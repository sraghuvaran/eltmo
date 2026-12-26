"""The Monitor view: everything that is broken right now, in one list a team can work through.

The Runs and Jobs pages explain one failure well. They do not answer "what is wrong across the whole
project today, and who has it?". This module builds that list without measuring anything new:

  * entities (models, seeds, snapshots, sources, dlt pipelines, dashboards) whose own signals fail or
    warn, from the entity health rollup: latest build, tests, Elementary and dbt-expectations monitors,
    freshness, data contracts, profile drift, BI sync. One issue per entity, with every bad signal on it.
  * jobs whose latest run failed for a reason no single model explains (bad connection, compile error,
    timeout). When the failure is a model, the model's issue says which job hit it instead.

Each issue also carries its owner (governance ownership), how long it has been failing, and what sits
downstream of it (reusing the lineage walk behind entity health). Teammates can acknowledge an issue and
assign it; that is kept in `monitor_issues` and cleared when the issue goes away. An issue that comes back
starts again.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from . import artifacts, entity_health, failures, governance, incidents, ingest_health, store, workspaces

SEV = {entity_health.FAILING: "failing", entity_health.WARNING: "warning"}
CATEGORY = {"build": "Run", "tests": "Tests", "monitors": "Monitors", "freshness": "Freshness",
            "contract": "Contract", "drift": "Drift", "sync": "Dashboard sync"}
JOB_DONE = ("success", "error")
MAX_ISSUES = 300


def _parse(ts: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _hours_since(ts: str | None) -> float | None:
    dt = _parse(ts)
    return round((datetime.now(timezone.utc) - dt).total_seconds() / 3600, 1) if dt else None


def _owner(node: dict[str, Any] | None, groups: dict[str, Any], fallback: Any) -> dict[str, str | None]:
    own = governance.ownership(node, groups) if node else {"owner": None, "team": None, "domain": None}
    if not own["owner"] and isinstance(fallback, str):
        own["owner"] = fallback
    if not own["owner"] and node and isinstance(node.get("owner"), dict):
        o = node["owner"]
        own["owner"] = o.get("name") or o.get("email")
    return own


def _impact(data: dict[str, Any], uid: str) -> dict[str, Any]:
    down = entity_health.downstream_of(data, uid)
    kinds = {"exposure": 0, "bi_dashboard": 0}
    for d in down:
        if d["resource_type"] in kinds:
            kinds[d["resource_type"]] += 1
    return {"total": len(down), "exposures": kinds["exposure"], "dashboards": kinds["bi_dashboard"],
            "failing": sum(1 for d in down if d["status"] == "failing"),
            "examples": [{"unique_id": d["unique_id"], "name": d["name"], "resource_type": d["resource_type"]}
                         for d in down[:5]]}


def _streak_start(project_id: int, uid: str, scopes: list[str] | None = None) -> tuple[str | None, int | None]:
    """When the node's current run of failures began, and the latest failing run."""
    history = store.node_history(project_id, uid, 30, scopes)
    since, run_id = None, None
    for h in history:  # newest first
        if (h.get("status") or "").lower() in ("error", "fail", "runtime error"):
            since = h["run_started_at"]
            run_id = run_id or h["run_id"]
        elif (h.get("status") or "").lower() in ("skipped",):
            continue
        else:
            break
    return since, run_id


def _job_failures(project: dict[str, Any], env: str) -> list[dict[str, Any]]:
    """One record per job whose latest finished run failed, with the models its failing step named."""
    out = []
    envs = {e["id"]: e["name"] for e in store.list_environments(project["id"])}
    for job in store.list_jobs(project["id"]):
        if not job.get("enabled", True):
            continue
        job_env = envs.get(job.get("environment_id")) or "Development"
        if job_env != env:
            continue
        runs = [r for r in store.list_job_runs(project["id"], job["id"], limit=30) if r["status"] in JOB_DONE]
        if not runs or runs[0]["status"] != "error":
            continue
        streak = []
        for r in runs:
            if r["status"] != "error":
                break
            streak.append(r)
        latest = streak[0]
        info = None
        full = store.get_job_run(latest["id"]) or {}
        for step in reversed(full.get("steps") or []):
            if step.get("status") == "error":
                info = failures.summarize(store.get_run(step["id"]) or {})
                break
        out.append({"job": job, "latest": latest, "since": streak[-1].get("started_at") or streak[-1]["queued_at"],
                    "attempts": len(streak), "info": info})
    return out


def _signals(entity: dict[str, Any]) -> list[dict[str, Any]]:
    return [{**s, "category": CATEGORY.get(s["key"], s["label"])}
            for s in entity["signals"] if s["state"] in (entity_health.FAIL, entity_health.WARN)]


def collect(project: dict[str, Any], status: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Current issues, before ownership of the work (acknowledged, assigned) is added."""
    data = entity_health.compute(project, status)
    if not data["built"]:
        return {"built": False, "environment": None, "issues": []}
    env = data["environment"]
    m = artifacts.manifest(project) or {}
    nodes = artifacts.all_nodes(m)
    nodes.update(m.get("exposures") or {})
    groups = m.get("groups") or {}
    jobs = _job_failures(project, env)
    covered: dict[str, list[dict[str, Any]]] = {}  # entity uid -> jobs that failed on it
    for j in jobs:
        for f in (j["info"] or {}).get("failed", []):
            covered.setdefault(f["unique_id"], []).append(
                {"id": j["job"]["id"], "name": j["job"]["name"], "job_run_id": j["latest"]["id"]})

    issues: list[dict[str, Any]] = []
    entity_keys: set[str] = set()
    for uid, e in data["entities"].items():
        if e["own"] not in SEV:
            continue
        sigs = _signals(e)
        if not sigs:
            continue
        entity_keys.add(uid)
        own = _owner(nodes.get(uid), groups, e.get("owner"))
        build_bad = any(s["key"] == "build" and s["state"] == entity_health.FAIL for s in sigs)
        since, run_id = _streak_start(project["id"], uid, workspaces.run_scopes(project)) if build_bad and e["resource_type"] in entity_health.BUILT \
            else (None, None)
        issues.append({
            "key": f"entity:{uid}", "kind": "entity", "title": e["name"], "unique_id": uid,
            "resource_type": e["resource_type"], "severity": SEV[e["own"]], "signals": sigs, "reason": e["reason"],
            "owner": own["owner"], "team": own["team"], "domain": own["domain"],
            "since_evidence": since, "run_id": run_id, "jobs": covered.get(uid, []),
            "impact": _impact(data, uid),
        })
    for j in jobs:
        failed = (j["info"] or {}).get("failed", [])
        if failed and all(f["unique_id"] in entity_keys for f in failed):
            continue  # the model issues already say it, and name this job
        info = j["info"] or {}
        issues.append({
            "key": f"job:{j['job']['id']}", "kind": "job", "title": j["job"]["name"], "unique_id": None,
            "resource_type": "job", "severity": "failing",
            "signals": [{"key": "job", "label": "Job run", "state": "fail", "category": "Job",
                         "detail": info.get("headline") or j["latest"].get("error") or "The last run failed"}],
            "reason": info.get("headline") or j["latest"].get("error") or "The last run failed",
            "hint": info.get("hint"), "owner": None, "team": None, "domain": None,
            "since_evidence": j["since"], "run_id": None, "job_run_id": j["latest"]["id"],
            "job_id": j["job"]["id"], "attempts": j["attempts"], "jobs": [], "impact": None,
        })
    issues.extend(_schema_issues(project, data, nodes, groups))
    try:
        from . import targets

        issues.extend(targets.issues(project, status))
    except Exception:  # noqa: BLE001 - a broken targets file must not hide the other issues
        pass
    return {"built": True, "environment": env, "issues": issues}


def _schema_issues(project: dict[str, Any], data: dict[str, Any], nodes: dict[str, Any],
                   groups: dict[str, Any]) -> list[dict[str, Any]]:
    """Breaking changes in what a dlt pipeline loads (dropped or retyped columns, removed tables)."""
    try:
        found = ingest_health.schema_issues(project)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for f in found:
        models = sorted({m for v in f["affected"].values() for m in v})
        uids = [uid for uid, n in nodes.items() if n.get("name") in models and n.get("resource_type") == "model"]
        reached = [d for uid in uids for d in entity_health.downstream_of(data, uid)]
        total = set(uids) | {d["unique_id"] for d in reached}
        detail = "; ".join(c["detail"] + f" in {c['table']}" for c in f["changes"][:4])
        out.append({
            "key": f"schema:{f['pipeline']}", "kind": "schema", "title": f"{f['pipeline']}: schema changed", "unique_id": None,
            "resource_type": "dlt_pipeline", "severity": "warning",
            "signals": [{"key": "schema", "label": "Schema change", "state": "warn", "category": "Schema", "detail": detail}],
            "reason": detail, "hint": "A column was dropped or changed type in the source. Check the models that read it before the next build.",
            "owner": None, "team": None, "domain": None, "since_evidence": f["at"], "run_id": None, "jobs": [],
            "pipeline": f["pipeline"], "changes": f["changes"][:20],
            "impact": {"total": len(total), "exposures": sum(1 for d in reached if d["resource_type"] == "exposure"),
                       "dashboards": sum(1 for d in reached if d["resource_type"] == "bi_dashboard"), "failing": 0,
                       "examples": [{"unique_id": u, "name": nodes.get(u, {}).get("name") or u, "resource_type": "model"} for u in uids[:5]]},
        })
    return out


def _persist_ok(project: dict[str, Any]) -> bool:
    """Only the shared view is recorded. A developer's own workspace sees its own results, which
    must not open or close issues for the team."""
    ws = project.get("workspace")
    return ws in (None, "main") or str(ws).startswith("env:")


def build(project: dict[str, Any], status: dict[str, dict[str, Any]]) -> dict[str, Any]:
    found = collect(project, status)
    if not found["built"]:
        return {"built": False, "issues": [], "counts": {}, "resolved": []}
    pid, env = project["id"], found["environment"]
    issues = found["issues"][:MAX_ISSUES] if len(found["issues"]) > MAX_ISSUES else found["issues"]
    persist, closed = _persist_ok(project), []
    if persist:
        for i in issues:
            store.monitor_open(pid, env, i["key"], i["title"], i["since_evidence"] or store.now())
        closed = store.monitor_resolve(pid, env, {i["key"] for i in issues})
    records = store.monitor_records(pid, env)
    for i in issues:  # paging needs the level; fill it for the page even when nothing is paged
        i["level"] = (records.get(i["key"]) or {}).get("severity_override") or incidents.default_level(i)
    if persist and incidents.lifecycle(project, env, issues, records, closed):
        records = store.monitor_records(pid, env)
    events = store.monitor_events(pid, env, store.ago(days=14))
    for i in issues:
        rec = records.get(i["key"]) if records.get(i["key"], {}).get("resolved_at") is None else None
        i["since"] = i["since_evidence"] or (rec or {}).get("first_seen") or store.now()
        if rec and rec["first_seen"] < i["since"]:
            i["since"] = rec["first_seen"]
        i["hours"] = _hours_since(i["since"])
        i["acknowledged_by"] = (rec or {}).get("acknowledged_by")
        i["acknowledged_at"] = (rec or {}).get("acknowledged_at")
        i["assignee"] = (rec or {}).get("assignee")
        i["assigned_by"] = (rec or {}).get("assigned_by")
        i["note"] = (rec or {}).get("note")
        i["status"] = (rec or {}).get("status") or ("investigating" if i["acknowledged_by"] else "open")
        i["state"] = "open" if i["status"] == "open" and not i["acknowledged_by"] else "acknowledged"
        i["level"] = (rec or {}).get("severity_override") or incidents.default_level(i)
        i["level_overridden"] = bool((rec or {}).get("severity_override"))
        i["paged_at"] = (rec or {}).get("notified_at")
        i["escalated_at"] = (rec or {}).get("escalated_at")
        i["timeline"] = events.get(i["key"], [])[-12:]
        i.pop("since_evidence", None)
    issues.sort(key=lambda i: (i["state"] == "acknowledged", incidents.LEVELS.index(i["level"]),
                               -((i["impact"] or {}).get("total") or 0), -(i["hours"] or 0), i["title"] or ""))
    live = {i["key"] for i in issues}
    cutoff = store.ago(days=7)
    resolved = sorted((r for k, r in records.items() if k not in live and r["resolved_at"] and r["resolved_at"] >= cutoff),
                      key=lambda r: r["resolved_at"], reverse=True)[:20]
    counts = {
        "open": sum(1 for i in issues if i["state"] == "open"),
        "acknowledged": sum(1 for i in issues if i["state"] == "acknowledged"),
        "failing": sum(1 for i in issues if i["severity"] == "failing"),
        "warning": sum(1 for i in issues if i["severity"] == "warning"),
        "unassigned": sum(1 for i in issues if not i["assignee"]),
        "unowned": sum(1 for i in issues if not i["owner"]),
        "sev1": sum(1 for i in issues if i["level"] == "sev1"),
        "mitigated": sum(1 for i in issues if i["status"] == "mitigated"),
    }
    return {"built": True, "environment": env, "issues": issues, "counts": counts,
            "stats": incidents.stats(pid, env), "on_call": incidents.describe(store.list_oncall(pid)),
            "resolved": [{"key": r["key"], "title": r["title"], "first_seen": r["first_seen"],
                          "resolved_at": r["resolved_at"], "assignee": r["assignee"]} for r in resolved]}


def act(project: dict[str, Any], status: dict[str, dict[str, Any]], key: str, action: str,
        user: dict[str, Any], assignee: str | None = None, note: str | None = None,
        level: str | None = None) -> dict[str, Any]:
    """Acknowledge, reopen, assign or add a note. Returns the issue as the list shows it."""
    found = build(project, status)
    issue = next((i for i in found["issues"] if i["key"] == key), None)
    if not issue:
        raise LookupError("That issue is no longer open")
    pid, env = project["id"], found["environment"]
    who = user.get("username") or "unknown"
    fields: dict[str, Any] = {}
    log: list[tuple[str, str]] = []
    if action == "acknowledge":
        fields = {"acknowledged_by": who, "acknowledged_at": store.now(), "status": "investigating"}
        log.append(("acknowledged", "Acknowledged, investigating"))
    elif action == "reopen":
        fields = {"acknowledged_by": None, "acknowledged_at": None, "status": "open"}
        log.append(("reopened", "Reopened"))
    elif action == "mitigate":
        fields = {"status": "mitigated"}
        if not issue["acknowledged_by"]:
            fields.update({"acknowledged_by": who, "acknowledged_at": store.now()})
        log.append(("status", "Marked mitigated: a fix or workaround is in, still watching"))
    elif action == "assign":
        fields = {"assignee": assignee or None, "assigned_by": who if assignee else None}
        log.append(("assigned", f"Assigned to {assignee}" if assignee else "Unassigned"))
        if assignee and not issue["acknowledged_by"]:
            fields.update({"acknowledged_by": who, "acknowledged_at": store.now(), "status": "investigating"})  # taking it on counts
    elif action == "severity":
        if level and level not in incidents.LEVELS and level != "auto":
            raise ValueError("Severity is sev1, sev2, sev3 or auto")
        fields = {"severity_override": None if level in (None, "", "auto") else level}
        log.append(("severity", f"Severity set to {level.upper()}" if fields["severity_override"] else "Severity back to automatic"))
    elif action != "note":
        raise ValueError(f"Unknown action {action!r}")
    if note is not None:
        fields["note"] = note.strip()[:500] or None
        if fields["note"]:
            log.append(("note", fields["note"]))
    store.monitor_update(pid, env, key, issue["title"], issue["since"], **fields)
    for kind, text in log:
        store.monitor_event(pid, env, key, kind, text, who)
    return next(i for i in build(project, status)["issues"] if i["key"] == key)


_last_sync = -1e9  # not 0: on a machine that just booted the clock starts near 0
SYNC_EVERY = 300  # seconds; the page also syncs whenever someone opens it


def sync_all(force: bool = False) -> None:
    """Keep every project's issue list current so first seen, and recently resolved, are right even
    when nobody has the page open."""
    global _last_sync
    from . import environments

    if not force and time.monotonic() - _last_sync < SYNC_EVERY:
        return
    _last_sync = time.monotonic()
    for project in store.list_projects():
        try:
            view = environments.dev_view(project, None, create=False)
            if artifacts.manifest(view):
                build(view, store.latest_node_status(project["id"], "main"))
        except Exception:  # noqa: BLE001 - never stop the other projects
            continue
