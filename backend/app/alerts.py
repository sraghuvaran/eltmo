"""Paging alerts: channels (PagerDuty, Opsgenie, email, webhook), job failure alerts and SLAs.

An alert channel belongs to a project. Jobs page their channels when a run fails and resolve the
page when the job next succeeds. SLAs watch a production environment:

* ``model_freshness``   a model (or snapshot, seed) must have built successfully within N minutes
* ``source_freshness``  a source's newest row (max_loaded_at from `dbt source freshness`) must be
                        younger than N minutes
* ``job_finish``        a job must have succeeded by HH:MM each day, in a time zone

The app server that holds the leader lease checks every SLA once a minute and pages the SLA's
channels when it is breached, then resolves the page when it recovers.
"""
from __future__ import annotations

import json
import logging
import re
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import artifacts, config, netguard, secrets_store, store, vault

log = logging.getLogger("eltmo.alerts")

KINDS = ("slack", "teams", "email", "pagerduty", "opsgenie", "webhook")
# What a channel can subscribe to. A channel with events listed gets those alerts for the whole project,
# on top of any job, SLA or contract that names it explicitly.
EVENTS = {
    "job_failed": "A job run fails",
    "dq_failed": "Data quality tests fail",
    "contract_breached": "A data contract is breached",
    "contract_changed": "A published contract changes",
    "model_deprecated": "A model is deprecated",
    "sla_breached": "An SLA is breached",
    "dashboard_broken": "A synced dashboard reads a column that no longer exists",
    "dashboard_at_risk": "A pull request would break a dashboard",
    "sync_stale": "A dlt pipeline has not loaded within its freshness limit",
    "sync_failed": "A dlt pipeline's last load failed",
    "sync_schema_changed": "A dlt pipeline loaded a changed schema",
    "incident_opened": "A failing issue opens on the Issues page",
    "incident_escalated": "A failing issue is not acknowledged in time",
    "incident_resolved": "A paged issue clears",
    "target_missed": "A quality target is missed",
    "release_published": "New release notes are published for Staging or Production",
}
# job runs no longer wait for approval: these events never fire and are dropped from old channels
_RETIRED_EVENTS = {"approval_needed", "approval_decided"}
CHAT_KINDS = ("slack", "teams", "webhook")
SLA_KINDS = ("model_freshness", "source_freshness", "job_finish")
SECRET_KEYS = {"routing_key", "api_key", "webhook_url"}
MASK = "••••••••"
CHECK_EVERY = 60
_last_check = [-1e9]  # not 0: on a machine that just booted the clock starts near 0


class AlertError(ValueError):
    pass


# ---- channels -----------------------------------------------------------------------------------

def validate_channel(kind: str, cfg: dict[str, Any], old: dict[str, Any] | None) -> dict[str, Any]:
    if kind not in KINDS:
        raise AlertError(f"Channel type must be one of {', '.join(KINDS)}")
    old = old or {}
    out: dict[str, Any] = {}
    cfg = dict(cfg)
    events = cfg.pop("events", None)
    if isinstance(events, str):
        events = [e.strip() for e in events.split(",")]
    events = [e for e in (events or []) if e and e not in _RETIRED_EVENTS]
    bad = [e for e in events if e not in EVENTS]
    if bad:
        raise AlertError(f"Unknown event {bad[0]!r}; choose from {', '.join(EVENTS)}")
    if events:
        out["events"] = list(dict.fromkeys(events))
    for key, value in cfg.items():
        if key in SECRET_KEYS:
            if value in (None, "", MASK):
                value = old.get(key)
            elif not secrets_store.is_ref(value):
                value = vault.encrypt(str(value).strip())
            else:
                secrets_store.check(value)
        if value not in (None, ""):
            out[key] = value
    if kind in ("slack", "teams"):
        url = out.get("webhook_url")
        if not url:
            raise AlertError(f"Paste the {'Slack incoming webhook' if kind == 'slack' else 'Teams workflow webhook'} URL")
        if not secrets_store.is_ref(url):
            plain = vault.decrypt(url) or ""
            if not plain.startswith("https://"):
                raise AlertError("The webhook URL must be an https:// URL")
    if kind == "pagerduty" and not out.get("routing_key"):
        raise AlertError("Give the PagerDuty integration (routing) key of an Events API v2 integration")
    if kind == "opsgenie":
        if not out.get("api_key"):
            raise AlertError("Give an Opsgenie API integration key")
        if out.get("region", "us") not in ("us", "eu"):
            raise AlertError("Opsgenie region is us or eu")
        if out.get("priority", "P2") not in ("P1", "P2", "P3", "P4", "P5"):
            raise AlertError("Opsgenie priority is P1 to P5")
    if kind == "email":
        to = out.get("to")
        to = [a.strip() for a in (to.split(",") if isinstance(to, str) else to or []) if a.strip()]
        if not to or any("@" not in a for a in to):
            raise AlertError("Give one or more email addresses, separated by commas")
        if not config.env("ELTMO_SMTP_HOST"):
            raise AlertError("Email is not set up yet. An admin can do it under Settings, Email")
        out["to"] = to
    if kind == "webhook" and not str(out.get("url") or "").startswith("https://"):
        raise AlertError("The webhook must be an https:// URL (Slack, Teams or any service)")
    if kind == "pagerduty" and out.get("severity", "critical") not in ("critical", "error", "warning", "info"):
        raise AlertError("PagerDuty severity is critical, error, warning or info")
    return out


def public_channel(ch: dict[str, Any]) -> dict[str, Any]:
    cfg = {k: (MASK if k in SECRET_KEYS and v and not secrets_store.is_ref(v) else v)
           for k, v in (ch.get("config") or {}).items()}
    return {**ch, "config": cfg}


def _secret(cfg: dict[str, Any], key: str) -> str:
    value = cfg.get(key) or ""
    return str(secrets_store.resolve(value)) if secrets_store.is_ref(value) else (vault.decrypt(value) or "")


def _http(url: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> int:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "eltmo",
                                          **(headers or {})})
    try:
        with netguard.urlopen(req, timeout=15) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        raise AlertError(f"{url.split('/')[2]} answered {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise AlertError(f"Could not reach {url.split('/')[2]}: {exc.reason}") from exc


def send(channel: dict[str, Any], alert: dict[str, Any]) -> None:
    """Send one alert. ``alert``: action (trigger or resolve), key (dedup), summary, details, link, severity."""
    cfg = channel.get("config") or {}
    kind = channel["kind"]
    action, key = alert["action"], alert["key"]
    if kind == "pagerduty":
        url = config.env("ELTMO_PAGERDUTY_URL") or "https://events.pagerduty.com/v2/enqueue"
        body: dict[str, Any] = {"routing_key": _secret(cfg, "routing_key"), "event_action": action, "dedup_key": key}
        if action == "trigger":
            body["payload"] = {"summary": alert["summary"][:1024], "source": "eltmo",
                               "severity": alert.get("severity") or cfg.get("severity") or "critical",
                               "component": alert.get("component"), "custom_details": alert.get("details") or {}}
            if alert.get("link"):
                body["links"] = [{"href": alert["link"], "text": "Open in Eltmo"}]
        _http(url, body)
    elif kind == "opsgenie":
        base = config.env("ELTMO_OPSGENIE_URL") or (
            "https://api.eu.opsgenie.com" if cfg.get("region") == "eu" else "https://api.opsgenie.com")
        headers = {"Authorization": "GenieKey " + _secret(cfg, "api_key")}
        if action == "trigger":
            details = {k: str(v) for k, v in (alert.get("details") or {}).items()}
            if alert.get("link"):
                details["link"] = alert["link"]
            _http(f"{base}/v2/alerts", {"message": alert["summary"][:130], "alias": key, "source": "eltmo",
                                        "description": alert.get("description") or alert["summary"],
                                        "priority": cfg.get("priority") or "P2", "details": details,
                                        "tags": ["eltmo"]}, headers)
        else:
            _http(f"{base}/v2/alerts/{urllib.request.quote(key, safe='')}/close?identifierType=alias",
                  {"source": "eltmo", "note": alert["summary"]}, headers)
    elif kind == "email":
        mark = "" if alert.get("news") else "[RESOLVED] " if action == "resolve" else "[ALERT] "
        _email(cfg.get("to") or [], mark + alert["summary"],
               "\n".join([alert.get("description") or alert["summary"], "",
                          *[f"{k}: {v}" for k, v in (alert.get("details") or {}).items()],
                          "", alert.get("link") or ""]))
    elif kind == "slack":
        _http(_secret(cfg, "webhook_url"), _slack_body(alert, cfg))
    elif kind == "teams":
        _http(_secret(cfg, "webhook_url"), _teams_body(alert))
    else:
        icon = "✅" if action == "resolve" else "📦" if alert.get("news") else "🚨"
        text = f"{icon} {alert['summary']}" + (f"\n{alert['link']}" if alert.get("link") else "")
        _http(cfg["url"], {"text": text, "status": "resolved" if action == "resolve" else "triggered",
                           "key": key, "summary": alert["summary"], "details": alert.get("details") or {},
                           "url": alert.get("link")})


_SEVERITY = {"error": "attention", "critical": "attention", "warning": "warning", "info": "accent"}


def _slack_body(alert: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    resolved = alert["action"] == "resolve"
    icon = ":white_check_mark:" if resolved else alert.get("icon") or (":package:" if alert.get("news") else ":rotating_light:")
    blocks: list[dict[str, Any]] = [{"type": "section", "text": {"type": "mrkdwn", "text": f"{icon} *{_esc(alert['summary'])}*"}}]
    if alert.get("description"):
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": _slack_markdown(alert["description"]) if alert.get("news") else _esc(alert["description"])[:2900]}})
    facts = [(k, v) for k, v in (alert.get("details") or {}).items() if v not in ("", None)][:10]
    if facts:
        blocks.append({"type": "section", "fields": [{"type": "mrkdwn", "text": f"*{_esc(str(k))}*\n{_esc(str(v))[:200]}"}
                                                      for k, v in facts]})
    if alert.get("link"):
        blocks.append({"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text", "text": "Open in Eltmo"},
                                                        "url": alert["link"]}]})
    return {"text": alert["summary"] if alert.get("news") else f"{'Resolved' if resolved else 'Alert'}: {alert['summary']}", "blocks": blocks}


def _slack_markdown(text: str) -> str:
    """Release notes for Slack, which writes headings and bold its own way and takes 3000 characters at most."""
    out: list[str] = []
    for line in _esc(text).splitlines():
        line = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)
        line = re.sub(r"^#+\s+(.*)$", r"*\1*", line)
        line = re.sub(r"^(\s*)[-*]\s+", r"\1• ", line)
        if sum(len(ln) + 1 for ln in out) + len(line) > 2800:
            out.append("…and more in Eltmo")
            break
        out.append(line)
    return "\n".join(out)


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _teams_body(alert: dict[str, Any]) -> dict[str, Any]:
    """An Adaptive Card, which Teams Workflows ("Post to a channel when a webhook request is received") accepts."""
    resolved = alert["action"] == "resolve"
    color = "good" if resolved else _SEVERITY.get(alert.get("severity") or "error", "attention")
    body: list[dict[str, Any]] = [{"type": "TextBlock", "text": ("✅ " if resolved else "📦 " if alert.get("news") else "🚨 ") + alert["summary"], "weight": "Bolder",
                                   "size": "Medium", "wrap": True, "color": color}]
    if alert.get("description"):
        body.append({"type": "TextBlock", "text": alert["description"][:2900], "wrap": True})
    facts = [{"title": str(k), "value": str(v)[:200]} for k, v in (alert.get("details") or {}).items() if v not in ("", None)][:10]
    if facts:
        body.append({"type": "FactSet", "facts": facts})
    card: dict[str, Any] = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
                            "version": "1.4", "body": body}
    if alert.get("link"):
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open in Eltmo", "url": alert["link"]}]
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}


def _email(to: list[str], subject: str, body: str) -> None:
    host = config.env("ELTMO_SMTP_HOST")
    if not host:
        raise AlertError("Email is not set up yet. An admin can do it under Settings, Email")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.env("ELTMO_SMTP_FROM") or "eltmo@localhost"
    msg["To"] = ", ".join(to)
    msg.set_content(body)
    port = int(config.env("ELTMO_SMTP_PORT") or 587)
    try:
        if port == 465:
            server: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=20, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(host, port, timeout=20)
            if (config.env("ELTMO_SMTP_STARTTLS") or "on").lower() not in ("off", "false", "0"):
                server.starttls(context=ssl.create_default_context())
        with server:
            user = config.env("ELTMO_SMTP_USER")
            if user:
                server.login(user, secrets_store.resolve(config.env("ELTMO_SMTP_PASSWORD") or ""))
            server.send_message(msg)
    except (OSError, smtplib.SMTPException) as exc:
        raise AlertError(f"Could not send email: {exc}") from exc


def deliver(project_id: int, channel_ids: list[int], alert: dict[str, Any], **ref: Any) -> None:
    """Send an alert to several channels, recording each attempt. Never raises."""
    alert = {**alert, "key": _current_key(project_id, alert["key"])}
    for cid in channel_ids or []:
        ch = store.get_channel(int(cid))
        if not ch or ch["project_id"] != project_id:
            continue
        status, detail = "sent", alert["summary"]
        try:
            send(ch, alert)
        except Exception as exc:  # noqa: BLE001 - one channel failing must not stop the others
            status, detail = "failed", str(exc)
            log.warning("alert to %s (%s) failed: %s", ch["name"], ch["kind"], exc)
        store.add_alert_event(project_id=project_id, channel_id=ch["id"], alert_key=alert["key"],
                              kind=alert["action"], status=status,
                              detail=detail[:1000], event=alert.get("event"), **ref)
    try:
        from . import telemetry

        telemetry.count("eltmo.alerts", 1, {"action": alert["action"]})
    except Exception:  # noqa: BLE001
        pass


def _current_key(project_id: int, key: str) -> str:
    """The key to send an alert under. One opened before the rename is open in PagerDuty or Opsgenie under
    its `datakiln-` key, so it keeps that key until it is closed; everything else uses the new name."""
    old = "datakiln-" + key.removeprefix("eltmo-")
    last = store.last_alert(project_id, old)
    return old if last and last["kind"] == "trigger" else key


def subscribers(project_id: int, event: str) -> list[int]:
    return [c["id"] for c in store.list_channels(project_id) if event in (c.get("config") or {}).get("events", [])]


def notify(project_id: int, event: str, alert: dict[str, Any], explicit: list[int] | None = None, **ref: Any) -> list[int]:
    """Send an alert to the channels that name it explicitly plus every channel subscribed to ``event``."""
    ids = list(dict.fromkeys([*(explicit or []), *subscribers(project_id, event)]))
    if ids:
        alert = {**alert, "event": event}
        deliver(project_id, ids, alert, **ref)
    return ids


def test_channel(ch: dict[str, Any]) -> None:
    key = f"eltmo-test-{ch['id']}-{int(time.time())}"
    send(ch, {"action": "trigger", "key": key, "summary": "Eltmo test alert: this channel works",
              "severity": "info", "details": {"channel": ch["name"]}, "link": config.public_url()})
    if ch["kind"] in ("pagerduty", "opsgenie"):
        send(ch, {"action": "resolve", "key": key, "summary": "Eltmo test alert resolved"})


# ---- job alerts ---------------------------------------------------------------------------------

def job_finished(job: dict[str, Any], jr_id: int, status: str, error: str | None) -> None:
    """Page a job's channels when a run fails; resolve the page when it next succeeds."""
    channels = job.get("alert_channel_ids") or []
    channels = list(dict.fromkeys([*channels, *subscribers(job["project_id"], "job_failed")]))
    if not channels or status in ("cancelled", "skipped", "rejected"):
        return
    key = f"eltmo-job-{job['id']}"
    link = f"{config.public_url()}/p/{job['project_id']}/jobs/runs/{jr_id}"
    if status == "success":
        if not _open_job_page(job["project_id"], key):
            return
        alert = {"action": "resolve", "key": key, "summary": f"dbt job {job['name']} succeeded again", "link": link}
    else:
        alert = {"action": "trigger", "key": key, "summary": f"dbt job {job['name']} failed" + (f": {error}" if error else ""),
                 "component": job["name"], "details": {"job": job["name"], "job_run": jr_id, "error": error or ""},
                 "link": link}
    deliver(job["project_id"], channels, {**alert, "event": "job_failed"}, job_run_id=jr_id)


def _open_job_page(project_id: int, key: str) -> bool:
    """Whether the last alert sent for this key was a trigger, so a success has something to resolve."""
    last = store.last_alert(project_id, _current_key(project_id, key))
    return bool(last and last["kind"] == "trigger")


# ---- data quality --------------------------------------------------------------------

def dq_failed(job: dict[str, Any], jr_id: int, view: dict[str, Any]) -> None:
    """Page the channels subscribed to data quality failures when a job's tests fail; resolve on the next clean run."""
    if not subscribers(job["project_id"], "dq_failed"):
        return
    results = [r for r in (artifacts.run_results(view) or {}).get("results") or []
               if str(r.get("unique_id", "")).startswith("test.")]
    if not results:
        return
    failed = [r for r in results if r.get("status") in ("fail", "error")]
    key = f"eltmo-dq-{job['id']}"
    link = f"{config.public_url()}/p/{job['project_id']}/jobs/runs/{jr_id}"
    if failed:
        names = [str(r["unique_id"]).split(".")[2] if str(r["unique_id"]).count(".") >= 2 else str(r["unique_id"]) for r in failed]
        notify(job["project_id"], "dq_failed",
               {"action": "trigger", "key": key, "severity": "error", "component": job["name"], "link": link,
                "summary": f"{len(failed)} data quality test{'s' if len(failed) != 1 else ''} failed in job {job['name']}",
                "description": "\n".join(f"• {n}" for n in names[:10]) + (f"\n…and {len(names) - 10} more" if len(names) > 10 else ""),
                "details": {"job": job["name"], "failed": len(failed), "tests run": len(results),
                            "failing rows": sum(int(r.get("failures") or 0) for r in failed)}},
               job_run_id=jr_id)
    elif _open_job_page(job["project_id"], key):
        notify(job["project_id"], "dq_failed",
               {"action": "resolve", "key": key, "link": link,
                "summary": f"Data quality tests in job {job['name']} pass again"}, job_run_id=jr_id)


# ---- SLAs ---------------------------------------------------------------------------------------

def validate_sla(project_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    kind = fields.get("kind")
    if kind not in SLA_KINDS:
        raise AlertError(f"SLA type must be one of {', '.join(SLA_KINDS)}")
    target = str(fields.get("target") or "").strip()
    if not target:
        raise AlertError("Name the model, source or job the SLA watches")
    env_id = fields.get("environment_id")
    env = store.get_environment(int(env_id)) if env_id else None
    if env_id and (not env or env["project_id"] != project_id):
        raise AlertError("That environment does not belong to this project")
    out: dict[str, Any] = {"kind": kind, "target": target, "environment_id": env["id"] if env else None,
                           "enabled": bool(fields.get("enabled", True))}
    if kind == "job_finish":
        job = store.get_job(int(target)) if target.isdigit() else None
        if not job or job["project_id"] != project_id:
            raise AlertError("Pick one of this project's jobs")
        deadline = str(fields.get("deadline") or "").strip()
        try:
            datetime.strptime(deadline, "%H:%M")
        except ValueError as exc:
            raise AlertError("Give the deadline as HH:MM, e.g. 07:00") from exc
        tz = (fields.get("timezone") or "UTC").strip()
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise AlertError(f"Unknown time zone {tz!r}") from exc
        out.update(deadline=deadline, timezone=tz, max_age_minutes=None)
    else:
        try:
            minutes = int(fields.get("max_age_minutes") or 0)
        except (TypeError, ValueError):
            minutes = 0
        if minutes < 5:
            raise AlertError("Give the largest acceptable age in minutes (at least 5)")
        if kind == "source_freshness" and not target.startswith("source."):
            parts = target.split(".")
            if len(parts) != 2:
                raise AlertError("Name the source as source_name.table_name")
        out.update(max_age_minutes=minutes, deadline=None, timezone=fields.get("timezone") or "UTC")
    channel_ids = [int(c) for c in fields.get("channel_ids") or []]
    for cid in channel_ids:
        ch = store.get_channel(cid)
        if not ch or ch["project_id"] != project_id:
            raise AlertError("Pick channels of this project")
    out["channel_ids"] = channel_ids
    return out


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _age(minutes: float) -> str:
    if minutes < 90:
        return f"{int(minutes)} min"
    if minutes < 48 * 60:
        return f"{minutes / 60:.1f}".removesuffix(".0") + " h"
    return f"{minutes / 1440:.1f}".removesuffix(".0") + " days"


def evaluate(sla: dict[str, Any], now: datetime | None = None) -> tuple[str, str]:
    """(state, detail): state is ok, breached or pending (nothing to judge yet)."""
    now = now or datetime.now(timezone.utc)
    env = store.get_environment(sla["environment_id"]) if sla.get("environment_id") else None
    if sla["kind"] == "model_freshness":
        workspace = f"env:{env['name']}" if env else None
        last = _parse(store.last_node_success(sla["project_id"], sla["target"], workspace))
        if not last:
            return "breached", f"{sla['target']} has never built successfully" + (f" in {env['name']}" if env else "")
        age = (now - last).total_seconds() / 60
        state = "breached" if age > sla["max_age_minutes"] else "ok"
        return state, f"{sla['target']} last built {_age(age)} ago (limit {_age(sla['max_age_minutes'])})"
    if sla["kind"] == "source_freshness":
        loaded = _source_loaded_at(sla, env)
        if loaded is None:
            return "pending", "No source freshness results yet: add `dbt source freshness` to a job"
        age = (now - loaded).total_seconds() / 60
        state = "breached" if age > sla["max_age_minutes"] else "ok"
        return state, f"Newest row in {sla['target']} is {_age(age)} old (limit {_age(sla['max_age_minutes'])})"
    # job_finish
    tz = ZoneInfo(sla.get("timezone") or "UTC")
    local = now.astimezone(tz)
    hh, mm = (int(x) for x in sla["deadline"].split(":"))
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    deadline = day_start.replace(hour=hh, minute=mm)
    job = store.get_job(int(sla["target"])) or {"name": f"#{sla['target']}"}
    done = _job_success_since(int(sla["target"]), day_start.astimezone(timezone.utc))
    if done:
        on_time = done <= deadline.astimezone(timezone.utc)
        when = done.astimezone(tz).strftime("%H:%M")
        return "ok", f"{job['name']} finished at {when}" + ("" if on_time else f", after the {sla['deadline']} deadline")
    if local < deadline:
        return "pending", f"{job['name']} is due by {sla['deadline']} {tz.key}"
    return "breached", f"{job['name']} had not finished by {sla['deadline']} {tz.key}"


def _job_success_since(job_id: int, since: datetime) -> datetime | None:
    for jr in store.list_job_runs(job_id=job_id, limit=50):
        if jr["status"] == "success":
            fin = _parse(jr.get("finished_at"))
            if fin and fin >= since:
                return fin
    return None


def _source_loaded_at(sla: dict[str, Any], env: dict[str, Any] | None) -> datetime | None:
    from . import environments, workspaces

    project = store.get_project(sla["project_id"])
    if not project:
        return None
    view = environments.deploy_view(project, env, create=False) if env else workspaces.view(project, user={}, create=False)
    data = artifacts._load(artifacts.target_dir(view) / "sources.json") or {}
    target = sla["target"]
    for res in data.get("results") or []:
        uid = res.get("unique_id") or ""
        if uid == target or uid.endswith("." + target):
            return _parse(res.get("max_loaded_at"))
    return None


def check(sla: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Evaluate one SLA, store its state, and page or resolve on a change."""
    try:
        state, detail = evaluate(sla, now)
    except Exception as exc:  # noqa: BLE001 - a broken SLA shows its error instead of paging
        state, detail = "pending", f"Could not check: {exc}"
    previous = sla.get("state") or "unknown"
    fields: dict[str, Any] = {"state": state, "detail": detail, "checked_at": store.now()}
    changed = state != previous and not (state == "pending" and previous in ("unknown", "ok"))
    if changed:
        fields["changed_at"] = store.now()
    sla = store.save_sla(sla["project_id"], sla["id"], **fields)
    key = f"eltmo-sla-{sla['id']}"
    link = f"{config.public_url()}/p/{sla['project_id']}/alerts"
    label = {"model_freshness": "Freshness SLA", "source_freshness": "Source freshness SLA",
             "job_finish": "Job deadline SLA"}[sla["kind"]]
    if state == "breached" and previous != "breached":
        notify(sla["project_id"], "sla_breached", 
                {"action": "trigger", "key": key, "summary": f"{label} breached: {detail}", "component": sla["target"],
                 "severity": "error", "details": {"sla": sla["id"], "target": sla["target"], "detail": detail},
                 "link": link}, sla["channel_ids"], sla_id=sla["id"])
        _metric_breach(sla)
    elif previous == "breached" and state != "breached":
        notify(sla["project_id"], "sla_breached",
               {"action": "resolve", "key": key, "summary": f"{label} recovered: {detail}", "link": link},
               sla["channel_ids"], sla_id=sla["id"])
    return sla


def _metric_breach(sla: dict[str, Any]) -> None:
    try:
        from . import telemetry

        telemetry.count("eltmo.sla.breaches", 1, {"kind": sla["kind"]})
    except Exception:  # noqa: BLE001
        pass


def check_all(force: bool = False) -> int:
    """Check every enabled SLA, at most once a minute. Run by the leader app server."""
    every = int(config.env("ELTMO_SLA_CHECK_SECONDS") or CHECK_EVERY)
    if not force and time.monotonic() - _last_check[0] < every:
        return 0
    _last_check[0] = time.monotonic()
    n = 0
    for sla in store.list_slas():
        if sla["enabled"]:
            check(sla)
            n += 1
    return n


def describe_sla(sla: dict[str, Any]) -> dict[str, Any]:
    env = store.get_environment(sla["environment_id"]) if sla.get("environment_id") else None
    out = {**sla, "environment": env["name"] if env else None}
    if sla["kind"] == "job_finish" and str(sla["target"]).isdigit():
        job = store.get_job(int(sla["target"]))
        out["target_label"] = job["name"] if job else f"Deleted job #{sla['target']}"
    else:
        out["target_label"] = sla["target"]
    return out



# ---- dashboards ---------------------------------------------------------------------------------

def _kinds(broken: list[dict[str, Any]]) -> str:
    kinds = {"report" if d.get("kind") == "report" else "dashboard" for d in broken}
    s = "s" if len(broken) != 1 else ""
    return " and ".join(f"{k}{s}" for k in sorted(kinds))


def dashboards_at_risk(project_id: int, ci_id: int, pr: str, dashboards: list[dict[str, Any]], link: str) -> None:
    """Page the channels subscribed to dashboard risk when a pull request would break dashboards."""
    broken = [d for d in dashboards if d["severity"] == "breaking"]
    key = f"eltmo-bi-pr-{project_id}-{pr}"
    if broken:
        notify(project_id, "dashboard_at_risk",
               {"action": "trigger", "key": key, "severity": "warning", "component": pr, "link": link,
                "summary": f"{pr} would break {len(broken)} {_kinds(broken)}",
                "description": "\n".join(f"• {d['name']}: {'; '.join(d['reasons'])}" for d in broken[:10]),
                "details": {"pull request": pr, "dashboards": len(broken),
                            "owners": ", ".join(sorted({d["owner"] for d in broken if d.get("owner")})) or "unknown"}})
    elif _open_job_page(project_id, key):
        notify(project_id, "dashboard_at_risk", {"action": "resolve", "key": key, "link": link,
                                                 "summary": f"{pr} no longer breaks a dashboard or report"})
