"""Built-in orchestration: jobs, schedules, job-to-job DAGs, retries and alerts.

A job is an ordered list of steps: dbt commands (for example `deps`, `seed`,
`build --select tag:daily`) and dlt pipelines that load raw data first (`dlt` with a pipeline
from the project's ingest/ folder). It runs on the shared main checkout of a project. Jobs can run:

* on a cron schedule (in the job's time zone),
* when the jobs they depend on succeed (a DAG of jobs, also across dbt projects in one repo),
* by hand from the UI, or from another tool (Airflow, CI) through the API with a token.

A failed step is retried up to `retries` times, `retry_delay` seconds apart. A job never
runs twice at once: a trigger while it runs is recorded as skipped.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter

from . import artifacts, auth, config, environments, failures, git_ops, ingest, limits, netguard, packages, publish, runner, store, upgrading, varsets, workspaces

log = logging.getLogger("eltmo.jobs")
STEP_FIELDS = ("command", "select", "exclude", "full_refresh", "vars", "pipeline", "on_failure", "parallel",
               "changed_only")
DLT = "dlt"
_active: dict[tuple[int, int], int] = {}  # (job id, environment id or 0) -> job run id
_tasks: dict[int, asyncio.Task] = {}  # job run id -> task
_resume: dict[int, dict[str, Any]] = {}  # job run id -> where to pick up a resumed run
_scheduler: asyncio.Task | None = None


class JobError(ValueError):
    pass


CHANGED_ONLY = {"build", "run", "test", "seed", "snapshot"}


def changed_select(select: str) -> str:
    """Narrow a selector to what changed since the environment's last good build (dbt state)."""
    terms = select.split()
    return " ".join(f"{t},state:modified+" for t in terms) if terms else "state:modified+"


# ---- validation ------------------------------------------------------------------------

def next_run(schedule: str | None, tz: str, after: datetime | None = None) -> str | None:
    if not schedule:
        return None
    zone = ZoneInfo(tz)
    base = (after or datetime.now(timezone.utc)).astimezone(zone)
    nxt = croniter(schedule, base).get_next(datetime)
    return nxt.astimezone(timezone.utc).isoformat(timespec="seconds")


def validate(fields: dict[str, Any], job_id: int | None = None, project_id: int | None = None) -> dict[str, Any]:
    name = (fields.get("name") or "").strip()
    if not name:
        raise JobError("Give the job a name")
    steps: list[dict[str, Any]] = []
    for raw in fields.get("steps") or []:
        step = {k: raw.get(k) for k in STEP_FIELDS if raw.get(k) not in (None, "")}
        on_failure = step.pop("on_failure", "stop")
        if on_failure not in ("stop", "continue"):
            raise JobError("on_failure must be stop or continue")
        parallel = bool(step.pop("parallel", False))
        flags: dict[str, Any] = {}
        if on_failure == "continue":
            flags["on_failure"] = "continue"
        if step.get("command") == DLT:
            if not ingest.NAME_OK.match(step.get("pipeline") or ""):
                raise JobError("Pick the dlt pipeline the step runs")
            if parallel:
                if not steps or steps[-1]["command"] != DLT:
                    raise JobError("A step can run alongside the previous one only when both are dlt pipelines")
                flags["parallel"] = True
            steps.append({"command": DLT, "pipeline": step["pipeline"], **flags})
            continue
        step.pop("pipeline", None)
        if step.get("command") not in runner.COMMANDS:
            raise JobError(f"Unknown dbt command {step.get('command')!r}")
        runner.build_args({"path": ".", "profiles_dir": "."}, step["command"], select=step.get("select", ""),
                          exclude=step.get("exclude", ""))  # raises on unsafe selectors
        step["full_refresh"] = bool(step.get("full_refresh"))
        if step.pop("changed_only", False):
            if step["command"] not in CHANGED_ONLY:
                raise JobError(f"'Only what changed' works with {', '.join(sorted(CHANGED_ONLY))}")
            flags["changed_only"] = True
        steps.append({**step, **flags})
    if not steps:
        raise JobError("Add at least one step")
    schedule = (fields.get("schedule") or "").strip() or None
    tz = (fields.get("timezone") or "UTC").strip()
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise JobError(f"Unknown time zone {tz!r}") from exc
    if schedule and not croniter.is_valid(schedule):
        raise JobError(f"{schedule!r} is not a valid cron schedule (e.g. '0 6 * * *')")
    depends_on = sorted({int(x) for x in fields.get("depends_on") or []})
    all_jobs = {j["id"]: j for j in store.list_jobs()}
    for dep in depends_on:
        if dep not in all_jobs:
            raise JobError(f"Job #{dep} does not exist")
        if dep == job_id:
            raise JobError("A job cannot depend on itself")
    if job_id is not None:
        graph = {jid: set(j["depends_on"]) for jid, j in all_jobs.items()}
        graph[job_id] = set(depends_on)
        if _has_cycle(graph):
            raise JobError("These dependencies would create a cycle")
    # a job runs in one environment (older jobs could run in several; split_multi_env_jobs splits them)
    wanted = [int(x) for x in fields.get("environment_ids") or [] if x not in (None, "")]
    if not wanted and fields.get("environment_id"):
        wanted = [int(fields["environment_id"])]
    environment_ids: list[int] = []
    for eid in wanted:
        env = store.get_environment(eid)
        if not env or (project_id is not None and env["project_id"] != project_id):
            raise JobError("That environment does not belong to this project")
        if env["id"] not in environment_ids:
            environment_ids.append(env["id"])
    if len(environment_ids) > 1:  # one environment per job: each environment gets its own job
        raise JobError("A job runs in one environment. Create a separate job in each environment it should run in")
    if not environment_ids and project_id is not None:  # a job aimed at an environment's connection belongs to that environment
        owner = environments.env_for_target(project_id, (fields.get("target") or "").strip() or None)
        if owner:
            environment_ids = [owner["id"]]
    if not environment_ids and project_id is not None and store.list_environments(project_id):
        raise JobError("Every job runs in an environment. Choose one (switch the environment picker, then add the job)")
    environment_id = environment_ids[0] if environment_ids else None
    triggers = clean_data_triggers(fields.get("data_triggers"))
    publish_mode = (fields.get("publish_mode") or "direct").strip()
    if publish_mode not in ("direct", "wap"):
        raise JobError("publish_mode must be direct or wap")
    if publish_mode == "wap":
        check_wap_steps(steps)
        if not environment_ids and (fields.get("target") or "").strip():
            raise JobError("Safe publishing runs on the project's connection: clear the target override")
    notify_on = fields.get("notify_on") or "failure"
    if notify_on not in ("failure", "always", "never"):
        raise JobError("notify_on must be failure, always or never")
    url = (fields.get("notify_url") or "").strip() or None
    if url and not url.startswith("https://"):
        raise JobError("The alert webhook must be an https:// URL")
    try:
        existing = store.get_job(job_id) if job_id else None
        job_env_vars = varsets.clean_env_vars(fields.get("env_vars"), (existing or {}).get("env_vars"))
    except varsets.VarsError as exc:
        raise JobError(str(exc)) from exc
    return {
        "name": name, "description": fields.get("description") or None, "steps": steps, "env_vars": job_env_vars,
        # an environment always runs on its own connection: a target override would run it somewhere else
        "target": None if environment_ids else (fields.get("target") or "").strip() or None, "environment_id": environment_id,
        "environment_ids": environment_ids, "schedule": schedule, "timezone": tz,
        "depends_on": depends_on, "retries": max(0, min(int(fields.get("retries") or 0), 5)),
        "retry_delay": max(0, min(int(fields.get("retry_delay") or 60), 3600)),
        "timeout_minutes": int(fields["timeout_minutes"]) if fields.get("timeout_minutes") else None,
        "notify_url": url, "notify_on": notify_on, "enabled": bool(fields.get("enabled", True)),
        "pull_first": bool(fields.get("pull_first", True)),
        "deps_first": bool(fields.get("deps_first", False)),
        "profile_after": bool(fields.get("profile_after", False)),
        "run_on_change": bool(fields.get("run_on_change")) and bool(environment_ids),
        "data_triggers": triggers, "publish_mode": publish_mode,
        "min_gap_minutes": max(0, min(int(fields.get("min_gap_minutes") if fields.get("min_gap_minutes") is not None else 5), 1440)),
        "alert_channel_ids": _channels(fields.get("alert_channel_ids"), project_id),
        "next_run_at": next_run(schedule, tz) if schedule and fields.get("enabled", True) else None,
    }


SOURCE_OK = re.compile(r"^[A-Za-z0-9_.\-]{1,200}$")
WAP_BUILDS = {"build", "run", "seed"}


def clean_data_triggers(raw: Any) -> list[dict[str, str]]:
    """What new data starts a job: a dlt pipeline that loaded rows, or a dbt source that got newer rows."""
    out: list[dict[str, str]] = []
    for item in raw or []:
        kind = (item or {}).get("kind")
        if kind == "dlt":
            name = str(item.get("pipeline") or "")
            if not ingest.NAME_OK.match(name):
                raise JobError("Pick the dlt pipeline that starts the job")
            entry = {"kind": "dlt", "pipeline": name}
        elif kind == "source":
            name = str(item.get("source") or "").strip()
            if not SOURCE_OK.match(name) or "." not in name:
                raise JobError("Name the dbt source as source_name.table_name")
            entry = {"kind": "source", "source": name}
        else:
            raise JobError("A data trigger is a dlt pipeline or a dbt source")
        if entry not in out:
            out.append(entry)
    return out


def check_wap_steps(steps: list[dict[str, Any]]) -> None:
    """Safe publishing builds the whole project into a hidden copy and swaps it in, so a step cannot
    build only part of it, and snapshots (which keep history in the live schema) do not belong."""
    for st in steps:
        if st["command"] == DLT:
            continue
        if st["command"] == "snapshot":
            raise JobError("Safe publishing cannot run dbt snapshot: snapshots keep their history in the live schema. Put snapshots in a separate job")
        if st["command"] in WAP_BUILDS and (st.get("select") or st.get("exclude") or st.get("changed_only")):
            raise JobError("Safe publishing builds everything into a hidden copy and swaps it in, so dbt "
                           f"{st['command']} cannot select models or build only what changed. Clear the selection")


def _channels(ids: Any, project_id: int | None) -> list[int]:
    out = sorted({int(x) for x in ids or []})
    for cid in out:
        ch = store.get_channel(cid)
        if not ch or (project_id is not None and ch["project_id"] != project_id):
            raise JobError("Pick alert channels of this project")
    return out


def _has_cycle(graph: dict[int, set[int]]) -> bool:
    state: dict[int, int] = {}

    def visit(node: int) -> bool:
        if state.get(node) == 1:
            return True
        if state.get(node) == 2:
            return False
        state[node] = 1
        if any(visit(dep) for dep in graph.get(node, ())):
            return True
        state[node] = 2
        return False

    return any(visit(n) for n in list(graph))


# ---- running ------------------------------------------------------------------------------

def is_active(job_id: int, environment_id: int | None = None) -> int | None:
    """The running job run of a job (in that environment, or in any of them)."""
    if environment_id is not None:
        found = _active.get((job_id, environment_id))
    else:
        found = next((jr for (jid, _), jr in _active.items() if jid == job_id), None)
    if found:
        return found
    try:  # a run another app replica started
        other = store.other_active_job_run(job_id, environment_id) if environment_id is not None else None
        if environment_id is None:
            with store.connect() as conn:
                row = conn.execute("SELECT id FROM job_runs WHERE job_id = ? AND status IN ('queued', 'running') LIMIT 1",
                                   (job_id,)).fetchone()
            other = {"id": row["id"]} if row else None
    except Exception:  # noqa: BLE001
        other = None
    return other["id"] if other else None


def envs_of(job: dict[str, Any]) -> list[int | None]:
    return list(job.get("environment_ids") or ([job["environment_id"]] if job.get("environment_id") else [])) or [None]


def _wants_auto_deps(job: dict[str, Any]) -> bool:
    """A job with dbt steps installs changed packages first, unless its own first dbt step already is deps."""
    dbt_steps = [st for st in job["steps"] if st["command"] != DLT]
    if not dbt_steps or dbt_steps[0]["command"] in ("deps", "clean"):
        return False
    return any(st["command"] not in ("deps", "clean", "debug") for st in dbt_steps)


def _resume_plan(job: dict[str, Any], prev_id: int) -> dict[str, Any]:
    """Where to pick up after a failed job run: the first step that never succeeded, and the
    models in it that failed or were skipped."""
    prev = store.get_job_run(prev_id)
    if not prev or prev["job_id"] != job["id"]:
        raise JobError("That run belongs to a different job")
    if prev["status"] != "error":
        raise JobError("Only a failed run can be resumed")
    steps = prev.get("steps") or []
    planned = [st["command"] for st in job["steps"]]

    def added(st: dict[str, Any], command: str) -> bool:
        return command not in planned and re.match(rf"(dbt )?{command}\b", st["command"] or "") is not None

    if steps and planned[:1] != ["deps"] and re.match(r"(dbt )?deps\b", steps[0]["command"] or ""):
        steps = steps[1:]  # the packages installed on its own before the first step are not one of the job's steps
    # nor are the docs refresh after the steps (it runs after a failure too) and the parse of safe publishing
    steps = [st for st in steps if not added(st, "docs generate") and not added(st, "parse")]
    index = sum(1 for st in steps if st["status"] == "success")  # each finished step ends in one success
    if prev.get("trigger") == "resume" and prev.get("upstream_job_run_id"):
        index += _resume_plan(job, prev["upstream_job_run_id"])["index"]  # a resumed run started part way
    if index >= len(job["steps"]):
        raise JobError("Every step of that run already succeeded")
    plan: dict[str, Any] = {"index": index, "from": prev_id, "select": ""}
    failed = [st for st in steps if st["status"] == "error"]
    step = job["steps"][index]
    if failed and step["command"] in failures.RERUNNABLE:
        info = failures.summarize(store.get_run(failed[-1]["id"]) or {})
        plan["select"] = (info or {}).get("retry_select", "")
    return plan


def _has_flow_flags(job: dict[str, Any]) -> bool:
    """Parallel or keep-going steps break the "first step that never succeeded" resume rule."""
    return any(st.get("parallel") or st.get("on_failure") == "continue" for st in job["steps"])


def can_resume(jr: dict[str, Any]) -> bool:
    job = store.get_job(jr["job_id"])
    if not job or jr.get("status") != "error" or _has_flow_flags(job) or job.get("kind") == "deploy":
        return False
    try:
        _resume_plan(job, jr["id"])
    except JobError:
        return False
    return True


async def trigger(job: dict[str, Any], trigger_name: str, triggered_by: str | None,
                  upstream_job_run_id: int | None = None, resume_from: int | None = None,
                  environment_id: int | None = None) -> dict[str, Any]:
    """Queue a run of a job. Returns the job run, skipped if the job is already running. A job in
    several environments gets one run in each (the first is returned) unless one is named. Runs need
    no sign-off: the review happens on the pull request that brings the code into the environment."""
    if trigger_name != "upstream" and upgrading.paused():  # jobs that follow a running one still run
        raise limits.LimitError(upgrading.NO_NEW_RUNS)
    if resume_from is not None and environment_id is None:
        prev = store.get_job_run_row(resume_from)
        environment_id = (prev or {}).get("environment_id")
    targets = [environment_id] if environment_id is not None else envs_of(job)
    if len(targets) > 1:
        runs = [await trigger(job, trigger_name, triggered_by, upstream_job_run_id, None, e) for e in targets]
        return {**runs[0], "also": [r["id"] for r in runs[1:]]}
    env_id = targets[0]
    key = (job["id"], env_id or 0)
    busy = _active.get(key) or (store.other_active_job_run(job["id"], env_id) or {}).get("id")
    if busy:
        jr_id = store.create_job_run(job, trigger_name, triggered_by, upstream_job_run_id, environment_id=env_id)
        store.update_job_run(jr_id, status="skipped", finished_at=store.now(),
                             error=f"Job run #{busy} was still running")
        return store.get_job_run(jr_id)  # type: ignore[return-value]
    plan = None
    if resume_from is not None:
        plan = _resume_plan(job, resume_from)
        upstream_job_run_id = resume_from
    sha = subject = None
    env = store.get_environment(env_id) if env_id else None
    if env:  # every run in an environment records the commit it runs
        project = store.get_project(job["project_id"])
        if project:
            try:
                sha, subject = await asyncio.to_thread(environments.head_to_deploy, project, env)
            except Exception as exc:  # noqa: BLE001 - the run still goes ahead
                log.warning("could not read the commit to deploy: %s", exc)
    jr_id = store.create_job_run(job, trigger_name, triggered_by, upstream_job_run_id,
                                 commit_sha=sha, commit_message=subject, environment_id=env_id)
    if plan:
        _resume[jr_id] = plan
    return start(job, jr_id)


def start(job: dict[str, Any], jr_id: int) -> dict[str, Any]:
    """Start a queued job run."""
    key = (job["id"], (store.get_job_run_row(jr_id) or {}).get("environment_id") or 0)
    other = store.other_active_job_run(job["id"], key[1] or None, exclude=jr_id)
    busy = _active.get(key) or (other["id"] if other and other["id"] < jr_id else None)  # lowest run id wins a race
    if busy:
        store.update_job_run(jr_id, status="skipped", finished_at=store.now(),
                             error=f"Job run #{busy} was still running")
        return store.get_job_run(jr_id)  # type: ignore[return-value]
    store.update_job_run(jr_id, status="queued", instance=runner.instance_name())
    _active[key] = jr_id
    _tasks[jr_id] = asyncio.create_task(_run(job, jr_id))
    return store.get_job_run(jr_id)  # type: ignore[return-value]


async def cancel(job_run_id: int) -> bool:
    task = _tasks.get(job_run_id)
    if not task or task.done():
        jr = store.get_job_run_row(job_run_id)
        if jr and jr["status"] == "awaiting_approval":
            store.update_job_run(job_run_id, status="cancelled", finished_at=store.now(), error="Cancelled")
            return True
        return False
    task.cancel()
    return True


async def wait(job_run_id: int) -> None:
    task = _tasks.get(job_run_id)
    if task:
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            pass


async def _run(job: dict[str, Any], jr_id: int) -> None:
    started = time.monotonic()
    status, error = "error", None
    last_step = 0
    env: dict[str, Any] | None = None
    project: Any = None
    wap: publish.Plan | None = None  # safe publishing: where the dbt steps build
    wap_checked = False
    publish_note: str | None = None
    auth.set_current(None)  # jobs run as the service, with the shared GitHub token
    store.update_job_run(jr_id, status="running", started_at=store.now())
    env_id = (store.get_job_run_row(jr_id) or {}).get("environment_id")
    key = (job["id"], env_id or 0)
    try:
        project = store.get_project(job["project_id"])
        if not project:
            raise JobError("The project was deleted")
        env = store.get_environment(env_id) if env_id else None
        if env:  # the environment's own checkout of its branch, connection and variables
            project = await asyncio.to_thread(environments.deploy_view, project, env)
        else:
            if store.list_environments(project["id"]):
                raise JobError("This job has no environment. Every job runs in one: edit the job and choose it")
            project = workspaces.view(project, user={}, create=False)  # the shared main checkout
        if job.get("env_vars"):  # the job's own variables win over the environment's
            project["_env_vars"] = {**project.get("_env_vars", {}), **varsets.env_dict(job["env_vars"])}
            environments.add_secret_names(project, varsets.secret_names(job["env_vars"]))
        deadline = started + job["timeout_minutes"] * 60 if job.get("timeout_minutes") else None
        if job.get("pull_first") and not (env and jr_row_sha(jr_id)):  # a pinned commit is checked out below
            await asyncio.to_thread(_pull, project, jr_id)
        jr_row = store.get_job_run_row(jr_id) or {}
        if env and jr_row.get("commit_sha"):
            await asyncio.to_thread(environments.pin_commit, project, env, jr_row["commit_sha"])
        if env and any(st.get("changed_only") for st in job["steps"]):
            state = environments.state_dir(env)
            if (state / "manifest.json").exists():  # else the first build: everything
                job = {**job, "steps": [{**st, "select": changed_select(st.get("select", "")), "state": str(state)}
                                        if st.get("changed_only") else st for st in job["steps"]]}
        if job.get("publish_mode") == "wap":
            wap = await asyncio.to_thread(publish.wap_view, project, job["id"], env_id)
        attempts = 1
        plan = _resume.pop(jr_id, None)
        live: set[int] = set()  # run ids in flight, so a cancel stops all of them
        tolerated: list[str] = []

        async def wap_ready() -> None:
            """Before the first dbt step that builds: clear an old hidden copy and check that every model builds under the hidden schema."""
            nonlocal wap_checked, publish_note
            if wap is None or wap_checked:
                return
            await asyncio.to_thread(publish.drop_hidden, wap, project)
            rid = await runner.start(wap.view, "parse", source="job", job_run_id=jr_id)
            live.add(rid)
            parsed = await runner.wait(rid, None if deadline is None else max(1.0, deadline - time.monotonic()))
            live.discard(rid)
            if parsed == "cancelled":
                raise asyncio.CancelledError
            if parsed != "success":
                raise JobError("dbt parse failed, so the hidden copy could not be checked. See the parse step above")
            try:
                notes = await asyncio.to_thread(publish.check_isolation, wap)
            except publish.PublishError as exc:
                raise JobError(str(exc)) from exc
            wap_checked = True
            if notes:
                publish_note = "; ".join(notes)

        touched_models: list[str] = []
        docs_note: list[str] = []

        async def refresh_docs() -> None:
            """After the steps (whatever happened to them), regenerate this environment's docs so the
            Catalog, Lineage and other data pages show the latest. Never fails the job."""
            if wap is not None or any(st["command"] == "docs generate" for st in job["steps"]):
                return
            # a job of only dlt loads builds no models, but an environment that has no manifest yet still needs one
            first = env is not None and artifacts.project_file(project["path"]) and \
                not (artifacts.target_dir(project) / "manifest.json").exists()
            if not touched_models and not first:
                return
            touched_models.clear()
            try:
                rid = await runner.start(project, "docs generate", source="job", job_run_id=jr_id,
                                         target=None if env else job.get("target"))
                live.add(rid)
                st = await runner.wait(rid, 900)
                live.discard(rid)
                if st != "success":
                    docs_note.append("the docs refresh after the run did not finish, so the Catalog may be slightly behind")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                docs_note.append(f"the docs refresh after the run could not start ({exc})")

        async def do_step(index: int, step: dict[str, Any]) -> None:
            nonlocal attempts, last_step
            tries = 0
            if wap is not None and step["command"] not in (DLT, "deps", "clean", "debug", "parse"):
                await wap_ready()
            if step["command"] in DOCS_TRIGGERS:
                touched_models.append(step["command"])
            while True:
                remaining = None if deadline is None else max(1.0, deadline - time.monotonic())
                if step["command"] == DLT:
                    run_id = await ingest.start(project, step["pipeline"], source="job", job_run_id=jr_id,
                                                target=None if env else job.get("target"))
                else:
                    run_id = await runner.start(
                        wap.view if wap is not None and step["command"] not in ("deps", "clean") else project,
                        step["command"], source="job", job_run_id=jr_id, select=step.get("select", ""),
                        exclude=step.get("exclude", ""), full_refresh=bool(step.get("full_refresh")),
                        target=None if env else job.get("target"), extra_vars=step.get("vars", ""),
                        **({"state": step["state"]} if step.get("state") else {}),
                    )
                live.add(run_id)
                step_status = await runner.wait(run_id, remaining)  # on cancel the id stays in `live`
                live.discard(run_id)
                last_step = run_id
                if step_status == "success":
                    return
                if deadline is not None and time.monotonic() >= deadline:
                    raise JobError(f"Timed out after {job['timeout_minutes']} minutes")
                if step_status == "cancelled":
                    raise asyncio.CancelledError
                if tries >= job.get("retries", 0):
                    why = await asyncio.to_thread(failures.step_headline, run_id)
                    raise JobError(f"Step '{_label(step)}' failed" + (f". {why}" if why else ""))
                tries += 1
                attempts = max(attempts, tries + 1)
                delay = job.get("retry_delay", 60)
                # say so on the run page: the step failed and the job is waiting to try again, it is not stuck
                store.update_job_run(jr_id, attempt=attempts, error=(
                    f"Step '{_label(step)}' failed. Trying again in {delay} s "
                    f"(attempt {tries + 1} of {job.get('retries', 0) + 1})."))
                await asyncio.sleep(delay)
                store.update_job_run(jr_id, error=None)

        async def guarded(index: int, step: dict[str, Any]) -> JobError | None:
            try:
                await do_step(index, step)
            except JobError as exc:
                if step.get("on_failure") == "continue":
                    tolerated.append(f"{_label(step)}: {exc}")
                    return None
                return exc
            return None

        groups: list[list[tuple[int, dict[str, Any]]]] = []
        for index, step in enumerate(job["steps"]):
            if plan and index < plan["index"]:
                continue  # this step already succeeded in the run being resumed
            if plan and index == plan["index"] and plan["select"]:
                step = {**step, "select": plan["select"]}
            if step.get("parallel") and groups:
                groups[-1].append((index, step))
            else:
                groups.append([(index, step)])
        try:
            # "Always run dbt deps first" on the job, or packages missing or changed since the last install here
            if _wants_auto_deps(job) and (job.get("deps_first") or await asyncio.to_thread(packages.deps_stale, project)):
                # a package was added or changed in a merge: install it here first, so nobody has to add a deps step
                deps_run = await runner.start(project, "deps", source="job", job_run_id=jr_id,
                                              target=None if env else job.get("target"))
                live.add(deps_run)
                deps_status = await runner.wait(deps_run, None if deadline is None else max(1.0, deadline - time.monotonic()))
                live.discard(deps_run)
                if deps_status == "cancelled":
                    raise asyncio.CancelledError
                if deps_status != "success":
                    raise JobError("Installing the dbt packages (packages.yml changed) failed. Check packages.yml and the deps run above")
                await asyncio.to_thread(packages.mark_installed, project)
            for group in groups:
                results = await asyncio.gather(*(guarded(i, st) for i, st in group))
                failed_step = next((r for r in results if r), None)
                if failed_step:
                    raise failed_step
        except asyncio.CancelledError:
            for rid in list(live):
                await runner.cancel(rid)
            raise
        except Exception:
            await refresh_docs()  # a failed or partly finished run still changed models
            raise
        await refresh_docs()
        if wap is not None:
            if tolerated:
                raise JobError("Not published: " + "; ".join(tolerated) + ". A failed step holds the hidden copy back")
            if not wap_checked:
                raise JobError("Nothing in this job builds models, so there is nothing to publish safely. Switch safe publishing off or add a dbt build step")
            try:
                done = await asyncio.to_thread(publish.publish, wap, project)
            except Exception as exc:  # noqa: BLE001 - the live schemas are untouched when the swap rolls back
                raise JobError(f"Tests passed but the swap failed and was rolled back; the live schemas are unchanged. {exc}") from exc
            publish_note = (f"Published {done['objects']} tables and views into {', '.join(done['schemas'])} after every step passed"
                            + (f". Note: {publish_note}" if publish_note else ""))
            wap = None  # published: nothing is held back
            await refresh_docs()
        if tolerated:
            error = "Finished, but these steps failed and were skipped over: " + "; ".join(tolerated)
        status = "success"
        if docs_note:
            error = (error + "; " if error else "Finished, but ") + docs_note[0]
        if env:
            await asyncio.to_thread(environments.save_state, project, env)
    except asyncio.CancelledError:
        status, error = "cancelled", "Cancelled"
    except Exception as exc:  # noqa: BLE001
        status, error = "error", str(exc)
    finally:
        if wap is not None and wap_checked:  # a failure or a cancel: the hidden copy stays for inspection
            hint = f" Hint: {publish_note}" if publish_note and "hidden copy's schema" in publish_note else ""
            publish_note = (f"Not published. The live schemas were not touched. The hidden copy is in {wap.hidden} "
                            f"(and its _suffixed schemas) until the job's next run.{hint}")
        store.update_job_run(jr_id, status=status, error=error, finished_at=store.now(),
                             elapsed=round(time.monotonic() - started, 3), publish_note=publish_note)
        _active.pop(key, None)
        asyncio.get_running_loop().call_later(60, _tasks.pop, jr_id, None)
    if env and isinstance(project, dict) and project.get("workspace", "").startswith("env:"):
        try:
            await asyncio.to_thread(record_deployment, job, env, project, jr_id, status)
        except Exception as exc:  # noqa: BLE001 - history is best effort
            log.warning("could not record the deployment: %s", exc)
    await asyncio.to_thread(_notify, job, jr_id, status, error)
    if status != "cancelled":
        await asyncio.to_thread(_notify_dq, job, jr_id, project)
    if status == "success" and job.get("profile_after") and isinstance(project, dict):
        await asyncio.to_thread(_profile_after, job, jr_id, project)
    if status == "success":
        await _trigger_downstream(job, jr_id)


DOCS_TRIGGERS = {"build", "run", "seed", "snapshot", "compile"}


def record_deployment(job: dict[str, Any], env: dict[str, Any], view: dict[str, Any], jr_id: int,
                      status: str) -> dict[str, Any] | None:
    """Keep what a job run in a staging or production environment shipped: the commit, the
    commits and files since the last successful deployment, who started and approved it."""
    jr = store.get_job_run_row(jr_id) or {}
    if status == "cancelled" and not jr.get("started_at"):
        return None
    sha = None
    root = git_ops.repo_root(view)
    if root:
        try:
            sha = git_ops.git(["rev-parse", "HEAD"], root).strip()
        except git_ops.GitError:
            sha = None
    previous = store.last_deployed_sha(env["id"])
    changes = environments.changes_between(view, previous, sha)
    approved = [a["username"] for a in store.list_approvals(jr_id) if a["decision"] == "approve"]
    return store.create_deployment(
        project_id=job["project_id"], environment_id=env["id"], job_id=job["id"], job_run_id=jr_id,
        job_name=job["name"], status=status, branch=env.get("branch"), commit_sha=sha,
        commit_message=changes["message"], previous_sha=previous, commits=changes["commits"],
        files=changes["files"], triggered_by=jr.get("triggered_by"), approved_by=approved,
        started_at=jr.get("started_at"), finished_at=store.now())


def _label(step: dict[str, Any]) -> str:
    if step["command"] == DLT:
        return f"dlt run {step.get('pipeline')}"
    return " ".join(x for x in (step["command"], step.get("select") and f"--select {step['select']}") if x)


def jr_row_sha(jr_id: int) -> str | None:
    return (store.get_job_run_row(jr_id) or {}).get("commit_sha")


def _pull(project: dict[str, Any], jr_id: int) -> None:
    try:
        if git_ops.repo_root(project):
            st = git_ops.status(project)
            if st.get("upstream"):
                git_ops.pull(project)
    except git_ops.GitError as exc:
        store.update_job_run(jr_id, error=f"git pull skipped: {exc}")


async def _trigger_downstream(job: dict[str, Any], jr_id: int) -> None:
    """Start the jobs that depend on this one once all their upstream jobs have succeeded."""
    for child in store.list_jobs():
        if job["id"] not in child["depends_on"] or not child["enabled"]:
            continue
        ready = True
        for dep in child["depends_on"]:
            if dep == job["id"]:
                continue
            last = store.list_job_runs(job_id=dep, limit=1)
            if not last or last[0]["status"] != "success":
                ready = False
        if ready:
            await trigger(child, "upstream", f"job:{job['name']}", upstream_job_run_id=jr_id)


def _notify(job: dict[str, Any], jr_id: int, status: str, error: str | None) -> None:
    from . import alerts, telemetry

    telemetry.job_finished(job, jr_id, status)
    alerts.job_finished(job, jr_id, status, error)
    url = job.get("notify_url")
    if not url or job.get("notify_on") == "never" or (job.get("notify_on") == "failure" and status == "success"):
        return
    link = f"{config.public_url()}/p/{job['project_id']}/jobs/runs/{jr_id}"
    icon = {"success": "✅", "cancelled": "⏹️"}.get(status, "❌")
    text = f"{icon} dbt job *{job['name']}* {status}" + (f": {error}" if error else "") + f"\n{link}"
    _post(url, {"text": text, "job": job["name"], "job_id": job["id"], "job_run_id": jr_id, "status": status,
                "error": error, "url": link})


def _notify_dq(job: dict[str, Any], jr_id: int, view: Any) -> None:
    from . import alerts

    try:
        if isinstance(view, dict):
            alerts.dq_failed(job, jr_id, view)
    except Exception as exc:  # noqa: BLE001 - notifications are best effort
        log.warning("data quality notification failed: %s", exc)


def _profile_after(job: dict[str, Any], jr_id: int, view: dict[str, Any]) -> None:
    """Profile what the run built or loaded; incremental profiles read only the new rows."""
    from . import profiling

    try:
        profiling.after_job(view, job, jr_id)
    except Exception as exc:  # noqa: BLE001 - profiling is an extra; the job already succeeded
        log.warning("profiling after job %s failed: %s", job.get("id"), exc)


def _post(url: str, payload: dict[str, Any]) -> None:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "eltmo"})
    try:
        netguard.urlopen(req, timeout=10).close()
    except Exception as exc:  # noqa: BLE001 - alerts are best effort
        log.warning("job alert to webhook failed: %s", exc)


# ---- scheduler -----------------------------------------------------------------------------

async def _tick() -> None:
    from . import worker

    if not await asyncio.to_thread(worker.is_scheduler):
        return  # another app replica runs the scheduler
    if await asyncio.to_thread(upgrading.paused):
        return  # jobs that come due during an upgrade start right after it
    now = datetime.now(timezone.utc)
    for job in store.due_jobs(now.isoformat(timespec="seconds")):
        if not store.claim_due_job(job["id"], job["next_run_at"], next_run(job["schedule"], job["timezone"], now)):
            continue  # another replica already took this run
        await trigger(job, "schedule", "scheduler")
    from . import datatriggers, deploys

    try:
        await datatriggers.check_all()  # jobs that wait for new data
    except Exception as exc:  # noqa: BLE001
        log.warning("data trigger check failed: %s", exc)
    try:
        await deploys.check_all()  # deploy on merge: staging and production follow their branches
    except Exception as exc:  # noqa: BLE001
        log.warning("deploy check failed: %s", exc)


async def _loop() -> None:
    while True:
        try:
            await _tick()
        except Exception as exc:  # noqa: BLE001
            log.exception("scheduler tick failed: %s", exc)
        await asyncio.sleep(15)


def scheduler_enabled() -> bool:
    return (config.env("ELTMO_SCHEDULER", "on") or "on").lower() not in ("off", "false", "0", "no")


def start_scheduler() -> None:
    global _scheduler
    if scheduler_enabled() and (_scheduler is None or _scheduler.done()):
        _scheduler = asyncio.get_running_loop().create_task(_loop())


async def stop_scheduler() -> None:
    global _scheduler
    if _scheduler:
        _scheduler.cancel()
        _scheduler = None


def describe(job: dict[str, Any], last: dict[str, Any] | None = None) -> dict[str, Any]:
    from . import jobfiles

    job = {**job, "env_vars": varsets.mask_env_vars(job.get("env_vars"))}  # secrets never leave the server
    envs = [store.get_environment(e) for e in envs_of(job) if e]
    return {**job, "from_files": any(jobfiles.locked(e) for e in envs), "running_job_run_id": is_active(job["id"]), "last_run": last}


def adopt_env_jobs() -> int:
    """A job with no environment whose connection belongs to Staging or Production would run the main checkout's code
    against that database and leave the environment's own checkout (and its Catalog) empty. Move it into that
    environment. Returns how many jobs moved."""
    moved = 0
    for job in store.list_jobs():
        if job.get("environment_ids") or job.get("environment_id") or job.get("kind") == "deploy":
            continue
        envs = store.list_environments(job["project_id"])
        owner = environments.env_for_target(job["project_id"], job.get("target")) \
            or next((e for e in envs if e["kind"] == "development"), None)
        if owner:
            store.update_job(job["id"], environment_id=owner["id"], environment_ids=[owner["id"]], target=None)
            moved += 1
    return moved


def split_multi_env_jobs() -> int:
    """One environment per job: split a job set to run in several into one copy per environment. The original
    keeps its first environment; each copy takes the other environment's runs, and jobs that run after the
    original in that environment now run after its copy there. Returns how many copies were made."""
    made = 0
    for job in store.list_jobs():
        envs = list(job.get("environment_ids") or [])
        if len(envs) < 2:
            continue
        keep, rest = envs[0], envs[1:]
        for eid in rest:
            fields = {k: job.get(k) for k in store._JOB_FIELDS if k not in ("environment_ids", "environment_id", "next_run_at")}
            copy = store.create_job(job["project_id"], **{**fields, "environment_id": eid, "environment_ids": [eid],
                                                           "next_run_at": job.get("next_run_at"),
                                                           "created_by": job.get("created_by")})
            store.move_job_runs(job["id"], copy["id"], eid)
            for other in store.list_jobs(job["project_id"]):  # downstream jobs in that environment follow the copy
                if job["id"] in (other.get("depends_on") or []) and eid in (other.get("environment_ids") or []):
                    store.update_job(other["id"], depends_on=sorted({copy["id"] if d == job["id"] else d for d in other["depends_on"]}))
            made += 1
        store.update_job(job["id"], environment_id=keep, environment_ids=[keep])
    return made
