"""Model-level and column-level lineage.

Model lineage comes straight from the manifest's parent/child maps. dbt artifacts
do not record column lineage, so we derive it by parsing each model's compiled SQL
with sqlglot, using the catalog's column lists as the schema of upstream relations.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.lineage import lineage as sqlglot_lineage
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import build_scope
from sqlglot.schema import MappingSchema

from . import artifacts, ingest

log = logging.getLogger(__name__)

DIALECTS = {
    "postgres": "postgres", "duckdb": "duckdb", "snowflake": "snowflake", "bigquery": "bigquery",
    "redshift": "redshift", "databricks": "databricks", "spark": "spark", "trino": "trino",
    "athena": "athena", "clickhouse": "clickhouse", "sqlserver": "tsql", "fabric": "tsql",
}
GRAPH_TYPES = {"model", "source", "seed", "snapshot", "exposure", "metric", "semantic_model"}

_column_cache: dict[tuple[str, float, float], dict[str, Any]] = {}
_COLUMN_GRAPHS = 8
_column_lock = threading.Lock()


# ---- model lineage --------------------------------------------------------

def model_graph(project: dict[str, Any], focus: str | None = None, upstream: int = 99,
                downstream: int = 99, include_tests: bool = False,
                extra: tuple[dict[str, dict], list[dict]] | None = None) -> dict[str, Any]:
    """`extra` adds nodes from outside dbt (dlt pipelines and the tables they load), already
    summarized, with their edges."""
    m = artifacts.manifest(project)
    if not m:
        return {"nodes": [], "edges": []}
    nodes = artifacts.all_nodes(m)
    types = set(GRAPH_TYPES) | ({"test"} if include_tests else set())
    parent_map: dict[str, list[str]] = m.get("parent_map") or {}
    child_map: dict[str, list[str]] = m.get("child_map") or {}
    keep = {uid for uid, n in nodes.items() if n.get("resource_type") in types}
    extra_nodes, extra_edges = extra or ({}, [])
    if extra_nodes:
        parent_map = {k: list(v) for k, v in parent_map.items()}
        child_map = {k: list(v) for k, v in child_map.items()}
        for e in extra_edges:
            parent_map.setdefault(e["target"], []).append(e["source"])
            child_map.setdefault(e["source"], []).append(e["target"])
        keep |= set(extra_nodes)

    if focus and (focus in nodes or focus in extra_nodes):
        selected = {focus}
        for depth_limit, mapping in ((upstream, parent_map), (downstream, child_map)):
            frontier, depth = {focus}, 0
            while frontier and depth < depth_limit:
                nxt = {p for f in frontier for p in mapping.get(f, []) if p in keep} - selected
                selected |= nxt
                frontier, depth = nxt, depth + 1
        keep &= selected | {focus}

    cat = artifacts.catalog(project)
    out_nodes = [extra_nodes[uid] if uid in extra_nodes else artifacts.summarize(uid, nodes[uid], cat)
                 for uid in sorted(keep)]
    edges = [
        {"source": p, "target": uid}
        for uid in keep for p in parent_map.get(uid, []) if p in keep
    ]
    return {"nodes": out_nodes, "edges": edges}


# ---- column lineage -------------------------------------------------------

def _rel_keys(database: str | None, schema: str | None, name: str | None) -> list[str]:
    parts = [p.strip('"`[]').lower() for p in (database, schema, name) if p]
    keys = [".".join(parts)]
    if len(parts) >= 2:
        keys.append(".".join(parts[-2:]))
    if parts:
        keys.append(parts[-1])
    return keys


def _build_context(m: dict[str, Any], cat: dict[str, Any] | None):
    """Map relation names to unique_ids and build a sqlglot schema from the catalog."""
    nodes = artifacts.all_nodes(m)
    rel_to_uid: dict[str, str] = {}
    schema: dict[str, dict[str, dict[str, str]]] = {}
    columns_by_uid: dict[str, list[str]] = {}
    # sources first, so a seed that backs a source does not hide it in lineage
    ordered = sorted(nodes.items(), key=lambda kv: kv[1].get("resource_type") != "source")
    for uid, n in ordered:
        if n.get("resource_type") not in ("model", "source", "seed", "snapshot"):
            continue
        name = n.get("alias") or n.get("identifier") or n.get("name")
        for key in _rel_keys(n.get("database"), n.get("schema"), name):
            rel_to_uid.setdefault(key, uid)
        cols = artifacts.node_columns(m, cat, uid)
        columns_by_uid[uid] = [c["name"] for c in cols]
        if cols:
            db = (n.get("database") or "").lower()
            sch = (n.get("schema") or "").lower()
            schema.setdefault(db, {}).setdefault(sch, {})[name.lower()] = {
                c["name"].lower(): (c.get("type") or "text") for c in cols
            }
    return nodes, rel_to_uid, schema, columns_by_uid


def _is_passthrough(expression: exp.Expression) -> bool:
    inner = expression.this if isinstance(expression, exp.Alias) else expression
    return isinstance(inner, exp.Column)


def _leaves(node, path_transforms: bool = False):
    """Yield (table expression, column name, transformed?) for each leaf of a sqlglot lineage tree."""
    transformed = path_transforms or not (
        isinstance(node.expression, exp.Table) or _is_passthrough(node.expression)
    )
    if not node.downstream:
        if isinstance(node.expression, exp.Table):
            yield node.expression, node.name.split(".")[-1], transformed
        return
    for child in node.downstream:
        yield from _leaves(child, transformed)


def _compiled_sql(tdir: Path, node: dict[str, Any]) -> str | None:
    """The compiled SQL of a model. manifest.json only carries it for nodes the last dbt command
    compiled: any later `compile --inline`, `show`, `parse` or test run rewrites the manifest without
    it. dbt leaves the compiled files in target/compiled, so read those when the manifest has none."""
    sql = node.get("compiled_code") or node.get("compiled_sql")
    if sql:
        return sql
    rel = node.get("original_file_path")
    pkg = node.get("package_name")
    if not rel or not pkg:
        return None
    try:
        f = tdir / "compiled" / pkg / rel
        return f.read_text() if f.is_file() else None
    except OSError:
        return None


def _model_column_edges(uid: str, node: dict[str, Any], dialect: str, schema: Any, rel_to_uid: dict,
                        out_columns: list[str]) -> tuple[list[dict[str, Any]], list[str], str | None]:
    sql = node.get("compiled_code") or node.get("compiled_sql")
    if not sql:
        return [], out_columns, "not compiled: run dbt compile (or build) so column lineage can read the SQL"
    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
        qualified = qualify(parsed, schema=schema, dialect=dialect, validate_qualify_columns=False,
                            identify=False)
        # shared by all columns: without it every column's trace would qualify the whole query again
        scope = build_scope(qualified)
        if not out_columns and isinstance(qualified, exp.Query):
            out_columns = [s for s in qualified.named_selects if s != "*"]
    except Exception as exc:  # noqa: BLE001
        return [], out_columns, f"parse error: {exc}"

    edges: list[dict[str, Any]] = []
    errors = 0
    for col in out_columns:
        try:
            root = sqlglot_lineage(col.lower(), qualified, schema=schema, dialect=dialect, scope=scope, copy=False)
        except Exception:  # noqa: BLE001 - one bad column should not drop the model
            errors += 1
            continue
        seen = set()
        for table, src_col, transformed in _leaves(root):
            up = None
            for key in _rel_keys(table.catalog, table.db, table.name):
                up = rel_to_uid.get(key)
                if up:
                    break
            if not up or up == uid:
                continue
            k = (up, src_col.lower())
            if k in seen:
                continue
            seen.add(k)
            edges.append({
                "source": up, "source_column": src_col.lower(),
                "target": uid, "target_column": col.lower(),
                "transformation": "transformed" if transformed else "passthrough",
            })
    warning = f"{errors} column(s) could not be traced" if errors else None
    return edges, out_columns, warning


def column_graph(project: dict[str, Any]) -> dict[str, Any]:
    """Column edges for the whole project, cached until the manifest or catalog changes."""
    m = artifacts.manifest(project)
    if not m:
        return {"edges": [], "columns": {}, "warnings": {}, "extra_nodes": {}}
    tdir = artifacts.target_dir(project)
    mm = (tdir / "manifest.json").stat().st_mtime
    cm = (tdir / "catalog.json").stat().st_mtime if (tdir / "catalog.json").exists() else 0.0
    try:
        dlt_stamp = ingest.column_stamp(project)
    except Exception:  # noqa: BLE001 - lineage must work without ingestion
        dlt_stamp = ()
    key = (str(tdir), mm, cm, dlt_stamp)
    if hit := _column_cache.get(key):
        return hit
    # One computation at a time: the lineage page fires several requests at once, and each
    # would otherwise parse every model's SQL again.
    with _column_lock:
        if hit := _column_cache.get(key):
            return hit
        return _compute_column_graph(project, m, tdir, key)


def _compute_column_graph(project: dict[str, Any], m: dict[str, Any], tdir: Path, key: tuple) -> dict[str, Any]:

    cat = artifacts.catalog(project)
    dialect = DIALECTS.get((m.get("metadata") or {}).get("adapter_type", ""), None)
    nodes, rel_to_uid, schema, columns_by_uid = _build_context(m, cat)
    edges: list[dict[str, Any]] = []
    warnings: dict[str, str] = {}
    dlt_nodes: dict[str, dict[str, Any]] = {}
    try:
        dlt_tables = ingest.column_tables(project, m)
    except Exception:  # noqa: BLE001
        dlt_tables = []
    for t in dlt_tables:
        columns_by_uid[t["uid"]] = t["columns"]
        dlt_nodes[t["uid"]] = t["node"]
        src = t["source_uid"]
        if not src:
            continue
        sn = nodes[src]
        if not columns_by_uid.get(src):  # source declares no columns: use what dlt loaded, so models trace to it
            columns_by_uid[src] = t["columns"]
            name = (sn.get("identifier") or sn.get("name")).lower()
            schema.setdefault((sn.get("database") or "").lower(), {}).setdefault(
                (sn.get("schema") or "").lower(), {})[name] = {c: t["types"].get(c) or "text" for c in t["columns"]}
        known = {c.lower() for c in columns_by_uid[src]}
        for c in t["columns"]:
            if c in known:
                edges.append({"source": t["uid"], "source_column": c, "target": src, "target_column": c,
                              "transformation": "passthrough"})
    try:
        tables: Any = MappingSchema(schema, dialect=dialect)  # built once: sqlglot would build it again for every column
    except Exception:  # noqa: BLE001 - let each model report it
        tables = schema
    for uid, n in nodes.items():
        if n.get("resource_type") not in ("model", "snapshot"):
            continue
        sql = _compiled_sql(tdir, n)
        if sql and not n.get("compiled_code"):
            n = {**n, "compiled_code": sql}
        e, cols, warning = _model_column_edges(
            uid, n, dialect, tables, rel_to_uid, [c.lower() for c in columns_by_uid.get(uid, [])]
        )
        edges.extend(e)
        if cols and not columns_by_uid.get(uid):
            columns_by_uid[uid] = cols
        if warning:
            warnings[uid] = warning
    result = {"edges": edges, "columns": columns_by_uid, "warnings": warnings, "extra_nodes": dlt_nodes}
    # one for each environment and workspace people look at; an older one of the same project folder is of no use
    for old in [k for k in _column_cache if k[0] == key[0]]:
        _column_cache.pop(old, None)
    while len(_column_cache) >= _COLUMN_GRAPHS:
        _column_cache.pop(next(iter(_column_cache)), None)
    _column_cache[key] = result
    return result


def column_lineage(project: dict[str, Any], uid: str, column: str) -> dict[str, Any]:
    """Upstream and downstream columns of one column, across the whole project."""
    graph = column_graph(project)
    up_index: dict[tuple[str, str], list[dict]] = {}
    down_index: dict[tuple[str, str], list[dict]] = {}
    for e in graph["edges"]:
        up_index.setdefault((e["target"], e["target_column"]), []).append(e)
        down_index.setdefault((e["source"], e["source_column"]), []).append(e)

    start = (uid, column.lower())
    found: list[dict[str, Any]] = []
    for index, direction in ((up_index, "upstream"), (down_index, "downstream")):
        queue, seen = deque([start]), {start}
        while queue:
            cur = queue.popleft()
            for e in index.get(cur, []):
                found.append(e)
                nxt = (e["source"], e["source_column"]) if direction == "upstream" else (e["target"], e["target_column"])
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)

    unique = {(e["source"], e["source_column"], e["target"], e["target_column"]): e for e in found}
    involved = {start[0]} | {e["source"] for e in unique.values()} | {e["target"] for e in unique.values()}
    m = artifacts.manifest(project) or {}
    nodes = artifacts.all_nodes(m)
    cat = artifacts.catalog(project)
    return {
        "focus": {"unique_id": uid, "column": column.lower()},
        "edges": list(unique.values()),
        "nodes": [
            {**artifacts.summarize(n, nodes[n], cat), "columns": graph["columns"].get(n, [])}
            for n in sorted(involved) if n in nodes
        ] + [
            {**graph["extra_nodes"][n], "columns": graph["columns"].get(n, [])}
            for n in sorted(involved) if n in graph.get("extra_nodes", {})
        ],
        "warnings": {n: graph["warnings"][n] for n in involved if n in graph["warnings"]},
    }


def model_column_lineage(project: dict[str, Any], uid: str) -> dict[str, Any]:
    """Direct column mappings into and out of one model, for the model's lineage tab."""
    graph = column_graph(project)
    return {
        "columns": graph["columns"].get(uid, []),
        "inputs": [e for e in graph["edges"] if e["target"] == uid],
        "outputs": [e for e in graph["edges"] if e["source"] == uid],
        "warning": graph["warnings"].get(uid),
    }


def column_map(project: dict[str, Any], uids: list[str]) -> dict[str, Any]:
    """Columns of each requested node plus the direct column edges between them,
    so the lineage graph can expand tables in place."""
    graph = column_graph(project)
    wanted = set(uids)
    return {
        "columns": {u: graph["columns"].get(u, []) for u in uids},
        "edges": [e for e in graph["edges"] if e["source"] in wanted and e["target"] in wanted],
        "warnings": {u: graph["warnings"][u] for u in uids if u in graph["warnings"]},
    }
