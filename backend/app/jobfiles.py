"""Jobs as files: what runs in Staging and Production is defined in the repo and reviewed on the pull request.

A job of a higher environment is a YAML file under `jobs/` in the app's folder (repofiles.py) on that environment's branch.
Merging the pull request that adds or changes the file is the review; when the branch moves, the
app reads the files and makes the environment's jobs match them (`sync_env`). In Development jobs
stay editable in the app, and "Save as file" writes one into the developer's workspace so it travels
with their next pull request.

Files hold what a job does and when it runs. Secrets (job variables) and alert webhook URLs are
not in the repo: variables are set in the app, alert channels are referenced by name.
"""
from __future__ import annotations

import logging
import re
import secrets
import shutil
from pathlib import Path
from typing import Any

import yaml

from . import config, environments, git_ops, github_flow, jobs, repofiles, store

log = logging.getLogger("eltmo.jobfiles")
DIR = "jobs"  # in the app's folder of the repository
REPO = "repo"  # jobs.source of a job a file defines
GONE = "repo-removed"  # its file was deleted from the branch; the job is paused and keeps its history
_FIELDS = ("description", "schedule", "timezone", "retries", "retry_delay", "timeout_minutes", "notify_on",
           "enabled", "pull_first", "deps_first", "run_on_change", "profile_after", "data_triggers", "min_gap_minutes",
           "publish_mode")
_DEFAULTS = {"timezone": "UTC", "retries": 0, "retry_delay": 60, "notify_on": "failure", "enabled": True,
             "pull_first": True, "deps_first": False, "run_on_change": False,
             "profile_after": False, "min_gap_minutes": 5, "publish_mode": "direct"}


class JobFileError(ValueError):
    pass


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "job"


def dump(job: dict[str, Any]) -> str:
    """The file for a job, with dependencies and alert channels by name."""
    names = {j["id"]: j["name"] for j in store.list_jobs(job["project_id"])}
    out: dict[str, Any] = {"name": job["name"]}
    for key in _FIELDS:
        value = job.get(key)
        if value in (None, "", [], False) and key not in ("enabled", "pull_first", "min_gap_minutes"):
            continue
        if key in _DEFAULTS and value == _DEFAULTS[key]:
            continue
        out[key] = value
    out["steps"] = [{k: v for k, v in st.items() if v not in (None, "", False)} for st in job["steps"]]
    after = [names[d] for d in job.get("depends_on") or [] if d in names]
    if after:
        out["run_after"] = after
    channels = [c["name"] for c in store.list_channels(job["project_id"]) if c["id"] in (job.get("alert_channel_ids") or [])]
    if channels:
        out["alert_channels"] = channels
    return yaml.safe_dump(out, sort_keys=False, default_flow_style=False, width=100)


def parse(text: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise JobFileError(f"not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise JobFileError("a job file is a YAML mapping with a name and steps")
    unknown = set(data) - {"name", "steps", "run_after", "alert_channels", *_FIELDS}
    if unknown:
        raise JobFileError("unknown field(s): " + ", ".join(sorted(unknown)))
    if not isinstance(data.get("steps"), list):
        raise JobFileError("steps must be a list")
    return data


def folder(env: dict[str, Any]) -> str:
    """Where an environment's job files are (or would go) in its repository, for messages."""
    project = store.get_project(env["project_id"])
    root = environments.checkout(project, env, create=False) if project else Path()
    return f"{repofiles.folder(root)}/{DIR}"


def files_in(root: Path) -> list[str]:
    """The job files of a checkout, relative to it."""
    return repofiles.listing(root, DIR, "*.y*ml")


def save_to_workspace(project: dict[str, Any], user: dict[str, Any] | None, job: dict[str, Any]) -> dict[str, str]:
    """Write a job's file into the user's own workspace; it goes up with their next commit."""
    view = environments.dev_view(project, user)
    rel = repofiles.locate(view["path"], f"{DIR}/{slug(job['name'])}.yml")
    target = Path(view["path"]) / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    text = dump(job)
    target.write_text(text)
    return {"path": rel, "yaml": text}


def propose(project: dict[str, Any], env: dict[str, Any], form: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """Staging and Production jobs are files, so saving one is a pull request: the job's YAML goes onto a new
    branch cut from the environment's branch, and a pull request into that branch is opened (or, with only a
    deploy key, GitHub's compare page is handed back). The job goes live when that pull request is merged."""
    try:
        fields = jobs.validate({**form, "environment_ids": [env["id"]]}, (existing or {}).get("id"), project["id"])
    except jobs.JobError as exc:
        raise JobFileError(str(exc)) from exc
    text = dump({**fields, "project_id": project["id"]})
    rel = (existing or {}).get("source_file") if (existing or {}).get("source") == REPO else None
    return _open_pr(project, env, fields["name"], rel or f"{DIR}/{slug(fields['name'])}.yml", text, new=rel is None)


def propose_removal(project: dict[str, Any], env: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    """Deleting a job that a file defines is a pull request too: it removes the file. Once merged, the job is
    paused and marked "file removed", and an admin can delete it with its history."""
    if job.get("source") != REPO or not job.get("source_file"):
        raise JobFileError("No file defines this job, so it can be deleted directly")
    return _open_pr(project, env, job["name"], job["source_file"], None)


def _open_pr(project: dict[str, Any], env: dict[str, Any], name: str, rel: str, text: str | None,
             new: bool = False) -> dict[str, Any]:
    """Put a job's file (or, with no text, its removal) on a new branch off the environment's branch and open the pull request.
    A new job's path is relative to the app's folder, whichever name that has on the branch."""
    branch = env.get("branch")
    if not branch:
        raise JobFileError(f"{env['name']} has no branch yet, so its jobs cannot be proposed as a pull request")
    root = git_ops.repo_root(project)
    if not root:
        raise JobFileError("This project is not in a git repository")
    sub = Path(project["path"]).resolve().relative_to(root.resolve())
    head = f"jobs/{re.sub(r'[^A-Za-z0-9._-]+', '-', branch).strip('-')}-{slug(name)[:40]}-{secrets.token_hex(3)}"
    git_ops.valid_branch(head)
    owner_repo = github_flow.repo_of(project)
    if not git_ops.has_git_access(owner_repo):
        raise JobFileError("Eltmo has no way to push to GitHub yet. Ask an admin to add the deploy key or connect the GitHub App in Settings")
    work = config.data_dir() / "tmp" / f"jobpr-{secrets.token_hex(4)}"
    try:
        work.parent.mkdir(parents=True, exist_ok=True)
        git_ops.git(["clone", "--quiet", "--no-checkout", "--", str(root), str(work)], None, timeout=600)
        origin = git_ops.git(["remote", "get-url", "origin"], root).strip()
        git_ops.git(["remote", "set-url", "origin", origin], work)
        git_ops.git(["fetch", "--quiet", "origin", branch], work, network=True, timeout=300)
        git_ops.git(["checkout", "--quiet", "-b", head, "FETCH_HEAD"], work)
        if new:
            rel = repofiles.locate(work / sub, rel)
        target = work / sub / rel
        old = target.read_text() if target.exists() else None
        if old == text:
            raise JobFileError(f"{env['name']} already has this job exactly as it is, nothing to change" if text is not None
                               else f"{rel} is already gone from {branch}. Use Sync from repo on the Jobs page to update the list")
        if text is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        git_ops.git(["add", "--", str(Path(sub) / rel)], work)
        verb = "Remove" if text is None else "Change" if old is not None else "Add"
        message = f"{verb} job {name} {'from' if text is None else 'in'} {env['name']}"
        git_ops.git(["commit", "--quiet", "-m", message], work)
        net_args, net_env = git_ops.network_setup(["push", "origin"], work)
        import subprocess
        res = subprocess.run(["git", *net_args, "push", "--quiet", "-u", "origin", head], cwd=work, capture_output=True,
                             text=True, timeout=180, env={**git_ops._env(), **net_env})
        if res.returncode != 0:
            raise JobFileError(git_ops._friendly(git_ops._scrub(res.stderr.strip())) or "push failed")
    except git_ops.GitError as exc:
        raise JobFileError(str(exc)) from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if text is None:
        body = (f"Removes the job **{name}** from {env['name']} (`{rel}`). It stops running when this pull request is merged "
                f"into `{branch}`; its run history stays until an admin deletes the job in Eltmo.")
    else:
        body = (f"{verb}s the job **{name}** in {env['name']} (`{rel}`). It goes live when this pull request is merged "
                f"into `{branch}`: merging only moves the file, nothing runs because of it.\n\n```yaml\n{text}```")
    try:
        pr = github_flow.create_pr(project, message, body, branch, head=head)
    except git_ops.GitError as exc:
        raise JobFileError(f"The branch {head} is on GitHub, but the pull request could not be opened: {exc}") from exc
    return {**pr, "file": rel, "yaml": text, "environment": env["name"], "branch": branch}


def _follow_renames(root: Path, paths: list[str], existing: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The jobs whose file now gives them another name: they stay the same job, with their history and variables."""
    out: dict[str, dict[str, Any]] = {}
    names: dict[str, str] = {}
    for rel in paths:
        try:
            names[rel] = str(parse((root / rel).read_text()).get("name"))
        except (JobFileError, OSError, ValueError):
            continue
    for job in existing.values():
        rel = job.get("source_file")
        if job.get("source") == REPO and rel in names and names[rel] not in existing and job["name"] not in names.values():
            out[rel] = job
    return out


def sync_env(project: dict[str, Any], env: dict[str, Any]) -> dict[str, Any]:
    """Make an environment's jobs match the files on its branch. Returns what changed, and the files
    that could not be read (those jobs are left as they were)."""
    # read the branch as it is now
    if environments.pull_latest(environments.deploy_view(project, env), env).get("state") == "busy":
        raise JobFileError(f"A job is running in {env['name']}, so its latest job files cannot be read yet. Sync again when it is done")
    root = environments.checkout(project, env)
    existing = {j["name"]: j for j in store.list_jobs(project["id"]) if env["id"] in jobs.envs_of(j) and j.get("kind", "job") == "job"}
    channels = {c["name"]: c["id"] for c in store.list_channels(project["id"])}
    result: dict[str, Any] = {"created": [], "updated": [], "removed": [], "errors": []}
    renamed = _follow_renames(root, files_in(root), existing)
    seen: set[str] = set()
    pending: list[tuple[int, list[str]]] = []
    for rel in files_in(root):
        data: Any = None
        try:
            data = parse((root / rel).read_text())
            run_after = [str(x) for x in data.get("run_after") or []]
            missing = [c for c in data.get("alert_channels") or [] if c not in channels]
            if missing:
                raise JobFileError("unknown alert channel(s): " + ", ".join(missing))
            if str(data.get("name")) in seen:
                raise JobFileError("another file already defines this job")
            mine = existing.get(str(data.get("name"))) or renamed.get(rel)
            fields = jobs.validate({
                "name": data.get("name"), "steps": data["steps"], "environment_ids": [env["id"]],
                **{k: data[k] for k in _FIELDS if k in data},
                "alert_channel_ids": [channels[c] for c in data.get("alert_channels") or []],
                "env_vars": [], "notify_url": (mine or {}).get("notify_url"),
            }, (mine or {}).get("id"), project["id"])
            fields["env_vars"] = (mine or {}).get("env_vars") or []  # variables are set in the app, not the repo
        except (JobFileError, jobs.JobError, ValueError, KeyError, TypeError) as exc:
            result["errors"].append({"file": rel, "error": str(exc)})
            if isinstance(data, dict) and data.get("name") in existing:
                seen.add(str(data["name"]))  # keep the job it defines as it was
            elif rel in renamed:
                seen.add(renamed[rel]["name"])
            continue
        fields.update(source=REPO, source_file=rel)
        if mine:
            keep = {k: v for k, v in fields.items() if k not in ("depends_on",)}
            store.update_job(mine["id"], **keep)
            result["updated"].append(fields["name"])
            job_id = mine["id"]
        else:
            fields["depends_on"] = []
            job_id = store.create_job(project["id"], "repo", **fields)["id"]
            result["created"].append(fields["name"])
        seen.add(fields["name"])
        pending.append((job_id, run_after))
    by_name = {j["name"]: j["id"] for j in store.list_jobs(project["id"]) if env["id"] in jobs.envs_of(j)}
    for job_id, run_after in pending:
        deps = []
        for name in run_after:
            if name not in by_name:
                result["errors"].append({"file": store.get_job(job_id)["source_file"], "error": f"run_after: no job named {name!r} in {env['name']}"})
            elif by_name[name] != job_id:
                deps.append(by_name[name])
        try:
            deps = sorted(set(deps))
            graph = {j["id"]: set(j["depends_on"]) for j in store.list_jobs()}
            graph[job_id] = set(deps)
            if jobs._has_cycle(graph):
                raise jobs.JobError("run_after would create a cycle")
            store.update_job(job_id, depends_on=deps)
        except jobs.JobError as exc:
            result["errors"].append({"file": store.get_job(job_id)["source_file"], "error": str(exc)})
    for name, job in existing.items():  # a file that is gone takes its job out of service
        if job.get("source") == REPO and name not in seen and job["id"] not in {jid for jid, _ in pending}:
            store.update_job(job["id"], enabled=False, source=GONE, next_run_at=None)
            result["removed"].append(name)
    return result


def enabled() -> bool:
    """Jobs as files is the default. ELTMO_JOBS_FROM_FILES=off lets admins edit Staging and Production
    jobs in the app instead, for installs without a reviewed repo."""
    return (config.env("ELTMO_JOBS_FROM_FILES") or "on").lower() not in ("0", "off", "false", "no")


def locked(env: dict[str, Any] | None) -> bool:
    """Jobs of every environment above Development come from files."""
    return enabled() and bool(env) and env["kind"] != "development"
