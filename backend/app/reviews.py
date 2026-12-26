"""Things somebody vouched for, looked at again from time to time: certified models, active data products, approved
glossary terms, and who has access to the project.

A review is a mark (governance_marks, kind ``review:<what>``) with who and when. Certifying counts as one. What was
certified before the app kept track starts its clock on the day it is first seen, so an upgrade makes nothing overdue.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from . import access, artifacts, governance, products, store

WHAT = ("node", "product", "term", "user")
SOON = 14  # days before its date that a review shows up in the to-do list


def days_of(conf: dict[str, Any], what: str) -> int:
    return int(conf["access_review_days"] if what == "user" else conf["review_days"])


def done(project_id: int, what: str, keys: list[str], by: str | None) -> None:
    for key in keys:
        store.set_mark(project_id, f"review:{what}", key, by)


def marks(project_id: int, what: str) -> dict[str, dict[str, Any]]:
    return {m["key"]: m for m in store.list_marks(project_id, f"review:{what}")}


def due(mark: dict[str, Any] | None, every: int, since: str | None = None) -> str | None:
    """The day it should be looked at again; None when reviews are off or the clock has not started."""
    start = (mark or {}).get("at") or since
    if not every or not start:
        return None
    return (date.fromisoformat(start[:10]) + timedelta(days=every)).isoformat()


def describe(mark: dict[str, Any] | None, every: int) -> dict[str, Any] | None:
    if not every or not mark:
        return None
    day = due(mark, every)
    return {"at": mark["at"][:10], "by": mark["by_user"], "due": day, "overdue": bool(day and day < date.today().isoformat())}


def vouched(project: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """What stands on somebody's word right now, per kind: key -> name and who looks after it."""
    m = artifacts.manifest(project) or {}
    groups = m.get("groups") or {}
    root = (m.get("metadata") or {}).get("project_name")
    nodes = {uid: {"name": n.get("name"), **governance.ownership(n, groups)} for uid, n in (m.get("nodes") or {}).items()
             if n.get("resource_type") == "model" and (not root or n.get("package_name") in (None, root))
             and governance.certification(n) == "certified"}
    active = {p["name"]: {"name": p["doc"].get("title") or p["name"], **{k: p["doc"].get(k) for k in ("owner", "steward", "team", "domain")}}
              for p in products.read_all(project) if p["doc"] and p["doc"].get("status") == "active"}
    terms = {str(t["id"]): {"name": t["name"], "owner": t["owner"], "steward": None, "team": None, "domain": t["domain"]}
             for t in store.list_terms(project["id"]) if t["status"] == "approved"}
    return {"node": nodes, "product": active, "term": terms}


def start_clocks(project_id: int, views: list[dict[str, Any]]) -> None:
    """Once a day: begin counting for what is new, and forget what nobody vouches for in any environment."""
    seen: dict[str, set[str]] = {"node": set(), "product": set(), "term": set()}
    for view in views:
        for what, found in vouched(view).items():
            seen[what] |= set(found)
    for what, keys in seen.items():
        have = marks(project_id, what)
        done(project_id, what, sorted(keys - set(have)), None)
        for key in set(have) - keys:
            store.clear_mark(project_id, f"review:{what}", key)


def people_with_access(project: dict[str, Any]) -> list[dict[str, Any]]:
    """Everybody who can open the project, with their role, when they were last here and when somebody last confirmed it."""
    every = days_of(governance.settings(project["id"]), "user")
    have = marks(project["id"], "user")
    out = []
    for u in store.list_users():
        role = "none" if u.get("disabled") else access.project_role(u, project)
        if role == "none":
            continue
        mark = have.get(u["username"])
        day = due(mark, every, u.get("created_at"))
        out.append({"username": u["username"], "name": u.get("name"), "role": role, "service": u.get("provider") == "service",
                    "last_login": u.get("last_login_at"), "reviewed_at": (mark or {}).get("at"), "reviewed_by": (mark or {}).get("by_user"),
                    "due": day, "overdue": bool(day and day <= date.today().isoformat())})
    return sorted(out, key=lambda x: (not x["overdue"], -access.ROLES.get(x["role"], 0), x["username"]))
