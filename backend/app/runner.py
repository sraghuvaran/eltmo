"""Run dbt Core commands and stream their output.

Each run is stored in SQLite with its full log. When the command writes a
run_results.json, the per-node results are saved too, which feeds the run
history and observability pages.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import socket
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from . import artifacts, config, connections, dbtver, git_ops, limits, store, telemetry, varsets, vault, version
from . import pools as pool_rules

COMMANDS = {
    "build": ["build"], "run": ["run"], "test": ["test"], "compile": ["compile"], "seed": ["seed"],
    "snapshot": ["snapshot"], "deps": ["deps"], "debug": ["debug"], "parse": ["parse"],
    "docs generate": ["docs", "generate"], "source freshness": ["source", "freshness"], "ls": ["ls"],
    "clean": ["clean"], "retry": ["retry"], "clone": ["clone"], "run-operation": ["run-operation"],
    "show": ["show"],
}
SELECTABLE = {"build", "run", "test", "compile", "seed", "snapshot", "ls", "docs generate", "source freshness",
              "clone", "show"}
WRITES_RESULTS = {"build", "run", "test", "seed", "snapshot", "compile", "source freshness", "retry", "clone"}
EMPTY_OK = {"build", "run"}
THREADED = {"build", "run", "test", "seed", "snapshot", "compile", "clone", "retry", "docs generate",
            "source freshness"}
MACRO_OK = re.compile(r"^[A-Za-z_][\w]*(\.[A-Za-z_][\w]*)?$")
STATE_NEEDS = {"clone"}
WARMS_LINEAGE = {"build", "run", "compile", "docs generate", "snapshot"}  # seeds, tests, deps... do not change lineage
ANSI = re.compile(r"\x1b\[[0-9;]*m")
SELECTOR_OK = re.compile(r"^[\w.,:+*@/ \-=]*$")


class _Live:
    """In-memory fan-out of a running command's output to any number of listeners."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.done = False
        self.cond = asyncio.Condition()

    async def push(self, line: str | None) -> None:
        async with self.cond:
            if line is None:
                self.done = True
            else:
                self.lines.append(line)
            self.cond.notify_all()


_live: dict[int, _Live] = {}
_procs: dict[int, asyncio.subprocess.Process] = {}


# dbt Fusion (`dbtf`) support was removed for now; see docs/runners.md ("Planned: dbt Fusion").
# To bring it back, add "dbtf" here and restore the removal commit (git revert).
SUPPORTED_EXECUTABLES = ("dbt",)


def find_executable(name: str) -> str | None:
    candidates = [name]
    for c in candidates:
        found = shutil.which(c) or shutil.which(c, path=str(Path(sys.executable).parent))
        if found:
            return found
    return None


def available_executables() -> dict[str, str | None]:
    return {name: find_executable(name) for name in SUPPORTED_EXECUTABLES}


def build_args(project: dict[str, Any], command: str, select: str = "", exclude: str = "",
               full_refresh: bool = False, target: str | None = None, extra_vars: str = "",
               selector: str = "", empty: bool = False, threads: int | None = None, fail_fast: bool = False,
               macro: str = "", macro_args: str = "", state: str | None = None,
               limit: int | None = None, inline: str = "") -> list[str]:
    if command not in COMMANDS:
        raise ValueError(f"Unknown command {command!r}")
    for label, value in (("select", select), ("exclude", exclude), ("selector", selector)):
        if value and not SELECTOR_OK.match(value):
            raise ValueError(f"Invalid characters in {label}")
        # a word starting with "-" would be read by dbt as another option (--project-dir, --target...)
        if value and any(word.startswith("-") for word in value.split()):
            raise ValueError(f"Invalid {label}: a word may not start with '-'")
    args = list(COMMANDS[command])
    if command == "run-operation":
        if not MACRO_OK.match(macro or ""):
            raise ValueError("Give the name of the macro to run, e.g. grant_select")
        args.append(macro)
        if macro_args:
            args += ["--args", macro_args]
    if command in SELECTABLE:
        if selector:
            args += ["--selector", selector.strip()]
        if select:
            args += ["--select", *select.split()]
        if exclude:
            args += ["--exclude", *exclude.split()]
    if command == "show":
        if inline:
            if len(inline) > 20000:
                raise ValueError("That SQL is too long")
            args += ["--inline", inline]
        if limit:
            args += ["--limit", str(max(1, min(int(limit), 5000)))]
    if full_refresh and command in {"build", "run", "seed", "clone"}:
        args.append("--full-refresh")
    if empty and command in EMPTY_OK:
        args.append("--empty")
    if fail_fast and command in {"build", "run", "test", "seed", "snapshot", "retry"}:
        args.append("--fail-fast")
    if threads and command in THREADED:
        args += ["--threads", str(max(1, min(int(threads), 64)))]
    if state and command in SELECTABLE:
        args += ["--state", state]
    elif command in STATE_NEEDS:
        raise ValueError("dbt clone needs production artifacts to clone from; run a job first")
    try:
        tgt = connections.pick_target(project, target)
    except connections.ConnectionError_ as exc:
        raise ValueError(str(exc)) from exc
    if tgt and command not in {"deps", "clean"}:
        args += ["--target", tgt]
    if extra_vars and command not in {"deps", "clean"}:
        args += ["--vars", extra_vars]
    args += ["--profiles-dir", str(connections.profiles_dir(project))]
    return args


# ELTMO_* settings that are credentials of the app itself: dbt code (macros, hooks, inline SQL) can
# read its environment, so they never reach it.
APP_SECRETS = ("SECRET_KEY", "DATABASE_URL", "GITHUB_CLIENT_SECRET", "OIDC_CLIENT_SECRET", "ADMIN_PASSWORD",
               "ADMIN_USER", "METRICS_TOKEN", "SMTP_PASSWORD", "VAULT_TOKEN", "VAULT_SECRET_ID", "VAULT_ROLE_ID",
               "BACKUP_UPLOAD_COMMAND", "BACKUP_VERIFY_URL")


def without_app_secrets(env: Mapping[str, str]) -> dict[str, str]:
    """`env` without what only the app itself may know. For everything a developer's files can read."""
    # the second group is the platform's own app-database URL and tokens; warehouse access uses PG*/profile variables
    hidden = {name for secret in APP_SECRETS for name in config.names("ELTMO_" + secret)}
    hidden |= {"DATABASE_URL", "RAILWAY_TOKEN", "RAILWAY_API_TOKEN", "VAULT_TOKEN", "VAULT_SECRET_ID"}
    return {k: v for k, v in env.items() if k not in hidden}


def dbt_env(project: dict[str, Any], user: dict[str, Any] | None) -> dict[str, str]:
    """The environment dbt runs with: no colours or tracking, workspace info, no app secrets."""
    env = {**os.environ, "DBT_USE_COLORS": "false", "NO_COLOR": "1", "DO_NOT_TRACK": "1",
           "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
           # profiles can use these, e.g. schema: "dbt_{{ env_var('ELTMO_WORKSPACE') }}"
           # (under every name the app has had, because profiles in customers' repositories use them)
           **{n: project.get("workspace") or "main" for n in config.names("ELTMO_WORKSPACE")},
           **{n: (user or {}).get("username") or "local" for n in config.names("ELTMO_USER")},
           # the environment's variables and secrets, and a developer's own credentials
           **connections.env_vars(project)}
    return without_app_secrets(env)


def secret_values(project: dict[str, Any], env: dict[str, str]) -> list[str]:
    """Values to hide in a run's output: variables marked secret, stored project secrets and the
    developer's own password."""
    names = set(project.get("_secret_env") or [])
    names |= {n for n in env if n.startswith((*config.names("ELTMO_SECRET_"), *config.names("ELTMO_DEV_"),
                                                *config.names("ELTMO_ENVCRED_"), "DBT_ENV_SECRET_"))}
    return [env[n] for n in names if env.get(n)]


_tasks: dict[int, asyncio.Task] = {}
FINAL = {"success", "error", "cancelled"}


# ---- where runs execute ----------------------------------------------------------------------------
# Every run goes through the run queue (a table in the app database). The web app has an
# embedded runner that serves the "default" pool (ELTMO_RUNNER_POOLS), and runs those in
# this process straight away. Runs for other pools wait for a separate runner process
# (`python -m app.worker --pools prod`), e.g. one inside a production network.

def instance_name() -> str:
    return config.env("ELTMO_INSTANCE_NAME") or f"{socket.gethostname()}:{os.getpid()}"


def embedded_pools() -> list[str]:
    if (config.env("ELTMO_EMBEDDED_RUNNER", "on") or "on").lower() in ("off", "false", "0", "no"):
        return []
    return [p.strip() for p in (config.env("ELTMO_RUNNER_POOLS", "default") or "default").split(",") if p.strip()]


_self_runner: dict[str, int] = {}


def self_runner_id() -> int:
    """This process's runner row (registered on first use)."""
    name = instance_name()
    if name not in _self_runner:
        row = store.upsert_runner(name, kind="embedded", pools=embedded_pools(), host=socket.gethostname(),
                                  capacity=int(config.env("ELTMO_MAX_CONCURRENT_RUNS", "4") or 4),
                                  started_at=store.now(), version=version.VERSION)
        _self_runner[name] = row["id"]
    return _self_runner[name]


def _dispatch(project: dict[str, Any], pool: str, target: str | None = None) -> bool:
    """Check the pool rules (before a run record exists). True when the run goes to a separate runner."""
    pool_rules.check_dispatch(project, pool, embedded_pools())
    return pool not in embedded_pools()


def _portable_for_pool(project: dict[str, Any], target: str | None) -> dict[str, Any]:
    """The project as a separate runner gets it: only the secrets of the run's own target."""
    view = _portable(project)
    view["_secrets"] = connections.secrets_for_target(project, target)
    return view


def _portable(project: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(project, default=str))


_busy: dict[str, int] = {}  # project folder -> run id: one dbt process per folder at a time
_slots: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None


def _semaphore() -> asyncio.Semaphore:
    """Limits how many dbt processes run at once (ELTMO_MAX_CONCURRENT_RUNS, default 4)."""
    global _slots
    loop = asyncio.get_running_loop()
    if _slots is None or _slots[0] is not loop:
        _slots = (loop, asyncio.Semaphore(int(config.env("ELTMO_MAX_CONCURRENT_RUNS", "4") or 4)))
    return _slots[1]


def busy(path: str) -> int | None:
    return _busy.get(str(Path(path).resolve()))


def _check_free(key: str, job_run_id: int | None) -> None:
    """One run a person started per workspace. Jobs queue instead, and a preview or a compile (ide.py marks it -1) is
    over in seconds, so a run waits for it too."""
    running = _busy.get(key, -1)
    if running != -1 and job_run_id is None:
        raise ValueError(f"Run #{running} is still running in this workspace; wait for it or cancel it")


async def start(project: dict[str, Any], command: str, refresh_catalog: bool = False,
                user: dict[str, Any] | None = None, source: str = "app", job_run_id: int | None = None,
                **kwargs: Any) -> int:
    exe_name = project.get("executable") or "dbt"
    limits.check_run(project, user, command, job=job_run_id is not None)
    exe = find_executable(exe_name)
    # dbt vars layer key by key: the environment's, then the developer's own, then this run's
    kwargs["extra_vars"] = varsets.merge_dbt_vars(
        project.get("_dbt_vars"), project.get("_user_dbt_vars"), kwargs.get("extra_vars")) or ""
    if not kwargs.get("threads") and project.get("_threads"):
        kwargs["threads"] = project["_threads"]
    if command == "clone" and not kwargs.get("state") and project.get("_compare_state"):
        kwargs["state"] = project["_compare_state"]
    args = build_args(project, command, **kwargs)
    pool = project.get("_runner_pool") or pool_rules.default_pool()
    remote = _dispatch(project, pool)
    key = str(Path(project["path"]).resolve())
    _check_free(key, job_run_id)
    display = " ".join(shlex.quote(a) for a in [exe_name, *args[: args.index("--profiles-dir")]])  # quoted so it can be run again as typed
    branch = None
    try:
        branch = git_ops.git(["rev-parse", "--abbrev-ref", "HEAD"], project["path"]).strip()
    except git_ops.GitError:
        pass
    run_id = store.create_run(project["id"], display, source=source, user=user,
                              workspace=project.get("workspace") or "main", job_run_id=job_run_id,
                              git_branch=branch)
    _tasks.pop(run_id, None)  # never confuse this run with an older one of the same id
    _live.pop(run_id, None)
    if remote:
        payload = {"project": _portable_for_pool(project, kwargs.get("target")), "exe_name": exe_name, "args": args, "command": command,
                   "refresh_catalog": refresh_catalog, "key": key,
                   "user": {k: (user or {}).get(k) for k in ("id", "username", "name")} if user else None}
        store.set_run_status(run_id, "queued")
        store.enqueue_run(run_id, pool, vault.encrypt_for_pool(pool, json.dumps(payload)))
        store.append_log(run_id, f"Queued for a runner in the '{pool}' pool.\n")
        return run_id
    store.enqueue_run(run_id, pool, None, status="claimed", runner_id=self_runner_id())
    live = _live[run_id] = _Live()
    if not exe:
        store.update_queue(run_id, status="done")
        await live.push(f"Could not find the '{exe_name}' executable on PATH.\n")
        store.append_log(run_id, f"Could not find the '{exe_name}' executable on PATH.\n")
        store.finish_run(run_id, "error", None, 0)
        await live.push(None)
        return run_id
    _tasks[run_id] = asyncio.create_task(_execute(project, run_id, [exe, *args], command, refresh_catalog, key, user))
    return run_id


async def start_process(project: dict[str, Any], display: str, cmd: list[str], *, kind: str, cwd: str | None = None,
                        extra_env: dict[str, str] | None = None, user: dict[str, Any] | None = None,
                        source: str = "app", job_run_id: int | None = None) -> int:
    """Run a program other than dbt (such as a dlt pipeline) as a run of the project: it goes
    through the run queue to the project's runner pool, and its output streams and is stored
    like a dbt command's. cmd[0] == "python" runs it with the runner's own Python for dlt."""
    limits.check_run(project, user, kind, job=job_run_id is not None)
    pool = project.get("_runner_pool") or pool_rules.default_pool()
    remote = _dispatch(project, pool)
    key = str(Path(project["path"]).resolve())
    _check_free(key, job_run_id)
    branch = None
    try:
        branch = git_ops.git(["rev-parse", "--abbrev-ref", "HEAD"], project["path"]).strip()
    except git_ops.GitError:
        pass
    run_id = store.create_run(project["id"], display, source=source, user=user,
                              workspace=project.get("workspace") or "main", job_run_id=job_run_id,
                              git_branch=branch)
    _tasks.pop(run_id, None)
    _live.pop(run_id, None)
    if remote:
        payload = {"project": _portable_for_pool(project, (extra_env or {}).get("ELTMO_TARGET")), "cmd": cmd, "command": kind, "cwd": cwd,
                   "extra_env": extra_env or {}, "key": key,
                   "user": {k: (user or {}).get(k) for k in ("id", "username", "name")} if user else None}
        store.set_run_status(run_id, "queued")
        store.enqueue_run(run_id, pool, vault.encrypt_for_pool(pool, json.dumps(payload)))
        store.append_log(run_id, f"Queued for a runner in the '{pool}' pool.\n")
        return run_id
    store.enqueue_run(run_id, pool, None, status="claimed", runner_id=self_runner_id())
    _live[run_id] = _Live()
    _tasks[run_id] = asyncio.create_task(_execute(project, run_id, resolve_cmd(cmd), kind, False, key, user,
                                                  cwd=cwd, extra_env=extra_env))
    return run_id


def resolve_cmd(cmd: list[str]) -> list[str]:
    """Run "python" programs with this runner's Python (ELTMO_DLT_PYTHON, else its own)."""
    if cmd and cmd[0] == "python":
        return [config.env("ELTMO_DLT_PYTHON") or sys.executable, *cmd[1:]]
    return cmd


async def wait(run_id: int, timeout: float | None = None) -> str:
    """Wait for a run to end (here or on another runner) and return its status."""
    task = _tasks.get(run_id)
    if task:
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout)
        except asyncio.TimeoutError:
            await cancel(run_id)
            await task
    else:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            status, _ = await asyncio.to_thread(store.run_log_since, run_id, 10 ** 9)
            if status in FINAL:
                break
            if deadline is not None and time.monotonic() >= deadline:
                await cancel(run_id)
                deadline = None
            await asyncio.sleep(1)
    return store.run_log_since(run_id, 10 ** 9)[0]


async def _execute(project: dict[str, Any], run_id: int, cmd: list[str], command: str,
                   refresh_catalog: bool, key: str, user: dict[str, Any] | None, cwd: str | None = None,
                   extra_env: dict[str, str] | None = None) -> None:
    live = _live[run_id]
    started = time.monotonic()
    exe, args = cmd[0], cmd[1:]
    env = {**dbt_env(project, user), **(extra_env or {})}
    scrub = varsets.scrubber(secret_values(project, env))
    exit_code: int | None = None
    slots = _semaphore()
    if slots.locked():
        msg = "Waiting for a free run slot...\n"
        store.append_log(run_id, msg)
        await live.push(msg)
    try:
        await slots.acquire()
    except asyncio.CancelledError:
        store.finish_run(run_id, "cancelled", None, 0)
        store.update_queue(run_id, status="done")
        await live.push(None)
        return
    try:
        while key in _busy:  # jobs queue behind a run already using this folder
            await asyncio.sleep(1)
    except asyncio.CancelledError:
        slots.release()
        store.finish_run(run_id, "cancelled", None, 0)
        store.update_queue(run_id, status="done")
        await live.push(None)
        return
    _busy[key] = run_id
    wall_start = time.time() - 1
    watchdog = None
    if Path(cmd[0]).name in ("dbt", "dbt.exe") and dbtver.dbt_pins(project["path"]):
        # the repo pins this environment's dbt version (versions.txt, see dbtver.py): run with that one
        try:
            lines: list[str] = []
            built = await asyncio.to_thread(dbtver.ensure, project, lines.append)
            for ln in lines:
                store.append_log(run_id, ln + "\n")
                await live.push(ln + "\n")
            if built:
                cmd = [built, *cmd[1:]]
                exe = built
        except Exception as exc:  # noqa: BLE001
            msg = f"{exc}\n"
            store.append_log(run_id, msg)
            await live.push(msg)
            slots.release()
            _busy.pop(key, None)
            store.finish_run(run_id, "error", None, round(time.monotonic() - started, 3))
            store.update_queue(run_id, status="done")
            await live.push(None)
            return
    try:
        max_minutes = limits.run_minutes(project)
    except Exception:  # noqa: BLE001 - a settings problem must not stop the run
        max_minutes = 0
    per_run = int(next((extra_env[n] for n in config.names("ELTMO_RUN_TIMEOUT_MIN") if (extra_env or {}).get(n)), 0))  # a pipeline's own limit
    own = bool(per_run and (not max_minutes or per_run < max_minutes))
    if own:
        max_minutes = per_run
    if max_minutes:
        watchdog = asyncio.create_task(_watchdog(run_id, live, max_minutes, own))
    try:
        # show exactly what is being run (the profiles folder is left out), so a run can be checked at a glance
        shown = " ".join(shlex.quote(a) for a in [Path(cmd[0]).name, *_without_profiles(cmd[1:])])
        line = scrub(f"$ {shown}\n")
        store.append_log(run_id, line)
        await live.push(line)
        await _stream(run_id, live, cmd, cwd or project["path"], env, scrub)
        proc = _procs.pop(run_id, None)
        exit_code = proc.returncode if proc else None
        if command in WRITES_RESULTS:
            _ingest(project, run_id, wall_start, scrub)
        if refresh_catalog and exit_code == 0 and command in {"build", "run", "seed", "snapshot"}:
            docs_args = ["docs", "generate"] + _passthrough(args)
            await live.push("\n--- refreshing catalog (docs generate) ---\n")
            store.append_log(run_id, "\n--- refreshing catalog (docs generate) ---\n")
            await _stream(run_id, live, [exe, *docs_args], project["path"], env, scrub)
            _procs.pop(run_id, None)
    except Exception as exc:  # noqa: BLE001
        msg = f"\nFailed to run command: {exc}\n"
        store.append_log(run_id, msg)
        await live.push(msg)
    finally:
        if watchdog:
            watchdog.cancel()
        slots.release()
        _busy.pop(key, None)
        status = "success" if exit_code == 0 else ("cancelled" if exit_code in (-15, -9) else "error")
        store.finish_run(run_id, status, exit_code, round(time.monotonic() - started, 3))
        store.update_queue(run_id, status="done")
        ws = str(project.get("workspace") or "")
        telemetry.run_finished(project, command, status, time.monotonic() - started,
                               "job" if ws.startswith("env:") else "ci" if ws.startswith("ci:") else "ide")
        await live.push(None)  # the run is finished for the person watching; warming below happens afterwards
        if exit_code == 0 and command in WARMS_LINEAGE and not str(project.get("workspace") or "").startswith("ci:"):
            # warm the column-lineage cache so the lineage page opens instantly, without holding the run open
            asyncio.get_running_loop().run_in_executor(None, _warm_lineage, project)
        loop = asyncio.get_running_loop()
        loop.call_later(300, _live.pop, run_id, None)
        loop.call_later(300, _tasks.pop, run_id, None)


async def _watchdog(run_id: int, live: "_Live", minutes: int, own: bool = False) -> None:
    """Stop a run that goes over the project's longest allowed run time."""
    await asyncio.sleep(minutes * 60)
    where = "set for this pipeline in ingest/pipelines.yml" if own else "set under Usage and limits"
    msg = f"\nStopped: this run went over the {minutes} minute limit {where}.\n"
    store.append_log(run_id, msg)
    await live.push(msg)
    await cancel(run_id)


def _warm_lineage(project: dict[str, Any]) -> None:
    from . import lineage

    try:
        lineage.column_graph(project)
    except Exception:  # noqa: BLE001 - best effort
        pass


def _without_profiles(args: list[str]) -> list[str]:
    out, i = [], 0
    while i < len(args):
        if args[i] == "--profiles-dir" and i + 1 < len(args):
            i += 2
        else:
            out.append(args[i])
            i += 1
    return out


def _passthrough(args: list[str]) -> list[str]:
    """Keep --target, --vars and --profiles-dir when chaining a second command."""
    out, i = [], 0
    while i < len(args):
        if args[i] in ("--target", "--vars", "--profiles-dir") and i + 1 < len(args):
            out += args[i: i + 2]
            i += 2
        else:
            i += 1
    return out


async def _stream(run_id: int, live: _Live, cmd: list[str], cwd: str, env: dict[str, str],
                  scrub: Callable[[str], str] | None = None) -> None:
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    _procs[run_id] = proc
    buffer: list[str] = []
    last_flush = time.monotonic()
    assert proc.stdout is not None
    async for raw in proc.stdout:
        line = ANSI.sub("", raw.decode(errors="replace"))
        if scrub:
            line = scrub(line)
        buffer.append(line)
        await live.push(line)
        if time.monotonic() - last_flush > 1 or len(buffer) > 50:
            store.append_log(run_id, "".join(buffer))
            buffer, last_flush = [], time.monotonic()
    await proc.wait()
    if buffer:
        store.append_log(run_id, "".join(buffer))


def _ingest(project: dict[str, Any], run_id: int, since: float = 0.0,
            scrub: Callable[[str], str] | None = None) -> None:
    path = artifacts.target_dir(project) / "run_results.json"
    if not path.exists() or path.stat().st_mtime < since:
        return  # this command did not write results (e.g. source freshness writes sources.json)
    results = artifacts.run_results(project)
    if not results:
        return
    if scrub:  # warehouse errors can echo connection strings
        for r in results.get("results", []):
            if r.get("message"):
                r["message"] = scrub(str(r["message"]))
    store.attach_run_results(run_id, results, artifacts.resource_types(artifacts.manifest(project)))


async def cancel(run_id: int) -> bool:
    proc = _procs.get(run_id)
    if proc and proc.returncode is None:
        proc.terminate()
        return True
    task = _tasks.get(run_id)
    if task and not task.done() and run_id not in _busy.values():
        task.cancel()  # still waiting for a slot
        return True
    entry = store.queue_entry(run_id)
    if entry and entry["status"] == "queued":
        store.update_queue(run_id, status="cancelled")
        store.finish_run(run_id, "cancelled", None, 0)
        return True
    if entry and entry["status"] == "claimed":
        store.update_queue(run_id, cancel_requested=1)  # the runner stops it at its next heartbeat
        return True
    return False


async def follow(run_id: int) -> AsyncIterator[str]:
    """Yield the log of a run: what has been written so far, then new lines until it ends."""
    live = _live.get(run_id)
    if not live:
        sent = 0
        while True:  # a run on another runner (or already finished): follow the stored log
            status, tail, new_offset = await asyncio.to_thread(store.run_log_chunk, run_id, sent)
            if tail:
                sent = new_offset
                yield tail
            if status in FINAL or (sent == 0 and status not in ("running", "queued")):
                return
            await asyncio.sleep(0.7)
    sent = 0
    while True:
        async with live.cond:
            await live.cond.wait_for(lambda: len(live.lines) > sent or live.done)
            new = live.lines[sent:]
            sent = len(live.lines)
            done = live.done
        if new:
            yield "".join(new)
        if done:
            return
