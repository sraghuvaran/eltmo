"""First-run onboarding: what is set up so far, and the sample project.

The wizard in the web app walks an admin through GitHub, a first project, its warehouse
connection and its environments by calling the same endpoints as the Projects, Connections
and Environments pages. This module only answers "what is left?" and installs the sample.
"""
from __future__ import annotations

import shutil
import subprocess
from typing import Any

from . import auth, config, connections, demo, git_ops, projects, runner, store

SAMPLE_NAME = "Retail sample"
DISMISSED = "onboarding_dismissed"


def status(visible: list[dict[str, Any]]) -> dict[str, Any]:
    """`visible` are the projects the caller may see."""
    user = auth.current_user()
    project_rows = []
    for p in visible:
        conns = connections.list_connections(p)
        envs = store.list_environments(p["id"])
        project_rows.append({
            "id": p["id"], "name": p["name"], "git_url": p.get("git_url"),
            "connections": len(conns["connections"]), "default_target": conns["default_target"],
            "environments": [e["name"] for e in envs if e["kind"] != "development"],
        })
    return {
        "dismissed": store.get_setting(DISMISSED) == "1",
        "github": {
            "shared_token": bool(store.get_setting("github_token")),
            "user_linked": bool(user.get("github_login")) if user else False,
            "login": (user or {}).get("github_login"),
        },
        "executables": runner.available_executables(),
        "git_author": bool(store.get_setting("git_author_name") and store.get_setting("git_author_email")),
        "projects": project_rows,
        "sample_available": demo.SOURCE.is_dir() and not any(p["name"] == SAMPLE_NAME for p in store.list_projects()),
        # nothing at all is set up: the app should offer the wizard by itself
        "fresh": not store.list_projects(),
    }


def dismiss(value: bool) -> None:
    store.set_setting(DISMISSED, "1" if value else None)


def check_github(token: str | None) -> dict[str, Any]:
    """Ask GitHub who a token belongs to (the token typed in, else the saved one)."""
    token = (token or "").strip() or git_ops.github_token()
    if not token:
        raise git_ops.GitError("No GitHub token yet")
    me = git_ops._github(token, "GET", "/user")
    return {"login": me.get("login"), "name": me.get("name")}


def install_sample() -> dict[str, Any]:
    """Copy examples/retail_demo into the data folder as a git repository on DuckDB, no server needed."""
    if any(p["name"] == SAMPLE_NAME for p in store.list_projects()):
        raise projects.ProjectError("The sample project is already added")
    if not demo.SOURCE.is_dir():
        raise projects.ProjectError("The sample project is not part of this install")
    dest = config.data_dir() / "samples" / "retail_sample"
    n = 1
    while dest.exists():
        n += 1
        dest = dest.with_name(f"retail_sample-{n}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(demo.SOURCE, dest, ignore=demo.IGNORE)
    try:
        demo._git(["init", "-q", "-b", "main"], dest)
        demo._git(["add", "-A"], dest)
        demo._git(["commit", "-q", "-m", "Retail sample project"], dest)
    except (OSError, subprocess.SubprocessError):
        pass  # still usable, just without git
    return projects.register(SAMPLE_NAME, str(dest), None, None, None, "dbt", None, "dev")
