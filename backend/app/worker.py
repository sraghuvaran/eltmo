"""Runners: processes that take dbt runs from the queue and execute them.

The web app has an embedded runner (pools from ELTMO_RUNNER_POOLS, default "default").
Separate runners serve other pools, for example a runner inside a production network that
alone can reach the production warehouse:

    ELTMO_DATABASE_URL=postgresql://... ELTMO_SECRET_KEY=... ELTMO_DATA_DIR=/data \\
    python -m app.worker --name prod-runner-1 --pools prod --capacity 4

A runner needs the app database, the same secret key, and the data folder (a shared volume),
where the checkouts and profiles live. It never needs to be reachable from the web app: it
only connects out to the database. Each runner sends a heartbeat every few seconds; runs on a
runner that goes silent for a minute are marked as failed, so jobs can retry them.

In Kubernetes a runner can start each run in its own pod instead (``--executor kubernetes``,
see app/k8s_executor.py and docs/kubernetes.md). A runner stops taking runs on SIGTERM and waits
for the runs it has (ELTMO_DRAIN_SECONDS, default 3600) before it exits, so scaling runners
down never cuts a run short.

Every app replica also takes part in leader election (a lease in the app database): the
leader runs the scheduler, the nightly backup and the clean-up of lost runs, so several
replicas can sit behind one load balancer.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import socket
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

from . import config, migrations, runner, store, upgrading, vault, version

log = logging.getLogger("eltmo.worker")
HEARTBEAT = 5          # seconds between heartbeats
DEAD_AFTER = 60        # a runner silent this long is lost
LEASE_SECONDS = 30
_active: dict[int, asyncio.Task] = {}
_loops: list[asyncio.Task] = []
_name: dict[str, str] = {}
_stopping = asyncio.Event()


def _ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def online(r: dict[str, Any]) -> bool:
    return (r.get("last_seen") or "") >= _ago(DEAD_AFTER)


# ---- executing a claimed run ---------------------------------------------------------------

async def _run_entry(entry: dict[str, Any]) -> None:
    run_id = entry["run_id"]
    try:
        text = vault.decrypt_for_pool(entry["pool"], entry["payload"])
        if text is None:
            raise RuntimeError(f"this runner has no key for the '{entry['pool']}' pool")
        payload = json.loads(text)
        project = payload["project"]
        if payload.get("cmd"):  # a program other than dbt, such as a dlt pipeline
            store.set_run_status(run_id, "running")
            store.append_log(run_id, f"Picked up by runner {_name.get('name') or runner.instance_name()}.\n")
            runner._live[run_id] = runner._Live()
            await runner._execute(project, run_id, runner.resolve_cmd(payload["cmd"]), payload["command"], False,
                                  payload["key"], payload.get("user"), cwd=payload.get("cwd"),
                                  extra_env=payload.get("extra_env"))
            return
        exe = runner.find_executable(payload["exe_name"])
        store.set_run_status(run_id, "running")
        store.append_log(run_id, f"Picked up by runner {_name.get('name') or runner.instance_name()}.\n")
        live = runner._live[run_id] = runner._Live()
        if not exe:
            msg = f"Could not find the '{payload['exe_name']}' executable on this runner.\n"
            store.append_log(run_id, msg)
            store.finish_run(run_id, "error", None, 0)
            store.update_queue(run_id, status="done")
            await live.push(None)
            return
        await runner._execute(project, run_id, [exe, *payload["args"]], payload["command"],
                              payload.get("refresh_catalog", False), payload["key"], payload.get("user"))
    except Exception as exc:  # noqa: BLE001
        log.exception("run %s failed on this runner", run_id)
        store.append_log(run_id, f"\nThe runner could not run this: {exc}\n")
        store.finish_run(run_id, "error", None, 0)
        store.update_queue(run_id, status="done")
    finally:
        _active.pop(run_id, None)


async def _run_in_pod(entry: dict[str, Any]) -> None:
    from . import k8s_executor

    try:
        key = json.loads(vault.decrypt_for_pool(entry["pool"], entry["payload"]) or "{}").get("key")
    except Exception:  # noqa: BLE001 - the pod reports a payload it can't read
        key = None
    try:
        await k8s_executor.run_in_pod(entry, key)
    finally:
        _active.pop(entry["run_id"], None)


def executor() -> str:
    value = (config.env("ELTMO_RUNNER_EXECUTOR") or "local").strip().lower()
    return "kubernetes" if value in ("kubernetes", "k8s", "pod") else "local"


async def _claim_loop(runner_id: int, pools: list[str], capacity: int, mode: str = "local") -> None:
    while not _stopping.is_set():
        try:
            me = store.get_runner(runner_id)
            if me and not me["disabled"] and not await asyncio.to_thread(upgrading.locked) and len(_active) < capacity and pools:
                entry = await asyncio.to_thread(store.claim_run, runner_id, pools)
                if entry:
                    run = _run_in_pod(entry) if mode == "kubernetes" else _run_entry(entry)
                    _active[entry["run_id"]] = asyncio.create_task(run)
                    continue
        except Exception as exc:  # noqa: BLE001
            log.warning("claiming a run failed: %s", exc)
        await asyncio.sleep(2)


async def _heartbeat_loop(name: str, runner_id: int, pools: list[str], leader: bool) -> None:
    while True:
        try:
            running = sum(1 for k in runner._busy.values()) if leader else len(_active)
            store.upsert_runner(name, pools=pools, running=running)
            for run_id in store.cancel_requests(runner_id):
                await runner.cancel(run_id)
            if leader and store.acquire_lease("maintenance", name, LEASE_SECONDS):
                await asyncio.to_thread(maintenance, name)
        except Exception as exc:  # noqa: BLE001
            log.warning("heartbeat failed: %s", exc)
        await asyncio.sleep(HEARTBEAT)


# ---- leader duties --------------------------------------------------------------------------

def live_instances(exclude: str | None = None) -> list[str]:
    return [r["name"] for r in store.list_runners()
            if r["kind"] == "embedded" and online(r) and r["name"] != exclude]


def sweep(exclude_self: str | None = None) -> int:
    """Fail runs and job runs whose runner or app instance went away. Returns how many."""
    n = 0
    for row in store.orphaned_runs(_ago(DEAD_AFTER)):
        store.append_log(row["run_id"], f"\nRunner {row['name']} stopped responding during this run.\n")
        store.finish_run(row["run_id"], "error", None, None)
        store.update_queue(row["run_id"], status="lost")
        n += 1
    alive = live_instances(exclude=exclude_self)
    if exclude_self is None:
        alive.append(runner.instance_name())
    for jr in store.stale_job_runs(alive):
        store.update_job_run(jr["id"], status="error", finished_at=store.now(),
                             error="The Eltmo server running this job stopped during the run")
        n += 1
    # runs with no queue entry (from before runners) or run by a server that is gone
    with store.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT r.id, r.started_at, q.runner_id, q.status AS qstatus FROM runs r"
            " LEFT JOIN run_queue q ON q.run_id = r.id WHERE r.status IN ('running', 'queued')").fetchall()]
    young = _ago(60)
    runners = store.list_runners()
    names = {r["id"]: r["name"] for r in runners}
    up = {r["name"] for r in runners if online(r) and r["name"] != exclude_self}
    if exclude_self is None:
        up.add(runner.instance_name())
    for row in rows:
        if row["qstatus"] == "queued" or (row["qstatus"] is None and row["started_at"] > young
                                           and exclude_self is None):
            continue  # waiting in the queue, or just created and not queued yet
        owner = names.get(row["runner_id"]) if row["runner_id"] else None
        if owner is None or owner not in up:
            store.finish_run(row["id"], "error", None, None)
            if row["runner_id"]:
                store.update_queue(row["id"], status="lost")
            n += 1
    return n


def maintenance(name: str) -> None:
    sweep()
    from . import pools

    pools.expire_queued()
    if upgrading.paused():
        return  # nothing scheduled starts during an upgrade
    # forget app instances gone for a day
    for r in store.list_runners():
        if r["kind"] == "embedded" and (r.get("last_seen") or "") < _ago(86400) and r["name"] != name:
            store.delete_runner(r["id"])
    from . import backup

    backup.maybe_scheduled()
    from . import retention

    try:
        retention.maybe_scheduled()
    except Exception:  # noqa: BLE001 - never stop maintenance for it
        log.exception("retention failed")
    from . import alerts

    alerts.check_all()
    from . import ingest_health

    ingest_health.check_all()
    from . import dataquality, profiling

    profiling.maybe_scheduled()
    dataquality.snapshot_all()
    from . import entity_health, targets

    entity_health.snapshot_all()
    targets.snapshot_all()
    from . import monitor

    monitor.sync_all()
    from . import contract_checks

    contract_checks.maybe_scheduled()
    from . import usage

    usage.maybe_scheduled()
    from . import todo

    todo.maybe_scheduled()
    from . import bi

    try:
        bi.maybe_scheduled(store.get_project)
    except Exception:  # noqa: BLE001 - one broken BI tool must not stop maintenance
        log.exception("BI dashboard sync failed")


def is_scheduler() -> bool:
    return store.acquire_lease("scheduler", runner.instance_name(), LEASE_SECONDS)


# ---- starting -----------------------------------------------------------------------------------

def startup_sweep() -> None:
    """At start-up: runs this server was running before a restart can never finish."""
    sweep(exclude_self=runner.instance_name())


async def start_embedded() -> None:
    """The web app's own runner: heartbeats, leader duties, and queued runs of its pools."""
    runner._self_runner.clear()
    rid = runner.self_runner_id()
    store.upsert_runner(runner.instance_name(), started_at=store.now(), running=0)
    loop = asyncio.get_running_loop()
    _loops.append(loop.create_task(_heartbeat_loop(runner.instance_name(), rid, runner.embedded_pools(), True)))
    capacity = int(config.env("ELTMO_MAX_CONCURRENT_RUNS", "4") or 4)
    _loops.append(loop.create_task(_claim_loop(rid, runner.embedded_pools(), capacity)))


async def stop() -> None:
    for task in _loops:
        task.cancel()
    _loops.clear()


def check_pool_keys(pools: list[str]) -> None:
    """A runner given pool keys and no ELTMO_SECRET_KEY must hold the key of every pool it serves;
    it then never holds (or needs) the master key."""
    if config.env("ELTMO_SECRET_KEY") or not any(vault.has_pool_key(p) for p in pools):
        return  # a runner with the master key (or its secret.key file) needs no pool keys
    missing = [p for p in pools if not vault.has_pool_key(p)]
    if missing:
        raise SystemExit("This runner has no ELTMO_SECRET_KEY, so it needs a key for each pool it serves: set "
                         + ", ".join(vault._pool_var(p) for p in missing)
                         + " (get them with: python -m app.worker pool-key <pool> on the app server)")
    vault.isolate()
    log.info("running with pool keys only (no master key): stored secrets stay unreadable here")


async def serve(name: str, pools: list[str], capacity: int, mode: str = "local") -> None:
    _name["name"] = name
    _stopping.clear()
    rid = store.upsert_runner(name, kind="remote", pools=pools, host=socket.gethostname(), capacity=capacity,
                              version=version.VERSION,
                              started_at=store.now(), running=0)["id"]
    log.info("runner %s serving pools %s (capacity %s, executor %s)", name, ",".join(pools), capacity, mode)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _stopping.set)
        except (NotImplementedError, RuntimeError):  # not on the main thread, or Windows
            pass
    beat = loop.create_task(_heartbeat_loop(name, rid, pools, False))
    await _claim_loop(rid, pools, capacity, mode)
    await drain()
    beat.cancel()
    store.upsert_runner(name, running=0)
    log.info("runner %s stopped", name)


async def drain() -> None:
    """After a stop signal: let the runs this runner has finish (up to ELTMO_DRAIN_SECONDS)."""
    if not _active:
        return
    limit = float(config.env("ELTMO_DRAIN_SECONDS", "3600") or 3600)
    log.info("stopping: waiting up to %ss for %s run(s) to finish", int(limit), len(_active))
    done, pending = await asyncio.wait(list(_active.values()), timeout=limit)
    for task in pending:
        task.cancel()


async def run_one(run_id: int) -> int:
    """Run one run that a runner claimed and handed to this process (a pod of its own)."""
    entry = store.queue_entry(run_id)
    if not entry or entry["status"] != "claimed":
        log.error("run %s is not waiting for this pod (queue status %s)", run_id, (entry or {}).get("status"))
        return 1
    _name["name"] = f"{socket.gethostname()} (pod)"

    async def watch_cancel() -> None:
        while True:
            await asyncio.sleep(3)
            q = store.queue_entry(run_id) or {}
            if q.get("cancel_requested"):
                await runner.cancel(run_id)
                return

    watcher = asyncio.create_task(watch_cancel())
    try:
        await _run_entry(entry)
    finally:
        watcher.cancel()
    run = store.get_run(run_id) or {}
    return 0 if run.get("status") == "success" else 2


async def run_scheduler_only() -> int:
    """A dedicated scheduler process: it competes for the same lease as the web replicas, so run two
    for a standby. It starts scheduled job runs itself, so it needs dbt and the data folder like a web replica."""
    from . import jobs

    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopping.set)
    worker_pools = runner.embedded_pools()
    worker_name = runner.instance_name()
    store.upsert_runner(worker_name, started_at=store.now(), running=0, version=version.VERSION)
    startup_sweep()
    _loops.append(loop.create_task(_heartbeat_loop(worker_name, runner.self_runner_id(), worker_pools, True)))
    jobs._scheduler = loop.create_task(jobs._loop())
    log.info("scheduler-only process %s started", worker_name)
    await stopping.wait()
    await jobs.stop_scheduler()
    await stop()
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.worker", description="Run dbt jobs from the Eltmo queue.")
    parser.add_argument("--name", default=config.env("ELTMO_RUNNER_NAME") or socket.gethostname())
    parser.add_argument("--pools", default=config.env("ELTMO_RUNNER_POOLS", "default"),
                        help="comma-separated pools to serve, e.g. prod or prod,stage")
    parser.add_argument("--capacity", type=int, default=int(config.env("ELTMO_MAX_CONCURRENT_RUNS", "4") or 4),
                        help="runs at once (with --executor kubernetes: pods at once)")
    parser.add_argument("--executor", choices=["local", "kubernetes"], default=executor(),
                        help="run dbt in this process (local) or each run in its own Kubernetes pod")
    parser.add_argument("--scheduler-only", action="store_true",
                        help="run only the job scheduler and leader duties (backups, clean-up); no web server")
    parser.add_argument("--run-one", type=int, metavar="RUN_ID",
                        help="run one claimed run and exit (used by the pods that --executor kubernetes starts)")
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "pool-key":  # python -m app.worker pool-key prod
        if len(argv) != 2:
            raise SystemExit("usage: python -m app.worker pool-key <pool>")
        print(vault.pool_key(argv[1]))
        return
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        store.init(migrate=False)  # the web app migrates the database; runners wait for it
    except migrations.UpgradeBlocked as exc:
        raise SystemExit(str(exc))
    if args.run_one is not None:
        raise SystemExit(asyncio.run(run_one(args.run_one)))
    if args.scheduler_only:
        raise SystemExit(asyncio.run(run_scheduler_only()))
    pools = [p.strip() for p in args.pools.split(",") if p.strip()]
    check_pool_keys(pools)
    asyncio.run(serve(args.name, pools, args.capacity, args.executor))


if __name__ == "__main__":
    main()
