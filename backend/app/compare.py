"""Compare a model as built in a developer's workspace with the same model in Production.

Recce (DataRecce, Apache-2.0) is the model for what to compare: schema, row count, profile (counts,
nulls, distinct, min, max, mean), top-k values and a value diff by primary key. Recce itself is not
embedded. It is its own server and UI, and it reads a base and a current schema through ONE warehouse
connection, while in Eltmo each environment has its own database or file. So the same checks are
done here, each side through its own connection:

* ``sql`` mode: both relations are reachable through one connection (two schemas of one database),
  so rows are joined in the warehouse (`impact.diff_model`).
* ``fetch`` mode: the relations live in different databases. Each side is aggregated in place (counts,
  profile, top-k) and the rows are read ordered by key, up to `max_rows`, and joined here.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from . import access, artifacts, connections, environments, governance, impact, profiling, sqlquery, store

DEFAULT_ROWS = 50_000
MAX_ROWS = 200_000
MAX_COLUMNS = 60
TOP_K = 8
SAMPLES = 15


class CompareError(ValueError):
    pass


# ---- what to compare ---------------------------------------------------------------------------

def production(project_id: int) -> dict[str, Any] | None:
    return next((e for e in store.list_environments(project_id) if e["kind"] == "production"), None)


def _prod_manifest(view: dict[str, Any], env: dict[str, Any]) -> dict[str, Any] | None:
    path = environments.state_dir(env) / "manifest.json"
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            pass
    return artifacts.manifest(view)


def _find(manifest: dict[str, Any] | None, uid: str | None, name: str) -> tuple[str, dict[str, Any]] | None:
    nodes = (manifest or {}).get("nodes") or {}
    if uid and uid in nodes:
        return uid, nodes[uid]
    for u, n in nodes.items():
        if n.get("name") == name and n.get("resource_type") in impact.DIFFABLE:
            return u, n
    return None


def candidates(dev: dict[str, Any], limit: int = 500) -> list[dict[str, Any]]:
    """Models that could be compared, for a picker."""
    nodes = (artifacts.manifest(dev) or {}).get("nodes") or {}
    return [{"unique_id": u, "name": n.get("name")} for u, n in nodes.items()
            if n.get("resource_type") in impact.DIFFABLE][:limit]


def _fingerprint(view: dict[str, Any]) -> str:
    out = connections.resolve(view)
    out.pop("schema", None)
    for k in ("threads", "_target", "keepalives_idle", "connect_timeout"):
        out.pop(k, None)
    return json.dumps(out, sort_keys=True, default=str)


def same_warehouse(a: dict[str, Any], b: dict[str, Any]) -> bool:
    try:
        return _fingerprint(a) == _fingerprint(b)
    except Exception:  # noqa: BLE001
        return False


# ---- one side ------------------------------------------------------------------------------------

def _side(view: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    adapter = connections.adapter_for(view)[0]
    schema, table = node.get("schema"), node.get("alias") or node.get("name")
    rel = impact.relation(node, adapter)
    cols = sqlquery.columns(view, schema, table) if schema and table else []
    return {"view": view, "node": node, "adapter": adapter, "rel": rel, "label": f"{schema}.{table}",
            "database": node.get("database"), "columns": cols}


def _profile(side: dict[str, Any], cols: list[dict[str, Any]]) -> tuple[int, dict[str, dict[str, Any]], dict[str, list]]:
    """Row count, per-column aggregates and top values of the columns, on one connection."""
    sess = profiling._Session(side["view"])  # noqa: SLF001 - the profiler's own connection handling
    try:
        rel = side["rel"]
        rows = int(sess.run(f"select count(*) from {rel}")[0][0] or 0)
        prof = [{"name": c["name"], "type": c["type"], "kind": profiling.kind_of(c["type"])} for c in cols]
        for start in range(0, len(prof), profiling.CHUNK) if rows else []:
            chunk = prof[start:start + profiling.CHUNK]
            parts = [("n_all", "count(*)")] + [a for i, c in enumerate(chunk) for a in profiling._aggregates(c, i)]  # noqa: SLF001
            sql = f"select {', '.join(f'{e} as {a}' for a, e in parts)} from {rel}"
            row = sess.run(sql)[0]
            vals = {a: row[k] for k, (a, _e) in enumerate(parts)}
            for i, c in enumerate(chunk):
                profiling._fill(c, i, vals, rows)  # noqa: SLF001
        top: dict[str, list] = {}
        for c in prof:
            if not rows or c["kind"] not in ("text", "bool") or (c.get("distinct") or 0) > 500:
                continue
            q = profiling._q(c["name"])  # noqa: SLF001
            try:
                got = sess.run(f"select {q}, count(*) as n from {rel} group by {q} order by n desc, {q} limit {TOP_K}")
                top[c["name"]] = [[_plain(r[0]), int(r[1])] for r in got]
            except profiling.ProfileError:
                continue
        return rows, {c["name"]: c for c in prof}, top
    finally:
        sess.close()


def _plain(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v)


_STATS = ("non_null", "null_pct", "distinct", "min", "max", "mean", "zeros", "true_pct", "min_len", "max_len")


def _stat_changes(p: dict[str, Any] | None, d: dict[str, Any] | None) -> list[str]:
    if not p or not d:
        return []
    out = []
    for k in _STATS:
        a, b = p.get(k), d.get(k)
        if a is None and b is None:
            continue
        try:
            same = math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
        except (TypeError, ValueError):
            same = a == b
        if not same:
            out.append(k)
    return out


# ---- the value diff ---------------------------------------------------------------------------

def _norm(v: Any) -> Any:
    if isinstance(v, Decimal):
        v = float(v)
    if isinstance(v, float):
        return None if math.isnan(v) else round(v, 9)
    if isinstance(v, datetime):
        return v.replace(tzinfo=None) if v.tzinfo is None else v.astimezone().replace(tzinfo=None)
    return v


def _fetch(side: dict[str, Any], key: str, cols: list[str], limit: int, upto: Any = None) -> list[dict[str, Any]]:
    q = lambda c: profiling._q(c)  # noqa: E731, SLF001
    select = ", ".join(q(c) for c in dict.fromkeys([key] + cols))
    where, params = "", ()
    if upto is not None:
        where, params = f" where {q(key)} <= %s", (upto,)
    sql = f"select {select} from {side['rel']}{where} order by {q(key)} limit {int(limit)}"
    res = connections.query(side["view"], sql, params, limit=limit, portable=True)
    return res["rows"]


def _fetch_diff(prod: dict[str, Any], dev: dict[str, Any], key: str, shared: list[str], max_rows: int) -> dict[str, Any]:
    cols = [c for c in shared if c != key]
    p_rows = _fetch(prod, key, cols, max_rows + 1)
    p_cut = len(p_rows) > max_rows
    if p_cut:
        p_rows = p_rows[:max_rows]
    hi = p_rows[-1][key] if p_cut and p_rows else None
    d_rows = _fetch(dev, key, cols, max_rows + 1, hi)
    d_cut = len(d_rows) > max_rows
    if d_cut:
        d_rows = d_rows[:max_rows]
        hi = d_rows[-1][key]
        p_rows = [r for r in p_rows if r[key] is not None and r[key] <= hi]
    if hi is not None:
        d_rows = [r for r in d_rows if r[key] is not None and r[key] <= hi]
    pm = {_norm(r[key]): r for r in p_rows}
    dm = {_norm(r[key]): r for r in d_rows}
    added = [k for k in dm if k not in pm]
    removed = [k for k in pm if k not in dm]
    by_col: dict[str, int] = {}
    changed = 0
    samples: list[dict[str, Any]] = []
    for k, d in dm.items():
        p = pm.get(k)
        if p is None:
            continue
        diff = [c for c in cols if _norm(p[c]) != _norm(d[c])]
        if not diff:
            continue
        changed += 1
        for c in diff:
            by_col[c] = by_col.get(c, 0) + 1
        if len(samples) < SAMPLES:
            samples.append({"key": _plain(k), "changes": [{"column": c, "prod": _plain(p[c]), "dev": _plain(d[c])}
                                                           for c in diff[:6]]})
    return {"added": len(added), "removed": len(removed), "changed": changed, "changed_by_column": by_col,
            "samples": samples, "added_keys": [_plain(k) for k in added[:SAMPLES]],
            "removed_keys": [_plain(k) for k in removed[:SAMPLES]],
            "compared": len(pm.keys() | dm.keys()), "truncated": p_cut or d_cut,
            "note": (f"Only rows up to key {_plain(hi)} were compared (the first {max_rows:,} rows by {key})."
                     if p_cut or d_cut else None)}


# ---- entry point ------------------------------------------------------------------------------

def compare(dev: dict[str, Any], main: dict[str, Any], user: dict[str, Any] | None, name: str,
            uid: str | None = None, key: str | None = None, max_rows: int = DEFAULT_ROWS) -> dict[str, Any]:
    """Compare model `name` in the developer's workspace (`dev`) with Production."""
    env = production(main["id"])
    if not env:
        raise CompareError("This project has no Production environment to compare with.")
    if not access.has(access.project_role(user, main, env["id"]), "viewer"):
        raise CompareError("You do not have access to read Production data in this project.")
    max_rows = max(100, min(int(max_rows or DEFAULT_ROWS), MAX_ROWS))
    dev_m = artifacts.manifest(dev)
    mine = _find(dev_m, uid, name)
    if not mine:
        raise CompareError(f"{name} is not in your workspace's manifest yet. Compile or run it first.")
    uid, dev_node = mine
    pview = environments.deploy_view(main, env, create=False)
    theirs = _find(_prod_manifest(pview, env), uid, name)
    out: dict[str, Any] = {"name": name, "unique_id": uid, "environment": env["name"]}
    if not theirs:
        out["new_model"] = True
        out["note"] = f"{name} is not in {env['name']} yet, so this is a new model and there is nothing to compare with."
        return out
    prod_node = theirs[1]
    try:
        dev_side, prod_side = _side(dev, dev_node), _side(pview, prod_node)
    except Exception as exc:  # noqa: BLE001
        raise CompareError(f"Could not read the warehouse: {str(exc).splitlines()[0][:300]}") from exc
    out["dev_relation"] = dev_side["label"]
    out["prod_relation"] = prod_side["label"]
    if not dev_side["columns"]:
        raise CompareError(f"{dev_side['label']} is not in your warehouse yet. Run the model first (Run in the toolbar).")
    if not prod_side["columns"]:
        raise CompareError(f"{prod_side['label']} is not in {env['name']} yet. Has the model been deployed there?")
    same = same_warehouse(dev, pview)
    if same and dev_side["rel"] == prod_side["rel"]:
        raise CompareError("Your workspace builds into the Production table itself, so there is nothing to compare. "
                           "Point Development at its own database or schema.")
    out["mode"] = "sql" if same else "fetch"

    pc = {c["name"].lower(): c for c in prod_side["columns"]}
    dc = {c["name"].lower(): c for c in dev_side["columns"]}
    schema = []
    for k, c in {**pc, **dc}.items():
        a, b = pc.get(k), dc.get(k)
        status = "added" if not a else "removed" if not b else (
            "type_changed" if (a["type"] or "").lower() != (b["type"] or "").lower() else "same")
        schema.append({"name": (b or a)["name"], "prod_type": a and a["type"], "dev_type": b and b["type"],
                       "status": status})
    out["schema"] = schema
    shared = [k for k in dc if k in pc][:MAX_COLUMNS]
    out["columns_truncated"] = len([k for k in dc if k in pc]) > MAX_COLUMNS

    p_cols = [{"name": pc[k]["name"], "type": pc[k]["type"]} for k in shared]
    d_cols = [{"name": dc[k]["name"], "type": dc[k]["type"]} for k in shared]
    try:
        p_rows, p_prof, p_top = _profile(prod_side, p_cols)
        d_rows, d_prof, d_top = _profile(dev_side, d_cols)
    except profiling.ProfileError as exc:
        raise CompareError(f"A query failed: {exc}") from exc
    out["rows"] = {"prod": p_rows, "dev": d_rows}
    profile = []
    for k in shared:
        p, d = p_prof.get(pc[k]["name"]), d_prof.get(dc[k]["name"])
        profile.append({"name": dc[k]["name"], "type": dc[k]["type"], "kind": (d or {}).get("kind"),
                        "prod": {s: p.get(s) for s in _STATS if p and s in p}, "dev": {s: d.get(s) for s in _STATS if d and s in d},
                        "changed": _stat_changes(p, d), "prod_top": p_top.get(pc[k]["name"]),
                        "dev_top": d_top.get(dc[k]["name"]), "top_changed": p_top.get(pc[k]["name"]) != d_top.get(dc[k]["name"])
                        if (pc[k]["name"] in p_top or dc[k]["name"] in d_top) else False})
    out["profile"] = profile

    mkey = key or impact.unique_key(dev_m or {}, uid)
    if not mkey or mkey.lower() not in shared:
        out["values"] = {"skipped": True,
                         "note": "No unique key, so rows were not matched. Add a unique test to the model, or pick a key."}
        out["key_candidates"] = [c["name"] for c in d_cols]
    else:
        out["key"] = dc[mkey.lower()]["name"]
        out["key_candidates"] = [c["name"] for c in d_cols]
        try:
            if same:
                r = impact.diff_model(dev, uid, prod_node, dev_node, dev_m or {})
                if r.get("error"):
                    raise CompareError(r["error"])
                out["values"] = {k: r.get(k) for k in ("added", "removed", "changed", "changed_by_column", "note")
                                 if k in r}
                out["values"].update(samples=[], truncated=False)
            else:
                out["values"] = _fetch_diff(prod_side, dev_side, out["key"], [dc[k]["name"] for k in shared], max_rows)
        except CompareError:
            raise
        except Exception as exc:  # noqa: BLE001 - e.g. a column changed type
            out["values"] = {"skipped": True, "note": f"Rows were not compared: {str(exc).splitlines()[0][:300]}"}
    return _mask(out, main, user)


def _mask(out: dict[str, Any], main: dict[str, Any], user: dict[str, Any] | None) -> dict[str, Any]:
    """Hide the values of sensitive columns from people who may not see them."""
    try:
        if governance.can_see_sensitive(user, main):
            out["masked"] = []
            return out
        uid = out.get("unique_id")
        names = governance.masked_names(main, {uid} if uid else None)
    except Exception:  # noqa: BLE001 - when it cannot be told what is sensitive, hide every value
        names = {p["name"].lower() for p in out.get("profile", [])} | {(out.get("key") or "").lower()} \
            | {c["column"].lower() for s in (out.get("values") or {}).get("samples", []) for c in s["changes"]}
    hidden = [p["name"] for p in out.get("profile", []) if p["name"].lower() in names]
    for p in out.get("profile", []):
        if p["name"].lower() in names:
            for side in ("prod", "dev"):
                for k in ("min", "max"):
                    p[side].pop(k, None)
                p[f"{side}_top"] = None
    vals = out.get("values") or {}
    mark = "•••"
    key = (out.get("key") or "").lower()
    for s in vals.get("samples", []):
        for c in s["changes"]:
            if c["column"].lower() in names:
                c["prod"] = c["dev"] = mark
        if key in names:
            s["key"] = mark
    if key in names:
        vals["added_keys"] = [mark for _ in vals.get("added_keys", [])]
        vals["removed_keys"] = [mark for _ in vals.get("removed_keys", [])]
    out["masked"] = hidden
    return out
