"""Deprecation workflow: warn everyone downstream before a model is removed.

Starting a deprecation does four things:

1. writes dbt's own ``deprecation_date`` (and ``meta: {certification: deprecated, replaced_by: ...}``) into the
   model's YAML in your workspace, so the change goes through the normal pull request;
2. works out who is affected: models and dashboards downstream, registered contract consumers, owners, and
   the people who queried the model recently (from usage analytics);
3. emails those people (see people.py; who could not be reached is kept, with why) and tells the project's
   alert channels that subscribe to ``model_deprecated``; and
4. keeps a record, so the Deprecations page can show who has acknowledged, who still reads the model, and
   when it is safe to remove.

A deprecation is *ready to remove* once its date has passed, nobody has queried the model since it was
announced, and nothing downstream still reads it.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import alerts, artifacts, config, governance, people, store, usage

log = logging.getLogger("eltmo.deprecations")
DEFAULT_NOTICE_DAYS = 14


class DeprecationError(ValueError):
    pass


def notice_days(project_id: int) -> int:
    raw = store.get_setting(f"deprecations:{project_id}:notice_days")
    return int(raw) if raw else DEFAULT_NOTICE_DAYS


def set_notice_days(project_id: int, days: int) -> int:
    days = max(0, min(int(days), 365))
    store.set_setting(f"deprecations:{project_id}:notice_days", str(days))
    return days


def _node(m: dict[str, Any] | None, uid: str) -> dict[str, Any]:
    n = artifacts.all_nodes(m or {}).get(uid) if m else None
    if not n or n.get("resource_type") not in ("model", "seed", "snapshot"):
        raise DeprecationError("That model is not in the project")
    return n


def _parse_date(value: str | None) -> date:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError as exc:
        raise DeprecationError("Give the removal date as YYYY-MM-DD") from exc


# ---- who is affected --------------------------------------------------------------------------

def impact(project: dict[str, Any], uid: str) -> dict[str, Any]:
    """Everything that depends on a model: downstream nodes, dashboards, contract consumers, recent readers."""
    m = artifacts.manifest(project) or {}
    nodes = artifacts.all_nodes(m)
    groups = m.get("groups") or {}
    child_map = m.get("child_map") or {}
    seen: dict[str, int] = {}
    queue = [(c, 1) for c in child_map.get(uid, [])]
    while queue:
        c, depth = queue.pop(0)
        if c in seen or c.startswith(("test.", "unit_test.")):
            continue
        seen[c] = depth
        queue += [(g, depth + 1) for g in child_map.get(c, [])]
    downstream = []
    for c, depth in seen.items():
        n = nodes.get(c) or {}
        own = governance.ownership(n, groups) if n else {"owner": None, "team": None}
        owner = own.get("owner") or ((n.get("owner") or {}).get("email") if isinstance(n.get("owner"), dict) else None)
        downstream.append({"unique_id": c, "name": n.get("name") or c.split(".")[-1],
                           "type": n.get("resource_type") or c.split(".")[0], "direct": depth == 1,
                           "owner": owner, "team": own.get("team"), "owner_email": governance.owner_email(n, groups)})
    downstream.sort(key=lambda d: (not d["direct"], d["name"]))
    dashboards = []
    try:
        from . import bi

        for d in bi.resolved(project, project["id"]):
            if any(u["unique_id"] == uid for u in d["upstream"]):
                dashboards.append({"name": d["name"], "owner": d.get("owner"), "url": d.get("url")})
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import reportlineage

        dashboards += [{"name": r["name"], "owner": None, "url": r["url"]} for r in reportlineage.readers(project, {uid})]
    except Exception:  # noqa: BLE001
        pass
    consumers: list[dict[str, Any]] = []
    try:
        from . import contracts

        by_contract: dict[str, list[dict[str, Any]]] = {}
        for c in store.list_consumers(project["id"]):
            by_contract.setdefault(c["contract"], []).append(c)
        for c in contracts.discover(project):
            if c.get("doc") and contracts.target(c["doc"]) == uid:
                consumers += [{"contract": c["name"], "consumer": x["consumer"], "contact": x.get("contact"),
                               "team": x.get("team")} for x in by_contract.get(c["name"], [])]
    except Exception:  # noqa: BLE001
        pass
    readers = usage.for_node(project, uid, 30)
    return {"downstream": downstream, "dashboards": dashboards, "consumers": consumers,
            "readers": readers["users"], "queries_30d": readers["queries"]}


def _people(imp: dict[str, Any], node: dict[str, Any], groups: dict[str, Any]) -> list[dict[str, Any]]:
    """Who to tell, once each, with why."""
    out: dict[str, dict[str, Any]] = {}

    def add(who: str | None, kind: str, why: str, email: str | None = None) -> None:
        if who and who not in out:
            out[who] = {"who": who, "kind": kind, "why": why, **({"email": email} if email else {})}

    own = governance.ownership(node, groups)
    add(own.get("owner"), "owner", "owns the model", governance.owner_email(node, groups))
    for d in imp["downstream"]:
        add(d.get("owner") or d.get("team"), "downstream", f"owns {d['name']}", d.get("owner_email"))
    for d in imp["dashboards"]:
        add(d.get("owner"), "dashboard", f"owns dashboard {d['name']}")
    for c in imp["consumers"]:
        add(c.get("contact") or c["consumer"], "consumer", f"consumer of contract {c['contract']}")
    for r in imp["readers"]:
        add(r["user"], "reader", f"queried it {r['queries']} time(s) in the last 30 days")
    return list(out.values())


# ---- starting, cancelling, acknowledging ---------------------------------------------------------

def start(project: dict[str, Any], uid: str, remove_after: str, replaced_by: str | None, reason: str | None,
          user: dict[str, Any] | None, force: bool = False) -> dict[str, Any]:
    m = artifacts.manifest(project)
    node = _node(m, uid)
    when = _parse_date(remove_after)
    today = datetime.now(timezone.utc).date()
    need = notice_days(project["id"])
    if when < today + timedelta(days=need) and not force:
        raise DeprecationError(f"Give readers at least {need} days of notice: remove it on or after {today + timedelta(days=need)}")
    if when <= today:
        raise DeprecationError("The removal date must be in the future")
    for d in store.list_deprecations(project["id"]):
        if d["uid"] == uid and d["status"] == "announced":
            raise DeprecationError(f"{node['name']} already has an announced deprecation; cancel it first")
    replacement = (replaced_by or "").strip() or None
    if replacement and replacement == node["name"]:
        raise DeprecationError("A model cannot replace itself")
    try:
        written = governance.update_model(project, uid, {"deprecation_date": when.isoformat(), "certification": "deprecated",
                                                         "replaced_by": replacement}, None, user)
    except governance.GovernanceError as exc:
        raise DeprecationError(str(exc)) from exc
    imp = impact(project, uid)
    affected = _people(imp, node, (m or {}).get("groups") or {})
    row = store.add_deprecation(project["id"], uid, node["name"], when.isoformat(), replacement,
                                (reason or "").strip() or None, (user or {}).get("username"), affected)
    sent = notify(project, row, imp)
    row = store.update_deprecation(row["id"], notified=tell(project, row)) or row
    return {**row, "file": written["file"], "channels_notified": sent, "impact": _counts(imp)}


def _counts(imp: dict[str, Any]) -> dict[str, int]:
    return {"downstream": len(imp["downstream"]), "dashboards": len(imp["dashboards"]),
            "consumers": len(imp["consumers"]), "readers": len(imp["readers"])}


def tell(project: dict[str, Any], row: dict[str, Any]) -> list[dict[str, Any]]:
    """Email everyone affected who has not been told yet; each comes back with whether that worked."""
    done = [p for p in row["notified"] if p.get("told")]
    todo = [p for p in row["notified"] if not p.get("told")]
    lines = [f"The model {row['name']} is deprecated and will be removed after {row['remove_after']}."]
    if row.get("replaced_by"):
        lines.append(f"Use {row['replaced_by']} instead.")
    if row.get("reason"):
        lines.append(f"Reason: {row['reason']}")
    lines.append("Move what you have on it before that date, then press \"I have seen this\" on the Deprecations page.")
    return done + people.tell(project["id"], todo, f"{row['name']} will be removed after {row['remove_after']}",
                              "\n".join(lines), f"{config.public_url()}/p/{project['id']}/deprecations")


def tell_again(project: dict[str, Any], dep_id: int) -> dict[str, Any]:
    """Try the people who were not reached once more (email was set up since, an address was added)."""
    row = _mine(project, dep_id)
    if row["status"] != "announced":
        raise DeprecationError("This deprecation is already closed")
    return store.update_deprecation(dep_id, notified=tell(project, row))  # type: ignore[return-value]


def notify(project: dict[str, Any], row: dict[str, Any], imp: dict[str, Any]) -> int:
    ids = alerts.subscribers(project["id"], "model_deprecated")
    if not ids:
        return 0
    lines = [f"Remove after {row['remove_after']}" + (f"; use {row['replaced_by']} instead" if row.get("replaced_by") else "")]
    if row.get("reason"):
        lines.append(row["reason"])
    if imp["downstream"]:
        lines.append("Downstream: " + ", ".join(d["name"] for d in imp["downstream"][:8]))
    if imp["dashboards"]:
        lines.append("Dashboards: " + ", ".join(d["name"] for d in imp["dashboards"][:5]))
    alerts.deliver(project["id"], ids, {
        "event": "model_deprecated", "action": "trigger", "key": f"eltmo-deprecation-{project['id']}-{row['id']}",
        "severity": "warning", "component": row["name"],
        "link": f"{config.public_url()}/p/{project['id']}/deprecations",
        "summary": f"Model {row['name']} is deprecated and will be removed after {row['remove_after']}",
        "description": "\n".join(lines),
        "details": {"people": ", ".join(p["who"] for p in row["notified"][:12]) or "nobody found"}})
    return len(ids)


def cancel(project: dict[str, Any], dep_id: int, user: dict[str, Any] | None) -> dict[str, Any]:
    row = _mine(project, dep_id)
    if row["status"] != "announced":
        raise DeprecationError("This deprecation is already closed")
    m = artifacts.manifest(project)
    if m and row["uid"] in artifacts.all_nodes(m):
        try:
            governance.update_model(project, row["uid"], {"deprecation_date": None, "certification": None, "replaced_by": None},
                                    None, user)
        except governance.GovernanceError as exc:
            raise DeprecationError(str(exc)) from exc
    return store.update_deprecation(dep_id, status="cancelled", closed_at=store.now())  # type: ignore[return-value]


def acknowledge(project: dict[str, Any], dep_id: int, username: str) -> dict[str, Any]:
    row = _mine(project, dep_id)
    acks = [a for a in row["acks"] if a["user"] != username]
    acks.append({"user": username, "at": store.now()})
    return store.update_deprecation(dep_id, acks=acks)  # type: ignore[return-value]


def _mine(project: dict[str, Any], dep_id: int) -> dict[str, Any]:
    row = store.get_deprecation(dep_id)
    if not row or row["project_id"] != project["id"]:
        raise DeprecationError("No such deprecation")
    return row


# ---- the list -----------------------------------------------------------------------------------

def _since(announced_at: str) -> str:
    return str(announced_at)[:10]


def overview(project: dict[str, Any]) -> dict[str, Any]:
    m = artifacts.manifest(project)
    nodes = artifacts.all_nodes(m or {})
    today = datetime.now(timezone.utc).date()
    rep = usage.report(project, 30) if m else {"nodes": []}
    by_uid = {n["unique_id"]: n for n in rep["nodes"]}
    rows = store.list_deprecations(project["id"])
    out = []
    for d in rows:
        present = d["uid"] in nodes
        if d["status"] == "announced" and m and not present:
            d = store.update_deprecation(d["id"], status="removed", closed_at=store.now()) or d
        item = {k: d[k] for k in ("id", "uid", "name", "status", "remove_after", "replaced_by", "reason", "announced_by",
                                  "announced_at", "notified", "acks", "closed_at")}
        item["present"] = present
        if d["status"] == "announced" and present:
            imp = impact(project, d["uid"])
            readers_since = [r for r in usage.for_node(project, d["uid"], 365)["users"]]
            since = _since(d["announced_at"])
            recent = sorted({u["username"] for u in store.usage_rows(project["id"], usage._env(project), since)
                             if u["uid"] == d["uid"] and u["username"]})
            days_left = (date.fromisoformat(d["remove_after"]) - today).days if d["remove_after"] else None
            blockers = list((by_uid.get(d["uid"]) or {}).get("blockers", []))
            if imp["downstream"] and not any("downstream" in b.lower() or "feeds" in b.lower() for b in blockers):
                blockers.append(f"{len(imp['downstream'])} downstream node(s) still read it")
            if recent:
                blockers.append("Still queried since the announcement by " + ", ".join(recent[:4]))
            item.update({"days_left": days_left, "impact": _counts(imp), "downstream": imp["downstream"][:30],
                         "dashboards": imp["dashboards"], "consumers": imp["consumers"], "still_reading": recent,
                         "blockers": blockers, "readers_ever": len(readers_since),
                         "state": "due" if days_left is not None and days_left <= 0 else "announced",
                         "ready_to_remove": bool(days_left is not None and days_left <= 0 and not blockers)})
        out.append(item)
    announced_uids = {d["uid"] for d in rows if d["status"] == "announced"}
    unannounced = []
    for uid, n in nodes.items():
        if n.get("resource_type") in ("model", "seed", "snapshot") and (n.get("deprecation_date") or governance.certification(n) == "deprecated") \
                and uid not in announced_uids:
            unannounced.append({"unique_id": uid, "name": n["name"], "deprecation_date": n.get("deprecation_date"),
                                "readers": len([c for c in (m.get("child_map") or {}).get(uid, []) if not c.startswith(("test.", "unit_test."))])})
    return {"environment": usage._env(project), "notice_days": notice_days(project["id"]), "deprecations": out,
            "unannounced": sorted(unannounced, key=lambda u: u["name"]),
            "counts": {"announced": sum(1 for d in out if d["status"] == "announced"),
                       "ready": sum(1 for d in out if d.get("ready_to_remove")),
                       "due": sum(1 for d in out if d.get("state") == "due")}}


def for_node(project: dict[str, Any], uid: str) -> dict[str, Any] | None:
    for d in store.list_deprecations(project["id"]):
        if d["uid"] == uid and d["status"] == "announced":
            return {k: d[k] for k in ("id", "name", "remove_after", "replaced_by", "reason", "announced_by", "announced_at")}
    return None


def warnings_for(project: dict[str, Any], uid: str) -> list[dict[str, Any]]:
    """Announced deprecations of the models this one reads, for the model's own page."""
    m = artifacts.manifest(project)
    if not m:
        return []
    parents = list((m.get("parent_map") or {}).get(uid, [])) or [p for p, kids in (m.get("child_map") or {}).items() if uid in kids]
    mine = {d["uid"]: d for d in store.list_deprecations(project["id"]) if d["status"] == "announced"}
    return [{"unique_id": p, "name": mine[p]["name"], "remove_after": mine[p]["remove_after"],
             "replaced_by": mine[p]["replaced_by"]} for p in parents if p in mine]
