"""Jobs that start when their data arrives, instead of (or as well as) on a clock.

A job lists what it waits for:

* a **dlt pipeline**: the job starts after the pipeline finishes a load that brought rows (the
  load can come from any job, by hand, or from the Ingestion page);
* a **dbt source**: the job starts when the source's newest row is newer than last time (its
  `loaded_at_field`, as in `dbt source freshness`), or, for a source without one, when its row
  count changes.

The scheduler looks every minute or so. The first look at something only remembers where it is
(like deploy on merge), so turning a trigger on never fires by itself. A burst of loads starts one
run: after a run starts, the job waits `min_gap_minutes` before it can start again, and whatever
arrived meanwhile is picked up by the next run. A job that is still running keeps its trigger
waiting; nothing is lost.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

from . import artifacts, connections, environments, ingest_health, store, workspaces

log = logging.getLogger("eltmo.datatriggers")
CHECK_EVERY = 60  # seconds between looks at one trigger
_checked: dict[str, float] = {}
NOTHING = "none"  # baseline for a pipeline that has never loaded


def _key(job_id: int, env_id: int | None, trigger: dict[str, str]) -> str:
    return f"datatrig:{job_id}:{env_id or 0}:{trigger['kind']}:{trigger.get('pipeline') or trigger.get('source')}"


def _mark_get(key: str) -> str | None:
    raw = store.get_setting(key)
    try:
        return json.loads(raw)["mark"] if raw else None
    except (ValueError, KeyError, TypeError):
        return None


def _mark_set(key: str, mark: str) -> None:
    store.set_setting(key, json.dumps({"mark": mark, "at": store.now()}))


def view_for(project: dict[str, Any], env: dict[str, Any] | None) -> dict[str, Any]:
    if env and env.get("kind") == "development":
        # Development's jobs run in the shared main checkout, and their runs are recorded as env:<name>
        return {**workspaces.view(project, user={}, create=False), "workspace": f"env:{env['name']}"}
    if env:
        return environments.deploy_view(project, env, create=False)
    return workspaces.view(project, user={}, create=False)


def pipeline_mark(view: dict[str, Any], name: str) -> str | None:
    """The newest successful load that brought rows (or the newest success where the load did not report rows)."""
    runs = ingest_health._runs_by_pipeline(view).get(name, [])  # noqa: SLF001
    for run in runs:  # newest first
        if run["status"] != "success":
            continue
        summary = ingest_health._summary(run["id"])  # noqa: SLF001
        rows = (summary or {}).get("rows") or {}
        # no row counts at all (dlt did not report them) is not "no rows": the load counts as news
        if not rows or sum(rows.values()) > 0:
            return f"run:{run['id']}"
    return None


def find_source(manifest: dict[str, Any] | None, name: str) -> dict[str, Any] | None:
    for uid, node in ((manifest or {}).get("sources") or {}).items():
        if name in (uid, f"{node.get('source_name')}.{node.get('name')}"):
            return node
    return None


def source_mark(view: dict[str, Any], name: str) -> str | None:
    node = find_source(artifacts.manifest(view), name)
    if not node or not node.get("relation_name"):
        raise ValueError(f"source {name} is not in the project's manifest (run dbt parse or a build first)")
    field = node.get("loaded_at_field") or (node.get("freshness") or {}).get("loaded_at_field")
    rel = node["relation_name"]
    if field:
        if not str(field).replace("_", "").replace(".", "").isalnum():
            raise ValueError(f"loaded_at_field of {name} is an expression; use a plain column for data triggers")
        row = (connections.query(view, f'SELECT MAX("{field}") AS m FROM {rel}')["rows"] or [{}])[0]
        return f"max:{row.get('m')}" if row.get("m") is not None else "max:none"
    row = (connections.query(view, f"SELECT COUNT(*) AS n FROM {rel}")["rows"] or [{}])[0]
    return f"count:{row.get('n')}"


def current_mark(view: dict[str, Any], trigger: dict[str, str]) -> str | None:
    if trigger["kind"] == "dlt":
        return pipeline_mark(view, trigger["pipeline"])
    return source_mark(view, trigger["source"])


def _label(trigger: dict[str, str]) -> str:
    return f"dlt pipeline {trigger['pipeline']}" if trigger["kind"] == "dlt" else f"source {trigger['source']}"


def _gap_ok(job: dict[str, Any], env_id: int | None) -> bool:
    gap = int(job.get("min_gap_minutes") or 0)
    if gap <= 0:
        return True
    for run in store.list_job_runs(job["project_id"], job["id"], limit=5):
        if run.get("environment_id") == env_id and run.get("trigger") == "data" and run.get("queued_at"):
            then = datetime.fromisoformat(run["queued_at"].replace("Z", "+00:00"))
            if then.tzinfo is None:
                then = then.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - then).total_seconds() >= gap * 60
    return True


def look(job: dict[str, Any], project: dict[str, Any], env: dict[str, Any] | None) -> list[tuple[str, str, str]]:
    """Look at every trigger of a job in one environment. Returns what changed (a reason per trigger) and
    remembers the first look. Marks of changed triggers are saved by
    `accept` once the run has started."""
    view = view_for(project, env)
    env_id = env["id"] if env else None
    changed: list[tuple[str, str, str]] = []
    for trig in job.get("data_triggers") or []:
        key = _key(job["id"], env_id, trig)
        if time.monotonic() - _checked.get(key, -1e9) < CHECK_EVERY:
            continue
        _checked[key] = time.monotonic()
        try:
            mark = current_mark(view, trig)
        except Exception as exc:  # noqa: BLE001 - a source that cannot be read now is looked at again later
            log.info("data trigger %s for job %s: %s", _label(trig), job["id"], exc)
            continue
        old = _mark_get(key)
        if mark is None:
            if old is None:
                _mark_set(key, NOTHING)  # nothing loaded yet: the first load after this is news
            continue
        if old is None:
            _mark_set(key, mark)  # first look: remember, never fire
        elif old != mark:  # includes NOTHING -> first load
            changed.append((key, mark, _label(trig)))
    return changed  # type: ignore[return-value]


async def check_all() -> list[int]:
    from . import jobs

    started: list[int] = []
    for project in store.list_projects():
        for job in store.list_jobs(project["id"]):
            if not job.get("enabled") or not job.get("data_triggers"):
                continue
            for env_id in jobs.envs_of(job):
                env = store.get_environment(env_id) if env_id else None
                if jobs.is_active(job["id"], env_id) or not _gap_ok(job, env_id):
                    continue  # the trigger waits; nothing is lost
                changes = await asyncio.to_thread(look, job, project, env)
                if not changes:
                    continue
                reason = ", ".join(c[2] for c in changes)[:200]
                jr = await jobs.trigger(job, "data", f"new data: {reason}", environment_id=env_id)
                if jr.get("status") != "skipped":
                    for key, mark, _ in changes:
                        _mark_set(key, mark)
                    started.append(jr["id"])
    return started
