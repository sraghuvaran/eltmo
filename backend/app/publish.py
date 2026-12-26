"""Safe publishing (write, audit, publish) for jobs.

A job with *Publish safely* never builds into the schemas people read. It builds the whole
project into a hidden copy (the target schema with `__wap` added, e.g. `analytics__wap` and
`analytics__wap_marts`), runs the job's tests there, and only when every step passed swaps the copy
in. When a step or a test fails the live schemas are exactly as they were, and the hidden copy stays
for you to look at until the job's next run.

* **Write.** dbt steps run with a profile whose schema is the hidden one. Raw loads (dlt steps) are
  not copied: they write raw data, not the tables people read.
* **Audit.** The job's own steps decide: `dbt build` runs tests as it goes and stops on a failure.
  Put a `dbt test` step last for more. A step allowed to fail (`on_failure: continue`) that failed
  holds the publish back too.
* **Publish.** Per table and view, inside one database transaction: PostgreSQL moves the finished
  objects into the live schema (a metadata change, no copying); DuckDB copies them. Readers see the
  old tables until the commit and the new ones right after it. Objects the new build did not
  produce are left alone, like a normal dbt build leaves removed models.

Supported warehouses: PostgreSQL and DuckDB. Every dbt model must land under the target schema
(dbt's default `generate_schema_name` does that); a macro that ignores it is caught before building.
Limits: the build starts empty, so incremental models rebuild in full; snapshots are refused;
grants and comments on the old live tables are replaced by the new build's own.
"""
from __future__ import annotations

import logging
import re
import shutil
from typing import Any


from . import artifacts, ci, config, connections, impact

log = logging.getLogger("eltmo.publish")
SUFFIX = "__wap"
SUPPORTED = ("postgres", "duckdb")
ARTIFACTS = ("manifest.json", "catalog.json", "run_results.json", "semantic_manifest.json", "sources.json")


class PublishError(ValueError):
    pass


class Plan:
    def __init__(self, live: str, hidden: str, view: dict[str, Any], kind: str) -> None:
        self.live, self.hidden, self.view, self.kind = live, hidden, view, kind


def _q(name: str) -> str:
    return impact._q(name)  # noqa: SLF001


def hidden_name(live: str) -> str:
    return f"{live}{SUFFIX}"


def swap_pairs(live: str, hidden: str, schemas: list[str]) -> list[tuple[str, str]]:
    """(hidden schema, live schema) for every schema that belongs to the hidden copy."""
    out = []
    for s in sorted(schemas):
        if s.lower() == hidden.lower() or s.lower().startswith(hidden.lower() + "_"):
            out.append((s, live + s[len(hidden):]))
    return out


# ---- before the build ------------------------------------------------------------------------------

def wap_view(view: dict[str, Any], job_id: int, env_id: int | None) -> Plan:
    """The project as the job's dbt steps build it: the same connection, the hidden schema."""
    adapter, out = connections.adapter_for(view)
    if adapter.type not in SUPPORTED:
        raise PublishError(f"Safe publishing works on PostgreSQL and DuckDB, not {adapter.type}. Switch it off for this job")
    live = str(out.get("schema") or ("main" if adapter.type == "duckdb" else ""))
    if not live:
        raise PublishError("The connection has no schema to publish into")
    hidden = hidden_name(live)
    if len(hidden) > 50:
        raise PublishError(f"The schema name {live!r} is too long to add a hidden copy next to it (limit 45 characters)")
    v = {**view, "profiles_dir": view.get("profiles_dir") or str(connections.profiles_dir(view))}
    try:
        ci._overlay_schema(v, f"wap-{job_id}-{env_id or 0}", hidden)  # noqa: SLF001
    except ci.CIError as exc:
        raise PublishError(str(exc)) from exc
    return Plan(live, hidden, v, adapter.type)


def list_schemas(view: dict[str, Any]) -> list[str]:
    rows = connections.query(view, "SELECT schema_name FROM information_schema.schemata")["rows"]
    return [str(r["schema_name"]) for r in rows]


def drop_hidden(plan: Plan, view: dict[str, Any]) -> list[str]:
    """Remove a hidden copy left by an earlier run (kept for inspection until now)."""
    dropped = []
    try:
        schemas = list_schemas(view)
    except Exception as exc:  # noqa: BLE001
        if "does not exist yet" in str(exc):  # a DuckDB file nothing has built yet: no copy to find
            return []
        raise
    for hidden, _ in swap_pairs(plan.live, plan.hidden, schemas):
        connections.query(view, f"DROP SCHEMA IF EXISTS {_q(hidden)} CASCADE", write=True)
        dropped.append(hidden)
    return dropped


def check_isolation(plan: Plan) -> list[str]:
    """After `dbt parse` with the hidden profile: every model and seed must build under the hidden
    schema, or the build would write into live schemas. Returns notes about what a rebuild means."""
    m = artifacts.manifest(plan.view)
    if not m:
        raise PublishError("dbt parse did not produce a manifest, so the hidden copy cannot be checked")
    stray, notes = [], []
    incremental = 0
    for uid, node in (m.get("nodes") or {}).items():
        rtype = node.get("resource_type")
        if rtype not in ("model", "seed", "snapshot") or not node.get("config", {}).get("enabled", True):
            continue
        schema = str(node.get("schema") or "")
        if rtype == "snapshot":
            raise PublishError(f"Snapshot {node.get('name')} is in the project: snapshots keep history in the live schema. "
                               "Disable it, or run safe publishing from a copy of the project without snapshots")
        if not (schema.lower() == plan.hidden.lower() or schema.lower().startswith(plan.hidden.lower() + "_")):
            stray.append(f"{node.get('name')} ({schema})")
        if (node.get("config") or {}).get("materialized") == "incremental":
            incremental += 1
    if stray:
        raise PublishError(
            f"These would build outside the hidden schema {plan.hidden}: {', '.join(stray[:6])}"
            f"{' …' if len(stray) > 6 else ''}. Your generate_schema_name macro ignores the target schema, so a safe copy "
            "cannot be kept apart. Switch safe publishing off for this job, or make the macro build under target.schema")
    srcs = sorted({f"{n.get('source_name')}.{n.get('name')}" for n in (m.get("sources") or {}).values()
                   if str(n.get("schema") or "").lower().startswith(plan.hidden.lower())})
    if srcs:
        notes.append(f"{len(srcs)} source table{'s' if len(srcs) != 1 else ''} (such as {srcs[0]}) read from the hidden copy's schema, "
                     "which starts empty: only seeds built earlier in this job fill it. Put a seed step before the build, "
                     "or give the source a fixed schema instead of one based on target.schema")
    if incremental:
        notes.append(f"{incremental} incremental model{'s' if incremental != 1 else ''} will be rebuilt in full this run")
    return notes


# ---- the swap -----------------------------------------------------------------------------------------------

def _pg_objects(conn: Any, schema: str) -> dict[str, str]:
    cur = conn.cursor()
    cur.execute("SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm')", (schema,))
    kinds = {"r": "TABLE", "p": "TABLE", "v": "VIEW", "m": "MATERIALIZED VIEW"}
    return {name: kinds[kind] for name, kind in cur.fetchall()}


def _pg_swap(conn: Any, pairs: list[tuple[str, str]]) -> int:
    cur = conn.cursor()
    moved = 0
    cur.execute("BEGIN")
    try:
        plan = []
        for hidden, live in pairs:
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {_q(live)}")
            new, old = _pg_objects(conn, hidden), _pg_objects(conn, live)
            plan.append((hidden, live, new, old))
        for hidden, live, new, old in plan:  # clear the way: what the new build replaces
            for name in new:
                if name in old:
                    cur.execute(f"DROP {old[name]} IF EXISTS {_q(live)}.{_q(name)} CASCADE")
        for hidden, live, new, old in plan:  # tables first: views in the hidden schema reach them by identity
            for name, kind in sorted(new.items(), key=lambda kv: kv[1] != "TABLE"):
                cur.execute(f"ALTER {kind} {_q(hidden)}.{_q(name)} SET SCHEMA {_q(live)}")
                moved += 1
            cur.execute(f"DROP SCHEMA IF EXISTS {_q(hidden)} CASCADE")
        cur.execute("COMMIT")
    except Exception:
        cur.execute("ROLLBACK")
        raise
    return moved


_VIEW_BODY = re.compile(r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+.+?\s+AS\s+(.*?);?\s*$", re.S | re.I)


def _duck_swap(conn: Any, pairs: list[tuple[str, str]]) -> int:
    moved = 0
    conn.execute("BEGIN TRANSACTION")
    try:
        for hidden, live in pairs:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {_q(live)}")
            tables = [r[0] for r in conn.execute(
                "SELECT table_name FROM duckdb_tables() WHERE schema_name = ? AND database_name = current_database()", [hidden]).fetchall()]
            views = {r[0]: r[1] for r in conn.execute(
                "SELECT view_name, sql FROM duckdb_views() WHERE schema_name = ? AND NOT internal AND database_name = current_database()",
                [hidden]).fetchall()}
            for name in list(views) + tables:  # what the new build replaces goes first
                for kind in ("VIEW", "TABLE"):
                    exists = conn.execute(
                        f"SELECT 1 FROM duckdb_{kind.lower()}s() WHERE schema_name = ? AND {kind.lower()}_name = ? "
                        "AND database_name = current_database()", [live, name]).fetchone()
                    if exists:
                        conn.execute(f"DROP {kind} {_q(live)}.{_q(name)} CASCADE")
            for name in tables:
                conn.execute(f"CREATE TABLE {_q(live)}.{_q(name)} AS SELECT * FROM {_q(hidden)}.{_q(name)}")
                moved += 1
            qualifier = re.compile(r'(?<![\w])"?' + re.escape(hidden) + r'"?(?=\s*\.)', re.I)
            bodies = {}
            for name, sql in views.items():
                found = _VIEW_BODY.match(sql or "")
                if not found:
                    raise PublishError(f"Could not read the definition of view {hidden}.{name}")
                bodies[name] = qualifier.sub(_q(live), found.group(1))
            done: set[str] = set()
            while len(done) < len(bodies):  # a view after the views it reads
                ready = [n for n in bodies if n not in done and not any(
                    o != n and o not in done and re.search(r'(?<![\w])"?' + re.escape(o) + r'"?(?![\w])', bodies[n]) for o in bodies)]
                if not ready:
                    ready = [n for n in bodies if n not in done][:1]
                for name in ready:
                    conn.execute(f"CREATE VIEW {_q(live)}.{_q(name)} AS {bodies[name]}")
                    done.add(name)
                    moved += 1
            conn.execute(f"DROP SCHEMA IF EXISTS {_q(hidden)} CASCADE")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return moved


def publish(plan: Plan, view: dict[str, Any]) -> dict[str, Any]:
    """Swap the hidden copy in. Returns what was published."""
    pairs = swap_pairs(plan.live, plan.hidden, list_schemas(view))
    if not pairs:
        raise PublishError(f"The hidden schema {plan.hidden} was not created: the steps built nothing to publish")
    conn, adapter, _ = connections._open(view, write=True)  # noqa: SLF001
    try:
        moved = _pg_swap(conn, pairs) if plan.kind == "postgres" else _duck_swap(conn, pairs)
    finally:
        conn.close()
    rewrite_artifacts(plan.view, plan.hidden, plan.live)
    return {"objects": moved, "schemas": [live for _, live in pairs]}


def rewrite_artifacts(view: dict[str, Any], hidden: str, live: str) -> None:
    """The artifacts of the build name the hidden schemas; once published they name the live ones,
    so the catalog, lineage and the environment's state describe what people read."""
    pattern = re.compile(re.escape(hidden), re.I)

    def swap(m: re.Match[str]) -> str:
        return live.upper() if m.group(0).isupper() else live

    tdir = artifacts.target_dir(view)
    files = [tdir / name for name in ARTIFACTS]
    compiled = tdir / "compiled"
    if compiled.is_dir():
        files += [p for p in compiled.rglob("*.sql") if p.stat().st_size < 2_000_000]
    for path in files:
        try:
            if path.is_file():
                text = path.read_text()
                if hidden.lower() in text.lower():
                    path.write_text(pattern.sub(swap, text))
        except OSError as exc:
            log.warning("could not rewrite %s: %s", path, exc)
