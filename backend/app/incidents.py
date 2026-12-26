"""Incidents on top of the Monitor issues: severity, status, on-call routing, paging and escalation.

An issue (see monitor.py) is something that is broken. It becomes an incident when it is failing and
somebody needs to act on it:

  * severity   sev1 a failing issue that reaches a dashboard or exposure, sev2 any other failing issue,
               sev3 a warning. Anyone who can work on the project may override it.
  * status     open, investigating (acknowledged), mitigated (a fix or workaround is in, still watching).
               An issue closes by itself when its signal passes.
  * on-call    schedules rotate a list of people. The first schedule whose team or domain matches the
               issue is used, else the schedule that matches everything. A new failing issue is paged to
               the schedule's channels and, when nobody has it, assigned to whoever is on call.
  * escalation a failing issue nobody has acknowledged after the schedule's wait is paged again and handed
               to the next person in the rotation.
  * timeline   every page, assignment, status change and note is kept per issue.

Paging goes through the alert channels (Slack, Teams, email, PagerDuty, Opsgenie) as the events
`incident_opened`, `incident_escalated` and `incident_resolved`.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from . import alerts, config, store

STATUSES = ("open", "investigating", "mitigated")
LEVELS = ("sev1", "sev2", "sev3")
LABEL = {"sev1": "SEV1", "sev2": "SEV2", "sev3": "SEV3"}


def default_level(issue: dict[str, Any]) -> str:
    if issue["severity"] != "failing":
        return "sev3"
    impact = issue.get("impact") or {}
    return "sev1" if (impact.get("exposures") or 0) + (impact.get("dashboards") or 0) > 0 else "sev2"


def _parse(ts: str | None) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def rotation_index(schedule: dict[str, Any], today: date | None = None) -> int | None:
    members = schedule.get("members") or []
    if not members:
        return None
    try:
        start = date.fromisoformat(str(schedule["start_date"])[:10])
    except ValueError:
        start = date.today()
    days = max(0, ((today or datetime.now(timezone.utc).date()) - start).days)
    return (days // max(1, int(schedule.get("rotation_days") or 7))) % len(members)


def on_call(schedule: dict[str, Any], today: date | None = None) -> str | None:
    i = rotation_index(schedule, today)
    return None if i is None else schedule["members"][i]


def schedule_for(schedules: list[dict[str, Any]], issue: dict[str, Any]) -> dict[str, Any] | None:
    """The most specific schedule: one that names the issue's team or domain, else the catch-all."""
    fallback = None
    for s in schedules:
        match = s.get("match") or {}
        teams = {t.lower() for t in match.get("teams") or []}
        domains = {d.lower() for d in match.get("domains") or []}
        if not teams and not domains:
            fallback = fallback or s
            continue
        if (issue.get("team") or "").lower() in teams or (issue.get("domain") or "").lower() in domains:
            return s
    return fallback


def describe(schedules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for s in schedules:
        i = rotation_index(s)
        out.append({**s, "on_call": None if i is None else s["members"][i],
                    "next": None if i is None or len(s["members"]) < 2 else s["members"][(i + 1) % len(s["members"])]})
    return out


def _channels(schedule: dict[str, Any] | None) -> list[int] | None:
    return list((schedule or {}).get("channel_ids") or []) or None


def _page(pid: int, env: str, issue: dict[str, Any], event: str, summary: str, action: str = "trigger",
          schedule: dict[str, Any] | None = None, extra: str = "") -> None:
    level = issue["level"]
    link = f"{config.public_url()}/p/{pid}/monitor"
    desc = [issue.get("reason") or ""]
    imp = issue.get("impact") or {}
    if imp.get("total"):
        desc.append(f"Affects {imp['total']} downstream" + (f", {imp['dashboards'] + imp['exposures']} dashboards or exposures"
                                                              if imp.get("dashboards") or imp.get("exposures") else ""))
    if extra:
        desc.append(extra)
    alerts.notify(pid, event, {"action": action, "key": f"eltmo-incident-{pid}-{env}-{issue['key']}",
                               "severity": "critical" if level == "sev1" else "error" if level == "sev2" else "warning",
                               "component": issue["title"], "link": link, "summary": summary,
                               "description": "\n".join(d for d in desc if d)},
                  explicit=_channels(schedule))


def lifecycle(project: dict[str, Any], env: str, issues: list[dict[str, Any]], records: dict[str, dict[str, Any]],
              closed: list[dict[str, Any]], now: datetime | None = None) -> bool:
    """Page, assign, escalate and resolve. Returns True when it changed records. Runs only for the shared
    view. Issues recorded before incidents existed (no opened_at) are never paged."""
    now = now or datetime.now(timezone.utc)
    pid = project["id"]
    schedules = store.list_oncall(pid)
    changed = False
    for r in closed:
        if r.get("notified_at") and r.get("opened_at"):
            sched = next((x for x in schedules if x["id"] == r.get("schedule_id")), None)
            stub = {"key": r["key"], "title": r["title"], "level": r.get("severity_override") or "sev2", "reason": "", "impact": None}
            _page(pid, env, stub, "incident_resolved", f"Resolved: {r['title']}", "resolve", sched)
            store.monitor_event(pid, env, r["key"], "resolved", "The signal passes again"
                                + (f" (was with {r['assignee']})" if r.get("assignee") else ""))
            changed = True
    for i in issues:
        rec = records.get(i["key"])
        if not rec or rec.get("resolved_at") or not rec.get("opened_at"):
            continue
        i["level"] = rec.get("severity_override") or default_level(i)
        if i["severity"] != "failing":
            continue
        sched = schedule_for(schedules, i)
        if not rec.get("notified_at"):
            who = None if rec.get("assignee") or not sched else on_call(sched)
            fields: dict[str, Any] = {"notified_at": store.now(), "schedule_id": sched["id"] if sched else None}
            if who:
                fields.update({"assignee": who, "assigned_by": "on-call", "oncall": who})
            store.monitor_update(pid, env, i["key"], i["title"], rec["first_seen"], **fields)
            store.monitor_event(pid, env, i["key"], "paged",
                                f"Opened as {LABEL[i['level']]}" + (f", assigned to {who} (on call: {sched['name']})" if who else ""))
            _page(pid, env, i, "incident_opened", f"{LABEL[i['level']]} {i['title']}: {i.get('reason') or 'failing'}",
                  schedule=sched, extra=f"On call: {who}" if who else "")
            changed = True
        elif (sched and not rec.get("acknowledged_by") and not rec.get("escalated_at")
              and (opened := _parse(rec.get("notified_at"))) and (now - opened).total_seconds() / 60 >= sched["escalate_minutes"]):
            idx = rotation_index(sched)
            members = sched["members"]
            nxt = members[(idx + 1) % len(members)] if idx is not None and len(members) > 1 else None
            fields = {"escalated_at": store.now()}
            if nxt:
                fields.update({"assignee": nxt, "assigned_by": "escalation", "oncall": nxt})
            store.monitor_update(pid, env, i["key"], i["title"], rec["first_seen"], **fields)
            store.monitor_event(pid, env, i["key"], "escalated",
                                f"Nobody acknowledged it in {sched['escalate_minutes']} minutes" + (f"; handed to {nxt}" if nxt else ""))
            _page(pid, env, i, "incident_escalated", f"Escalated {LABEL[i['level']]} {i['title']}: nobody has acknowledged it",
                  schedule=sched, extra=f"Handed to {nxt}" if nxt else "")
            changed = True
    return changed


def stats(pid: int, env: str, days: int = 30) -> dict[str, Any]:
    """Mean time to acknowledge and to resolve over issues that closed in the last `days`."""
    done = store.monitor_resolved_since(pid, env, store.ago(days=days))
    mtta, mttr = [], []
    for r in done:
        first, res, ack = _parse(r["first_seen"]), _parse(r["resolved_at"]), _parse(r.get("acknowledged_at"))
        if first and res:
            mttr.append((res - first).total_seconds() / 3600)
        if first and ack and ack >= first:
            mtta.append((ack - first).total_seconds() / 3600)
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else None  # noqa: E731
    return {"days": days, "resolved": len(done), "mtta_hours": avg(mtta), "mttr_hours": avg(mttr)}
