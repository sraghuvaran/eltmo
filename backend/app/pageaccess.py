"""Which menu pages each role sees in each environment (keyed by environment id).

This only decides what the menu shows. What a person may *do* is still decided by their role
(auth.py) and by whether the environment is read-only, so hiding a page never grants anything and
showing one never lets a viewer change something.
"""
from __future__ import annotations

import json
from typing import Any

from . import publicdemo, store

# (id, label, section): the same ids the menu uses
PAGES: list[tuple[str, str, str]] = [
    ("overview", "Home", ""),
    ("git", "Git", "Build"),
    ("develop", "Develop", "Build"), ("ingest", "Ingestion", "Build"), ("quality", "Code quality", "Build"),
    ("deploy", "Deploy", "Run"), ("jobs", "Jobs", "Run"), ("releases", "Releases", "Run"), ("ci", "PR checks", "Run"),
    ("catalog", "Catalog", "Discover"), ("lineage", "Lineage", "Discover"), ("sql", "SQL", "Discover"),
    ("metrics", "Explore", "Discover"), ("reports", "Reports", "Discover"), ("dashboards", "Dashboards", "Discover"), ("glossary", "Glossary", "Discover"),
    ("monitor", "Issues", "Monitor"), ("data-quality", "Data quality", "Monitor"),
    ("observability", "Observability", "Monitor"), ("health", "Health and cost", "Monitor"),
    ("alerts", "Alerts and SLAs", "Monitor"),
    ("governance", "Governance", "Govern"), ("todo", "To do", "Govern"), ("contracts", "Data contracts", "Govern"),
    ("products", "Data products", "Govern"), ("usage", "Usage", "Govern"), ("deprecations", "Deprecations", "Govern"),
    ("packages", "Packages", "Setup"), ("environments", "Environments", "Setup"),
    ("connections", "Connections", "Setup"), ("access", "Access", "Setup"),
    ("settings", "Settings", "Setup"),
]
ROLES = ("consumer", "viewer", "steward", "developer", "admin")
# Pages that ignore the environment picker (your own work, and moving code between environments): the menu
# shows or hides them by the Development row, whichever environment is picked
OWN_WORK = ["develop", "quality", "git", "deploy", "ci"]


def _default(env: dict[str, Any], role: str) -> list[str]:
    return []


def defaults(project_id: int) -> dict[str, dict[str, list[str]]]:
    return {str(e["id"]): {r: _default(e, r) for r in ROLES} for e in store.list_environments(project_id)}


def _key(project_id: int) -> str:
    return f"page_access:{project_id}"


def _overrides(project_id: int) -> dict[str, Any]:
    raw = store.get_setting(_key(project_id))
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def hidden(project_id: int) -> dict[str, dict[str, list[str]]]:
    """The effective matrix per environment id and role: saved choices over the defaults. A choice saved
    for a kind (development, staging, production) applies to every environment of that kind."""
    out = defaults(project_id)
    saved = _overrides(project_id)
    ids = {p[0] for p in PAGES}
    for env in store.list_environments(project_id):
        for role in ROLES:
            row = (saved.get(env["kind"]) or {}).get(role)
            row = (saved.get(str(env["id"])) or {}).get(role, row)
            if isinstance(row, list):
                out[str(env["id"])][role] = [p for p in row if p in ids]
    if publicdemo.enabled():
        for roles in out.values():
            roles["viewer"] = list(publicdemo.HIDDEN_PAGES)
    return out


def describe(project_id: int) -> dict[str, Any]:
    envs = store.list_environments(project_id)
    return {"pages": [{"id": i, "label": label, "section": sec} for i, label, sec in PAGES],
            "environments": [{"id": str(e["id"]), "name": e["name"], "kind": e["kind"]} for e in envs],
            "roles": list(ROLES), "hidden": hidden(project_id), "own_work": OWN_WORK,
            "defaults": defaults(project_id), "customized": bool(_overrides(project_id))}


def save(project_id: int, body: dict[str, Any]) -> dict[str, Any]:
    if body.get("reset"):
        store.set_setting(_key(project_id), None)
        return describe(project_id)
    raw = body.get("hidden")
    if not isinstance(raw, dict):
        raise ValueError("hidden must map environment -> role -> list of pages")
    ids = {p[0] for p in PAGES}
    env_ids = {str(e["id"]) for e in store.list_environments(project_id)}
    clean: dict[str, dict[str, list[str]]] = {}
    for env, roles in raw.items():
        if env not in env_ids or not isinstance(roles, dict):
            raise ValueError(f"unknown environment {env!r}")
        for role, pages in roles.items():
            if role not in ROLES or not isinstance(pages, list):
                raise ValueError(f"unknown role {role!r}")
            bad = [p for p in pages if p not in ids]
            if bad:
                raise ValueError(f"unknown page {bad[0]!r}")
            if role == "admin" and ("access" in pages or "settings" in pages):
                raise ValueError("Admins keep Access and Settings, so nobody gets locked out")
            clean.setdefault(env, {})[role] = sorted(set(pages))
    store.set_setting(_key(project_id), json.dumps(clean))
    return describe(project_id)
