"""Deploying is moving code: a merged pull request into an environment's branch. Nothing runs
because of it. What runs in staging and production is jobs, which admins set up; a job may opt in
to "run when the branch changes", and this module notices those changes (within a minute, or
seconds after a merge made in the app) and starts such jobs.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any

from . import environments, git_ops, jobfiles, releases, rollbacks, store, workspaces

log = logging.getLogger("eltmo.deploys")
CHECK_EVERY = 60  # seconds between looks at each environment's branch
_checked: dict[int, float] = {}  # environment id -> monotonic time of the last look


def soon(env_id: int) -> None:
    """Look at an environment's branch on the next scheduler tick (within seconds), e.g. right
    after a pull request into it was merged from the app."""
    _checked.pop(env_id, None)


def deployable(env: dict[str, Any]) -> bool:
    return env["kind"] != "development" and bool(env.get("branch"))


def jobs_in(env: dict[str, Any]) -> list[dict[str, Any]]:
    from . import jobs

    return [j for j in store.list_jobs(env["project_id"]) if env["id"] in jobs.envs_of(j)]


# ---- watching branches -------------------------------------------------------------------------------

async def check_all(force: bool = False) -> list[int]:
    """Start the jobs that run when their environment's branch changes, for every branch that moved
    since the last look. The first look at a branch only remembers where it is."""
    from . import jobs

    started = []
    for project in store.list_projects():
        for env in store.list_environments(project["id"]):
            if not deployable(env):
                continue
            now = time.monotonic()
            if not force and now - _checked.get(env["id"], -1e9) < CHECK_EVERY:
                continue
            _checked[env["id"]] = now
            try:
                sha, _ = await asyncio.to_thread(environments.head_to_deploy, project, env)
            except Exception as exc:  # noqa: BLE001 - offline, bad token: look again next time
                log.info("could not read %s's branch: %s", env["name"], exc)
                continue
            seen = env.get("seen_sha")
            if not sha or sha == seen:
                continue
            if any(jobs.is_active(j["id"], env["id"]) for j in jobs_in(env)):
                # its checkout is pinned to the running job's commit, so the new job files cannot be read yet, and a job
                # that is still running cannot start again. Leave the merge unseen: the next look after the run picks it up
                log.info("%s's branch moved while a job runs there; looking again when it is done", env["name"])
                continue
            store.update_environment(env["id"], seen_sha=sha)
            if seen:  # new code arrived: write the release notes
                try:
                    if store.list_rollbacks(project["id"], env["id"]):
                        await asyncio.to_thread(_settle_rollbacks, project, env, sha)
                except Exception:  # noqa: BLE001 - the Releases page only shows it later
                    log.exception("could not follow the rollbacks of %s", env["name"])
                try:
                    await asyncio.to_thread(releases.record, project, env, seen, sha)
                except Exception:  # noqa: BLE001 - notes are best effort; the deploy goes on
                    log.exception("could not write release notes for %s", env["name"])
            try:  # the branch moved: the environment's jobs follow the files on it
                await asyncio.to_thread(jobfiles.sync_env, project, env)
            except Exception:  # noqa: BLE001
                log.exception("could not sync %s's jobs from the repo", env["name"])
            if not seen:
                continue
            for job in [j for j in jobs_in(env) if j.get("run_on_change") and j.get("enabled")]:
                jr = await jobs.trigger(job, "merge", "branch change", environment_id=env["id"])
                started.append(jr["id"])
    return started


def _settle_rollbacks(project: dict[str, Any], env: dict[str, Any], sha: str) -> None:
    rollbacks.settle(project, env, rollbacks.repo(project, env), sha)


# ---- the Deploy page -------------------------------------------------------------------------------

def _run_brief(jr: dict[str, Any] | None) -> dict[str, Any] | None:
    if not jr:
        return None
    return {k: jr.get(k) for k in ("id", "status", "trigger", "triggered_by", "queued_at", "started_at",
                                   "finished_at", "elapsed", "error", "commit_sha", "commit_message")}


_DBT_FILES = re.compile(r"^(models|macros|seeds|snapshots|tests|analyses)/|^(dbt_project|packages|dependencies)\.yml$")
_BUILDS = re.compile(r"^dbt (build|run)\b")


def _dev_build(project: dict[str, Any], user: dict[str, Any] | None, base: str, branch: str | None) -> dict[str, Any] | None:
    """Whether the dbt files changed on this branch were built in Development since they were last edited.
    None when nothing dbt-related changed. Only a warning: a pull request can still be opened."""
    from datetime import datetime, timezone

    try:
        view = workspaces.view(project, user, create=False)
        root = git_ops.repo_root(view)
        if not root or not branch:
            return None
        names = set(git_ops.git(["diff", "--name-only", f"origin/{base}...HEAD"], root).split())
        names |= {f["path"] for f in git_ops.status(view).get("files") or [] if f.get("path")}
    except Exception:  # noqa: BLE001 - no remote copy of the base yet
        return None
    rel = Path(view["path"]).resolve().relative_to(root.resolve())  # the dbt project may sit in a folder of the repo
    changed = [n for n in names if Path(n).is_relative_to(rel) and _DBT_FILES.match(Path(n).relative_to(rel).as_posix())
               and (root / n).exists()]
    if not changed:
        return None
    edited = max((root / n).stat().st_mtime for n in changed)
    runs = [r for r in store.list_runs(project["id"], 200, workspace=view.get("workspace"))
            if r["status"] == "success" and r.get("git_branch") == branch and _BUILDS.match(r["command"] or "")]
    last = runs[0] if runs else None
    started = datetime.fromisoformat(last["started_at"]).timestamp() if last else 0
    return {"built": bool(last) and started >= edited, "changed": len(changed),
            "edited_at": datetime.fromtimestamp(edited, timezone.utc).isoformat(timespec="seconds"),
            "last_build": {"id": last["id"], "command": last["command"], "started_at": last["started_at"]} if last else None}


def overview(project: dict[str, Any], user: dict[str, Any] | None) -> dict[str, Any]:
    """Dev -> staging -> production, each with what is live, what is waiting and the next step."""
    from . import github_flow, jobs

    envs = store.list_environments(project["id"])
    lanes: list[dict[str, Any]] = []
    dev = next((e for e in envs if e["kind"] == "development"), None)
    mine: dict[str, Any] = {"kind": "development", "name": dev["name"] if dev else "Development", "id": dev["id"] if dev else None}
    try:
        view = workspaces.view(project, user, create=False)
        st = git_ops.status(view) if git_ops.repo_root(view) else {}
        mine.update(branch=st.get("branch"), changes=len(st.get("files") or []), ahead=st.get("ahead"),
                    upstream=st.get("upstream"))
        if st.get("is_repo"):
            try:
                head = git_ops.git(["log", "-1", "--format=%H%x00%s"], git_ops.repo_root(view)).strip()
                mine["head_sha"], _, mine["last_subject"] = head.partition("\x00")
            except git_ops.GitError:
                pass  # no commits yet
    except Exception as exc:  # noqa: BLE001
        mine["error"] = str(exc)
    lanes.append(mine)
    # working straight on an environment's branch (or the default one) skips review: say so
    shared = {e["branch"]: e["name"] for e in envs if e["kind"] != "development" and e.get("branch")}
    if mine.get("branch") in shared:
        mine["on_shared_branch"] = shared[mine["branch"]]
    elif mine.get("branch") in ("main", "master"):
        mine["on_shared_branch"] = mine["branch"]
    if mine.get("on_shared_branch") and not mine.get("changes") and mine.get("upstream"):
        try:  # sitting on stage/prod with nothing edited: follow merges made on GitHub, no manual pull
            root = git_ops.repo_root(workspaces.view(project, user, create=False))
            git_ops.fetch_recent(root, mine["branch"], 10)
            git_ops.git(["merge", "--ff-only", "--quiet", f"origin/{mine['branch']}"], root)
            mine["head_sha"] = git_ops.git(["rev-parse", "HEAD"], root).strip()
        except git_ops.GitError:
            pass  # diverged or offline: leave it for the Git page
    try:
        github_flow.repo_of(project)
        on_github = True
    except Exception:  # noqa: BLE001
        on_github = False
    try:
        prs = github_flow.list_prs(project, "open")["pulls"] if on_github else []
    except Exception:  # noqa: BLE001 - no token yet: the lanes still show
        prs = []
    mine["open_pr"] = next(({k: p.get(k) for k in ("number", "url", "title", "base")}
                            for p in prs if mine.get("branch") and p.get("head") == mine.get("branch")), None)
    if on_github and mine.get("branch") and not mine["open_pr"] and not mine.get("on_shared_branch"):
        try:  # this exact work already went in: say so, rather than offer a pull request again
            done = github_flow.list_prs(project, "closed")["pulls"]
            mine["merged_pr"] = next(({k: p.get(k) for k in ("number", "url", "title", "base")} for p in done
                                      if p["state"] == "merged" and p.get("head") == mine["branch"]
                                      and p.get("head_sha") == mine.get("head_sha")), None)
        except Exception:  # noqa: BLE001
            pass
    deploy_envs = [e for e in envs if deployable(e)]
    if deploy_envs and mine.get("head_sha") and not mine.get("on_shared_branch"):
        try:  # commits on the branch that the first environment's branch lacks (0: nothing to send yet)
            root = git_ops.repo_root(workspaces.view(project, user, create=False))
            base = deploy_envs[0]["branch"]
            try:  # a merge made on GitHub since the last fetch
                git_ops.fetch_recent(root, base, 10)
            except git_ops.GitError:
                pass
            mine["new_commits"] = int(git_ops.git(["rev-list", "--count", f"origin/{base}..HEAD"], root).strip() or 0)
            if mine["new_commits"]:
                # a squash merge leaves the branch's commits "new" although the code is already there: if every
                # file the branch changed is identical on the base, the work is already on it
                files = git_ops.git(["diff", "--name-only", f"origin/{base}...HEAD"], root).split()
                if files and not git_ops.git(["diff", "--name-only", f"origin/{base}", "HEAD", "--", *files], root).strip():
                    mine["new_commits"] = 0
                    mine["already_on"] = deploy_envs[0]["name"]
        except (git_ops.GitError, ValueError):
            pass  # no remote copy of the branch yet
        mine["dev_build"] = _dev_build(project, user, deploy_envs[0]["branch"], mine.get("branch"))
    heads: dict[int, tuple[str | None, str | None]] = {}

    def _head(env: dict[str, Any]) -> tuple[str | None, str | None]:
        try:
            return environments.head_to_deploy(project, env, max_age=10)
        except Exception as exc:  # noqa: BLE001
            log.info("could not read %s's branch: %s", env["name"], exc)
            return (None, None)

    if deploy_envs:  # each environment's checkout fetches from GitHub: do them side by side
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, len(deploy_envs))) as pool:
            for env, head in zip(deploy_envs, pool.map(_head, deploy_envs)):
                heads[env["id"]] = head
    last = {}
    for jr in store.list_job_runs(project_id=project["id"], limit=200):
        last.setdefault((jr["job_id"], jr.get("environment_id")), jr)
    for i, env in enumerate(deploy_envs):
        head, subject = heads[env["id"]]
        lower = deploy_envs[i - 1] if i else None
        to_promote: list[dict[str, Any]] = []
        if lower and head and heads[lower["id"]][0] and heads[lower["id"]][0] != head:
            try:  # what the lower environment's branch has that this one lacks
                view = environments.deploy_view(project, env)
                root = git_ops.repo_root(view)
                git_ops.git(["fetch", "--quiet", "origin", lower["branch"], env["branch"]], root, network=True, timeout=300)
                # only commits touching files that still differ: one promoted by a squash on GitHub has
                # a different history but the same code, and is not waiting
                differ = git_ops.git(["diff", "--name-only", f"origin/{env['branch']}", f"origin/{lower['branch']}"],
                                     root).split()
                out = git_ops.git(["log", "--no-merges", "--format=%H%x00%s", "-n", "20",
                                   f"origin/{env['branch']}..origin/{lower['branch']}", "--", *differ], root) if differ else ""
                to_promote = [{"sha": a, "subject": b} for a, _, b in (ln.partition("\x00") for ln in out.splitlines())]
            except git_ops.GitError as exc:
                log.info("could not compare %s with %s: %s", lower["name"], env["name"], exc)
        env_jobs = []
        for job in jobs_in(env):
            run = last.get((job["id"], env["id"]))
            env_jobs.append({"id": job["id"], "name": job["name"], "enabled": job["enabled"],
                             "schedule": job.get("schedule"), "run_on_change": job.get("run_on_change"),
                             "running": bool(jobs.is_active(job["id"], env["id"])),
                             "last_run": _run_brief(run)})
        lanes.append({
            "kind": env["kind"], "name": env["name"], "id": env["id"], "branch": env["branch"],
            "target": env.get("target"),
            "head": {"sha": head, "subject": subject} if head else None,
            "to_promote": to_promote,
            "promote_from": {"id": lower["id"], "name": lower["name"], "branch": lower["branch"]} if lower else None,
            "prs_in": [p for p in prs if p.get("base") == env["branch"]],
            "jobs": env_jobs,
            "shares_database_with": environments.shares_database(project, env, envs),
        })
        if lower and store.list_rollbacks(project["id"], env["id"]):
            try:  # rolled back here but still in the environment below: it would return with the next promotion
                root = rollbacks.repo(project, env, lower["branch"])
                lanes[-1]["rolled_back"] = [{"title": r["data"]["name"], "release_id": r["release_id"]}
                                            for r in rollbacks.holds(project, env, root, f"origin/{lower['branch']}")]
            except git_ops.GitError as exc:
                log.info("could not look for rolled back changes in %s: %s", lower["name"], exc)
    return {"lanes": lanes, "github": on_github}


def start_branch(project: dict[str, Any], user: dict[str, Any] | None, name: str) -> dict[str, Any]:
    """Start a new branch in the person's workspace from the latest first environment's branch on
    the remote (what is in Staging now), so the pull request later holds only their change.
    Uncommitted changes come along."""
    envs = [e for e in store.list_environments(project["id"]) if deployable(e)]
    # a new developer has no workspace yet: make it, or the branch would start in the main checkout everyone shares
    view = workspaces.view(project, user)
    root = git_ops.repo_root(view)
    if not root:
        raise git_ops.GitError("Your workspace is not a git repository")
    name = git_ops.valid_branch(name)
    base = envs[0]["branch"] if envs else None
    start = None
    if base and git_ops.git(["remote"], root).strip():
        git_ops.git(["fetch", "--quiet", "origin", base], root, network=True, timeout=300)
        start = f"origin/{base}"
    git_ops.git(["switch", "--no-track", "-c", name, *([start] if start else [])], root)
    return {"branch": name, "from": base}
