"""Registering dbt projects from a local folder or a git repository."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from . import artifacts, config, git_ops, runner, store

GIT_URL = re.compile(r"^(https://|git@|ssh://)[\w.@:/~+-]+?(\.git)?/?$")


class ProjectError(ValueError):
    pass


def _find_project_root(path: Path, subdir: str | None) -> Path:
    root = (path / subdir).resolve() if subdir else path
    if subdir and not root.is_relative_to(path.resolve()):
        raise ProjectError("subdirectory must stay inside the repository")
    if (root / "dbt_project.yml").exists():
        return root
    matches = sorted(p.parent for p in root.rglob("dbt_project.yml") if "dbt_packages" not in p.parts)
    if len(matches) == 1:
        return matches[0]
    if matches:
        listed = ", ".join(str(m.relative_to(root)) for m in matches[:5])
        raise ProjectError(f"Found several dbt projects ({listed}); choose one with the subdirectory field")
    raise ProjectError(f"No dbt_project.yml found in {root}")


def _git(args: list[str], cwd: Path | None = None) -> str:
    try:
        res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=300,
                             env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except FileNotFoundError as exc:
        raise ProjectError("git is not installed on the server") from exc
    if res.returncode != 0:
        raise ProjectError(res.stderr.strip() or "git command failed")
    return res.stdout


def register(name: str | None, path: str | None, git_url: str | None, git_branch: str | None,
             subdir: str | None, executable: str, profiles_dir: str | None, target: str | None) -> dict[str, Any]:
    if executable not in runner.SUPPORTED_EXECUTABLES:
        raise ProjectError("executable must be 'dbt' (dbt Core)")
    if git_url:
        if not GIT_URL.match(git_url):
            raise ProjectError("Enter an https:// or SSH git URL")
        slug = re.sub(r"[^\w-]", "-", git_url.rstrip("/").split("/")[-1].removesuffix(".git"))
        dest = config.repos_dir() / slug
        n = 1
        while dest.exists():
            n += 1
            dest = config.repos_dir() / f"{slug}-{n}"
        # --depth alone would fetch only one branch, and then no other branch could be picked for an environment
        clone = ["clone", "--depth", "50", "--no-single-branch"]
        if git_branch:
            clone += ["--branch", git_branch]
        try:
            git_ops.git([*clone, "--", git_url, str(dest)], None, network=True, timeout=600)
        except git_ops.GitError as exc:
            raise ProjectError(str(exc)) from exc
        root = _find_project_root(dest, subdir)
    elif path:
        base = Path(path).expanduser().resolve()
        if not base.is_dir():
            raise ProjectError(f"{base} is not a folder on the server")
        root = _find_project_root(base, subdir)
    else:
        raise ProjectError("Provide a local path or a git URL")

    cfg = artifacts.project_file(str(root))
    return store.create_project(
        name=name or cfg.get("name") or root.name,
        path=str(root),
        git_url=git_url,
        git_branch=git_branch,
        executable=executable,
        profiles_dir=profiles_dir or None,
        target=target or None,
    )


def describe(project: dict[str, Any]) -> dict[str, Any]:
    cfg = artifacts.project_file(project["path"])
    info = {
        **{k: v for k, v in project.items() if not k.startswith("_")},  # never secrets or the user
        "dbt_project": {
            "name": cfg.get("name"),
            "profile": cfg.get("profile"),
            "version": cfg.get("version"),
            "model_paths": cfg.get("model-paths", ["models"]),
            "require_dbt_version": cfg.get("require-dbt-version"),
        },
        "artifacts": artifacts.artifact_status(project),
        "exists": Path(project["path"]).exists(),
        "has_packages": (Path(project["path"]) / "packages.yml").exists()
        or (Path(project["path"]) / "dependencies.yml").exists(),
        "packages_installed": (Path(project["path"]) / "dbt_packages").is_dir()
        and any((Path(project["path"]) / "dbt_packages").iterdir()),
    }
    info["git"] = None
    if Path(project["path"]).exists() and git_ops.repo_root(project):
        try:
            lines = _git(["status", "--porcelain", "--branch"], Path(project["path"])).splitlines()
            info["git"] = {
                "branch": git_ops._branch_line(lines[0])[0],
                "commit": _git(["log", "-1", "--format=%h %s"], Path(project["path"])).strip(),
                "dirty": len(lines) > 1,
            }
        except ProjectError:
            info["git"] = None
    return info


def pull(project: dict[str, Any]) -> str:
    try:
        return git_ops.pull(project)
    except git_ops.GitError as exc:
        raise ProjectError(str(exc)) from exc
