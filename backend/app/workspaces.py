"""Per-developer workspaces.

When sign-in is on, each developer works in their own clone of a project's git repository,
so switching branches, editing files and building never get in anyone else's way. Each
workspace has its own target/ folder (catalog, lineage, run results) too.

The project's registered folder is the shared "main" checkout: viewers read it, and
scheduled jobs run there.
"""
from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from . import auth, config, connections, git_ops

MAIN = "main"
_locks: dict[str, threading.Lock] = {}


def enabled() -> bool:
    return config.auth_enabled()


def name_for(user: dict[str, Any] | None) -> str:
    """The workspace a user works in: their username for developers and admins, else main."""
    if not enabled() or not user or not user.get("id") or not auth.has_role(user, "developer"):
        return MAIN
    if not auth.dev_mode(user):
        return MAIN  # Development mode off: they see the shared main checkout
    return user["username"]


def read_only_main(user: dict[str, Any] | None) -> bool:
    """True for a developer who switched Development mode off: main, read-only."""
    return enabled() and bool(user and user.get("id")) and auth.has_role(user, "developer") \
        and not auth.dev_mode(user)


# Edits that need Development mode: files, git, builds. Reading, compiling and previewing do not.
_P = "/api/projects/{project_id}"
DEV_MODE_ROUTES = {
    ("PUT", f"{_P}/files/content"), ("DELETE", f"{_P}/files/content"), ("POST", f"{_P}/models"),
    ("POST", f"{_P}/ide/folder"), ("DELETE", f"{_P}/ide/folder"), ("POST", f"{_P}/ide/rename"),
    ("POST", f"{_P}/scaffold"), ("POST", f"{_P}/templates"), ("PUT", f"{_P}/packages"),
    ("POST", f"{_P}/lint/fix"), ("POST", f"{_P}/lint/fix/project"), ("PUT", f"{_P}/lint/config"), ("DELETE", f"{_P}/lint/config"),
    ("POST", f"{_P}/runs"), ("POST", f"{_P}/ingest"), ("DELETE", f"{_P}/ingest/{{name}}"), ("POST", f"{_P}/dataquality/tests"),
    ("POST", f"{_P}/ingest/{{name}}/run"), ("POST", f"{_P}/ingest/{{name}}/test"), ("POST", f"{_P}/ingest/{{name}}/install"), ("POST", f"{_P}/ingest/{{name}}/dbt"),
    ("POST", f"{_P}/workspace/reset"),
    ("POST", f"{_P}/contracts"), ("PUT", f"{_P}/contracts/{{name}}"), ("DELETE", f"{_P}/contracts/{{name}}"),
    *(("POST", f"{_P}/git/{x}") for x in ("switch", "branch", "discard", "commit", "push", "pull", "pull-request", "sync", "continue",
                                                  "abort", "conflict/resolve", "stash", "stash/apply", "discard-all",
                                                  "branch/delete", "workflow-template/install")),
    ("DELETE", f"{_P}/git/stash/{{index}}"),
}


def _paths(project: dict[str, Any], workspace: str) -> tuple[Path, Path, Path]:
    """(main repo root, workspace repo root, workspace dbt project folder)."""
    main_root = git_ops.repo_root(project)
    if not main_root:
        raise git_ops.GitError("not a git repository")
    sub = Path(project["path"]).resolve().relative_to(main_root.resolve())
    ws_root = config.workspaces_dir() / str(project["id"]) / workspace
    return main_root, ws_root, ws_root / sub


def view(project: dict[str, Any], user: dict[str, Any] | None = None, create: bool = True) -> dict[str, Any]:
    """The project as the given user (default: the current user) sees it.

    Returns a copy whose path points at the user's workspace when they have one. Projects
    that are not in a git repository have no workspaces: everyone shares the folder.
    """
    user = user if user is not None else auth.current_user()
    workspace = name_for(user)
    out = {**project, "workspace": MAIN, "main_path": project["path"], "_user": user,
           "dev_mode": auth.dev_mode(user)}
    if read_only_main(user):
        out["read_only"] = True
        out["read_only_reason"] = "dev_mode_off"
    if workspace == MAIN or not Path(project["path"]).exists():
        return out
    try:
        main_root, ws_root, ws_path = _paths(project, workspace)
    except (git_ops.GitError, ValueError):
        return out
    if not ws_root.exists():
        if not create:
            return out
        _create(project, main_root, ws_root)
    # dbt must find the same profiles.yml as the main checkout (it is often untracked)
    if not project.get("profiles_dir"):
        out["profiles_dir"] = str(connections.profiles_dir(project))
    out.update(path=str(ws_path), workspace=workspace)
    return out


def _create(project: dict[str, Any], main_root: Path, ws_root: Path) -> None:
    key = str(ws_root)
    lock = _locks.setdefault(key, threading.Lock())
    with lock:
        if ws_root.exists():
            return
        ws_root.parent.mkdir(parents=True, exist_ok=True)
        tmp = ws_root.with_name(ws_root.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        origin = None
        try:
            origin = git_ops.git(["remote", "get-url", "origin"], main_root).strip()
        except git_ops.GitError:
            pass
        branch = git_ops.git(["rev-parse", "--abbrev-ref", "HEAD"], main_root).strip()
        # a local clone shares objects with the main checkout, so it is fast and small
        git_ops.git(["clone", "--quiet", "--branch", branch, "--", str(main_root), str(tmp)], None, timeout=600)
        if origin:
            git_ops.git(["remote", "set-url", "origin", origin], tmp)
            try:
                git_ops.git(["fetch", "--quiet", "origin"], tmp, network=True, timeout=300)
                git_ops.git(["branch", "--set-upstream-to", f"origin/{branch}", branch], tmp)
            except git_ops.GitError:
                pass  # offline or no access: the workspace still works locally
        # copy untracked local config the project needs to build (never committed)
        sub = Path(project["path"]).resolve().relative_to(main_root.resolve())
        for name in ("profiles.yml", "package-lock.yml"):
            src, dst = Path(project["path"]) / name, tmp / sub / name
            if src.exists() and not dst.exists():
                shutil.copy2(src, dst)
        # start from the main checkout's latest artifacts so the catalog and lineage work at once
        for folder in ("dbt_packages", "target"):
            src, dst = Path(project["path"]) / folder, tmp / sub / folder
            if src.is_dir() and not dst.exists():
                shutil.copytree(src, dst, symlinks=True)
        tmp.rename(ws_root)


def reset(project: dict[str, Any], workspace: str) -> None:
    """Delete a workspace; it is recreated from the main checkout the next time it is opened."""
    if workspace == MAIN:
        raise ValueError("The main checkout cannot be reset here")
    ws_root = config.workspaces_dir() / str(project["id"]) / workspace
    if ws_root.exists():
        shutil.rmtree(ws_root)


def list_for(project: dict[str, Any]) -> list[dict[str, Any]]:
    base = config.workspaces_dir() / str(project["id"])
    out = []
    if base.exists():
        for d in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.endswith(".tmp")):
            try:
                branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=d, capture_output=True,
                                        text=True, timeout=10).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                branch = ""
            out.append({"workspace": d.name, "branch": branch})
    return out


def run_scopes(project: dict) -> list[str] | None:
    """Which workspaces' run results this view shows: an environment's own runs, or the shared main
    checkout's plus the caller's own workspace; None (every run) when workspaces are off."""
    ws = project.get("workspace")
    if str(ws).startswith("env:"):
        return [ws]
    if not enabled():
        return None
    return [MAIN] if ws in (None, MAIN) else [MAIN, ws]
