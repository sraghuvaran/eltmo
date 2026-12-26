"""Sync health for dlt pipelines: how fresh each pipeline and table is, how many rows each load
brought, and what changed in the schema.

The numbers come from the runs Eltmo already keeps. The dlt shim prints one `[eltmo-sync]`
line after each load (rows per table, the schema), so it works the same for runs on any runner.
Alerts (`sync_stale`, `sync_failed`, `sync_schema_changed`) go through the notification channels.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

import yaml

from . import alerts, config, ingest, store

MARKS = ("[eltmo-sync] ", "[datakiln-sync] ")  # the second is in run logs from before the rename
DEFAULT_STALE_MINUTES = 1440
HISTORY = 30
_cache: dict[int, dict[str, Any] | None] = {}


def parse_log(log: str) -> dict[str, Any] | None:
    """The last load summary in a run's log (a run can load several times; the last one wins for
    the schema, and rows are added up)."""
    rows: dict[str, int] = {}
    schema: dict[str, dict[str, str]] = {}
    seen = False
    for line in (log or "").splitlines():
        mark = next((m for m in MARKS if line.startswith(m)), None)
        if not mark:
            continue
        try:
            data = json.loads(line[len(mark):])
        except ValueError:
            continue
        seen = True
        for table, n in (data.get("rows") or {}).items():
            rows[table] = rows.get(table, 0) + int(n)
        schema = data.get("schema") or schema
    return {"rows": rows, "schema": schema} if seen else None


def _summary(run_id: int) -> dict[str, Any] | None:
    if run_id in _cache:
        return _cache[run_id]
    run = store.get_run(run_id)
    if not run or run["status"] not in ("success", "error", "cancelled"):
        return None  # still running: do not cache
    out = parse_log(run.get("log") or "")
    if len(_cache) > 2000:
        _cache.clear()
    _cache[run_id] = out
    return out


BREAKING = ("column_removed", "type_changed", "table_removed")
SCHEMA_POLICIES = ("all", "breaking", "off")
SCHEMA_ISSUE_DAYS = 3


def schema_diff(old: dict[str, dict[str, str]], new: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    changes: list[dict[str, str]] = []
    for table, cols in new.items():
        if table not in old:
            changes.append({"kind": "table_added", "table": table, "detail": f"new table with {len(cols)} columns"})
            continue
        for col, typ in cols.items():
            if col not in old[table]:
                changes.append({"kind": "column_added", "table": table, "column": col, "detail": f"new column {col} ({typ})"})
            elif old[table][col] != typ:
                changes.append({"kind": "type_changed", "table": table, "column": col,
                                "detail": f"{col} changed from {old[table][col]} to {typ}"})
    for table, cols in old.items():
        if table not in new:
            changes.append({"kind": "table_removed", "table": table, "detail": "table no longer in the schema"})
            continue
        for col in cols:
            if col not in new[table]:
                changes.append({"kind": "column_removed", "table": table, "column": col, "detail": f"column {col} is gone"})
    for c in changes:
        c["breaking"] = c["kind"] in BREAKING
    return changes


def schema_policy(view: dict[str, Any], name: str) -> str:
    """`schema_alerts` for the pipeline in ingest/pipelines.yml: all (default), breaking (dropped or retyped
    columns, removed tables) or off."""
    try:
        cfg = (yaml.safe_load((ingest.folder(view) / "pipelines.yml").read_text()) or {}).get(name) or {}
        raw = cfg.get("schema_alerts", "all")
        value = "off" if raw is False else "all" if raw in (True, None) else str(raw).lower()  # YAML reads off/on as booleans
    except (OSError, AttributeError, yaml.YAMLError):
        value = "all"
    return value if value in SCHEMA_POLICIES else "all"


def affected_models(view: dict[str, Any], tables: set[str]) -> dict[str, list[str]]:
    """For each loaded table, the dbt models that read it, directly or through other models. Sources are
    matched on their table name (identifier) because dbt does not know which dlt pipeline fills them."""
    from . import artifacts

    m = artifacts.manifest(view) or {}
    nodes = {**(m.get("sources") or {}), **(m.get("nodes") or {})}
    wanted = {t.lower() for t in tables}
    children: dict[str, list[str]] = {}
    for uid, n in (m.get("nodes") or {}).items():
        for parent in (n.get("depends_on") or {}).get("nodes") or []:
            children.setdefault(parent, []).append(uid)
    out: dict[str, list[str]] = {}
    for uid, n in nodes.items():
        if n.get("resource_type") != "source":
            continue
        table = str(n.get("identifier") or n.get("name") or "").lower()
        if table not in wanted:
            continue
        seen, queue = set(), list(children.get(uid, []))
        while queue:
            cur = queue.pop()
            if cur in seen:
                continue
            seen.add(cur)
            queue.extend(children.get(cur, []))
        names = sorted({(m["nodes"][c].get("name") or c) for c in seen if m["nodes"][c].get("resource_type") in ("model", "snapshot")})
        out.setdefault(table, [])
        out[table] = sorted(set(out[table]) | set(names))
    return out


def stale_minutes(view: dict[str, Any], name: str) -> int:
    """freshness_minutes for the pipeline in ingest/pipelines.yml (default 24 hours)."""
    path = ingest.folder(view) / "pipelines.yml"
    try:
        cfg = (yaml.safe_load(path.read_text()) or {}).get(name) or {}
        value = int(cfg.get("freshness_minutes") or 0)
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError):
        value = 0
    return value if value >= 5 else DEFAULT_STALE_MINUTES


def _age_minutes(ts: str | None, now: datetime) -> float | None:
    dt = alerts._parse(ts)  # noqa: SLF001
    return None if dt is None else (now - dt).total_seconds() / 60


def pipeline_health(view: dict[str, Any], name: str, runs: list[dict[str, Any]], now: datetime | None = None) -> dict[str, Any]:
    """Health of one pipeline from its runs, newest first."""
    now = now or datetime.now(timezone.utc)
    limit = stale_minutes(view, name)
    mine = runs[:HISTORY]
    history: list[dict[str, Any]] = []
    for r in mine:
        s = _summary(r["id"]) if r["status"] != "running" else None
        history.append({"id": r["id"], "status": r["status"], "started_at": r["started_at"],
                        "finished_at": r.get("finished_at"), "elapsed": r.get("elapsed"),
                        "source": r.get("source"), "rows": (s or {}).get("rows"),
                        "rows_total": sum(((s or {}).get("rows") or {}).values()) if s else None,
                        "_schema": (s or {}).get("schema")})
    # schema changes: compare each successful run that reported a schema with the one before it
    reported = [h for h in reversed(history) if h["status"] == "success" and h["_schema"]]
    prev = None
    for h in reported:
        h["schema_changes"] = schema_diff(prev["_schema"], h["_schema"]) if prev else []
        prev = h
    for h in history:
        h.setdefault("schema_changes", [])
    last_ok = next((h for h in history if h["status"] == "success"), None)
    last = history[0] if history else None
    age = _age_minutes(last_ok["finished_at"] or last_ok["started_at"], now) if last_ok else None
    if not history:
        status = "never"
    elif last["status"] == "running":
        status = "running"
    elif last["status"] in ("error", "cancelled"):
        status = "failing"
    elif age is not None and age > limit:
        status = "stale"
    else:
        status = "healthy"
    # per table: when it last got rows, rows in the last load, rows over the loads kept
    tables: dict[str, dict[str, Any]] = {}
    for h in reversed(history):
        if h["status"] != "success":
            continue
        for table, n in (h["rows"] or {}).items():
            t = tables.setdefault(table, {"table": table, "rows_total": 0, "last_loaded_at": None, "last_rows": 0, "loads": 0})
            t["rows_total"] += n
            t["loads"] += 1
            t["last_rows"] = n
            if n > 0:
                t["last_loaded_at"] = h["finished_at"] or h["started_at"]
    schema_run = next((h for h in history if h["status"] == "success" and h["_schema"]), None)
    for table in (schema_run or {}).get("_schema", {}):
        tables.setdefault(table, {"table": table, "rows_total": 0, "last_loaded_at": None, "last_rows": 0, "loads": 0})
    for t in tables.values():
        ta = _age_minutes(t["last_loaded_at"], now)
        t["age_minutes"] = None if ta is None else round(ta, 1)
        t["stale"] = ta is not None and ta > limit
    recent_changes = [{**c, "run_id": h["id"], "at": h["finished_at"] or h["started_at"]}
                      for h in history for c in h["schema_changes"]][:50]
    for h in history:
        h.pop("_schema", None)
    return {"name": name, "status": status, "stale_after_minutes": limit,
            "last_success_at": (last_ok["finished_at"] or last_ok["started_at"]) if last_ok else None,
            "age_minutes": None if age is None else round(age, 1),
            "last_run": history[0] if history else None,
            "last_rows": last_ok["rows_total"] if last_ok else None,
            "tables": sorted(tables.values(), key=lambda t: t["table"]),
            "schema_changes": recent_changes, "runs": history}


def _runs_by_pipeline(view: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Loads in the view's workspace. A developer's view also counts Development's job runs
    (the main checkout), so a scheduled load shows up there too."""
    out: dict[str, list[dict[str, Any]]] = {}
    workspace = view.get("workspace") or "main"
    runs = store.list_runs(view["id"], 500, workspace=workspace)
    if not str(workspace).startswith("env:") and workspace != "main":
        dev = next((e for e in store.list_environments(view["id"]) if e["kind"] == "development"), None)
        shared = ["main"] + ([f"env:{dev['name']}"] if dev else [])
        for ws in shared:  # Development's job runs are recorded as env:<name>
            runs = runs + store.list_runs(view["id"], 500, workspace=ws)
        runs = sorted(runs, key=lambda r: r["id"], reverse=True)
    for run in runs:
        if run["command"].startswith("dlt run "):
            out.setdefault(run["command"][8:].strip(), []).append(run)
    return out


def health(view: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    by = _runs_by_pipeline(view)
    pipelines = [pipeline_health(view, p["name"], by.get(p["name"], []), now) for p in ingest.discover(view, with_runs=False)]
    counts = {s: sum(1 for p in pipelines if p["status"] == s) for s in ("healthy", "stale", "failing", "never", "running")}
    return {"pipelines": pipelines, "counts": counts, "events": [e for e in (alerts.EVENTS) if e.startswith("sync_")]}


# ---- alerts ------------------------------------------------------------------------------------------

def _state_path():
    return config.data_dir() / "ingest-sync-alerts.json"


def _load_state() -> dict[str, Any]:
    try:
        return json.loads(_state_path().read_text())
    except (OSError, ValueError):
        return {}


def check_alerts(project: dict[str, Any], view: dict[str, Any], now: datetime | None = None) -> int:
    """Send alerts for stale/failing syncs and new schema changes; resolve them when they clear.
    Each is sent once per condition. Returns how many alerts were sent."""
    state = _load_state()
    pid = project["id"]
    sent = 0
    link = f"/p/{pid}/ingest"
    env = (view.get("environment") or {}) if str(view.get("workspace", "")).startswith("env:") else {}
    for p in health(view, now)["pipelines"]:
        # Development keeps its old keys; staging and production get their own, and say where
        key_base = f"eltmo-sync-{pid}-{p['name']}" + (f"-env{env['id']}" if env else "")
        st = state.setdefault(f"{pid}:{p['name']}" + (f":env{env['id']}" if env else ""), {})
        where = f" in {env['name']}" if env else ""
        for kind, bad, summary in (
            ("sync_stale", p["status"] == "stale",
             f"dlt pipeline {p['name']}{where} is stale: last successful load {alerts._age(p['age_minutes'] or 0)} ago "
             f"(limit {alerts._age(p['stale_after_minutes'])})"),
            ("sync_failed", p["status"] == "failing", f"dlt pipeline {p['name']}{where}: the last load failed"),
        ):
            was = bool(st.get(kind))
            if bad and not was:
                alerts.notify(pid, kind, {"action": "trigger", "key": f"{key_base}-{kind}", "severity": "warning",
                                          "component": p["name"], "link": link, "summary": summary})
                sent += 1
                st[kind] = True
            elif was and not bad:
                if p["status"] in ("healthy", "running"):
                    alerts.notify(pid, kind, {"action": "resolve", "key": f"{key_base}-{kind}", "link": link,
                                              "summary": f"dlt pipeline {p['name']}{where} is syncing again"})
                    sent += 1
                st[kind] = False
        last_seen = int(st.get("schema_run") or 0)
        new = [c for c in p["schema_changes"] if c["run_id"] > last_seen]
        policy = schema_policy(view, p["name"])
        if last_seen == 0 and new:
            st["schema_run"] = max(c["run_id"] for c in new)  # first look: do not alert on old history
        elif new:
            st["schema_run"] = max(c["run_id"] for c in new)
            shown = [c for c in new if policy == "all" or (policy == "breaking" and c["breaking"])]
            if shown and policy != "off":
                breaking = [c for c in shown if c["breaking"]]
                hit = affected_models(view, {c["table"] for c in breaking}) if breaking else {}
                lines = [f"• {c['table']}: {c['detail']}{' (breaking)' if c['breaking'] else ''}" for c in shown[:15]]
                for table, models in hit.items():
                    if models:
                        lines.append(f"Models reading {table}: {', '.join(models[:8])}{' and more' if len(models) > 8 else ''}")
                alerts.notify(pid, "sync_schema_changed",
                              {"action": "trigger", "key": f"{key_base}-schema-{max(c['run_id'] for c in new)}",
                               "severity": "warning" if breaking else "info", "component": p["name"], "link": link,
                               "summary": f"dlt pipeline {p['name']}{where}: {len(shown)} schema change{'s' if len(shown) != 1 else ''}"
                                          + (f", {len(breaking)} breaking" if breaking else ""),
                               "description": "\n".join(lines)})
                sent += 1
        elif last_seen == 0:
            st["schema_run"] = max([h["id"] for h in p["runs"]] or [0])
    try:
        _state_path().parent.mkdir(parents=True, exist_ok=True)
        _state_path().write_text(json.dumps(state))
    except OSError:
        pass
    return sent


def schema_issues(view: dict[str, Any], now: datetime | None = None) -> list[dict[str, Any]]:
    """Breaking schema changes from the last few days, one record per pipeline, for the Monitor page. They
    clear by themselves once they are older than SCHEMA_ISSUE_DAYS or the pipeline's policy turns alerts off."""
    now = now or datetime.now(timezone.utc)
    out = []
    for p in health(view, now)["pipelines"]:
        if schema_policy(view, p["name"]) == "off":
            continue
        recent = [c for c in p["schema_changes"] if c["breaking"]
                  and (_age_minutes(c["at"], now) or 0) <= SCHEMA_ISSUE_DAYS * 1440]
        if not recent:
            continue
        hit = affected_models(view, {c["table"] for c in recent})
        out.append({"pipeline": p["name"], "changes": recent, "affected": hit, "at": min(c["at"] for c in recent)})
    return out


def check_all() -> None:
    from . import environments

    for project in store.list_projects():
        try:
            views = [environments.dev_view(project, None, create=False)]
            views += [environments.deploy_view(project, env, create=False)
                      for env in store.list_environments(project["id"]) if env["kind"] != "development"]
        except Exception:  # noqa: BLE001 - never stop the other projects
            continue
        for view in views:
            try:
                if ingest.folder(view).is_dir():
                    check_alerts(project, view)
            except Exception:  # noqa: BLE001
                continue
