"""Data retention: how long Eltmo keeps its own records, and how long warehouse tables keep rows.

Two kinds of policy, both off until an admin sets them:

* App data: audit log, run history and logs, job runs, CI runs, alert events, health snapshots and
  deployment records older than N days are deleted once a day. 0 keeps a kind forever. The audit log
  cannot be kept for fewer than 30 days. A legal hold stops every deletion.
* Table rules: "delete rows from schema.table where column is older than N days", for the raw or
  ingested tables a team must not keep forever (personal data, logs). Each rule runs in one
  environment's database, once a day, and can be previewed first. An automatic run refuses to
  delete more than the rule's safety limit (default half the table); an admin can run it by hand.

Every purge is written to the audit log and kept in a short history.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from . import connections, environments, store

log = logging.getLogger("eltmo.retention")

MIN_AUDIT_DAYS = 30
BATCH = 5000

# key -> (label, table, time column, extra condition, what is deleted)
APP_KINDS: dict[str, dict[str, str]] = {
    "audit_days": {"label": "Audit log", "table": "audit_log", "column": "at", "where": "",
                   "help": "Who did what. Keep this longest: auditors ask for a year."},
    "runs_days": {"label": "dbt runs and their results", "table": "runs", "column": "finished_at",
                  "where": "finished_at IS NOT NULL", "help": "Run history, per-model results and logs."},
    "run_log_days": {"label": "dbt run logs only", "table": "runs", "column": "finished_at",
                     "where": "finished_at IS NOT NULL AND (log <> '' OR log_ref IS NOT NULL)", "help": "Empties the log text but keeps the run and its results."},
    "job_runs_days": {"label": "Job runs", "table": "job_runs", "column": "finished_at",
                      "where": "finished_at IS NOT NULL", "help": "History of scheduled and manual job runs, with approvals."},
    "ci_days": {"label": "Pull request checks", "table": "ci_runs", "column": "created_at",
                "where": "finished_at IS NOT NULL", "help": "CI runs with their impact and data diffs."},
    "alert_days": {"label": "Alert events", "table": "alert_events", "column": "at", "where": "",
                   "help": "Past alerts and notification attempts."},
    "snapshot_days": {"label": "Quality and health snapshots", "table": "quality_snapshots", "column": "day", "where": "",
                      "help": "Daily scores behind the trend charts."},
    "deployments_days": {"label": "Deployment records", "table": "deployments", "column": "finished_at", "where": "",
                         "help": "What was deployed to each environment. Keep this as long as the audit log."},
}
DEFAULTS: dict[str, Any] = {**{k: 0 for k in APP_KINDS}, "hold": False, "hold_reason": ""}

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")


class RetentionError(ValueError):
    pass


# ---- settings ---------------------------------------------------------------------------------

def _load(key: str, default: Any) -> Any:
    raw = store.get_setting(key)
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


def settings() -> dict[str, Any]:
    return {**DEFAULTS, **{k: v for k, v in _load("retention:app", {}).items() if k in DEFAULTS}}


def save(fields: dict[str, Any]) -> dict[str, Any]:
    cur = settings()
    for key, value in fields.items():
        if key in APP_KINDS:
            try:
                days = int(value or 0)
            except (TypeError, ValueError) as exc:
                raise RetentionError(f"{APP_KINDS[key]['label']}: enter a number of days (0 keeps it forever)") from exc
            if days < 0 or days > 36500:
                raise RetentionError(f"{APP_KINDS[key]['label']}: enter 0 to 36500 days")
            if key == "audit_days" and 0 < days < MIN_AUDIT_DAYS:
                raise RetentionError(f"The audit log must be kept at least {MIN_AUDIT_DAYS} days")
            cur[key] = days
        elif key == "hold":
            cur["hold"] = bool(value)
        elif key == "hold_reason":
            cur["hold_reason"] = str(value or "")[:300]
    if cur["hold"] and not cur["hold_reason"].strip():
        raise RetentionError("Say why the legal hold is on, so it is clear when to lift it")
    store.set_setting("retention:app", json.dumps(cur))
    return cur


def history() -> list[dict[str, Any]]:
    return _load("retention:history", [])


def _remember(entry: dict[str, Any]) -> None:
    store.set_setting("retention:history", json.dumps(([entry] + history())[:30]))


def _cutoff(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


# ---- app data ---------------------------------------------------------------------------------

def _condition(kind: str, days: int) -> tuple[str, list[Any]]:
    spec = APP_KINDS[kind]
    cutoff = _cutoff(days)
    if spec["column"] == "day":
        cutoff = cutoff[:10]
    where = f"{spec['column']} < ?" + (f" AND {spec['where']}" if spec["where"] else "")
    return where, [cutoff]


def _count(kind: str, days: int) -> int:
    where, params = _condition(kind, days)
    spec = APP_KINDS[kind]
    n = 0
    with store.connect() as conn:
        n += int(conn.execute(f"SELECT COUNT(*) AS n FROM {spec['table']} WHERE {where}", params).fetchone()["n"])
        if kind == "snapshot_days":
            n += int(conn.execute("SELECT COUNT(*) AS n FROM health_snapshots WHERE day < ?", params).fetchone()["n"])
    return n


def preview() -> dict[str, Any]:
    """What the policy would delete now, per kind."""
    conf = settings()
    out = []
    for key, spec in APP_KINDS.items():
        days = int(conf.get(key) or 0)
        out.append({"key": key, "label": spec["label"], "days": days, "help": spec["help"],
                    "would_delete": _count(key, days) if days else 0})
    return {"hold": conf["hold"], "hold_reason": conf["hold_reason"], "kinds": out}


def _delete_batches(table: str, where: str, params: list[Any]) -> int:
    total = 0
    while True:
        with store.connect() as conn:
            cur = conn.execute(f"DELETE FROM {table} WHERE id IN (SELECT id FROM {table} WHERE {where} LIMIT {BATCH})", params)
            n = getattr(cur, "rowcount", 0) or 0
        total += max(n, 0)
        if n < BATCH:
            return total


def purge_app_data(by: str = "scheduler") -> dict[str, Any]:
    conf = settings()
    if conf["hold"]:
        return {"skipped": f"Legal hold is on: {conf['hold_reason']}", "deleted": {}}
    deleted: dict[str, int] = {}
    for key, spec in APP_KINDS.items():
        days = int(conf.get(key) or 0)
        if not days:
            continue
        where, params = _condition(key, days)
        if key == "run_log_days":
            with store.connect() as conn:
                ids = [r["id"] for r in conn.execute(f"SELECT id FROM runs WHERE {where} AND log_ref IS NOT NULL", params).fetchall()]
            store.delete_run_logs(ids)  # the log files go first, then the pointer and any old database text
            with store.connect() as conn:
                cur = conn.execute(f"UPDATE runs SET log = '', log_ref = NULL WHERE {where}", params)
                deleted[key] = max(getattr(cur, "rowcount", 0) or 0, 0)
        elif key == "snapshot_days":
            n = _delete_batches("quality_snapshots", where, params)
            with store.connect() as conn:
                cur = conn.execute("DELETE FROM health_snapshots WHERE day < ?", params)
                n += max(getattr(cur, "rowcount", 0) or 0, 0)
            deleted[key] = n
        elif key == "runs_days":
            while True:  # their log files are removed with them
                with store.connect() as conn:
                    ids = [r["id"] for r in conn.execute(f"SELECT id FROM runs WHERE {where} LIMIT {BATCH}", params).fetchall()]
                if not ids:
                    break
                store.delete_run_logs(ids)
                with store.connect() as conn:
                    conn.execute(f"DELETE FROM runs WHERE id IN ({','.join('?' * len(ids))})", ids)
                deleted[key] = deleted.get(key, 0) + len(ids)
                if len(ids) < BATCH:
                    break
        else:
            deleted[key] = _delete_batches(spec["table"], where, params)
    with store.connect() as conn:  # sign-ins that have expired are never needed again
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (store.now(),))
    deleted = {k: v for k, v in deleted.items() if v}
    entry = {"at": store.now(), "by": by, "scope": "app data", "deleted": deleted}
    if deleted:
        _remember(entry)
        if by == "scheduler":  # a manual run is audited by the request itself
            store.audit({"username": by}, "POST", "/api/retention/run", 200,
                    "retention purge: " + ", ".join(f"{APP_KINDS[k]['label']} {n}" for k, n in deleted.items()))
    return entry


# ---- table rules ------------------------------------------------------------------------------

def rules() -> list[dict[str, Any]]:
    return _load("retention:tables", [])


def _save_rules(items: list[dict[str, Any]]) -> None:
    store.set_setting("retention:tables", json.dumps(items))


def _ident(value: Any, what: str) -> str:
    text = str(value or "").strip()
    if not _IDENT.match(text):
        raise RetentionError(f"{what} must be a plain name (letters, digits and underscores)")
    return text


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def clean_rule(fields: dict[str, Any]) -> dict[str, Any]:
    project = store.get_project(int(fields.get("project_id") or 0))
    if not project:
        raise RetentionError("Pick a project")
    env_id = fields.get("environment_id")
    env = None
    if env_id:
        env = next((e for e in store.list_environments(project["id"]) if e["id"] == int(env_id)), None)
        if not env:
            raise RetentionError("That environment does not exist")
    try:
        days = int(fields.get("keep_days") or 0)
    except (TypeError, ValueError) as exc:
        raise RetentionError("Keep for: enter a number of days") from exc
    if days < 1 or days > 36500:
        raise RetentionError("Keep for: enter 1 to 36500 days")
    try:
        pct = int(fields.get("max_delete_pct") if fields.get("max_delete_pct") not in (None, "") else 50)
    except (TypeError, ValueError) as exc:
        raise RetentionError("Safety limit: enter a percentage") from exc
    if not 1 <= pct <= 100:
        raise RetentionError("Safety limit: enter 1 to 100")
    return {"project_id": project["id"], "environment_id": env["id"] if env else None,
            "schema": _ident(fields.get("schema"), "Schema"), "table": _ident(fields.get("table"), "Table"),
            "column": _ident(fields.get("column"), "Date column"), "keep_days": days, "max_delete_pct": pct,
            "enabled": bool(fields.get("enabled", True)), "reason": str(fields.get("reason") or "")[:200]}


def add_rule(fields: dict[str, Any]) -> dict[str, Any]:
    items = rules()
    rule = {**clean_rule(fields), "id": max([r["id"] for r in items], default=0) + 1, "created_at": store.now()}
    _save_rules(items + [rule])
    return rule


def update_rule(rule_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    items = rules()
    old = next((r for r in items if r["id"] == rule_id), None)
    if not old:
        raise RetentionError("Rule not found")
    new = {**old, **clean_rule({**old, **fields})}
    _save_rules([new if r["id"] == rule_id else r for r in items])
    return new


def delete_rule(rule_id: int) -> None:
    _save_rules([r for r in rules() if r["id"] != rule_id])


def get_rule(rule_id: int) -> dict[str, Any]:
    rule = next((r for r in rules() if r["id"] == rule_id), None)
    if not rule:
        raise RetentionError("Rule not found")
    return rule


def _view(rule: dict[str, Any]) -> dict[str, Any]:
    project = store.get_project(rule["project_id"])
    if not project:
        raise RetentionError("The rule's project no longer exists")
    if rule.get("environment_id"):
        env = next((e for e in store.list_environments(project["id"]) if e["id"] == rule["environment_id"]), None)
        if not env:
            raise RetentionError("The rule's environment no longer exists")
        return environments.deploy_view(project, env, create=False)
    return project


def _relation(rule: dict[str, Any]) -> str:
    return f"{_quote(rule['schema'])}.{_quote(rule['table'])}"


def _where(rule: dict[str, Any]) -> str:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=rule["keep_days"])).strftime("%Y-%m-%d %H:%M:%S")
    return f"{_quote(rule['column'])} < CAST('{cutoff}' AS TIMESTAMP)"


def _scalar(view: dict[str, Any], sql: str) -> int:
    out = connections.query(view, sql, portable=True)
    return int(next(iter(out["rows"][0].values()))) if out["rows"] else 0


def preview_rule(rule: dict[str, Any]) -> dict[str, Any]:
    view = _view(rule)
    rel = _relation(rule)
    try:
        total = _scalar(view, f"SELECT COUNT(*) AS n FROM {rel}")
        old = _scalar(view, f"SELECT COUNT(*) AS n FROM {rel} WHERE {_where(rule)}")
    except Exception as exc:  # noqa: BLE001 - the database's message is the useful part
        raise RetentionError(str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__) from exc
    pct = round(100 * old / total, 1) if total else 0.0
    return {"total_rows": total, "would_delete": old, "percent": pct, "over_limit": pct > rule["max_delete_pct"]}


def run_rule(rule: dict[str, Any], by: str, force: bool = False) -> dict[str, Any]:
    """Delete the rule's expired rows. Automatic runs (force off) refuse when too much would go."""
    conf = settings()
    if conf["hold"]:
        raise RetentionError(f"Legal hold is on: {conf['hold_reason']}")
    info = preview_rule(rule)
    result: dict[str, Any] = {**info, "deleted": 0, "ran_at": store.now(), "by": by}
    if info["over_limit"] and not force:
        result["error"] = (f"Skipped: this would delete {info['percent']}% of the rows, over the {rule['max_delete_pct']}% "
                           "safety limit. Check the date column, then run it by hand.")
    elif info["would_delete"]:
        try:
            connections.query(_view(rule), f"DELETE FROM {_relation(rule)} WHERE {_where(rule)}", portable=True, write=True)
            result["deleted"] = info["would_delete"]
        except Exception as exc:  # noqa: BLE001
            result["error"] = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
    items = rules()
    for r in items:
        if r["id"] == rule["id"]:
            r["last_run"] = {k: result[k] for k in ("ran_at", "by", "deleted", "percent") if k in result}
            r["last_run"]["error"] = result.get("error")
    _save_rules(items)
    if result["deleted"] or result.get("error"):
        _remember({"at": result["ran_at"], "by": by, "scope": f"table {rule['schema']}.{rule['table']}",
                   "deleted": {"rows": result["deleted"]}, "error": result.get("error")})
        if by == "scheduler":
            store.audit({"username": by}, "POST", "/api/retention/run", 200 if not result.get("error") else 500,
                        f"retention rule {rule['schema']}.{rule['table']}: deleted {result['deleted']} rows older than "
                        f"{rule['keep_days']} days" + (f" ({result['error']})" if result.get("error") else ""))
    return result


# ---- the daily run ----------------------------------------------------------------------------

def due() -> bool:
    last = store.get_setting("retention:last_run")
    return not last or last < _cutoff(1)


def maybe_scheduled() -> None:
    """Called by the leader replica: purge once a day."""
    if not due():
        return
    store.set_setting("retention:last_run", store.now())
    try:
        purge_app_data()
    except Exception:  # noqa: BLE001
        log.exception("app data retention failed")
    if settings()["hold"]:
        return
    for rule in rules():
        if not rule.get("enabled", True):
            continue
        try:
            run_rule(rule, "scheduler")
        except Exception as exc:  # noqa: BLE001 - one broken rule must not stop the others
            log.warning("retention rule %s failed: %s", rule.get("id"), exc)
