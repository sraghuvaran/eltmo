"""Optional demo project: the retail demo, registered at start-up and built into a PostgreSQL warehouse.

Set ELTMO_DEMO_PROJECT=on and point PGHOST, PGPORT, PGUSER, PGPASSWORD and PGDATABASE at
an empty PostgreSQL database (never the app database). On first start the server copies
examples/retail_demo into <data dir>/demo, makes it a git repository (so developers get their
own workspaces), registers it as "Retail demo" with the `postgres` target, and runs `dbt seed`
and `dbt build` so the catalog, lineage and runs pages have something to show.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
from pathlib import Path

from . import config, elementary, projects, runner, store, workspaces

log = logging.getLogger("eltmo.demo")

NAME = "Retail demo"
SOURCE = Path(__file__).resolve().parents[2] / "examples" / "retail_demo"
IGNORE = shutil.ignore_patterns("target", "target_pg", "logs", "dbt_packages", "*.duckdb", "*.duckdb.wal",
                                "__pycache__")


def enabled() -> bool:
    return (config.env("ELTMO_DEMO_PROJECT") or "").lower() in ("1", "on", "true", "yes")


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", "-c", "user.name=Eltmo", "-c", "user.email=demo@eltmo.local", *args],
                   cwd=cwd, check=True, capture_output=True, timeout=120)


def _install() -> dict | None:
    if any(p["name"] == NAME for p in store.list_projects()):
        return None
    if not SOURCE.is_dir():
        log.warning("Demo project not found at %s", SOURCE)
        return None
    dest = config.data_dir() / "demo" / "retail_demo"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SOURCE, dest, ignore=IGNORE)
        elementary.configure({"path": str(dest)})  # not in the example itself: Elementary does not build on DuckDB
        try:
            _git(["init", "-q", "-b", "main"], dest)
            _git(["add", "-A"], dest)
            _git(["commit", "-q", "-m", "Retail demo project"], dest)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("Could not make the demo a git repository: %s", exc)
    return projects.register(NAME, str(dest), None, None, None, "dbt", None, "postgres")


def _upgrade() -> dict | None:
    """A demo registered before Elementary was added: add it and build once more. None when nothing to do."""
    project = next((p for p in store.list_projects() if p["name"] == NAME), None)
    if not project or not Path(project["path"]).is_dir():
        return None
    marker = Path(project["path"]) / "packages.yml"
    if marker.exists() and "elementary" in marker.read_text():
        return None
    try:
        changed = elementary.configure(project)
        _git(["add", "-A"], Path(project["path"]))
        _git(["commit", "-q", "-m", "Add Elementary"], Path(project["path"]))
    except Exception:  # noqa: BLE001
        log.exception("Could not add Elementary to the demo project")
        return None
    log.info("Added Elementary to the demo project (%s)", ", ".join(changed))
    return project


async def _build(project: dict) -> None:
    view = {**project, "workspace": workspaces.MAIN, "main_path": project["path"]}
    steps = [("seed", ""), ("build", "")]
    if (Path(project["path"]) / "packages.yml").exists():
        # deps and the Elementary models first, so the build's test results and run history are recorded
        steps = [("deps", ""), ("seed", ""), ("run", "elementary"), ("build", "")]
    for command, select in steps:
        run_id = await runner.start(view, command, refresh_catalog=command == "build", select=select, source="demo")
        status = await runner.wait(run_id)
        log.info("Demo %s finished: %s", command, status)
        if status != "success":
            return


async def bootstrap() -> None:
    """Register and build the demo project once, if ELTMO_DEMO_PROJECT is on."""
    if not enabled():
        return
    try:
        project = await asyncio.to_thread(_install)
    except Exception:  # never stop the server for the demo
        log.exception("Could not register the demo project")
        return
    if not project:
        project = await asyncio.to_thread(_upgrade)
    if project:
        log.info("Building the demo project #%s", project["id"])
        asyncio.create_task(_build(project))
