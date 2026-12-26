"""Read observability data that the Elementary dbt package writes to the warehouse.

Elementary (https://github.com/elementary-data/dbt-data-reliability) stores dbt
invocations, run results and test results (including anomaly and schema-change
tests) in tables in an `<schema>_elementary` schema. We query those tables
directly. The SQL here is written in PostgreSQL syntax and translated to each warehouse's
dialect (DuckDB, Redshift, BigQuery) by connections.query(..., portable=True).
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import yaml

from . import connections
from .warehouses import WarehouseError

log = logging.getLogger("eltmo.elementary")

MARKER_TABLE = "elementary_test_results"

SETUP_PACKAGES_YML = """packages:
  - package: elementary-data/elementary
    version: [">=0.18.0", "<0.19.0"]
  - package: metaplane/dbt_expectations
    version: [">=0.10.0", "<0.11.0"]
"""

SETUP_PROJECT_YML = """models:
  elementary:
    +schema: elementary
"""


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _query(project: dict[str, Any], sql: str, params: tuple = (), limit: int = 1000) -> list[dict[str, Any]]:
    return connections.query(project, sql, params, limit=limit, portable=True)["rows"]


def find_schema(project: dict[str, Any]) -> str | None:
    location = find_location(project)
    return location[1] if location else None


def find_location(project: dict[str, Any]) -> tuple[str, str] | None:
    """(database, schema) of the Elementary tables, or None when they don't exist yet."""
    adapter, out = connections.adapter_for(project)
    rows = _query(
        project,
        f"select table_catalog, table_schema from {adapter.tables_view(out)} "
        "where lower(table_name) = %s order by table_schema",
        (MARKER_TABLE,),
    )
    if not rows:
        return None
    rows = [{k.lower(): v for k, v in r.items()} for r in rows]
    # Prefer a dedicated Elementary schema over leftovers in the main schema from before the move
    rows.sort(key=lambda r: not str(r["table_schema"]).lower().endswith("elementary"))
    return rows[0]["table_catalog"], rows[0]["table_schema"]


def _table(location: tuple[str, str], name: str, fold: Any = str) -> str:
    database, schema = location
    return f"{_q(database)}.{_q(schema)}.{_q(fold(name))}"


def overview(project: dict[str, Any], days: int = 30) -> dict[str, Any]:
    """Everything the observability page needs from Elementary, in one round trip per table."""
    try:
        location = find_location(project)
    except Exception as exc:  # noqa: BLE001
        return {"installed": False, "error": str(exc), "setup": setup_instructions()}
    if not location:
        return {"installed": False, "setup": setup_instructions()}

    fold = connections.adapter_for(project)[0].relation_name
    tests = _table(location, "elementary_test_results", fold)
    runs = _table(location, "dbt_run_results", fold)
    invocations = _table(location, "dbt_invocations", fold)

    latest_tests = _query(project, f"""
        select * from (
            select test_unique_id, model_unique_id, table_name, column_name, test_type, test_sub_type,
                   test_short_name, test_name, status, severity, failures, test_results_description,
                   detected_at,
                   row_number() over (partition by test_unique_id order by detected_at desc) as rn
            from {tests}
        ) t where rn = 1 order by detected_at desc
    """, limit=2000)

    anomalies = _query(project, f"""
        select test_unique_id, model_unique_id, table_name, column_name, test_sub_type, test_short_name,
               status, test_results_description, detected_at
        from {tests}
        where test_type in ('anomaly_detection', 'schema_change') and status <> 'pass'
        order by detected_at desc
    """, limit=200)

    daily_tests = _query(project, f"""
        select cast(cast(detected_at as date) as varchar) as day,
               sum(case when status = 'pass' then 1 else 0 end) as passed,
               sum(case when status = 'warn' then 1 else 0 end) as warned,
               sum(case when status in ('fail', 'error') then 1 else 0 end) as failed
        from {tests}
        group by 1 order by 1
    """, limit=days * 2)[-days:]

    try:
        recent_invocations = _query(project, f"""
            select invocation_id, command, run_started_at, run_completed_at, target_name, dbt_version,
                   job_name, orchestrator, dbt_user, selected
            from {invocations} order by run_started_at desc
        """, limit=50)
    except Exception:  # noqa: BLE001 - older Elementary versions
        recent_invocations = []

    model_runs = _query(project, f"""
        select unique_id, name, resource_type, status, execution_time, rows_affected, message,
               invocation_id, generated_at
        from {runs}
        where resource_type in ('model', 'snapshot', 'seed')
        order by generated_at desc
    """, limit=500)

    counts = {"pass": 0, "warn": 0, "fail": 0, "error": 0}
    for t in latest_tests:
        if t["status"] in counts:
            counts[t["status"]] += 1

    return {
        "installed": True,
        "schema": location[1],
        "own_schema": str(location[1]).lower().endswith("elementary"),
        "test_counts": counts,
        "latest_tests": latest_tests,
        "anomalies": anomalies,
        "daily_tests": daily_tests,
        "invocations": recent_invocations,
        "model_runs": model_runs,
    }


def test_history(project: dict[str, Any], test_unique_id: str, samples: bool = False) -> list[dict[str, Any]]:
    """Results of one test, newest first. ``samples`` adds the rows that failed, which hold real values."""
    try:
        location = find_location(project)
    except (connections.ConnectionError_, WarehouseError):  # nothing is built in this workspace yet
        return []
    if not location:
        return []
    return _query(project, f"""
        select status, failures, test_results_description, detected_at, invocation_id{", result_rows" if samples else ""}
        from {_table(location, 'elementary_test_results', connections.adapter_for(project)[0].relation_name)}
        where test_unique_id = %s order by detected_at desc
    """, (test_unique_id,), limit=100)


def setup_instructions() -> dict[str, str]:
    return {
        "packages_yml": SETUP_PACKAGES_YML,
        "dbt_project_yml": SETUP_PROJECT_YML,
        "commands": "dbt deps\ndbt run --select elementary\ndbt build",
        "docs": "https://docs.elementary-data.com/oss/quickstart/quickstart-cli-package",
    }


# ---- one-click setup ---------------------------------------------------------------------------------------

STEPS = [("deps", ""), ("run", "elementary"), ("build", "")]


def configure(project: dict[str, Any]) -> list[str]:
    """Add Elementary to packages.yml and dbt_project.yml (idempotent). Returns the files that changed."""
    from ruamel.yaml import YAML

    root = Path(project["path"])
    changed: list[str] = []

    pkg_file = root / "dependencies.yml" if (root / "dependencies.yml").exists() else root / "packages.yml"
    data = yaml.safe_load(pkg_file.read_text()) if pkg_file.exists() else None
    data = data or {}
    entries = data.get("packages") or []
    have = {str(e.get("package")) for e in entries if isinstance(e, dict)}
    wanted = yaml.safe_load(SETUP_PACKAGES_YML)["packages"]
    added = [w for w in wanted if w["package"] not in have]
    if added:
        data["packages"] = [*entries, *added]
        pkg_file.write_text(yaml.safe_dump(data, sort_keys=False))
        changed.append(pkg_file.name)

    proj_file = root / "dbt_project.yml"
    y = YAML()
    y.preserve_quotes = True
    doc = y.load(proj_file.read_text())
    models = doc.get("models")
    if models is None:
        doc["models"] = models = {}
    el = models.get("elementary")
    if el is None:
        models["elementary"] = {"+schema": "elementary"}
    elif hasattr(el, "get") and not any(k in el for k in ("+schema", "schema")):
        el["+schema"] = "elementary"  # Elementary configured without its own schema: move it out of the main one
    else:
        return changed
    with proj_file.open("w") as fh:
        y.dump(doc, fh)
    changed.append("dbt_project.yml")
    return changed


async def run_setup(project: dict[str, Any], user: dict[str, Any] | None = None) -> str:
    """dbt deps, build the Elementary models, then dbt build. Stops at the first failing step."""
    from . import runner

    for command, select in STEPS:
        run_id = await runner.start(project, command, refresh_catalog=command == "build", select=select,
                                    user=user, source="elementary-setup")
        status = await runner.wait(run_id)
        log.info("Elementary setup: dbt %s %s -> %s", command, select, status)
        if status != "success":
            return f"{command} {status}"
    return "success"


async def start_setup(project: dict[str, Any], user: dict[str, Any] | None = None) -> dict[str, Any]:
    """Configure the project and run the three setup steps in the background (one run per step)."""
    if project.get("read_only"):
        raise ValueError("This environment is read-only; Elementary is set up from your development workspace "
                         "and reaches it with the next deployment")
    changed = await asyncio.to_thread(configure, project)
    task = asyncio.create_task(run_setup(project, user))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"changed": changed, "steps": [f"dbt {c} {s}".strip() for c, s in STEPS]}


_tasks: set[asyncio.Task] = set()
