"""Data profiling: row counts, null and distinct rates, ranges, top values and distributions.

Profiling pushes plain SQL aggregates down to the warehouse (no data leaves it except the summary),
so it works on every adapter Eltmo supports. The queries are written in PostgreSQL syntax and
translated per warehouse by sqlglot, like the Elementary reader. Libraries such as ydata-profiling
or whylogs were considered and left out: they pull rows into pandas, which neither scales nor
respects the warehouse's access rules.

Cost control: one exact ``count(*)`` first, then, when the table is bigger than ``sample_rows``, every
other query reads a sample (TABLESAMPLE SYSTEM, or ``random()`` on Redshift). Rates, distinct counts
and distributions of a sampled profile are estimates and are marked as such. Each statement has a
timeout, and only the first ``max_columns`` columns are profiled.

Profiles are stored in the app database, so the catalog shows history over time and Eltmo can
suggest tests from them (see dataquality.py).
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any

from croniter import croniter

from . import artifacts, connections, sqlquery, store

log = logging.getLogger("eltmo.profiling")

DEFAULTS: dict[str, Any] = {
    "enabled": False, "schedule": "0 6 * * *", "sample_rows": 100_000, "max_columns": 50,
    "include_views": False, "include_sources": True, "environment_id": None, "max_models": 60,
    "incremental": True, "full_every_days": 7, "watermarks": {},
    # which tables a schedule profiles: none until picked (per table, see TABLE_FIELDS), or every table ("all_tables")
    "all_tables": False, "tables": {}, "since": None,
}
TABLE_FIELDS = ("scheduled", "schedule", "sample_rows")  # per table: on the schedule?, its own cron, its own sample size
LIMITS = {"sample_rows": (1_000, 10_000_000), "max_columns": (1, 200), "max_models": (1, 500), "full_every_days": (0, 365)}
STATEMENT_TIMEOUT = 120
CHUNK = 12  # columns per aggregate query
TOP_N = 10
BUCKETS = 10
SEED = 42
VALUES_KEEP = 200  # a column with at most this many values keeps every value's count, so merges stay exact
# columns that say when a row arrived, best first; used on sources and incremental models only (see watermark_for)
ARRIVAL_COLUMNS = ("_dlt_load_id", "_loaded_at", "loaded_at", "_etl_loaded_at", "_airbyte_extracted_at",
                   "_fivetran_synced", "_ingested_at", "ingested_at", "_inserted_at", "inserted_at", "created_at",
                   "updated_at", "_updated_at")
_INCR_FILTER = re.compile(r"(\w+)\"?\s*>=?\s*\(\s*select\s+(?:max|coalesce\s*\(\s*max)\s*\(\s*\"?(\w+)", re.I)


class ProfileError(ValueError):
    pass


# ---- column kinds -------------------------------------------------------------------------------

_NUM = re.compile(r"(?:u?(?:tiny|small|medium|big|huge)?int(?:eger)?\d*|numeric|decimal|float\d*|double|real|number"
                  r"|bignumeric|bigdecimal|dec)\b")


def kind_of(data_type: str | None) -> str:
    t = (data_type or "").strip().lower()
    if t.startswith("bool"):
        return "bool"
    if _NUM.match(t):
        return "number"
    if "timestamp" in t or t.startswith(("date", "time")):
        return "time"
    if "char" in t or t in ("text", "string", "name") or t.startswith(("varchar", "string")):
        return "text"
    if t == "uuid":
        return "uuid"
    return "other"


def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _lit(value: float) -> str:
    return repr(float(value))


# ---- what can be profiled ------------------------------------------------------------------------

def _relation(adapter: Any, parts: tuple[str | None, str | None, str | None]) -> tuple[str, str, str]:
    database, schema, name = parts
    if not schema or not name:
        raise ProfileError("This node has no table in the warehouse")
    names = [database, schema, name] if adapter.three_part and database else [schema, name]
    return ".".join(_q(adapter.relation_name(n)) for n in names), schema, name


def _incremental_column(raw_code: str | None) -> str | None:
    """The column an incremental model filters new rows on, from `where x > (select max(x) from {{ this }})`."""
    if not raw_code or "is_incremental" not in raw_code:
        return None
    m = _INCR_FILTER.search(raw_code)
    return m.group(1) if m else None


def nodes(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Models, seeds, snapshots and sources of the project that live in the warehouse."""
    m = artifacts.manifest(project)
    if not m:
        return {}
    root = (m.get("metadata") or {}).get("project_name")
    out: dict[str, dict[str, Any]] = {}
    for uid, n in (m.get("nodes") or {}).items():
        if n.get("resource_type") in ("model", "seed", "snapshot") and n.get("package_name") == root:
            mat = (n.get("config") or {}).get("materialized") or n.get("resource_type")
            if mat == "ephemeral":
                continue
            out[uid] = {"unique_id": uid, "name": n.get("name"), "type": n["resource_type"], "materialized": mat,
                        "database": n.get("database"), "schema": n.get("schema"),
                        "table": n.get("alias") or n.get("name"), "tags": n.get("tags") or [],
                        "arrival": _incremental_column(n.get("raw_code") or n.get("raw_sql")) if mat == "incremental" else None}
    for uid, s in (m.get("sources") or {}).items():
        if s.get("package_name") == root:
            out[uid] = {"unique_id": uid, "name": f"{s.get('source_name')}.{s.get('name')}", "type": "source",
                        "materialized": "source", "database": s.get("database"), "schema": s.get("schema"),
                        "table": s.get("identifier") or s.get("name"), "tags": s.get("tags") or [],
                        "arrival": s.get("loaded_at_field")}
    return out


def env_of(project: dict[str, Any]) -> dict[str, Any]:
    """The environment a view of the project is in (its name and id), Development when it has none."""
    env = project.get("environment") or {}
    return {"id": env.get("id"), "name": env.get("name") or "Development"}


def _key(project_id: int, env_id: int | None) -> str:
    return f"profiling:{project_id}:env:{env_id or 'dev'}"


def settings(project_id: int, env_id: int | None = None) -> dict[str, Any]:
    """Profiling settings of one environment. Before settings were kept per environment there was one set
    for the project, with the environment its schedule ran in: that set still applies to that environment."""
    out = dict(DEFAULTS)
    raw = store.get_setting(_key(project_id, env_id))
    loaded: dict[str, Any] = {}
    if raw:
        loaded = json.loads(raw)
    else:
        legacy = store.get_setting(f"profiling:{project_id}")
        if legacy:
            old = json.loads(legacy)
            if old.get("environment_id") == env_id or (env_id and not old.get("environment_id") and _is_dev(env_id)):
                loaded = old
    out.update(loaded)
    if "all_tables" not in loaded and loaded.get("enabled"):
        out["all_tables"] = True  # a schedule switched on before tables were picked one by one profiled them all
    out["environment_id"] = env_id
    out["watermarks"] = dict(out.get("watermarks") or {})
    out["tables"] = {k: dict(v) for k, v in (out.get("tables") or {}).items()}
    return out


def _is_dev(env_id: int) -> bool:
    env = store.get_environment(env_id)
    return bool(env and env["kind"] == "development")


def _table_settings(cur: dict[str, Any], tables: dict[str, Any]) -> None:
    """Apply per-table changes: {uid: {scheduled, schedule, sample_rows}} (None as the value forgets the table)."""
    lo, hi = LIMITS["sample_rows"]
    for uid, change in tables.items():
        uid = str(uid)
        if change is None:
            cur["tables"].pop(uid, None)
            continue
        if not isinstance(change, dict):
            raise ProfileError("Table settings are {scheduled, schedule, sample_rows}")
        t = dict(cur["tables"].get(uid) or {})
        for key in TABLE_FIELDS:
            if key not in change:
                continue
            value = change[key]
            if key == "scheduled":
                if value is None:
                    t.pop("scheduled", None)  # follow the environment ("every table" or not)
                    continue
                if bool(value) and not t.get("scheduled"):
                    t["since"] = store.now()  # the next run is the first one after this, not a catch-up now
                t["scheduled"] = bool(value)
            elif key == "schedule":
                value = (value or "").strip() or None
                if value and not croniter.is_valid(value):
                    raise ProfileError(f"{value!r} is not a cron expression such as 0 6 * * *")
                t["schedule"] = value
            elif key == "sample_rows":
                if value in (None, ""):
                    t["sample_rows"] = None
                else:
                    if not lo <= int(value) <= hi:
                        raise ProfileError(f"sample rows must be between {lo:,} and {hi:,}")
                    t["sample_rows"] = int(value)
        t = {k: v for k, v in t.items() if v is not None}
        if t and set(t) != {"since"}:
            cur["tables"][uid] = t
        else:
            cur["tables"].pop(uid, None)


def save_settings(project_id: int, fields: dict[str, Any], env_id: int | None = None,
                  user_id: int | None = None) -> dict[str, Any]:
    """Save one environment's settings. In Development, whoever saves them is remembered: the schedule
    profiles the tables their workspace builds (a table picked on a feature branch is not in main)."""
    cur = settings(project_id, env_id)
    was_on = cur["enabled"]
    for key in DEFAULTS:
        if key in fields and fields[key] is not None and key not in ("environment_id", "watermarks", "tables", "since"):
            cur[key] = fields[key]
    if isinstance(fields.get("watermarks"), dict):
        for uid, col in fields["watermarks"].items():
            if col is None:
                cur["watermarks"].pop(uid, None)  # back to automatic
            else:
                cur["watermarks"][str(uid)] = str(col)  # a column, or "" for always a full profile
    if isinstance(fields.get("tables"), dict):
        _table_settings(cur, fields["tables"])
        if any(isinstance(v, dict) and v.get("scheduled") for v in fields["tables"].values()) and "enabled" not in fields:
            cur["enabled"] = True  # ticking a table for the schedule means the schedule should run
    if not croniter.is_valid(str(cur["schedule"])):
        raise ProfileError("The schedule must be a cron expression such as 0 6 * * *")
    for key, (lo, hi) in LIMITS.items():
        cur[key] = int(cur[key])
        if not lo <= cur[key] <= hi:
            raise ProfileError(f"{key.replace('_', ' ')} must be between {lo:,} and {hi:,}")
    for key in ("enabled", "include_views", "include_sources", "incremental", "all_tables"):
        cur[key] = bool(cur[key])
    if cur["enabled"] and (not was_on or not cur.get("since")):
        cur["since"] = store.now()
    cur["environment_id"] = env_id
    if user_id and (not env_id or _is_dev(env_id)):
        cur["workspace_user"] = user_id
    store.set_setting(_key(project_id, env_id), json.dumps(cur))
    return cur


def watermark_for(node: dict[str, Any], cols: list[dict[str, Any]], cfg: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """The column that tells new rows from rows already profiled, and why (or why there is none).

    Only rows that never change can be profiled incrementally. Sources (raw loads) and incremental models
    append; a table model is rebuilt each run and its old rows can change, so it needs a column someone
    picked for it. Snapshots rewrite old rows (dbt_valid_to), so they always get a full profile.
    """
    if not cfg.get("incremental", True):
        return None, "Incremental profiling is turned off for this environment"
    by_name = {c["name"].lower(): c for c in cols}
    chosen = (cfg.get("watermarks") or {}).get(node["unique_id"])
    if chosen == "":
        return None, "Set to always profile every row"
    if chosen:
        col = by_name.get(chosen.lower())
        if not col:
            return None, f"The chosen column {chosen} is not in the table any more"
        return col, f"{col['name']} (chosen)"
    if node["type"] in ("snapshot", "seed"):
        return None, "Snapshots and seeds are profiled in full"
    if node["materialized"] not in ("source", "incremental"):
        return None, "Rebuilt on every run, so old rows can change. Pick a column to profile only new rows"
    hint = (node.get("arrival") or "").strip().strip('"').lower()
    if hint and hint in by_name and kind_of(by_name[hint]["type"]) in ("time", "number"):
        return by_name[hint], f"{by_name[hint]['name']} ({'loaded_at_field' if node['type'] == 'source' else 'the incremental filter'})"
    for name in ARRIVAL_COLUMNS:
        col = by_name.get(name)
        if col and (kind_of(col["type"]) == "time" or name == "_dlt_load_id"):
            return col, f"{col['name']} (found by name)"
    return None, "No column says when a row arrived (such as _dlt_load_id or loaded_at). Pick one to profile only new rows"


# ---- running queries -----------------------------------------------------------------------------

class _Session:
    def __init__(self, project: dict[str, Any]) -> None:
        try:
            self.conn, self.adapter, _out = connections._open(project)
        except Exception as exc:  # noqa: BLE001
            raise ProfileError(str(exc)) from exc
        self.adapter.harden(self.conn, STATEMENT_TIMEOUT)
        self.queries = 0

    def run(self, sql: str) -> list[tuple[Any, ...]]:
        native, args = self.adapter.prepare(sql, None, True)
        cur = self.conn.cursor()
        try:
            cur.execute(native, args)
            self.queries += 1
            return list(cur.fetchall()) if cur.description else []
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).strip() or exc.__class__.__name__
            if hasattr(self.conn, "rollback"):  # a failed statement poisons a PostgreSQL transaction
                try:
                    self.conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
            raise ProfileError(msg.splitlines()[0][:300]) from exc

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


def _num(v: Any) -> Any:
    return sqlquery.jsonable(v)


def _pct(part: Any, whole: Any) -> float | None:
    return round(100 * float(part) / float(whole), 2) if whole else None


def _flags(c: dict[str, Any], n: int) -> list[str]:
    out = []
    nn, nd = c.get("non_null") or 0, c.get("distinct")
    if n and nn == 0:
        out.append("all null")
    elif nd == 1 and n > 1:
        out.append("constant")
    elif nd is not None and nn == nd and nn > 1 and c["kind"] != "bool":
        out.append("unique")
    if c.get("empty"):
        out.append("has empty strings")
    return out


def _aggregates(c: dict[str, Any], i: int) -> list[tuple[str, str]]:
    """(alias, expression) pairs of the aggregates one column needs."""
    q, kind = _q(c["name"]), c["kind"]
    out = [(f"nn{i}", f"count({q})")]
    if kind in ("number", "text", "time", "bool", "uuid"):
        out.append((f"nd{i}", f"count(distinct {q})"))
    if kind == "number":
        f = f"cast({q} as double precision)"
        out += [(f"mn{i}", f"min({q})"), (f"mx{i}", f"max({q})"), (f"av{i}", f"avg({f})"), (f"sd{i}", f"stddev({f})"),
                (f"zr{i}", f"sum(case when {q} = 0 then 1 else 0 end)"),
                (f"ng{i}", f"sum(case when {q} < 0 then 1 else 0 end)"),
                (f"sm{i}", f"sum({f})"), (f"sq{i}", f"sum({f} * {f})")]
    elif kind == "time":
        out += [(f"mn{i}", f"min({q})"), (f"mx{i}", f"max({q})")]
    elif kind == "text":
        out += [(f"lmin{i}", f"min(length({q}))"), (f"lmax{i}", f"max(length({q}))"),
                (f"lavg{i}", f"avg(length({q}))"), (f"em{i}", f"sum(case when {q} = '' then 1 else 0 end)"),
                (f"lsm{i}", f"sum(length({q}))")]
    elif kind == "bool":
        out.append((f"tr{i}", f"sum(case when {q} then 1 else 0 end)"))
    return out


def _sample_from(adapter: Any, rel: str, rows: int, sample_rows: int) -> tuple[str, bool, float]:
    """The FROM clause the profile reads (a sample when the table is big) and the sampled percentage."""
    if rows <= sample_rows:
        return f"from {rel}", False, 100.0
    pct = max(100.0 * sample_rows / rows, 0.0001)
    return _sampled(adapter, rel, pct), True, pct


def _sampled(adapter: Any, rel: str, pct: float, where: str = "") -> str:
    if adapter.sample_style == "random":
        return f"from {rel} where random() < {pct / 100:.8f}" + (f" and {where}" if where else "")
    seed = f" repeatable ({SEED})" if adapter.type in ("postgres", "duckdb") else ""  # every query sees one sample
    return f"from {rel} tablesample system ({pct:.6f}){seed}" + (f" where {where}" if where else "")


def _literal(col: dict[str, Any], value: Any) -> str:
    """A watermark value as SQL, typed like its column so time zones and precision compare correctly."""
    kind = kind_of(col["type"])
    if kind == "number":
        return repr(float(value)) if not str(value).lstrip("-").isdigit() else str(int(value))
    text = "'" + str(value).replace("'", "''") + "'"
    return f"cast({text} as {col['type']})" if kind == "time" else text


def profile_node(project: dict[str, Any], uid: str, sample_rows: int | None = None, max_columns: int | None = None,
                 by: str | None = None, session: _Session | None = None, full: bool = False) -> dict[str, Any]:
    """Profile one model, seed, snapshot or source and store the result.

    After a first full profile, a node with a watermark column (see watermark_for) is profiled
    incrementally: only rows newer than the last profile are read and their statistics are merged into the
    stored ones. A full profile runs instead when asked (``full``), when the columns changed, when rows were
    updated or deleted (the exact row count does not add up), and every ``full_every_days``.
    """
    node = nodes(project).get(uid)
    if not node:
        raise ProfileError("That node is not in the project's manifest or has no table in the warehouse")
    env = env_of(project)
    cfg = settings(project["id"], env["id"])
    sample_rows = int(sample_rows or (cfg["tables"].get(uid) or {}).get("sample_rows") or cfg["sample_rows"])
    max_columns = int(max_columns or cfg["max_columns"])
    own = session is None
    sess = session or _Session(project)
    started = time.monotonic()
    try:
        rel, schema, table = _relation(sess.adapter, (node["database"], node["schema"], node["table"]))
        cols = sqlquery.columns(project, schema, table)
        if not cols:
            raise ProfileError(f"{schema}.{table} was not found in the warehouse. Build it first.")
        profiled = [{"name": c["name"], "type": c["type"], "kind": kind_of(c["type"])} for c in cols[:max_columns]]
        skipped = [c["name"] for c in cols[max_columns:]]
        wm, wm_why = watermark_for(node, cols, cfg)
        state = store.get_profile_state(project["id"], env["name"], uid) if wm else None
        why_full = "Asked for a full profile" if full else ("First profile" if wm and not state else wm_why)
        if wm and state and not full:
            done = _incremental(sess, rel, f"{schema}.{table}", profiled, wm, state, cfg, sample_rows)
            if isinstance(done, dict):
                return _save(project, uid, env["name"], f"{schema}.{table}", done, skipped, sess, started, by, wm,
                             cfg, state)
            why_full = done
        result = _full(sess, rel, profiled, sample_rows, wm)
    finally:
        if own:
            sess.close()
    result["why_full"] = why_full
    return _save(project, uid, env["name"], f"{schema}.{table}", result, skipped, sess, started, by, wm, cfg, None)


def _full(sess: _Session, rel: str, profiled: list[dict[str, Any]], sample_rows: int,
          wm: dict[str, Any] | None) -> dict[str, Any]:
    """Every row (or a sample of a big table), with the running totals an incremental profile continues from."""
    head = "select count(*)" + (f", max({_q(wm['name'])})" if wm else "") + f" from {rel}"
    first = sess.run(head)[0]
    rows = int(first[0])
    mark = _num(first[1]) if wm else None
    source, sampled, pct = _sample_from(sess.adapter, rel, rows, sample_rows)
    n = rows
    base = f"with s as (select * {source})"
    for start in range(0, len(profiled), CHUNK) if rows else []:
        chunk = profiled[start:start + CHUNK]
        parts = [("n_all", "count(*)")] + [a for i, c in enumerate(chunk) for a in _aggregates(c, i)]
        sql = f"select {', '.join(f'{e} as {a}' for a, e in parts)} from s"
        row = sess.run(f"{base} {sql}")[0]
        vals = {a: row[k] for k, (a, _e) in enumerate(parts)}
        if start == 0 and sampled and not vals["n_all"]:  # the sample was too small to hit a single page
            source, sampled, pct = f"from {rel}", False, 100.0
            base = f"with s as (select * {source})"
            row = sess.run(f"{base} {sql}")[0]
            vals = {a: row[k] for k, (a, _e) in enumerate(parts)}
        if start == 0:
            n = int(vals["n_all"] or 0)
        for i, c in enumerate(chunk):
            _fill(c, i, vals, int(vals["n_all"] or 0))
    for c in profiled:
        if not n or not c.get("non_null"):
            continue
        _extras(sess, base, c)
        c["flags"] = _flags(c, n)
    for c in profiled:
        c.setdefault("flags", _flags(c, n))
    return {"rows": rows, "n": n, "sampled": sampled, "pct": pct, "mark": mark, "columns": profiled, "mode": "full"}


def _incremental(sess: _Session, rel: str, relation: str, profiled: list[dict[str, Any]], wm: dict[str, Any],
                 state: dict[str, Any], cfg: dict[str, Any], sample_rows: int) -> dict[str, Any] | str:
    """Read only rows newer than the stored watermark and merge them in; or say why a full profile is needed."""
    if state.get("relation") != relation:
        return "The table moved, so it was profiled in full"
    if state.get("watermark_column") != wm["name"]:
        return f"The watermark column changed to {wm['name']}, so it was profiled in full"
    if [[c["name"], c["type"]] for c in profiled] != state.get("schema"):
        return "Columns were added, removed or changed type, so it was profiled in full"
    every = int(cfg.get("full_every_days") or 0)
    if every and state.get("full_at"):
        age = datetime.now(timezone.utc) - datetime.fromisoformat(state["full_at"])
        if age.total_seconds() >= every * 86400:
            return f"The full profile every {every} day{'s' if every != 1 else ''} was due"
    if state.get("mark") is None:
        new_where = f"{_q(wm['name'])} is not null"
    else:
        new_where = f"{_q(wm['name'])} > {_literal(wm, state['mark'])}"
    first = sess.run(f"select count(*), max({_q(wm['name'])}), sum(case when {new_where} then 1 else 0 end) from {rel}")[0]
    rows, mark, new = int(first[0]), _num(first[1]), int(first[2] or 0)
    if rows != int(state["rows"]) + new:
        return (f"Rows were changed or deleted since the last profile ({int(state['rows']):,} + {new:,} new "
                f"≠ {rows:,}), so it was profiled in full")
    if new == 0:
        return {"rows": rows, "n": state["n"], "sampled": state["sampled"], "pct": state["pct"], "mark": state.get("mark"),
                "columns": [_from_acc(dict(c), state["acc"].get(c["name"]) or {}, state["n"]) for c in profiled],
                "mode": "unchanged", "new_rows": 0}
    if not state["sampled"] and new > sample_rows:
        return f"{new:,} new rows is more than the sample size, so it was profiled in full"
    upper = f"{_q(wm['name'])} <= {_literal(wm, mark)}" if mark is not None else ""
    where = " and ".join(x for x in (new_where, upper) if x)
    source = _sampled(sess.adapter, rel, state["pct"], where) if state["sampled"] else f"from {rel} where {where}"
    base = f"with s as (select * {source})"
    acc = {k: dict(v) for k, v in state["acc"].items()}
    n_new = 0
    fresh: dict[str, dict[str, Any]] = {}
    for start in range(0, len(profiled), CHUNK):
        chunk = profiled[start:start + CHUNK]
        parts = [("n_all", "count(*)")] + [a for i, c in enumerate(chunk) for a in _aggregates(c, i)]
        row = sess.run(f"{base} select {', '.join(f'{e} as {a}' for a, e in parts)} from s")[0]
        vals = {a: row[k] for k, (a, _e) in enumerate(parts)}
        n_new = int(vals["n_all"] or 0)
        for i, c in enumerate(chunk):
            tmp = dict(c)
            _fill(tmp, i, vals, n_new)
            fresh[c["name"]] = tmp
    old_where = f"{_q(wm['name'])} <= {_literal(wm, state['mark'])}" if state.get("mark") is not None else "1 = 0"
    for c in profiled:
        a, f = acc.setdefault(c["name"], {}), fresh[c["name"]]
        if not f.get("non_null"):
            continue
        _merge(sess, base, rel, c, a, f, old_where)
    out = [_from_acc(dict(c), acc.get(c["name"]) or {}, int(state["n"]) + n_new) for c in profiled]
    return {"rows": rows, "n": int(state["n"]) + n_new, "sampled": state["sampled"], "pct": state["pct"], "mark": mark,
            "columns": out, "mode": "incremental", "new_rows": new, "acc": acc}


def _merge(sess: _Session, base: str, rel: str, c: dict[str, Any], a: dict[str, Any], f: dict[str, Any],
           old_where: str) -> None:
    """Add the new rows' statistics of one column (``f``) to its running totals (``a``)."""
    q, kind = _q(c["name"]), c["kind"]
    old_nn, old_nd = int(a.get("nn") or 0), a.get("nd")
    a["nn"] = old_nn + f["non_null"]
    for key, pick in (("min", min), ("max", max)):
        if f.get(key) is not None:
            a[key] = f[key] if a.get(key) is None else pick(a[key], f[key])
    for key in ("zeros", "negatives", "empty", "sum", "sumsq", "lsum", "tr"):
        if f.get(key) is not None:
            a[key] = (a.get(key) or 0) + f[key]
    if kind == "text":
        a["lmin"] = f["min_len"] if a.get("lmin") is None else min(a["lmin"], f["min_len"])
        a["lmax"] = f["max_len"] if a.get("lmax") is None else max(a["lmax"], f["max_len"])
    try:
        if a.get("values") is not None:  # few values: keep every count, so distinct and top values stay exact
            res = sess.run(f"{base} select cast({q} as varchar) as v, count(*) as c from s where {q} is not null "
                           f"group by 1 order by 2 desc limit {VALUES_KEEP + 1}")
            vals = dict(a["values"])
            for v, cnt in res:
                vals[str(v)[:80]] = vals.get(str(v)[:80], 0) + int(cnt)
            a["values"] = vals if len(vals) <= VALUES_KEEP and len(res) <= VALUES_KEEP else None
            if a["values"] is not None:
                a["nd"], a["nd_estimate"] = len(vals), False
        if a.get("values") is None and old_nd is not None and f.get("distinct") is not None:
            if old_nd == old_nn and old_nn:  # it was unique: prove whether it still is
                overlap = int(sess.run(f"{base} select count(*) from s where {q} in "
                                       f"(select {q} from {rel} where {old_where})")[0][0] or 0)
                a["nd"], a["nd_estimate"] = old_nd + f["distinct"] - overlap, False
            else:
                a["nd"], a["nd_estimate"] = min(old_nd + f["distinct"], a["nn"]), True
            if a.get("top") and kind in ("number", "text", "bool", "time"):
                res = sess.run(f"{base} select cast({q} as varchar) as v, count(*) as c from s where {q} is not null "
                               f"group by 1 order by 2 desc limit {TOP_N}")
                top = {t["value"]: t["count"] for t in a["top"]}
                for v, cnt in res:
                    top[str(v)[:80]] = top.get(str(v)[:80], 0) + int(cnt)
                a["top"] = [{"value": v, "count": n} for v, n in sorted(top.items(), key=lambda kv: -kv[1])[:TOP_N]]
                a["top_estimate"] = True
        if kind == "number" and a.get("hist") and a.get("min") is not None and a.get("max") is not None:
            a["hist"] = _merge_hist(sess, base, q, a["hist"], float(a["min"]), float(a["max"]))
    except ProfileError as exc:
        a["extras_error"] = str(exc)


def _merge_hist(sess: _Session, base: str, q: str, old: list[dict[str, Any]], lo: float, hi: float) -> list[dict[str, Any]]:
    """The old histogram re-bucketed onto the merged range (by bucket middle), plus the new rows' histogram."""
    if hi <= lo:
        return old
    width = (hi - lo) / BUCKETS
    counts = [0] * BUCKETS
    for b in old:
        mid = (float(b["lo"]) + float(b["hi"])) / 2
        counts[min(max(int((mid - lo) // width), 0), BUCKETS - 1)] += int(b["count"])
    res = sess.run(f"{base} select least(cast(floor((cast({q} as double precision) - {_lit(lo)}) / {_lit(width)}) "
                   f"as integer), {BUCKETS - 1}) as b, count(*) as c from s where {q} is not null group by 1 order by 1")
    for b, cnt in res:
        if b is not None:
            counts[min(max(int(b), 0), BUCKETS - 1)] += int(cnt)
    return [{"lo": round(lo + k * width, 6), "hi": round(lo + (k + 1) * width, 6), "count": counts[k]} for k in range(BUCKETS)]


def _acc_of(c: dict[str, Any]) -> dict[str, Any]:
    """The running totals of a fully profiled column, kept so the next profile can read only new rows."""
    a: dict[str, Any] = {"nn": c.get("non_null") or 0, "nd": c.get("distinct")}
    for key in ("min", "max", "zeros", "negatives", "empty", "sum", "sumsq", "lsum", "tr", "hist"):
        if c.get(key) is not None:
            a[key] = c[key]
    if c["kind"] == "text":
        a["lmin"], a["lmax"] = c.get("min_len"), c.get("max_len")
    a["values"] = c.pop("_values", None)
    if c.get("top"):
        a["top"] = [{"value": t["value"], "count": t["count"]} for t in c["top"]]
    return a


def _from_acc(c: dict[str, Any], a: dict[str, Any], n: int) -> dict[str, Any]:
    """A column's profile computed from its running totals."""
    nn = int(a.get("nn") or 0)
    c["non_null"] = nn
    c["null_pct"] = _pct(n - nn, n) if n else None
    if a.get("nd") is not None:
        c["distinct"] = int(a["nd"])
        c["distinct_pct"] = _pct(c["distinct"], nn)
        if a.get("nd_estimate"):
            c["distinct_estimate"] = True
    kind = c["kind"]
    if kind in ("number", "time"):
        c["min"], c["max"] = a.get("min"), a.get("max")
    if kind == "number":
        s, sq = a.get("sum"), a.get("sumsq")
        c["mean"] = _round(s / nn) if s is not None and nn else None
        c["stddev"] = _round(math.sqrt(max(0.0, (sq - s * s / nn) / (nn - 1)))) if s is not None and sq is not None and nn > 1 else None
        c["zeros"], c["negatives"] = int(a.get("zeros") or 0), int(a.get("negatives") or 0)
        if a.get("hist"):
            c["hist"] = a["hist"]
    elif kind == "text":
        c.update(min_len=a.get("lmin"), max_len=a.get("lmax"), avg_len=_round(a["lsum"] / nn) if a.get("lsum") is not None and nn else None,
                 empty=int(a.get("empty") or 0))
    elif kind == "bool":
        c["true_pct"] = _pct(a.get("tr") or 0, nn)
    if a.get("values") is not None:
        top = sorted(a["values"].items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_N]
        c["top"] = [{"value": v, "count": cnt, "pct": _pct(cnt, nn)} for v, cnt in top]
    elif a.get("top"):
        c["top"] = [{"value": t["value"], "count": t["count"], "pct": _pct(t["count"], nn)} for t in a["top"]]
        if a.get("top_estimate"):
            c["top_estimate"] = True
    if a.get("extras_error"):
        c["extras_error"] = a["extras_error"]
    c["flags"] = _flags(c, n)
    return c


def _save(project: dict[str, Any], uid: str, env: str, relation: str, res: dict[str, Any], skipped: list[str],
          sess: _Session, started: float, by: str | None, wm: dict[str, Any] | None, cfg: dict[str, Any],
          state: dict[str, Any] | None) -> dict[str, Any]:
    """Store a profile, and the running totals and watermark the next incremental profile starts from."""
    cols = res["columns"]
    if res["mode"] == "full":
        acc = {c["name"]: _acc_of(c) for c in cols}
    else:
        acc = res.get("acc") or (state or {}).get("acc") or {}
    for c in cols:  # running totals stay in the state, not in what the page shows
        for key in ("sum", "sumsq", "lsum", "tr", "_values"):
            c.pop(key, None)
    elapsed = round(time.monotonic() - started, 2)
    details: dict[str, Any] = {"watermark": wm["name"] if wm else None, "mark": res.get("mark"),
                               "queries": sess.queries}
    if res["mode"] != "full":
        details["new_rows"] = res.get("new_rows", 0)
        details["full_at"] = (state or {}).get("full_at")
    else:
        details["why_full"] = res.get("why_full")
    if wm:
        store.set_profile_state(project["id"], env, uid, {
            "v": 1, "relation": relation, "watermark_column": wm["name"], "mark": res.get("mark"),
            "rows": res["rows"], "n": res["n"], "sampled": res["sampled"], "pct": res["pct"],
            "full_at": store.now() if res["mode"] == "full" else (state or {}).get("full_at") or store.now(),
            "schema": [[c["name"], c["type"]] for c in cols], "acc": acc})
    else:
        store.set_profile_state(project["id"], env, uid, None)
    pid = store.save_profile(project["id"], uid, relation, env, res["rows"], res["n"], res["sampled"], elapsed, cols,
                             by, res["mode"], details)
    return {"unique_id": uid, "relation": relation, "environment": env, "row_count": res["rows"],
            "sample_rows": res["n"], "sampled": res["sampled"], "sample_pct": round(res["pct"], 4), "elapsed": elapsed,
            "columns": cols, "skipped_columns": skipped, "queries": sess.queries, "mode": res["mode"],
            "details": details, "id": pid, "profiled_at": store.now()}


def _fill(c: dict[str, Any], i: int, v: dict[str, Any], n: int) -> None:
    nn = int(v.get(f"nn{i}") or 0)
    c["non_null"] = nn
    c["null_pct"] = _pct(n - nn, n) if n else None
    if f"nd{i}" in v:
        c["distinct"] = int(v[f"nd{i}"] or 0)
        c["distinct_pct"] = _pct(c["distinct"], nn)
    if c["kind"] == "number":
        c.update(min=_num(v[f"mn{i}"]), max=_num(v[f"mx{i}"]), mean=_round(v[f"av{i}"]), stddev=_round(v[f"sd{i}"]),
                 zeros=int(v[f"zr{i}"] or 0), negatives=int(v[f"ng{i}"] or 0),
                 sum=None if v[f"sm{i}"] is None else float(v[f"sm{i}"]),
                 sumsq=None if v[f"sq{i}"] is None else float(v[f"sq{i}"]))
    elif c["kind"] == "time":
        c.update(min=_num(v[f"mn{i}"]), max=_num(v[f"mx{i}"]))
    elif c["kind"] == "text":
        c.update(min_len=_num(v[f"lmin{i}"]), max_len=_num(v[f"lmax{i}"]), avg_len=_round(v[f"lavg{i}"]),
                 empty=int(v[f"em{i}"] or 0), lsum=None if v[f"lsm{i}"] is None else int(v[f"lsm{i}"]))
    elif c["kind"] == "bool":
        c["true_pct"] = _pct(v[f"tr{i}"] or 0, nn)
        c["tr"] = int(v[f"tr{i}"] or 0)


def _round(v: Any) -> float | None:
    return None if v is None else round(float(v), 4)


def _extras(sess: _Session, base: str, c: dict[str, Any]) -> None:
    """Top values and a histogram, for columns where they say something. A failure only skips that column's extras.
    A column with few values keeps every value's count, so a later incremental profile can merge them exactly."""
    q, kind = _q(c["name"]), c["kind"]
    nn, nd = c["non_null"], c.get("distinct")
    try:
        if kind in ("number", "text", "bool", "time") and nd and not (nd == nn and nd > TOP_N * 4):
            keep = nd <= VALUES_KEEP
            res = sess.run(f"{base}, g as (select cast({q} as varchar) as v, count(*) as c from s "
                           f"where {q} is not null group by 1) select v, c, (select sum(c) from g) as total "
                           f"from g order by 2 desc, 1 limit {VALUES_KEEP if keep else TOP_N}")
            c["top"] = [{"value": str(r[0])[:80], "count": int(r[1]), "pct": _pct(r[1], r[2])} for r in res[:TOP_N]]
            if keep:
                values: dict[str, int] = {}
                for r in res:
                    values[str(r[0])[:80]] = values.get(str(r[0])[:80], 0) + int(r[1])
                c["_values"] = values
        lo, hi = c.get("min"), c.get("max")
        if kind == "number" and nd and nd > 2 and lo is not None and hi is not None and hi > lo:
            width = (float(hi) - float(lo)) / BUCKETS
            res = sess.run(
                f"{base} select least(cast(floor((cast({q} as double precision) - {_lit(lo)}) / {_lit(width)}) "
                f"as integer), {BUCKETS - 1}) as b, count(*) as c from s where {q} is not null group by 1 order by 1")
            counts = {int(r[0]): int(r[1]) for r in res if r[0] is not None}
            c["hist"] = [{"lo": round(float(lo) + k * width, 6), "hi": round(float(lo) + (k + 1) * width, 6),
                          "count": counts.get(k, 0)} for k in range(BUCKETS)]
    except ProfileError as exc:
        c["extras_error"] = str(exc)


# ---- history and changes ---------------------------------------------------------------------------

def changes(prev: dict[str, Any] | None, cur: dict[str, Any]) -> list[dict[str, str]]:
    """What moved between two profiles of the same node, in words."""
    if not prev:
        return []
    out: list[dict[str, str]] = []
    a, b = prev.get("row_count"), cur.get("row_count")
    if a and b is not None and abs(b - a) / a >= 0.25:
        out.append({"level": "warn", "text": f"Row count {'grew' if b > a else 'fell'} {abs(b - a) / a:.0%} "
                                              f"({a:,} → {b:,})"})
    elif a and b == 0:
        out.append({"level": "bad", "text": "The table is now empty"})
    old = {c["name"]: c for c in prev.get("columns") or []}
    new = {c["name"]: c for c in cur.get("columns") or []}
    for name in sorted(set(new) - set(old)):
        out.append({"level": "info", "text": f"New column {name}"})
    for name in sorted(set(old) - set(new)):
        out.append({"level": "warn", "text": f"Column {name} is gone"})
    for name, c in new.items():
        o = old.get(name)
        if not o:
            continue
        if o.get("type") != c.get("type"):
            out.append({"level": "warn", "text": f"{name} changed type: {o.get('type')} → {c.get('type')}"})
        if c.get("null_pct") is not None and o.get("null_pct") is not None and c["null_pct"] - o["null_pct"] >= 10:
            out.append({"level": "warn", "text": f"{name} nulls rose from {o['null_pct']}% to {c['null_pct']}%"})
        if "unique" in (o.get("flags") or []) and "unique" not in (c.get("flags") or []) and not c.get("distinct") == 0:
            out.append({"level": "bad", "text": f"{name} used to be unique and has duplicates now"})
    return out


def history(project_id: int, uid: str, environment: str | None = None, limit: int = 30) -> dict[str, Any]:
    rows = store.list_profiles(project_id, uid, limit, environment)
    trend = [{"id": r["id"], "at": r["profiled_at"], "rows": r["row_count"], "sampled": r["sampled"],
              "nulls": {c["name"]: c.get("null_pct") for c in r["columns"]},
              "distinct": {c["name"]: c.get("distinct_pct") for c in r["columns"]}} for r in reversed(rows)]
    latest = rows[0] if rows else None
    return {"latest": latest, "trend": trend, "changes": changes(rows[1] if len(rows) > 1 else None, latest) if latest else []}


def overview(project: dict[str, Any]) -> dict[str, Any]:
    """Every node of the project with the state of its newest profile, in the environment being viewed."""
    env = env_of(project)
    cfg = settings(project["id"], env["id"])
    latest = store.latest_profiles(project["id"], env["name"])
    out = []
    for uid, n in nodes(project).items():
        p = latest.get(uid)
        t = cfg["tables"].get(uid) or {}
        on = scheduled(n, cfg)
        out.append({**n, "watermark_choice": cfg["watermarks"].get(uid),
                    "table": {"scheduled": on, "explicit": "scheduled" in t, "schedule": t.get("schedule"),
                              "sample_rows": t.get("sample_rows"),
                              "next_run": _next_fire(t.get("schedule") or cfg["schedule"]) if on and cfg["enabled"] else None},
                    "profile": None if not p else {
            "id": p["id"], "at": p["profiled_at"], "rows": p["row_count"], "sampled": p["sampled"],
            "columns": len(p["columns"]), "elapsed": p["elapsed"], "mode": p.get("mode") or "full",
            "new_rows": (p.get("details") or {}).get("new_rows"), "watermark": (p.get("details") or {}).get("watermark"),
            "flags": sum(len(c.get("flags") or []) for c in p["columns"])}})
    out.sort(key=lambda x: (x["profile"] is not None, x["type"], x["name"] or ""))
    return {"environment": env["name"], "environment_id": env["id"], "nodes": out, "settings": cfg,
            "scheduled_count": sum(1 for n in out if n["table"]["scheduled"]),
            "next_run": _next_fire(cfg["schedule"]) if cfg["enabled"] else None,
            "batch": batch_status(project["id"], env["id"])}


def watermark_info(project: dict[str, Any], uid: str) -> dict[str, Any]:
    """Which column decides what is new for a node, why, and the columns that could."""
    node = nodes(project).get(uid)
    if not node:
        raise ProfileError("That node is not in the project's manifest")
    env = env_of(project)
    cfg = settings(project["id"], env["id"])
    try:
        cols = sqlquery.columns(project, node["schema"], node["table"])
    except sqlquery.QueryError as exc:
        raise ProfileError(str(exc)) from exc
    wm, why = watermark_for(node, cols, cfg)
    state = store.get_profile_state(project["id"], env["name"], uid)
    return {"column": wm["name"] if wm else None, "why": why, "choice": cfg["watermarks"].get(uid),
            "candidates": [c["name"] for c in cols if kind_of(c["type"]) in ("time", "number") or c["name"] == "_dlt_load_id"],
            "mark": (state or {}).get("mark"), "full_at": (state or {}).get("full_at"),
            "incremental": cfg["incremental"], "full_every_days": cfg["full_every_days"]}


# ---- many nodes at once, and the schedule --------------------------------------------------------------

_batches: dict[tuple[int, int | None], dict[str, Any]] = {}
_lock = threading.Lock()


def batch_status(project_id: int, env_id: int | None = None) -> dict[str, Any] | None:
    return _batches.get((project_id, env_id))


def candidates(project: dict[str, Any], cfg: dict[str, Any] | None = None, uids: list[str] | None = None) -> list[str]:
    cfg = cfg or settings(project["id"], env_of(project)["id"])
    found = nodes(project)
    if uids is not None:
        return [u for u in uids if u in found]
    keep = [u for u, n in found.items()
            if (n["materialized"] != "view" or cfg["include_views"]) and (n["type"] != "source" or cfg["include_sources"])
            and (cfg["tables"].get(u) or {}).get("scheduled") is not False]  # a table taken off stays off
    return keep[: int(cfg["max_models"])]


def start_batch(project: dict[str, Any], uids: list[str], by: str | None, full: bool = False) -> dict[str, Any]:
    """Profile several nodes in a background thread; poll batch_status for progress."""
    key = (project["id"], env_of(project)["id"])
    with _lock:
        cur = _batches.get(key)
        if cur and cur["state"] == "running":
            raise ProfileError("A profiling run is already in progress for this environment")
        state = {"state": "running", "total": len(uids), "done": 0, "failed": [], "started_at": store.now(),
                 "current": None, "by": by, "incremental": 0, "unchanged": 0, "full": 0}
        _batches[key] = state
    threading.Thread(target=_run_batch, args=(project, uids, by, state, full), daemon=True).start()
    return state


def _run_batch(project: dict[str, Any], uids: list[str], by: str | None, state: dict[str, Any], full: bool = False) -> None:
    sess: _Session | None = None
    try:
        sess = _Session(project)
        for uid in uids:
            state["current"] = uid
            try:
                res = profile_node(project, uid, by=by, session=sess, full=full)
                state[res["mode"]] = state.get(res["mode"], 0) + 1
            except ProfileError as exc:
                state["failed"].append({"unique_id": uid, "error": str(exc)})
                if sess.conn is not None and getattr(sess.conn, "closed", 0):
                    sess = _Session(project)
            state["done"] += 1
        state["state"] = "done"
    except Exception as exc:  # noqa: BLE001
        log.exception("profiling run failed")
        state["state"] = "error"
        state["error"] = str(exc)
    finally:
        state["current"] = None
        state["finished_at"] = store.now()
        if sess:
            sess.close()


def scheduled(node: dict[str, Any], cfg: dict[str, Any]) -> bool:
    """Whether the environment's schedule profiles this table: picked for it, or every table is (minus the
    views and sources the environment leaves out), unless it was taken off."""
    t = cfg["tables"].get(node["unique_id"]) or {}
    if "scheduled" in t:
        return bool(t["scheduled"])
    return bool(cfg.get("all_tables")) and (node["materialized"] != "view" or cfg["include_views"]) \
        and (node["type"] != "source" or cfg["include_sources"])


def _next_fire(cron: str, after: datetime | None = None) -> str:
    return croniter(cron, after or datetime.now(timezone.utc)).get_next(datetime).isoformat(timespec="seconds")


def due_tables(view: dict[str, Any], cfg: dict[str, Any], now: datetime | None = None) -> list[str]:
    """The tables whose own schedule (or the environment's) fired since they were last profiled, most
    overdue first. Each table keeps its own time, so tables picked with different schedules never all run at once."""
    if not cfg["enabled"]:
        return []
    now = now or datetime.now(timezone.utc)
    env = env_of(view)
    last = {u: p["profiled_at"] for u, p in store.latest_profiles(view["id"], env["name"]).items()}
    env_since = cfg.get("since") or now.isoformat(timespec="seconds")
    out: list[tuple[str, str]] = []
    for uid, n in nodes(view).items():
        if not scheduled(n, cfg):
            continue
        t = cfg["tables"].get(uid) or {}
        fired = croniter(t.get("schedule") or cfg["schedule"], now).get_prev(datetime).isoformat(timespec="seconds")
        floor = max(x for x in (t.get("since"), env_since, last.get(uid)) if x)
        if fired > floor:
            out.append((fired, uid))
    out.sort()
    return [u for _f, u in out][: int(cfg["max_models"])]


_checked: dict[tuple[int, int | None], str] = {}  # (project, environment) -> the minute it was last looked at


def view_for(project: dict[str, Any], env: dict[str, Any] | None, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """The project as an environment sees it: a staging or production checkout, or in Development the
    workspace of whoever set the schedule (else the shared main checkout)."""
    from . import environments

    if env and env["kind"] != "development":
        return environments.deploy_view(project, env, create=False)
    user = store.get_user(int(cfg["workspace_user"])) if cfg and cfg.get("workspace_user") else None
    return environments.dev_view(project, user, create=False)


def maybe_scheduled() -> None:
    """Called by the leader replica every few seconds: once a minute per environment, profile the tables whose
    schedule is due. They run one after another in one background run, never all at once, and a table that
    did not fit (Tables per run) waits for the next minute."""
    minute = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    for project in store.list_projects():
        envs = store.list_environments(project["id"]) or [None]
        for env in envs:
            env_id = env["id"] if env else None
            key = (project["id"], env_id)
            try:
                if _checked.get(key) == minute:
                    continue
                _checked[key] = minute
                cfg = settings(project["id"], env_id)
                if cfg["enabled"] and not cfg.get("since"):  # switched on before schedules kept a start time
                    cfg = save_settings(project["id"], {}, env_id)
                if not cfg["enabled"] or (batch_status(project["id"], env_id) or {}).get("state") == "running":
                    continue
                if not cfg["all_tables"] and not any(t.get("scheduled") for t in cfg["tables"].values()):
                    continue
                view = view_for(project, env, cfg)
                uids = due_tables(view, cfg)
                if uids:
                    start_batch(view, uids, "schedule")
            except Exception as exc:  # noqa: BLE001 - one project's trouble must not stop the others
                log.warning("scheduled profiling for project %s (%s) failed: %s", project.get("id"),
                            env["name"] if env else "Development", exc)


def after_job(project: dict[str, Any], job: dict[str, Any], jr_id: int) -> dict[str, Any] | None:
    """Profile what a job run just built or loaded (only new rows where possible): the models, seeds and
    snapshots its dbt steps built, and the sources its dlt pipelines load into."""
    from . import ingest

    found = nodes(project)
    uids = [n["unique_id"] for n in store.job_run_nodes(jr_id)
            if n["unique_id"] in found and n["status"] in ("success", "pass") and found[n["unique_id"]]["type"] != "source"]
    datasets = set()
    for step in job.get("steps") or []:
        if step.get("command") == "dlt":
            try:
                p = ingest.get(project, step["pipeline"])
                if p.get("dataset"):
                    datasets.add(str(p["dataset"]).lower())
            except Exception:  # noqa: BLE001 - a pipeline that cannot be read adds nothing to profile
                continue
    uids += [u for u, n in found.items() if n["type"] == "source" and (n["schema"] or "").lower() in datasets]
    uids = list(dict.fromkeys(uids))
    if not uids:
        return None
    return start_batch(project, uids, f"job {job.get('name')}")
