"""Lineage of a job: which models its dbt steps will run, and how each one did.

A job's steps hold dbt selectors (`build --select tag:daily+`). To show what a job covers we ask dbt
itself to resolve them (`dbt ls`, so every selector method and graph operator works the way it will at
run time), join the answer with the manifest's edges, and lay the results of a job run over it:
finished steps from the stored per-model results, a step still running from its log.
"""
from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from . import artifacts, dbtver, environments, git_ops, runner, store, varsets, workspaces

MAX_NODES = 600
MODEL_TYPES = ("model", "seed", "snapshot")
# the resource types each command works on
TYPES_OF = {"build": MODEL_TYPES, "run": ("model",), "seed": ("seed",), "snapshot": ("snapshot",),
            "test": ("test",), "compile": ("model",)}
DONE = {"success", "pass"}
BAD = {"error", "fail", "failed"}

_cache: dict[tuple, tuple[float, list[dict[str, Any]]]] = {}
_lock = threading.Lock()
_inflight: dict[tuple, asyncio.Future] = {}  # one `dbt ls` per distinct plan, however many requests ask
_gate: asyncio.Semaphore | None = None       # and at most two of them at once: a parse is CPU heavy
LS_TIMEOUT = 90


class PlanError(Exception):
    pass


def plan_steps(job: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    """The job's steps that select dbt resources, with their position in the job."""
    return [(i, st) for i, st in enumerate(job.get("steps") or []) if st.get("command") in TYPES_OF]


def view_for(job: dict[str, Any], env: dict[str, Any] | None) -> dict[str, Any] | None:
    """The folder the job's steps would run in, without creating one."""
    project = store.get_project(job["project_id"])
    if not project:
        return None
    if env:
        view = environments.deploy_view(project, env, create=False)
        return view if Path(view["path"]).exists() else None
    return workspaces.view(project, user={}, create=False)


def _head(path: str) -> str:
    try:
        return git_ops.git(["rev-parse", "HEAD"], path).strip()
    except Exception:  # noqa: BLE001 - not in git: the manifest time alone decides
        return ""


async def _ls(project: dict[str, Any], step: dict[str, Any], state: str | None, target: str | None) -> list[str]:
    """`dbt ls` for one step: the unique ids it would run."""
    exe = dbtver.executable(project) or runner.find_executable(project.get("executable") or "dbt")
    if not exe:
        raise PlanError("Could not find the dbt executable on the server")
    cmd = step["command"]
    args = runner.build_args(project, "ls", select=step.get("select", ""), exclude=step.get("exclude", ""),
                             state=state, target=target,
                             extra_vars=varsets.merge_dbt_vars(project.get("_dbt_vars"), None, step.get("vars")) or "")
    tmp = tempfile.mkdtemp(prefix="dk-plan-")  # dbt writes its parse cache and logs here, not into the checkout
    try:
        try:  # start from the checkout's parse cache: dbt re-reads only what changed, a few seconds instead of a full parse
            pp = artifacts.target_dir(project) / "partial_parse.msgpack"
            if pp.exists():
                shutil.copy2(pp, Path(tmp) / "partial_parse.msgpack")
        except OSError:
            pass
        args += ["--resource-type", *TYPES_OF[cmd], "--output", "json", "--output-keys", "unique_id",
                 "--quiet", "--target-path", tmp, "--log-path", tmp]
        proc = await asyncio.create_subprocess_exec(
            exe, *args, cwd=project["path"], env=runner.dbt_env(project, None),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), LS_TIMEOUT)
        except asyncio.TimeoutError as exc:
            proc.kill()
            raise PlanError(f"dbt took longer than {LS_TIMEOUT} seconds to work out the selection. Try again in a "
                            "moment (the server may be busy running jobs)") from exc
        text = out.decode(errors="replace")
        if proc.returncode:
            lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("{")]
            raise PlanError("dbt could not resolve the selection: " + " ".join(lines[-3:])[:400])
        uids = []
        for ln in text.splitlines():
            m = re.search(r'"unique_id":\s*"([^"]+)"', ln)
            if m:
                uids.append(m.group(1))
        return uids
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def resolve(job: dict[str, Any], project: dict[str, Any], env: dict[str, Any] | None) -> list[dict[str, Any]]:
    target = None if env else job.get("target")
    """For each planned step: {index, command, select, uids}."""
    steps = plan_steps(job)
    state = None
    if env and any(st.get("changed_only") for _, st in steps):
        from . import jobs
        sdir = environments.state_dir(env)
        if (sdir / "manifest.json").exists():
            state = str(sdir)
            steps = [(i, {**st, "select": jobs.changed_select(st.get("select", ""))} if st.get("changed_only") else st)
                     for i, st in steps]
    mf = artifacts.target_dir(project) / "manifest.json"
    stamp = mf.stat().st_mtime if mf.exists() else 0.0
    if env:  # an environment's checkout only changes when its branch moves; runs rewrite the manifest all the time
        stamp = 0.0
    key = (project["path"], _head(project["path"]), stamp, state, target,
           tuple((i, st["command"], st.get("select", ""), st.get("exclude", ""), st.get("vars", "")) for i, st in steps))
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    fut = _inflight.get(key)
    if fut is None:  # first asker does the work; the page polling every few seconds just waits on it
        fut = asyncio.ensure_future(_plan(key, steps, project, state, target))
        _inflight[key] = fut
        fut.add_done_callback(lambda f, k=key: (_inflight.pop(k, None), (f.cancelled() or f.exception())))
    return await asyncio.shield(fut)


async def _plan(key: tuple, steps: list[tuple[int, dict[str, Any]]], project: dict[str, Any],
                state: str | None, target: str | None) -> list[dict[str, Any]]:
    global _gate
    if _gate is None:
        _gate = asyncio.Semaphore(2)
    out = []
    async with _gate:
        done: dict[tuple, list[str]] = {}  # steps with the same selector (build, then test) share one answer
        for i, st in steps:
            sel = (TYPES_OF[st["command"]], st.get("select", ""), st.get("exclude", ""),
                   st.get("vars", ""), bool(st.get("changed_only")))
            if sel not in done:
                done[sel] = await _ls(project, st, state if st.get("changed_only") else None, target)
            out.append({"index": i, "command": st["command"], "select": st.get("select", ""),
                        "exclude": st.get("exclude", ""), "uids": done[sel]})
    with _lock:
        if len(_cache) > 200:
            _cache.clear()
        _cache[key] = (time.time(), out)
    return out


# ---- results ------------------------------------------------------------------------------

_LIVE = re.compile(r"\d+ of \d+ (START|OK|ERROR|SKIP|WARN)\b.*?\b(?:model|seed file|snapshot)\s+(\S+?)\s+\.{2,}", re.I)


def _live_results(run_id: int, by_alias: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Per-model states of a step that is still running, read from its log."""
    out: dict[str, dict[str, Any]] = {}
    _, text, _ = store.run_log_chunk(run_id, 0)
    for line in text.splitlines():
        m = _LIVE.search(line)
        if not m:
            continue
        uid = by_alias.get(m.group(2).rsplit(".", 1)[-1])
        if not uid:
            continue
        word = m.group(1).upper()
        out[uid] = {"status": {"START": "running", "OK": "success", "WARN": "success", "ERROR": "error",
                               "SKIP": "skipped"}[word]}
    return out


def _results(jr: dict[str, Any], m: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, int]]]:
    """(per model-like node: status, seconds, rows), (per node: test counts) for one job run."""
    nodes = m.get("nodes") or {}
    by_alias: dict[str, str] = {}
    for uid, n in nodes.items():
        if n.get("resource_type") in MODEL_TYPES:
            by_alias.setdefault((n.get("alias") or n.get("name")), uid)
    res: dict[str, dict[str, Any]] = {}
    tests: dict[str, dict[str, int]] = {}
    for step_run in sorted(jr.get("steps") or [], key=lambda s: s["id"]):  # later tries win
        if step_run["status"] in ("running", "queued"):
            res.update(_live_results(step_run["id"], by_alias))
            continue
        with store.connect() as conn:
            rows = store._rows(conn.execute(  # noqa: SLF001
                "SELECT unique_id, resource_type, status, execution_time, rows_affected, message FROM run_nodes "
                "WHERE run_id = ?", (step_run["id"],)))
        for r in rows:
            uid = r["unique_id"]
            if r["resource_type"] == "test" or uid.startswith("test."):
                for parent in ((nodes.get(uid) or {}).get("depends_on") or {}).get("nodes") or []:
                    t = tests.setdefault(parent, {"pass": 0, "fail": 0, "warn": 0})
                    t["fail" if r["status"] in BAD else "warn" if r["status"] == "warn" else "pass"] += 1
            elif uid in nodes:
                res[uid] = {"status": "success" if r["status"] in DONE else r["status"],
                            "seconds": r["execution_time"], "rows": r["rows_affected"],
                            "message": r["message"], "run_id": step_run["id"]}
    return res, tests


def build(job: dict[str, Any], project: dict[str, Any], plan: list[dict[str, Any]],
          jr: dict[str, Any] | None) -> dict[str, Any]:
    m = artifacts.manifest(project)
    if not m:
        return {"ready": False, "message": "No manifest yet: run a job or `dbt parse` in this environment first, "
                                           "then this graph can show what the job covers."}
    nodes = m.get("nodes") or {}
    res, tests = _results(jr, m) if jr else ({}, {})
    finished = bool(jr) and jr["status"] not in ("queued", "running", "awaiting_approval")
    chosen: dict[str, dict[str, Any]] = {}
    for step in plan:
        for uid in step["uids"]:
            if step["command"] == "test":  # a test step covers the models its tests guard
                for p in ((nodes.get(uid) or {}).get("depends_on") or {}).get("nodes") or []:
                    if p in nodes and nodes[p].get("resource_type") in MODEL_TYPES:
                        chosen.setdefault(p, {"steps": []})["steps"].append(step["index"])
            elif uid in nodes:
                chosen.setdefault(uid, {"steps": []})["steps"].append(step["index"])
    total = len(chosen)
    out_nodes = []
    for uid in sorted(chosen)[:MAX_NODES]:
        n = nodes[uid]
        r = res.get(uid)
        t = tests.get(uid)
        if r:
            status = r["status"]
        elif jr is None:
            status = "planned"
        else:
            status = "not_run" if finished else "waiting"
        out_nodes.append({
            "unique_id": uid, "name": n.get("name"), "resource_type": n.get("resource_type"),
            "materialized": (n.get("config") or {}).get("materialized"), "tags": n.get("tags") or [],
            "steps": sorted(set(chosen[uid]["steps"])), "status": status,
            "seconds": (r or {}).get("seconds"), "rows": (r or {}).get("rows"), "message": (r or {}).get("message"),
            "run_id": (r or {}).get("run_id"), "tests": t})
    shown = {n["unique_id"] for n in out_nodes}
    edges = []
    for uid in shown:
        for p in ((nodes[uid].get("depends_on") or {}).get("nodes") or []):
            if p in shown:
                edges.append({"source": p, "target": uid})
    counts: dict[str, int] = {}
    for n in out_nodes:
        counts[n["status"]] = counts.get(n["status"], 0) + 1
    return {"ready": True, "nodes": out_nodes, "edges": edges, "total": total, "truncated": total > len(out_nodes),
            "counts": counts,
            "steps": [{"index": s["index"], "command": s["command"], "select": s["select"], "exclude": s["exclude"],
                       "count": len(s["uids"])} for s in plan]}
