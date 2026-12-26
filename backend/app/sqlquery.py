"""The SQL page: ad-hoc, read-only queries against the environment someone is viewing.

Safety comes in layers: the SQL must be a single read statement (checked with sqlglot in the
warehouse's dialect), the connection itself is opened read-only (PostgreSQL and DuckDB), rows
are capped by wrapping the query in a LIMIT, and a timer cancels queries that run too long.
``ref()``/``source()``/macros are compiled by dbt first, exactly as in the IDE.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from . import artifacts, config, connections, ide, publicdemo
from .jsonvalues import jsonable
from .warehouses import WarehouseError

MAX_SQL = 100_000
DEFAULT_ROWS = 1000
HIDDEN_SCHEMAS = {"information_schema", "pg_catalog", "pg_toast", "pg_temp", "temp", "system", "main_temp"}


class QueryError(ValueError):
    """Shown to the person as is."""


def max_rows() -> int:
    return max(10, int(config.env("ELTMO_SQL_MAX_ROWS", "10000") or 10000))


def timeout_seconds() -> int:
    return max(1, int(config.env("ELTMO_SQL_TIMEOUT", "60") or 60))


# ---- read-only check ---------------------------------------------------------------------

_READ_ROOTS = (exp.Select, exp.SetOperation, exp.Subquery, exp.Describe, exp.Show)
_FORBIDDEN = tuple(getattr(exp, n) for n in (
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "Command", "Copy", "TruncateTable",
    "Set", "Use", "Grant", "Revoke", "Transaction", "Commit", "Rollback", "Pragma", "Attach", "Detach",
    "LoadData", "Export", "Analyze", "Kill") if hasattr(exp, n))


# Functions a SELECT can call that reach the database server's files, other sessions or other databases. A read-only
# connection does not stop them when its database user is allowed to call them.
_FORBIDDEN_FUNCTIONS = re.compile(r"^(pg_read_(binary_)?file|pg_ls_\w+|pg_stat_file|lo_(import|export|get|put)|dblink\w*|"
                                  r"pg_(terminate|cancel)_backend|pg_reload_conf|pg_rotate_logfile|set_config)$", re.I)


def parse_read_only(sql: str, dialect: str) -> exp.Expression:
    """The parsed statement, or QueryError when it is not one plain read query."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.SqlglotError as exc:
        raise QueryError(f"Could not read that SQL ({str(exc).splitlines()[0]}). "
                         "Only a single SELECT query can be run here.") from exc
    if not statements:
        raise QueryError("There is no SQL to run")
    if len(statements) > 1:
        raise QueryError("Run one statement at a time")
    tree = statements[0]
    if not isinstance(tree, _READ_ROOTS):
        raise QueryError("This page is read-only: only SELECT (or WITH ... SELECT) queries can be run. "
                         "Change data with a dbt model or job.")
    for node in tree.walk():
        bad = node if isinstance(node, _FORBIDDEN) else None
        if isinstance(node, exp.Select) and node.args.get("into"):
            bad = node
        if bad is not None:
            raise QueryError("This page is read-only: that query would change data or settings "
                             f"({bad.key.upper()}).")
        if isinstance(node, exp.Anonymous) and _FORBIDDEN_FUNCTIONS.match(node.name):
            raise QueryError(f"This page only reads tables: {node.name.lower()}() is not allowed here.")
    return tree


def cap_rows(tree: exp.Expression, dialect: str, rows: int) -> str:
    """The SQL with a LIMIT of at most ``rows`` + 1 (one extra row tells us it was cut)."""
    if isinstance(tree, (exp.Select, exp.SetOperation)):
        limit = tree.args.get("limit")
        existing = None
        if isinstance(limit, exp.Limit) and isinstance(limit.expression, exp.Literal):
            try:
                existing = int(limit.expression.name)
            except ValueError:
                existing = None
        if existing is None or existing > rows:
            tree = tree.limit(rows + 1)
    return tree.sql(dialect=dialect)


# ---- running -----------------------------------------------------------------------------

# Jinja that runs statements, reads the server's environment or reaches the adapter. The SQL page promises
# read-only queries, but compiling a template executes it with the warehouse's write credentials.
_JINJA_FORBIDDEN = re.compile(
    r"\b(run_query|statement|call\s+statement|load_result|store_result|store_raw_result|env_var|adapter|"
    r"modules|exceptions|run_hooks|invocation_args_dict|flags|context|builtins|dbt_metadata_envs|"
    r"__class__|__globals__|__builtins__|mro|subclasses)\b|\bdo\b|\bimport\b|\bset\b|\binclude\b|\bextends\b|\bmacro\b",
    re.I)


def check_template(sql: str) -> None:
    """Refuse Jinja that could run statements or read secrets, in the parts between {{ }} and {% %}."""
    for block in re.findall(r"\{\{.*?\}\}|\{%.*?%\}", sql, flags=re.S):
        if _JINJA_FORBIDDEN.search(block):
            raise QueryError("This page only allows ref(), source(), var() and read-only macros in templates; "
                             "that template calls something that could change data or read server settings.")


async def prepare(project: dict[str, Any], sql: str, user: dict[str, Any] | None) -> str:
    """Compile dbt Jinja (ref, source, macros) when the SQL has any; plain SQL runs as written."""
    if not sql.strip():
        raise QueryError("There is no SQL to run")
    if len(sql) > MAX_SQL:
        raise QueryError("That SQL is too long to run from this page")
    if "{{" in sql or "{%" in sql or "{#" in sql:
        if publicdemo.enabled():
            return publicdemo.fill_in(project, sql)
        check_template(sql)
        try:
            return (await ide.compile_sql(project, sql, user))["compiled"]
        except ide.IdeError as exc:
            raise QueryError(str(exc)) from exc
    return sql


def execute(project: dict[str, Any], compiled: str, limit: int, ceiling: int | None = None) -> dict[str, Any]:
    """Run compiled SQL read-only (blocking; call from a worker thread)."""
    limit = max(1, min(int(limit or DEFAULT_ROWS), ceiling or max_rows()))
    started = time.monotonic()
    timeout = timeout_seconds()
    try:
        conn, adapter, _out = connections._open(project)
    except (connections.ConnectionError_, WarehouseError) as exc:
        raise QueryError(str(exc)) from exc
    tree = parse_read_only(compiled.strip().rstrip(";"), adapter.dialect)
    final = cap_rows(tree, adapter.dialect, limit)
    if publicdemo.enabled():
        conn.close()
        cols, rows = publicdemo.run_apart(str(Path(project["path"]) / _out["path"]), final, limit + 1, timeout)
        return _answer(cols, rows, limit, final, started)
    timed_out = threading.Event()
    cur: Any = None

    def stop() -> None:
        timed_out.set()
        if callable(getattr(cur, "interrupt", None)):  # DuckDB: a cursor is a connection of its own, and it runs the query
            try:
                cur.interrupt()
                return
            except Exception:  # noqa: BLE001
                pass
        for name in ("cancel", "interrupt"):
            fn = getattr(conn, name, None)
            if callable(fn):
                try:
                    fn()
                    return
                except Exception:  # noqa: BLE001
                    pass
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    timer = threading.Timer(timeout, stop)
    timer.daemon = True
    try:
        adapter.harden(conn, timeout)
        timer.start()
        cur = conn.cursor()
        cur.execute(final)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(limit + 1) if cols else []
    except Exception as exc:  # noqa: BLE001 - the database's message is the useful part
        if timed_out.is_set() or "statement timeout" in str(exc).lower():
            raise QueryError(f"The query was stopped after {timeout} seconds. Add filters or a LIMIT, "
                             "or run it as a model.") from exc
        raise QueryError(str(exc).strip() or exc.__class__.__name__) from exc
    finally:
        timer.cancel()
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return _answer(cols, rows, limit, final, started)


def _answer(cols: list[str], rows: list[Any], limit: int, final: str, started: float) -> dict[str, Any]:
    truncated = len(rows) > limit
    rows = rows[:limit]
    return {"columns": cols, "rows": [[jsonable(v) for v in r] for r in rows], "row_count": len(rows),
            "limit": limit, "truncated": truncated, "sql": final,
            "elapsed": round(time.monotonic() - started, 2)}


# ---- schema browser ----------------------------------------------------------------------

def _dbt_relations(project: dict[str, Any]) -> dict[tuple[str, str], dict[str, str]]:
    m = artifacts.manifest(project) or {}
    found: dict[tuple[str, str], dict[str, str]] = {}
    for node in (m.get("nodes") or {}).values():
        if node.get("resource_type") in ("model", "seed", "snapshot") and node.get("schema"):
            name = node.get("alias") or node.get("name")
            found[(str(node["schema"]).lower(), str(name).lower())] = {
                "name": node.get("name"), "type": node["resource_type"]}
    return found


def schema(project: dict[str, Any]) -> dict[str, Any]:
    try:
        adapter, out = connections.adapter_for(project)
        view = adapter.tables_view(out)
        res = connections.query(
            project, f"select table_schema, table_name, table_type from {view} order by 1, 2",
            limit=20_000, portable=True)
    except Exception as exc:  # noqa: BLE001
        raise QueryError(str(exc)) from exc
    dbt = _dbt_relations(project)
    relations = []
    for r in res["rows"]:
        sch, name, kind = str(r["table_schema"]), str(r["table_name"]), str(r.get("table_type") or "")
        if sch.lower() in HIDDEN_SCHEMAS or sch.lower().startswith("pg_"):
            continue
        relations.append({"schema": sch, "name": name, "kind": "view" if "VIEW" in kind.upper() else "table",
                          "dbt": dbt.get((sch.lower(), name.lower()))})
    return {"target": out.get("_target"), "type": adapter.type, "dialect": adapter.dialect,
            "default_schema": out.get("schema"), "relations": relations}


def columns(project: dict[str, Any], schema_name: str, table: str) -> list[dict[str, str]]:
    try:
        adapter, out = connections.adapter_for(project)
        view = adapter.columns_view(out, schema_name)
        res = connections.query(
            project,
            f"select column_name, data_type from {view} where table_schema = %s and table_name = %s "
            "order by ordinal_position", (schema_name, table), limit=2000, portable=True)
    except Exception as exc:  # noqa: BLE001
        raise QueryError(str(exc)) from exc
    return [{"name": str(r["column_name"]), "type": str(r["data_type"])} for r in res["rows"]]
