"""Usage and cost limits: protect the warehouse bill, the runners and the API.

Two levels. **Global** limits (Admin > Usage and limits) apply to every project; a project can
set its own on top, and its value wins. A limit that is empty or 0 is off.

* ``rate_per_min`` / ``token_rate_per_min``: API calls per minute per signed-in person, and per
  API token (automation). Over the limit the API answers 429 with a Retry-After header. The
  count is kept per server process, so with several replicas the real limit is up to N times it.
* ``max_concurrent_runs``: runs of a project that may be queued or running at once.
* ``max_runs_per_day`` / ``max_runs_per_user_per_day``: runs started in the last 24 hours, for the
  project and for one person.
* ``max_run_minutes``: a run that takes longer is stopped (jobs can also set their own, shorter).
* ``monthly_budget``: warehouse spend for the calendar month, from the cost estimate on the Cost
  page. At ``warn_at_pct`` percent the usage page shows a warning; at 100% runs are refused when
  ``budget_action`` is "block" (the default is to only warn).

Runs started by people and by pull request checks count against the counts and the budget.
Scheduled jobs are never refused by them, so production keeps running, unless
``budget_applies_to_jobs`` is on (then a budget set to block stops jobs too).
"""
from __future__ import annotations

import json
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from . import config, store, upgrading

GLOBAL_KEYS = ("rate_per_min", "token_rate_per_min")
PROJECT_KEYS = ("max_concurrent_runs", "max_runs_per_day", "max_runs_per_user_per_day", "max_run_minutes",
                "monthly_budget", "warn_at_pct", "budget_action", "budget_applies_to_jobs")
DEFAULTS: dict[str, Any] = {
    "rate_per_min": 0, "token_rate_per_min": 0, "max_concurrent_runs": 0, "max_runs_per_day": 0,
    "max_runs_per_user_per_day": 0, "max_run_minutes": 0, "monthly_budget": 0, "warn_at_pct": 80,
    "budget_action": "warn", "budget_applies_to_jobs": False}
# commands that read or prepare but do not spend warehouse time
FREE_COMMANDS = {"ls", "parse", "debug", "deps", "clean", "docs generate", "compile", "show"}


class LimitError(ValueError):
    """A usage limit stopped this; the API answers 429."""


# ---- settings -------------------------------------------------------------------------------

def _load(key: str) -> dict[str, Any]:
    raw = store.get_setting(key)
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def _env_defaults() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, env in (("rate_per_min", "ELTMO_API_RATE_PER_MIN"), ("token_rate_per_min", "ELTMO_TOKEN_RATE_PER_MIN"),
                     ("max_run_minutes", "ELTMO_MAX_RUN_MINUTES")):
        value = config.env(env)
        if value and value.isdigit():
            out[key] = int(value)
    return out


def global_settings() -> dict[str, Any]:
    return {**DEFAULTS, **_env_defaults(), **{k: v for k, v in _load("limits:global").items() if k in DEFAULTS}}


def project_overrides(project_id: int) -> dict[str, Any]:
    return {k: v for k, v in _load(f"limits:{project_id}").items() if k in PROJECT_KEYS}


def effective(project_id: int | None) -> dict[str, Any]:
    out = global_settings()
    if project_id is not None:
        out.update(project_overrides(project_id))
    return out


def clean(fields: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """Validate what an admin sent; None (or empty) clears a value."""
    out: dict[str, Any] = {}
    for key in keys:
        if key not in fields:
            continue
        value = fields[key]
        if key == "budget_action":
            if value not in ("warn", "block"):
                raise ValueError("The budget action must be warn or block")
            out[key] = value
        elif key == "budget_applies_to_jobs":
            out[key] = bool(value)
        elif value in (None, ""):
            continue
        else:
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key.replace('_', ' ')} must be a number") from exc
            if number < 0:
                raise ValueError(f"{key.replace('_', ' ')} cannot be negative")
            if key == "warn_at_pct" and not 1 <= number <= 100:
                raise ValueError("The warning percentage must be between 1 and 100")
            out[key] = round(number, 2) if key == "monthly_budget" else int(number)
    return out


def save_global(fields: dict[str, Any]) -> dict[str, Any]:
    store.set_setting("limits:global", json.dumps(clean(fields, tuple(DEFAULTS))))
    return global_settings()


def save_project(project_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    store.set_setting(f"limits:{project_id}", json.dumps(clean(fields, PROJECT_KEYS)))
    return project_overrides(project_id)


# ---- API rate limit -------------------------------------------------------------------------

_hits: dict[str, deque[float]] = {}


def rate_check(user: dict[str, Any], how: str) -> None:
    """Count one API call by this person or token; 429 when it is over its limit per minute."""
    cfg = global_settings()
    token = user.get("_token")
    limit = int(cfg["token_rate_per_min"] if how == "token" else cfg["rate_per_min"] or 0)
    if limit <= 0:
        return
    key = f"token:{token['id']}" if token else f"user:{user.get('id')}"
    # one counter per key and minute in the app database, so all app replicas count together
    wall = time.time()
    minute = int(wall // 60)
    try:
        count = store.bump_counter("rate:" + key, minute, keep_before=minute - 5 if minute % 10 == 0 else None)
    except Exception:  # noqa: BLE001 - a database hiccup must not lock everyone out; count in this process
        window = _hits.setdefault(key, deque())
        mono = time.monotonic()
        while window and window[0] < mono - 60:
            window.popleft()
        window.append(mono)
        count = len(window)
    if count > limit:
        retry = max(1, int(60 - (wall % 60)) + 1)
        raise HTTPException(429, f"Rate limit reached ({limit} calls a minute). Try again in {retry} seconds.",
                            headers={"Retry-After": str(retry)})


def reset() -> None:
    _hits.clear()
    try:
        with store.connect() as conn:
            conn.execute("DELETE FROM rate_counters")
    except Exception:  # noqa: BLE001
        pass
    _spend_cache.clear()


# ---- spend ------------------------------------------------------------------------------------

_spend_cache: dict[int, tuple[float, float]] = {}


def month_spend(project: dict[str, Any], fresh: bool = False) -> float:
    """Estimated warehouse spend of the project this calendar month (cached for a minute)."""
    cached = _spend_cache.get(project["id"])
    if cached and not fresh and cached[0] > time.monotonic():
        return cached[1]
    from . import advisor

    today = datetime.now(timezone.utc)
    rates = advisor.cost_settings(project["id"])
    first = today.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
    rows = store.node_results_since(project["id"], first, None)
    total = sum(advisor._cost(r, rates) for r in rows)  # noqa: SLF001
    _spend_cache[project["id"]] = (time.monotonic() + 60, total)
    return total


def _day_ago() -> str:
    return store.ago(seconds=86400)


# ---- enforcement ---------------------------------------------------------------------------------

def check_run(project: dict[str, Any], user: dict[str, Any] | None, command: str, *, job: bool = False) -> None:
    """Refuse a run that would break a limit. Raises LimitError (HTTP 429)."""
    if not job and upgrading.paused():
        raise LimitError(upgrading.NO_NEW_RUNS)
    if command in FREE_COMMANDS:
        return
    cfg = effective(project["id"])
    pid = project["id"]
    if not job:
        if cfg["max_concurrent_runs"] and store.count_runs(pid, active=True) >= cfg["max_concurrent_runs"]:
            raise LimitError(f"This project already has {cfg['max_concurrent_runs']} runs in progress, its limit. "
                             "Wait for one to finish.")
        if cfg["max_runs_per_day"] and store.count_runs(pid, since=_day_ago(), interactive=True) >= cfg["max_runs_per_day"]:
            raise LimitError(f"This project has used its {cfg['max_runs_per_day']} runs for the last 24 hours.")
        username = (user or {}).get("username")
        if username and cfg["max_runs_per_user_per_day"] and \
                store.count_runs(pid, since=_day_ago(), username=username, interactive=True) >= cfg["max_runs_per_user_per_day"]:
            raise LimitError(f"You have used your {cfg['max_runs_per_user_per_day']} runs for the last 24 hours "
                             "in this project.")
    if cfg["monthly_budget"] and cfg["budget_action"] == "block" and (not job or cfg["budget_applies_to_jobs"]):
        spent = month_spend(project)
        if spent >= cfg["monthly_budget"]:
            raise LimitError(f"This project has used its monthly budget ({spent:,.2f} of {cfg['monthly_budget']:,.2f}). "
                             "An admin can raise it under Usage and limits.")


def run_minutes(project: dict[str, Any]) -> int:
    """The longest a run of this project may take, in minutes (0: no limit)."""
    return int(effective(project["id"])["max_run_minutes"] or 0)


# ---- the usage page ------------------------------------------------------------------------------

def usage(project: dict[str, Any]) -> dict[str, Any]:
    cfg = effective(project["id"])
    spent = month_spend(project, fresh=True)
    budget = float(cfg["monthly_budget"] or 0)
    pct = round(100 * spent / budget, 1) if budget else None
    state = "ok"
    if budget and pct is not None:
        state = "over" if pct >= 100 else "warning" if pct >= cfg["warn_at_pct"] else "ok"
    day = _day_ago()
    return {
        "project_id": project["id"], "project": project["name"], "limits": cfg,
        "overrides": project_overrides(project["id"]),
        "runs_active": store.count_runs(project["id"], active=True),
        "runs_24h": store.count_runs(project["id"], since=day), "runs_24h_interactive":
            store.count_runs(project["id"], since=day, interactive=True),
        "by_user_24h": store.runs_by_user(project["id"], day),
        "month_spend": round(spent, 2), "budget_used_pct": pct, "budget_state": state,
    }
