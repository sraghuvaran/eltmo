"""Impact analysis and data diff for a change to a dbt project.

`analyze` compares two manifests (production's saved state and the changed project) without
touching the warehouse: which nodes were added, changed or removed and why, what sits
downstream of them (models, tests, exposures, metrics), and which changes may break
consumers (a column removed from a model that others read, or a changed contract).

`data_diff` compares the rows of each changed model in production with the same model built
in a pull request's CI schema: row counts, columns added or removed and, when the model has a
unique key, rows added, removed and changed, and how many values changed in each column.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from . import artifacts, connections

DIFFABLE = {"model", "seed", "snapshot"}
LISTED = ("model", "seed", "snapshot", "source", "exposure", "metric", "semantic_model", "saved_query",
          "analysis")
MAX_DIFF_COLUMNS = 60

# the parts of each kind of node whose change means the node changed
_FINGERPRINT = {
    "source": ("loaded_at_field", "freshness", "columns", "description", "external", "identifier"),
    "exposure": ("depends_on", "type", "owner", "url", "maturity", "description", "label"),
    "metric": ("type", "type_params", "filter", "description", "label"),
    "semantic_model": ("model", "entities", "measures", "dimensions", "defaults", "primary_entity"),
    "saved_query": ("query_params", "exports", "description"),
}


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _macro_changes(base: dict[str, Any], head: dict[str, Any]) -> set[str]:
    bm, hm = base.get("macros") or {}, head.get("macros") or {}
    return {uid for uid, m in hm.items()
            if uid in bm and m.get("macro_sql") != bm[uid].get("macro_sql") and m.get("package_name") != "dbt"}


def _config(node: dict[str, Any]) -> Any:
    return node.get("unrendered_config") or {k: v for k, v in (node.get("config") or {}).items()
                                             if k not in ("meta", "tags", "docs")}


def _reasons(b: dict[str, Any], h: dict[str, Any], macros: set[str]) -> list[str]:
    rtype = h.get("resource_type")
    if rtype in _FINGERPRINT:
        keys = _FINGERPRINT[rtype]
        return ["definition"] if _hash([b.get(k) for k in keys]) != _hash([h.get(k) for k in keys]) else []
    out = []
    if (b.get("checksum") or {}).get("checksum") != (h.get("checksum") or {}).get("checksum"):
        out.append("code")
    if _hash(_config(b)) != _hash(_config(h)):
        out.append("config")
    if _hash(b.get("contract") or {}) != _hash(h.get("contract") or {}):
        out.append("contract")
    if _hash({k: (c.get("data_type"), c.get("constraints")) for k, c in (b.get("columns") or {}).items()}) \
            != _hash({k: (c.get("data_type"), c.get("constraints")) for k, c in (h.get("columns") or {}).items()}):
        out.append("columns")
    if b.get("description") != h.get("description") or _hash(
            {k: c.get("description") for k, c in (b.get("columns") or {}).items()}) != _hash(
            {k: c.get("description") for k, c in (h.get("columns") or {}).items()}):
        out.append("docs")
    used = set((h.get("depends_on") or {}).get("macros") or [])
    if used & macros:
        out.append("macro")
    return out


def _entry(uid: str, node: dict[str, Any]) -> dict[str, Any]:
    # a child the manifest lists under a section we do not read (unit tests, saved queries...) has no node here:
    # its unique id still says what it is (resource_type.package.name)
    return {"unique_id": uid, "name": node.get("name") or uid.rsplit(".", 1)[-1],
            "resource_type": node.get("resource_type") or uid.split(".", 1)[0],
            "path": node.get("original_file_path"), "materialized": (node.get("config") or {}).get("materialized")}


def _children(m: dict[str, Any]) -> dict[str, list[str]]:
    if m.get("child_map"):
        return m["child_map"]
    out: dict[str, list[str]] = {}
    for uid, node in artifacts.all_nodes(m).items():
        for parent in (node.get("depends_on") or {}).get("nodes") or []:
            out.setdefault(parent, []).append(uid)
    return out


def analyze(base: dict[str, Any] | None, head: dict[str, Any]) -> dict[str, Any]:
    """What changed between production's manifest (`base`) and the changed project (`head`)."""
    root = _root(head)
    head_nodes = {u: n for u, n in artifacts.all_nodes(head).items()
                  if n.get("package_name") == root and n.get("resource_type") != "test"}
    if base is None:
        return {"base": None, "modified": [], "downstream": [], "breaking": [],
                "counts": {"added": 0, "modified": 0, "removed": 0, "downstream": 0, "tests": 0,
                           "exposures": 0, "metrics": 0},
                "note": "There is no production state to compare with yet, so everything is new. Run a "
                        "production job once to enable impact analysis."}
    base_nodes = {u: n for u, n in artifacts.all_nodes(base).items() if n.get("resource_type") != "test"}
    macros = _macro_changes(base, head)
    modified: list[dict[str, Any]] = []
    breaking: list[dict[str, Any]] = []
    for uid, node in head_nodes.items():
        if node.get("resource_type") not in LISTED:
            continue
        if uid not in base_nodes:
            modified.append({**_entry(uid, node), "change": "added", "reasons": []})
            continue
        reasons = _reasons(base_nodes[uid], node, macros)
        if reasons:
            modified.append({**_entry(uid, node), "change": "modified", "reasons": reasons})
    for uid, node in base_nodes.items():
        if uid not in head_nodes and node.get("resource_type") in LISTED and node.get("package_name") == _root(base):
            modified.append({**_entry(uid, node), "change": "removed", "reasons": []})

    children = _children(head)
    base_children = _children(base)
    changed = {m["unique_id"] for m in modified if m["change"] != "removed"}
    seen: dict[str, str] = {}
    queue = list(changed)
    while queue:
        uid = queue.pop()
        for child in children.get(uid, []):
            if child not in seen and child not in changed:
                seen[child] = uid
                queue.append(child)
    all_head = artifacts.all_nodes(head)
    downstream, tests = [], 0
    for uid, via in seen.items():
        node = all_head.get(uid) or {}
        if (node.get("resource_type") or uid.split(".", 1)[0]) in ("test", "unit_test"):
            tests += 1
            continue
        downstream.append({**_entry(uid, node), "via": via})

    # changes that can break what reads a model
    for m in modified:
        uid = m["unique_id"]
        readers = [c for c in (children.get(uid) or base_children.get(uid) or [])
                   if (all_head.get(c) or {}).get("resource_type") not in (None, "test")]
        if m["change"] == "removed":
            gone = [c for c in base_children.get(uid, []) if c in head_nodes]
            if gone:
                breaking.append({"unique_id": uid, "name": m["name"], "reason": "removed while others still read it",
                                 "readers": gone})
            continue
        if m["change"] != "modified" or not readers:
            continue
        b, h = base_nodes[uid], head_nodes[uid]
        lost = sorted(set(b.get("columns") or {}) - set(h.get("columns") or {}))
        if lost:
            breaking.append({"unique_id": uid, "name": m["name"],
                             "reason": "documented columns removed: " + ", ".join(lost), "readers": readers})
        if "contract" in m["reasons"] and (b.get("contract") or {}).get("enforced"):
            breaking.append({"unique_id": uid, "name": m["name"], "reason": "its enforced contract changed",
                             "readers": readers})

    order = {"added": 0, "modified": 1, "removed": 2}
    modified.sort(key=lambda m: (order[m["change"]], m["resource_type"] or "", m["name"] or ""))
    downstream.sort(key=lambda d: (d["resource_type"] or "", d["name"] or ""))
    count = lambda kind: sum(1 for m in modified if m["change"] == kind)  # noqa: E731
    return {
        "base": (base.get("metadata") or {}).get("generated_at"),
        "modified": modified, "downstream": downstream, "breaking": breaking,
        "counts": {
            "added": count("added"), "modified": count("modified"), "removed": count("removed"),
            "downstream": len(downstream), "tests": tests,
            "exposures": sum(1 for d in downstream if d["resource_type"] == "exposure"),
            "metrics": sum(1 for d in downstream if d["resource_type"] == "metric"),
        },
    }


def _root(m: dict[str, Any]) -> str | None:
    return (m.get("metadata") or {}).get("project_name") or next(
        (n.get("package_name") for n in (m.get("nodes") or {}).values() if n.get("resource_type") == "model"), None)


# ---- data diff -----------------------------------------------------------------------------------

def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def relation(node: dict[str, Any], adapter: Any = None) -> str:
    parts = [node.get("database"), node.get("schema"), node.get("alias") or node.get("identifier") or node.get("name")]
    fold = adapter.relation_name if adapter else str  # Snowflake stores unquoted names in capitals
    return ".".join(_q(fold(str(p))) for p in parts if p)


def _label(node: dict[str, Any]) -> str:
    parts = [node.get("schema"), node.get("alias") or node.get("name")]
    return ".".join(p for p in parts if p)


def unique_key(m: dict[str, Any], uid: str) -> str | None:
    """A column with a unique test (preferably also not_null), else the model's unique_key config."""
    unique, not_null = set(), set()
    for node in (m.get("nodes") or {}).values():
        meta = node.get("test_metadata") or {}
        if node.get("resource_type") != "test" or meta.get("name") not in ("unique", "not_null"):
            continue
        if node.get("attached_node") != uid and uid not in ((node.get("depends_on") or {}).get("nodes") or []):
            continue
        col = node.get("column_name") or (meta.get("kwargs") or {}).get("column_name")
        if col:
            (unique if meta["name"] == "unique" else not_null).add(col)
    for col in sorted(unique):
        if col in not_null:
            return col
    if unique:
        return sorted(unique)[0]
    key = ((m.get("nodes") or {}).get(uid, {}).get("config") or {}).get("unique_key")
    return key if isinstance(key, str) and key.isidentifier() else None


def _columns(view: dict[str, Any], rel: str) -> list[str]:
    return connections.query(view, f"SELECT * FROM {rel} WHERE 1 = 0", portable=True)["columns"]


def diff_model(view: dict[str, Any], uid: str, base_node: dict[str, Any], head_node: dict[str, Any],
               head: dict[str, Any]) -> dict[str, Any]:
    adapter = connections.adapter_for(view)[0]
    base_rel, head_rel = relation(base_node, adapter), relation(head_node, adapter)
    out: dict[str, Any] = {"unique_id": uid, "name": head_node.get("name"),
                           "base_relation": _label(base_node), "head_relation": _label(head_node)}
    if base_rel == head_rel:
        out["error"] = "The pull request built into the production schema; set a CI target with its own schema"
        return out
    try:
        base_cols, head_cols = _columns(view, base_rel), _columns(view, head_rel)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"Could not read both relations: {str(exc).splitlines()[0][:300]}"
        return out
    lower_base = {c.lower(): c for c in base_cols}
    lower_head = {c.lower(): c for c in head_cols}
    out["columns_added"] = [lower_head[c] for c in lower_head if c not in lower_base]
    out["columns_removed"] = [lower_base[c] for c in lower_base if c not in lower_head]
    shared = [c for c in lower_head if c in lower_base][:MAX_DIFF_COLUMNS]
    counts = connections.query(
        view, f"SELECT (SELECT COUNT(*) FROM {base_rel}) AS base_rows, (SELECT COUNT(*) FROM {head_rel}) AS head_rows",
        portable=True)["rows"][0]
    out["base_rows"], out["head_rows"] = int(counts["base_rows"] or 0), int(counts["head_rows"] or 0)
    key = unique_key(head, uid)
    if not key or key.lower() not in lower_base or key.lower() not in lower_head:
        out["note"] = "No unique key (add a unique test) so only counts and columns are compared"
        return out
    out["key"] = key
    kb, kh = f"b.{_q(lower_base[key.lower()])}", f"h.{_q(lower_head[key.lower()])}"
    values = [c for c in shared if c != key.lower()]
    diffs = [f"b.{_q(lower_base[c])} IS DISTINCT FROM h.{_q(lower_head[c])}" for c in values]
    both = f"{kb} IS NOT NULL AND {kh} IS NOT NULL"
    select = [f"SUM(CASE WHEN {kb} IS NULL THEN 1 ELSE 0 END) AS added",
              f"SUM(CASE WHEN {kh} IS NULL THEN 1 ELSE 0 END) AS removed",
              (f"SUM(CASE WHEN {both} AND ({' OR '.join(diffs)}) THEN 1 ELSE 0 END) AS changed" if diffs
               else "0 AS changed")]
    select += [f"SUM(CASE WHEN {both} AND {d} THEN 1 ELSE 0 END) AS c{i}" for i, d in enumerate(diffs)]
    sql = (f"SELECT {', '.join(select)} FROM {base_rel} AS b FULL OUTER JOIN {head_rel} AS h ON {kb} = {kh}")
    try:
        row = connections.query(view, sql, portable=True)["rows"][0]
    except Exception as exc:  # noqa: BLE001 - e.g. a column changed type
        out["note"] = f"Rows were not compared: {str(exc).splitlines()[0][:300]}"
        return out
    out["added"], out["removed"], out["changed"] = (int(row.get(k) or 0) for k in ("added", "removed", "changed"))
    out["changed_by_column"] = {lower_head[c]: int(row.get(f"c{i}") or 0) for i, c in enumerate(values)
                                if int(row.get(f"c{i}") or 0)}
    return out


def data_diff(view: dict[str, Any], base: dict[str, Any], head: dict[str, Any], result: dict[str, Any],
              limit: int = 10) -> list[dict[str, Any]]:
    """Diff the changed models (not added or removed ones), up to `limit` of them."""
    base_nodes, head_nodes = base.get("nodes") or {}, head.get("nodes") or {}
    out = []
    for m in result.get("modified", []):
        if m["change"] != "modified" or m["resource_type"] not in DIFFABLE or m.get("materialized") == "ephemeral":
            continue
        uid = m["unique_id"]
        if uid not in base_nodes or uid not in head_nodes:
            continue
        if len(out) >= limit:
            out.append({"unique_id": uid, "name": m["name"], "skipped": True,
                        "note": f"Only the first {limit} changed models are diffed"})
            continue
        try:
            out.append(diff_model(view, uid, base_nodes[uid], head_nodes[uid], head))
        except Exception as exc:  # noqa: BLE001
            out.append({"unique_id": uid, "name": m["name"], "error": str(exc).splitlines()[0][:300]})
    return out
