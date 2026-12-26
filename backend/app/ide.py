"""Interactive dbt for the IDE: compile and preview SQL (saved or not), autocomplete data,
and file operations.

Compile and preview call the dbt CLI (`dbt compile --inline`, `dbt show --inline`) with JSON
logs, so Jinja, macros, refs and sources resolve exactly as in a real run. They share the per-folder lock with regular runs, so two dbt processes
never write the same target/ folder at once.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from . import artifacts, connections, files, runner, varsets

ANSI = re.compile(r"\x1b\[[0-9;]*m")
MAX_SQL = 200_000


class IdeError(ValueError):
    pass


def _base_args(project: dict[str, Any], target: str | None) -> list[str]:
    args = ["--log-format", "json", "--profiles-dir", str(connections.profiles_dir(project))]
    try:
        tgt = connections.pick_target(project, target)
    except connections.ConnectionError_ as exc:
        raise IdeError(str(exc)) from exc
    if tgt:
        args += ["--target", tgt]
    merged = varsets.merge_dbt_vars(project.get("_dbt_vars"), project.get("_user_dbt_vars"))
    if merged:
        args += ["--vars", merged]
    return args


async def _dbt_json(project: dict[str, Any], args: list[str], user: dict[str, Any] | None,
                    timeout: float = 180) -> tuple[list[dict[str, Any]], int | None]:
    """Run dbt with JSON logs and return its events and exit code."""
    from . import dbtver
    exe = dbtver.executable(project) or runner.find_executable(project.get("executable") or "dbt")
    if not exe:
        raise IdeError(f"Could not find the '{project.get('executable') or 'dbt'}' executable on the server")
    key = str(Path(project["path"]).resolve())
    deadline = time.monotonic() + 120
    while key in runner._busy:
        if time.monotonic() > deadline:
            raise IdeError(f"Run #{runner._busy[key]} is still using this workspace; try again when it finishes")
        await asyncio.sleep(0.5)
    runner._busy[key] = -1
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, *args, cwd=project["path"], env=runner.dbt_env(project, user),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError as exc:
            proc.kill()
            raise IdeError(f"dbt took longer than {int(timeout)} seconds") from exc
    finally:
        runner._busy.pop(key, None)
    env = runner.dbt_env(project, user)
    text = varsets.scrubber(runner.secret_values(project, env))(out.decode(errors="replace"))
    events = []
    for line in text.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            if line.strip():
                events.append({"info": {"name": "Raw", "level": "info", "msg": line}, "data": {}})
    return events, proc.returncode


def _errors(events: list[dict[str, Any]]) -> list[str]:
    msgs: list[str] = []
    for e in events:
        info = e.get("info", {})
        if info.get("level") == "error" and info.get("msg"):
            msg = ANSI.sub("", info["msg"]).strip()
            msg = re.sub(r"^\[?ERROR\]?:?\s*", "", msg)
            msg = msg.removeprefix("Encountered an error:").strip()
            if msg and msg not in msgs:
                msgs.append(msg)
    return msgs or ["dbt failed without an error message; see the server log"]


def _check_sql(sql: str) -> str:
    if not sql.strip():
        raise IdeError("There is no SQL to run")
    if len(sql) > MAX_SQL:
        raise IdeError("That SQL is too long to run from the editor")
    return sql


async def compile_sql(project: dict[str, Any], sql: str, user: dict[str, Any] | None,
                      target: str | None = None) -> dict[str, Any]:
    started = time.monotonic()
    events, code = await _dbt_json(
        project, ["compile", "--inline", _check_sql(sql), *_base_args(project, target)], user)
    for e in events:
        if e["info"].get("name") == "CompiledNode":
            return {"compiled": e["data"].get("compiled", ""), "elapsed": round(time.monotonic() - started, 2)}
    raise IdeError("\n\n".join(_errors(events)))


async def preview_sql(project: dict[str, Any], sql: str, user: dict[str, Any] | None, limit: int = 500,
                      target: str | None = None) -> dict[str, Any]:
    started = time.monotonic()
    limit = max(1, min(int(limit), 5000))
    args = ["show", "--inline", _check_sql(sql), "--limit", str(limit), "--output", "json",
            *_base_args(project, target)]
    events, code = await _dbt_json(project, args, user)
    compiled = None
    for e in events:
        if e["info"].get("name") == "CompiledNode":
            compiled = e["data"].get("compiled")
        if e["info"].get("name") == "ShowNode":
            raw = e["data"].get("preview") or "[]"
            rows = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(rows, dict):  # some versions wrap rows as {"show": [...]}
                rows = next(iter(rows.values()), [])
            columns = list(rows[0].keys()) if rows else []
            return {"columns": columns, "rows": [[r.get(c) for c in columns] for r in rows],
                    "row_count": len(rows), "limit": limit, "truncated": len(rows) >= limit,
                    "compiled": compiled, "elapsed": round(time.monotonic() - started, 2)}
    raise IdeError("\n\n".join(_errors(events)))


# ---- autocomplete ---------------------------------------------------------------------

JINJA = ["ref", "source", "config", "var", "env_var", "this", "is_incremental", "target", "adapter", "log",
         "run_query", "return", "statement", "dbt_utils", "exceptions", "modules", "doc", "graph"]
CONFIG_KEYS = ["materialized", "schema", "alias", "tags", "unique_key", "incremental_strategy",
               "on_schema_change", "pre_hook", "post_hook", "enabled", "contract", "access", "group",
               "persist_docs", "full_refresh", "meta", "docs", "grants", "indexes", "database"]


def completions(project: dict[str, Any]) -> dict[str, Any]:
    m = artifacts.manifest(project)
    if not m:
        return {"models": [], "sources": [], "macros": [], "jinja": JINJA, "config": CONFIG_KEYS, "ready": False}
    cat = artifacts.catalog(project) or {}
    cat_nodes = {**(cat.get("nodes") or {}), **(cat.get("sources") or {})}
    root = (m.get("metadata") or {}).get("project_name")

    def cols(uid: str, node: dict[str, Any]) -> list[dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for c in (cat_nodes.get(uid, {}).get("columns") or {}).values():
            out[c["name"].lower()] = {"name": c["name"], "type": c.get("type") or ""}
        for name, c in (node.get("columns") or {}).items():
            entry = out.setdefault(name.lower(), {"name": c.get("name") or name, "type": c.get("data_type") or ""})
            if c.get("description"):
                entry["description"] = c["description"][:200]
        return list(out.values())

    models, sources = [], []
    for uid, n in artifacts.all_nodes(m).items():
        rt = n.get("resource_type")
        if rt in ("model", "seed", "snapshot"):
            models.append({"name": n["name"], "type": rt, "package": n.get("package_name"),
                           "description": (n.get("description") or "")[:200], "columns": cols(uid, n),
                           "path": n.get("original_file_path")})
        elif rt == "source":
            sources.append({"source": n["source_name"], "name": n["name"],
                            "description": (n.get("description") or "")[:200], "columns": cols(uid, n)})
    macros = []
    for macro in (m.get("macros") or {}).values():
        pkg = macro.get("package_name")
        name = macro.get("name", "")
        if name.startswith("_") or name.startswith("test_") or name.startswith("materialization_"):
            continue
        if pkg == "dbt" or pkg.startswith("dbt_") and pkg not in ("dbt_utils", "dbt_expectations", "dbt_date"):
            continue  # adapter internals
        if "__" in name and pkg != root:
            continue  # adapter dispatch implementations like default__
        args = [a.get("name") for a in macro.get("arguments") or [] if a.get("name")]
        if not args:
            sig = re.search(r"macro\s+" + re.escape(name) + r"\s*\(([^)]*)\)", macro.get("macro_sql") or "")
            if sig:
                args = [a.split("=")[0].strip() for a in sig.group(1).split(",") if a.strip()]
        macros.append({"name": name if pkg == root else f"{pkg}.{name}", "package": pkg, "args": args,
                       "description": (macro.get("description") or "")[:200]})
    return {"models": sorted(models, key=lambda x: x["name"]),
            "sources": sorted(sources, key=lambda x: (x["source"], x["name"])),
            "macros": sorted(macros, key=lambda x: (x["package"] != root, x["name"])),
            "jinja": JINJA, "config": CONFIG_KEYS, "ready": True}


def model_for_file(project: dict[str, Any], rel: str) -> dict[str, Any] | None:
    """The dbt node defined by a file, for the IDE's side panel."""
    m = artifacts.manifest(project)
    if not m:
        return None
    for uid, n in artifacts.all_nodes(m).items():
        if n.get("original_file_path") == rel and n.get("resource_type") in (
                "model", "seed", "snapshot", "test", "analysis", "unit_test"):
            return {"unique_id": uid, "name": n["name"], "resource_type": n["resource_type"],
                    "materialized": (n.get("config") or {}).get("materialized"),
                    "description": n.get("description") or "",
                    "parents": (n.get("depends_on") or {}).get("nodes", []),
                    "children": [c for c in (m.get("child_map") or {}).get(uid, [])]}
    return None


# ---- file operations ------------------------------------------------------------------------

def create_folder(project: dict[str, Any], rel: str) -> None:
    path = files.safe_path(project, rel)
    if path.exists():
        raise IdeError(f"{rel} already exists")
    path.mkdir(parents=True)


def rename(project: dict[str, Any], src: str, dest: str) -> None:
    a, b = files.safe_path(project, src), files.safe_path(project, dest)
    if not a.exists():
        raise IdeError(f"{src} does not exist")
    if b.exists():
        raise IdeError(f"{dest} already exists")
    if a.is_file() and b.suffix not in files.EDITABLE_SUFFIXES:
        raise IdeError(f"Files must end in one of {', '.join(sorted(files.EDITABLE_SUFFIXES))}")
    if a == files.safe_path(project, "."):
        raise IdeError("The project folder cannot be renamed")
    b.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(a), str(b))


def delete_folder(project: dict[str, Any], rel: str) -> None:
    path = files.safe_path(project, rel)
    if path == files.safe_path(project, ".") or not path.is_dir():
        raise IdeError("Not a folder in this project")
    if any(path.iterdir()):
        raise IdeError("Only empty folders can be deleted; delete or move the files first")
    path.rmdir()


def tree(project: dict[str, Any]) -> list[dict[str, Any]]:
    """Files and folders for the IDE's file tree (folders listed so empty ones show too)."""
    found, folders = files.walk(project)
    out = [{**f, "dir": False} for f in found] + [{"path": p, "dir": True} for p in folders]
    return sorted(out, key=lambda x: x["path"])


def search(project: dict[str, Any], text: str, limit: int = 200) -> list[dict[str, Any]]:
    """Find text in the project's files (case-insensitive)."""
    if len(text) < 2:
        return []
    needle = text.lower()
    out = []
    for f in files.tree(project):
        try:
            lines = files.read(project, f["path"]).splitlines()
        except (files.FileError, UnicodeDecodeError):
            continue
        for i, line in enumerate(lines, 1):
            if needle in line.lower():
                out.append({"path": f["path"], "line": i, "text": line.strip()[:200]})
                if len(out) >= limit:
                    return out
    return out
