"""What the project's home page shows at a glance: the state of every model, what to fix first,
how much data was loaded in the last day, and the environment's latest job runs."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from . import alerts, artifacts, entity_health, ingest_health, store


def _state(e: dict[str, Any] | None) -> str:
    if not e:
        return "unknown"
    return "affected" if e.get("upstream_only") else e["status"]


def _layer(node: dict[str, Any]) -> str:
    parts = (node.get("original_file_path") or "").split("/")
    return parts[1] if len(parts) > 2 else "other"


def _models(project: dict[str, Any], entities: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The project's own models (not the ones packages bring), in the folder they live in."""
    m = artifacts.manifest(project) or {}
    root = (m.get("metadata") or {}).get("project_name")
    return [{"unique_id": uid, "name": n.get("name"), "layer": _layer(n), "state": _state(entities.get(uid))}
            for uid, n in sorted((m.get("nodes") or {}).items(), key=lambda kv: kv[1].get("name") or "")
            if n.get("resource_type") == "model" and (not root or n.get("package_name") == root)]


def _problems(data: dict[str, Any]) -> dict[str, Any]:
    """How many things are broken themselves, and the one most other things depend on."""
    failing = [uid for uid, e in data["entities"].items() if e["own"] == entity_health.FAILING]
    if not failing:
        return {"count": 0, "first": None}
    reach = {uid: len(entity_health.downstream_of(data, uid)) for uid in failing}
    uid = max(sorted(failing), key=reach.__getitem__)
    e = data["entities"][uid]
    return {"count": len(failing), "first": {"unique_id": uid, "name": e["name"], "resource_type": e["resource_type"],
                                             "reason": e["reason"], "affects": reach[uid]}}


def _loads(project: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    pipelines = ingest_health.health(project, now)["pipelines"]
    if not pipelines:
        return None
    since = now - timedelta(days=1)
    rows = 0
    for p in pipelines:
        for r in p["runs"]:
            at = alerts._parse(r["finished_at"] or r["started_at"])  # noqa: SLF001
            if r["status"] == "success" and at and at >= since:
                rows += r["rows_total"] or 0
    return {"rows": rows, "pipelines": [{"name": p["name"], "status": p["status"], "age_minutes": p["age_minutes"]}
                                        for p in pipelines]}


def overview(project: dict[str, Any], status: dict[str, dict[str, Any]], now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    data = entity_health.compute(project, status)
    env = project.get("environment") or {}
    job_runs: list[dict[str, Any]] = []
    if str(project.get("workspace", "")).startswith("env:"):
        job_runs = [r for r in store.list_job_runs(project_id=project["id"], limit=200)
                    if r.get("environment_id") == env.get("id")][:6]
    return {
        "models": _models(project, data["entities"]),
        "problems": _problems(data),
        "loads": _loads(project, now),
        "job_runs": [{k: r.get(k) for k in ("id", "job_name", "status", "started_at", "queued_at", "elapsed")} for r in job_runs],
    }
