"""Single sign-on group mapping: the provider's groups decide a person's role and teams.

At every sign-in through OpenID Connect (the ``groups`` claim) or GitHub (organization teams,
named ``org/team-slug``) the person's groups are read and then:

* their role becomes the highest role of any group that maps to one (admin > developer > viewer);
* they join the teams whose groups they are in, and leave mapped teams they no longer belong to;
* with ``deny_unmapped`` on, a person in none of the mapped groups cannot sign in.

* with project rules ("group X is a developer in project Y"), they get that role in those projects
  while they are in the group, and lose it when they leave (a grant an admin made by hand wins).

A person whose role an admin set by hand (Admin > Users) is "pinned": their groups still sync
teams, but the role stays as the admin set it, until the admin switches them back to "managed
by sign-in". Everything is set in Admin > Single sign-on, or with environment variables
(ELTMO_OIDC_GROUPS_CLAIM, ELTMO_OIDC_ADMIN_GROUPS, ELTMO_OIDC_DEVELOPER_GROUPS,
ELTMO_OIDC_VIEWER_GROUPS: comma-separated group names) for a server that is configured as code.
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import HTTPException

from . import config, store

SETTING = "sso:groups"
RANK = {"consumer": 1, "viewer": 2, "steward": 3, "developer": 4, "admin": 5}
EMPTY: dict[str, Any] = {"groups_claim": "groups", "role_groups": {"admin": [], "developer": [], "steward": [], "viewer": [], "consumer": []},
                         "team_groups": {}, "project_groups": [], "deny_unmapped": False, "unmapped_role": None}


def _split(value: str | None) -> list[str]:
    return [g.strip() for g in (value or "").split(",") if g.strip()]


def _env_config() -> dict[str, Any]:
    return {"groups_claim": config.env("ELTMO_OIDC_GROUPS_CLAIM") or "groups",
            "role_groups": {r: _split(config.env(f"ELTMO_OIDC_{r.upper()}_GROUPS")) for r in RANK}}


def settings() -> dict[str, Any]:
    """The mapping in force: what an admin saved in the app, else the environment variables."""
    out = json.loads(json.dumps(EMPTY))
    env = _env_config()
    out["groups_claim"] = env["groups_claim"]
    out["role_groups"] = env["role_groups"]
    raw = store.get_setting(SETTING)
    if raw:
        try:
            saved = json.loads(raw)
        except ValueError:
            saved = {}
        out.update({k: saved[k] for k in ("groups_claim", "role_groups", "team_groups", "project_groups", "deny_unmapped",
                                           "unmapped_role") if k in saved})
        out["source"] = "app"
    else:
        out["source"] = "environment"
    return out


def configured(cfg: dict[str, Any] | None = None) -> bool:
    cfg = cfg or settings()
    return any(cfg["role_groups"].get(r) for r in RANK) or bool(cfg["team_groups"]) or bool(cfg.get("project_groups"))


def validate(body: dict[str, Any]) -> dict[str, Any]:
    claim = str(body.get("groups_claim") or "groups").strip()
    if not claim or len(claim) > 100:
        raise ValueError("Name the claim that holds the groups (usually 'groups')")
    role_groups = {}
    for role in RANK:
        names = body.get("role_groups", {}).get(role) or []
        if isinstance(names, str):
            names = _split(names)
        role_groups[role] = sorted({str(n).strip() for n in names if str(n).strip()})
    teams = {t["name"] for t in store.list_teams()}
    team_groups = {}
    for team, names in (body.get("team_groups") or {}).items():
        if team not in teams:
            raise ValueError(f"There is no team called {team!r}")
        if isinstance(names, str):
            names = _split(names)
        names = sorted({str(n).strip() for n in names if str(n).strip()})
        if names:
            team_groups[team] = names
    rules, seen = [], set()
    for rule in body.get("project_groups") or []:
        group, role = str(rule.get("group") or "").strip(), rule.get("role")
        if not group:
            continue
        if role not in ("consumer", "viewer", "steward", "developer", "admin"):
            raise ValueError("A project rule's role must be consumer, viewer, steward, developer or admin")
        try:
            project_id = int(rule.get("project_id"))
        except (TypeError, ValueError):
            raise ValueError("Choose a project for every project rule") from None
        if not store.get_project(project_id):
            raise ValueError(f"There is no project #{project_id}")
        if (group.lower(), project_id) in seen:
            raise ValueError(f"The group {group!r} has two rules for the same project")
        seen.add((group.lower(), project_id))
        rules.append({"group": group, "project_id": project_id, "role": role})
    unmapped = body.get("unmapped_role") or None
    if unmapped not in (None, *RANK):
        raise ValueError("The role for people in no mapped group must be viewer, developer or admin")
    if unmapped == "admin":
        raise ValueError("Make people admins through a group, not as the fallback role")
    return {"groups_claim": claim, "role_groups": role_groups, "team_groups": team_groups,
            "project_groups": rules, "deny_unmapped": bool(body.get("deny_unmapped")), "unmapped_role": unmapped}


def save(body: dict[str, Any]) -> dict[str, Any]:
    cfg = validate(body)
    store.set_setting(SETTING, json.dumps(cfg))
    return settings()


# ---- reading groups from the provider ------------------------------------------------------

def claim_groups(claims: dict[str, Any], claim: str) -> list[str]:
    """The groups in a token or userinfo claim. The claim may be nested ("realm_access.roles"),
    a list, or a comma or space separated string."""
    value: Any = claims
    if claim in claims:
        value = claims[claim]
    else:
        for part in claim.split("."):
            value = value.get(part) if isinstance(value, dict) else None
    if value is None:
        return []
    if isinstance(value, str):
        return [g for g in value.replace(",", " ").split() if g]
    if isinstance(value, (list, tuple, set)):
        out = []
        for g in value:
            out.append(str(g.get("name") or g.get("id") or g.get("displayName")) if isinstance(g, dict) else str(g))
        return [g for g in out if g and g != "None"]
    return []


# ---- deciding ---------------------------------------------------------------------------------

def decide(groups: list[str], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """What a person with these groups gets: the role (or None when no group maps), the team names."""
    cfg = cfg or settings()
    have = {g.lower() for g in groups}
    role = None
    for r, names in cfg["role_groups"].items():
        if any(n.lower() in have for n in names) and RANK[r] > RANK.get(role or "", 0):
            role = r
    teams = sorted(t for t, names in cfg["team_groups"].items() if any(n.lower() in have for n in names))
    projects: dict[int, str] = {}
    for rule in cfg.get("project_groups") or []:
        if rule["group"].lower() in have and RANK[rule["role"]] > RANK.get(projects.get(rule["project_id"], ""), 0):
            projects[rule["project_id"]] = rule["role"]
    return {"role": role, "teams": teams, "projects": projects,
            "matched": role is not None or bool(teams) or bool(projects)}


def check_allowed(groups: list[str]) -> None:
    """Refuse the sign-in of someone in none of the mapped groups, when the admin asked for that."""
    cfg = settings()
    if configured(cfg) and cfg["deny_unmapped"] and not decide(groups, cfg)["matched"]:
        raise HTTPException(403, "Your account is not in any group that may use Eltmo. Ask an admin.")


def new_user_role(groups: list[str], fallback: str) -> tuple[str, str | None]:
    """(role, role_source) for a first sign-in."""
    cfg = settings()
    if not configured(cfg):
        return fallback, None
    got = decide(groups, cfg)["role"] or cfg.get("unmapped_role")
    return (got, "sso") if got else (fallback, None)


def sync(user: dict[str, Any], groups: list[str]) -> dict[str, Any]:
    """Apply the groups to an existing person at sign-in. Returns the refreshed user."""
    cfg = settings()
    fields: dict[str, Any] = {"sso_groups": json.dumps(sorted(groups))}
    if configured(cfg):
        got = decide(groups, cfg)
        pinned = user.get("role_source") == "manual"
        role = got["role"] or cfg.get("unmapped_role")
        if role and not pinned and role != user["role"]:
            if user["role"] == "admin" and store.count_admins() <= 1:
                pass  # never lock the last admin out because of a group change
            else:
                fields["role"] = role
        if role and not pinned:
            fields["role_source"] = "sso"
        managed = {t["id"] for t in store.list_teams() if t["name"] in cfg["team_groups"]}
        wanted = {t["id"] for t in store.list_teams() if t["name"] in got["teams"]}
        user = store.update_user(user["id"], **fields) or user
        store.set_user_teams(user["id"], wanted, managed)
        store.replace_sso_grants(user["id"], got["projects"])
        return user
    return store.update_user(user["id"], **fields) or user


def preview(groups: list[str], body: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = validate(body) if body else settings()
    got = decide(groups, cfg)
    denied = cfg["deny_unmapped"] and not got["matched"] and configured(cfg)
    return {**got, "role": got["role"] or cfg.get("unmapped_role"), "denied": denied}
