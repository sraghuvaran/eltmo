"""Runner pools per environment: which runs may use which pool, and what happens when none is up.

With ELTMO_ENFORCE_ENV_POOLS=on (the setting for "dev, stage and prod each on their own
runner VM"):

* a staging or production environment must name a runner pool, and a run of it never falls back
  to the default pool or to the web app's embedded runner;
* a pool used by a staging or production environment is exclusive to that kind: no other kind
  of environment, and no IDE or workspace run, may use it;
* a run is refused up front when no enabled runner is online for its pool (it fails closed
  rather than waiting, or running somewhere else).

Without it, pools behave as before, except that a run nobody picks up fails after
ELTMO_QUEUE_TIMEOUT_MINUTES (default 30) instead of waiting forever.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from . import config, store


class PoolError(ValueError):
    """A run was refused because of runner pool rules."""


def enforcing() -> bool:
    return (config.env("ELTMO_ENFORCE_ENV_POOLS", "off") or "off").lower() in ("on", "true", "1", "yes")


def default_pool() -> str:
    """The pool of runs that belong to no environment (IDE, previews, CI): the developers' pool."""
    return (config.env("ELTMO_DEFAULT_POOL", "default") or "default").strip()


def queue_timeout_minutes() -> int:
    return int(config.env("ELTMO_QUEUE_TIMEOUT_MINUTES", "30") or 30)


def pool_of(project: dict[str, Any]) -> str:
    return project.get("_runner_pool") or default_pool()


def kinds_by_pool(exclude_env_id: int | None = None) -> dict[str, set[str]]:
    """Which kinds of environment use each pool; the default pool counts as 'development'."""
    out: dict[str, set[str]] = {default_pool(): {"development"}}
    for p in store.list_projects():
        for e in store.list_environments(p["id"]):
            if e["id"] != exclude_env_id:
                out.setdefault(e.get("runner_pool") or default_pool(), set()).add(e["kind"])
    return out


def check_environment(kind: str, pool: str | None, env_id: int | None = None) -> None:
    """Rules checked when an environment is saved (only when enforcing)."""
    if not enforcing():
        return
    if kind != "development" and not pool:
        raise PoolError(f"A {kind} environment must name a runner pool (pool enforcement is on)")
    name = pool or default_pool()
    used = kinds_by_pool(env_id).get(name, set())
    if len(used | {kind}) > 1:
        raise PoolError(f"Pool '{name}' is already used by {', '.join(sorted(used))} environments; "
                        "each kind of environment needs a pool of its own")


def runners_online(pool: str) -> int:
    from . import worker

    return sum(1 for r in store.list_runners()
               if worker.online(r) and not r["disabled"] and pool in r["pools"])


def check_dispatch(project: dict[str, Any], pool: str, embedded: list[str]) -> None:
    """Refuse a run (before it exists as a queue entry) that breaks the pool rules."""
    if not enforcing():
        return
    env = project.get("environment") or {}
    kind = env.get("kind") or "development"
    if kind != "development" and not project.get("_runner_pool"):
        raise PoolError(f"Environment '{env.get('name')}' has no runner pool, and pool enforcement is on: "
                        "set one under Environments")
    if kind != "development" and pool in embedded:
        raise PoolError(f"Pool '{pool}' is served by the web app's own runner; {kind} runs must use a "
                        "separate runner VM")
    used = kinds_by_pool().get(pool, set())
    if len(used | {kind}) > 1:
        raise PoolError(f"Pool '{pool}' is shared by {', '.join(sorted(used | {kind}))} environments, which "
                        "pool enforcement doesn't allow")
    if not runners_online(pool):
        raise PoolError(f"No runner is online for the '{pool}' pool, so this run was not started "
                        f"(pool enforcement is on). Start a runner for '{pool}'.")


def expire_queued() -> int:
    """Fail queued runs no runner took within the timeout (the leader calls this)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=queue_timeout_minutes())).isoformat(timespec="seconds")
    n = 0
    with store.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT run_id, pool FROM run_queue WHERE status = 'queued' AND queued_at < ?", (cutoff,)).fetchall()]
    for row in rows:
        if runners_online(row["pool"]):
            continue  # runners are up, just busy: keep waiting
        store.append_log(row["run_id"], f"\nNo runner took this run from the '{row['pool']}' pool within "
                                        f"{queue_timeout_minutes()} minutes, so it was cancelled.\n")
        store.finish_run(row["run_id"], "error", None, None)
        store.update_queue(row["run_id"], status="expired")
        n += 1
    return n
