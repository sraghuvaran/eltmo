"""Slim CI for pull requests.

When a pull request is opened or updated on GitHub (a webhook), or when someone starts it by
hand for a branch or PR number, Eltmo:

1. checks out the pull request's code (data_dir/ci/<project>/<pr-N or branch>),
2. builds what changed, its children and everything they need (`dbt build --select
   +state:modified+ --state <production state>`) into a schema of its own, e.g. dbt_ci_pr_42,
   so nothing is read from production,
3. works out the impact of the change (what changed, what sits downstream, what may break),
4. compares the data of each changed model with production (data diff),
5. reports a commit status and one pull request comment on GitHub, kept up to date.

When the pull request closes, its CI schemas and checkout are removed, and when it merged, the
project's merge job (if one is set) runs, e.g. to build the changes in production.

A newer push to the same pull request cancels the CI run still going for the older one.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import shutil
import threading
from pathlib import Path
from typing import Any

import yaml

from . import access, alerts, artifacts, auth, bi, config, connections, contract_checks, environments, failures, filelock, git_ops, governance, impact, jobs, packages, quality, reportlineage, runner, store, upgrading, vault

log = logging.getLogger("eltmo.ci")
SECRET_KEY = "github_webhook_secret"
MARKER = "<!-- eltmo-ci -->"
OLD_MARKER = "<!-- datakiln-ci -->"  # in comments from before the rename, which are updated in place
STATUS_CONTEXT = "Eltmo CI"
OLD_STATUS_CONTEXT = "DataKiln CI"  # still reported too: GitHub branch rules may require it by this name
DEFAULTS: dict[str, Any] = {
    "enabled": False,         # run on GitHub pull request events
    "check_envs": None,       # ids of the environments whose branch pull requests get checked (default: production only)
    "compare_env_id": None,   # the environment to compare with when a pull request's base is no environment's branch
    "target": None,           # the connection CI builds with (default: the compared environment's)
    "schema_prefix": "dbt_ci",
    "command": "build",
    "select": "+state:modified+",
    "data_diff": True,
    "diff_limit": 10,
    "lint": True,             # SQLFluff on the changed models, with the rules in the pull request's .sqlfluff
    "lint_blocks": False,     # fail the check when the changed models have style problems
    "comment": True,          # post a pull request comment
    "status_check": True,     # set a commit status
    "merge_job_id": None,     # a job to run when a pull request merges
    "drop_on_close": True,
}
_active: dict[tuple[int, str], tuple[int, asyncio.Task]] = {}  # (project, key) -> (ci run id, task)
_locks: dict[str, threading.Lock] = {}


class CIError(ValueError):
    pass


# ---- settings -----------------------------------------------------------------------------------

def settings(project_id: int) -> dict[str, Any]:
    raw = store.get_setting(f"ci:{project_id}")
    return {**DEFAULTS, **(json.loads(raw) if raw else {})}


def save_settings(project: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    out = settings(project["id"])
    for key, default in DEFAULTS.items():
        if key not in fields:
            continue
        value = fields[key]
        if isinstance(default, bool):
            value = bool(value)
        out[key] = value
    envs = {e["id"]: e for e in store.list_environments(project["id"])}
    if out.get("check_envs") is not None:
        ids = sorted({int(i) for i in out["check_envs"]})
        if any(i not in envs or envs[i]["kind"] == "development" for i in ids):
            raise CIError("Pull requests can be checked into the staging and production environments of this project")
        out["check_envs"] = ids
    if out["compare_env_id"] is not None:
        out["compare_env_id"] = int(out["compare_env_id"])
        env = envs.get(out["compare_env_id"])
        if not env or env["kind"] == "development":
            raise CIError("Compare with a staging or production environment of this project")
    out["target"] = (out.get("target") or "").strip() or None
    if out["target"]:
        names = {c["name"] for c in connections.list_connections(project).get("connections") or []}
        if out["target"] not in names:
            raise CIError(f"There is no connection named {out['target']!r}")
    prefix = str(out.get("schema_prefix") or "").strip().lower()
    if not re.match(r"^[a-z_][a-z0-9_]{0,30}$", prefix):
        raise CIError("The schema prefix is letters, numbers and _, up to 31 characters")
    out["schema_prefix"] = prefix
    if out["command"] not in ("build", "run", "test"):
        raise CIError("CI runs dbt build, run or test")
    out["select"] = str(out.get("select") or "").strip() or "+state:modified+"
    if out["select"] == "state:modified+":  # the old default needed --defer; build the parents too
        out["select"] = "+state:modified+"
    runner.build_args({"path": ".", "profiles_dir": "."}, "build", select=out["select"])  # rejects unsafe text
    out["diff_limit"] = max(0, min(int(out.get("diff_limit") or 0), 50))
    if out["merge_job_id"] not in (None, ""):
        job = store.get_job(int(out["merge_job_id"]))
        if not job or job["project_id"] != project["id"]:
            raise CIError("The merge job must be a job of this project")
        out["merge_job_id"] = job["id"]
    else:
        out["merge_job_id"] = None
    store.set_setting(f"ci:{project['id']}", json.dumps(out))
    return out


def base_env(project_id: int, base_ref: str | None) -> dict[str, Any] | None:
    """The staging or production environment whose branch a pull request goes into."""
    if not base_ref:
        return None
    return next((e for e in store.list_environments(project_id)
                 if e["kind"] != "development" and e.get("branch") == base_ref), None)


def wants_check(project_id: int, conf: dict[str, Any], base_ref: str | None) -> bool:
    """Pull requests into the checked environments' branches (production's, unless chosen otherwise)."""
    env = base_env(project_id, base_ref)
    if not env:
        return False
    ids = conf.get("check_envs")
    if ids is None:
        return env["kind"] == "production"
    return env["id"] in ids


def compare_env(project_id: int, conf: dict[str, Any] | None = None, base_ref: str | None = None) -> dict[str, Any] | None:
    """What a pull request is compared with: the environment it goes into, else the configured one."""
    conf = conf or settings(project_id)
    env = base_env(project_id, base_ref)
    if env:
        return env
    envs = store.list_environments(project_id)
    if conf.get("compare_env_id"):
        return next((e for e in envs if e["id"] == conf["compare_env_id"]), None)
    return next((e for e in envs if e["kind"] == "production"), None)


def webhook_secret() -> str | None:
    return vault.decrypt(store.get_setting(SECRET_KEY))


def new_webhook_secret() -> str:
    value = secrets.token_hex(24)
    store.set_setting(SECRET_KEY, vault.encrypt(value))
    return value


def verify_signature(body: bytes, header: str | None) -> bool:
    secret = webhook_secret()
    if not secret or not header or not header.startswith("sha256="):
        return False
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, header[len("sha256="):])


# ---- where a pull request is built ------------------------------------------------------------

def run_key(pr_number: int | None, branch: str | None) -> str:
    if pr_number:
        return f"pr-{int(pr_number)}"
    slug = re.sub(r"[^a-z0-9]+", "_", (branch or "").lower()).strip("_")[:40] or "branch"
    return f"br-{slug}"


def schema_for(conf: dict[str, Any], key: str) -> str:
    return f"{conf['schema_prefix']}_{key.replace('-', '_')}"[:63]


def checkout_root(project_id: int, key: str) -> Path:
    return config.data_dir() / "ci" / str(project_id) / key


def _checkout(project: dict[str, Any], key: str, pr_number: int | None, branch: str | None,
              sha: str | None) -> tuple[Path, str]:
    """Check out the pull request's code. Returns the dbt project folder and the commit built."""
    main_root = git_ops.repo_root(project)
    if not main_root:
        raise CIError("CI needs the project to be in a git repository")
    root = checkout_root(project["id"], key)
    with filelock.locked(root):
        if not (root / ".git").exists():
            shutil.rmtree(root, ignore_errors=True)
            root.parent.mkdir(parents=True, exist_ok=True)
            git_ops.git(["clone", "--quiet", "--no-checkout", "--", str(main_root), str(root)], None, timeout=600)
            try:
                origin = git_ops.git(["remote", "get-url", "origin"], main_root).strip()
                git_ops.git(["remote", "set-url", "origin", origin], root)
            except git_ops.GitError:
                pass
        ref = f"refs/pull/{int(pr_number)}/head" if pr_number else branch
        fetched = False
        try:
            git_ops.git(["fetch", "--quiet", "origin", ref], root, network=True, timeout=300)
            fetched = True
        except git_ops.GitError:
            if pr_number:
                raise CIError(f"Could not fetch pull request #{pr_number} from origin") from None
        try:
            if sha and _has_commit(root, sha):
                git_ops.git(["checkout", "--quiet", "--force", "--detach", sha], root)
            elif fetched:
                git_ops.git(["checkout", "--quiet", "--force", "--detach", "FETCH_HEAD"], root)
            else:  # a local branch of the main checkout
                git_ops.git(["fetch", "--quiet", str(main_root), branch], root)
                git_ops.git(["checkout", "--quiet", "--force", "--detach", "FETCH_HEAD"], root)
        except git_ops.GitError as exc:
            raise CIError(f"Could not check out {ref}: {exc}") from exc
        git_ops.git(["clean", "-fdq", "-e", "dbt_packages", "-e", "target", "-e", "package-lock.yml"], root)
        head = git_ops.git(["rev-parse", "HEAD"], root).strip()
    sub = Path(project["path"]).resolve().relative_to(main_root.resolve())
    folder = root / sub
    if not folder.exists():
        raise CIError(f"The pull request has no folder {sub}")
    src = Path(project["path"]) / "dbt_packages"
    if src.is_dir() and not (folder / "dbt_packages").exists():
        shutil.copytree(src, folder / "dbt_packages", symlinks=True)
    lockfile = Path(project["path"]) / "package-lock.yml"
    if lockfile.exists() and not (folder / "package-lock.yml").exists():
        shutil.copy2(lockfile, folder / "package-lock.yml")
    return folder, head


def _has_commit(root: Path, sha: str) -> bool:
    try:
        git_ops.git(["cat-file", "-e", f"{sha}^{{commit}}"], root)
        return True
    except git_ops.GitError:
        return False


def ci_view(project: dict[str, Any], folder: Path, key: str, conf: dict[str, Any],
            env: dict[str, Any] | None) -> dict[str, Any]:
    """The project as a CI run builds it: the compared environment's connection and variables,
    with the schema swapped for the pull request's own."""
    view = environments.deploy_view(project, env, create=False) if env else {**project, "_user": None}
    view.update(path=str(folder), workspace=f"ci:{key}", read_only=True, main_path=project["path"])
    view["profiles_dir"] = project.get("profiles_dir") or str(connections.profiles_dir(project))
    if conf.get("target"):
        view["target"] = conf["target"]
    if env and (environments.state_dir(env) / "manifest.json").exists():
        view["_compare_state"] = str(environments.state_dir(env))
    _overlay_schema(view, key, schema_for(conf, key))
    return view


def _overlay_schema(view: dict[str, Any], key: str, schema: str) -> None:
    pdir = Path(view["profiles_dir"])
    data = yaml.safe_load((pdir / "profiles.yml").read_text()) if (pdir / "profiles.yml").exists() else None
    if not data:
        raise CIError(f"No profiles.yml in {pdir}")
    name = connections.profile_name(view)
    profile = data.get(name) or {}
    target = view.get("target") or profile.get("target")
    output = dict((profile.get("outputs") or {}).get(target) or {})
    if not output:
        raise CIError(f"The profile has no target {target!r}")
    if "dataset" in output and "schema" not in output:
        output["dataset"] = schema  # BigQuery
    else:
        output["schema"] = schema
    profile = {**profile, "target": target, "outputs": {**profile.get("outputs", {}), target: output}}
    out_dir = config.data_dir() / "profiles" / str(view["id"]) / "ci" / key
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "profiles.yml"
    out_file.write_text(yaml.safe_dump({name: profile}, sort_keys=False))
    out_file.chmod(0o600)
    view["profiles_dir"] = str(out_dir)
    view["target"] = target


# ---- running ---------------------------------------------------------------------------------------

def public(ci: dict[str, Any]) -> dict[str, Any]:
    out = dict(ci)
    out["key"] = run_key(ci.get("pr_number"), ci.get("head_ref"))
    return out


async def trigger(project: dict[str, Any], *, pr_number: int | None = None, branch: str | None = None,
                  sha: str | None = None, title: str | None = None, base_ref: str | None = None,
                  author: str | None = None, trigger_name: str = "manual") -> dict[str, Any]:
    if not pr_number and not branch:
        raise CIError("Give a pull request number or a branch")
    if branch:
        branch = git_ops.valid_branch(branch)
    key = run_key(pr_number, branch)
    old = _active.get((project["id"], key))
    if old and not old[1].done():
        old[1].cancel()
        try:
            await asyncio.wait_for(asyncio.shield(old[1]), 30)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass
        store.update_ci_run(old[0], status="cancelled", error="A newer push replaced this run",
                            finished_at=store.now())
    conf = settings(project["id"])
    env = compare_env(project["id"], conf, base_ref)
    ci = store.create_ci_run(project["id"], pr_number=pr_number, title=title, head_ref=branch or f"pull/{pr_number}",
                             head_sha=sha, base_ref=base_ref, author=author, trigger=trigger_name, status="queued",
                             schema_name=schema_for(conf, key), compare_env=env["name"] if env else None)
    task = asyncio.create_task(_run(ci["id"]))
    _active[(project["id"], key)] = (ci["id"], task)
    return public(ci)


async def wait(ci_id: int) -> None:
    for run_id, task in list(_active.values()):
        if run_id == ci_id:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                pass


async def cancel(ci_id: int) -> bool:
    for run_id, task in list(_active.values()):
        if run_id == ci_id and not task.done():
            task.cancel()
            return True
    return False


def _failed(what: str, run_id: int) -> str:
    """Said in the pull request's comment too, so it names what broke instead of only pointing at a log."""
    return f"{what} failed. {failures.step_headline(run_id) or 'See the log'}"


async def _run(ci_id: int) -> None:
    auth.set_current(None)  # CI runs as the service, with the shared GitHub token
    ci = store.get_ci_run(ci_id)
    assert ci is not None
    project = store.get_project(ci["project_id"])
    key = run_key(ci["pr_number"], None if ci["pr_number"] else ci["head_ref"])
    run_ids: list[int] = []
    status, error, result, diff = "error", None, None, None
    current: int | None = None
    store.update_ci_run(ci_id, status="running", started_at=store.now())
    try:
        if not project:
            raise CIError("The project was deleted")
        conf = settings(project["id"])
        env = compare_env(project["id"], conf, ci.get("base_ref"))
        branch = None if ci["pr_number"] else ci["head_ref"]
        folder, sha = await asyncio.to_thread(_checkout, project, key, ci["pr_number"], branch, ci["head_sha"])
        store.update_ci_run(ci_id, head_sha=sha)
        ci["head_sha"] = sha
        await asyncio.to_thread(_report, project, ci_id, "pending", "Building the changed models")
        view = ci_view(project, folder, key, conf, env)
        state = view.get("_compare_state")

        if await asyncio.to_thread(packages.deps_stale, view):  # the pull request's own packages
            current = await runner.start(view, "deps", source="ci")
            run_ids.append(current)
            store.update_ci_run(ci_id, run_ids=run_ids)
            if await runner.wait(current, 600) != "success":
                current = None
                raise CIError(_failed("Installing the dbt packages", run_ids[-1]))
            await asyncio.to_thread(packages.mark_installed, view)
        current = await runner.start(view, "parse", source="ci")
        run_ids.append(current)
        store.update_ci_run(ci_id, run_ids=run_ids)
        if await runner.wait(current) != "success":
            current = None
            raise CIError(_failed("dbt parse", run_ids[-1]))
        current = None
        head = artifacts.manifest(view) or {}
        base = _load(Path(state) / "manifest.json") if state else None
        result = impact.analyze(base, head)
        result["schema"] = schema_for(conf, key)
        result["governance"] = governance.ci_check(project, base, head)
        try:
            result["governance"] = contract_checks.ci_merge(project, folder, ci.get("base_ref"), head, result["governance"])
        except Exception:  # noqa: BLE001 - contracts are advisory if they cannot be read; never fail the build for it
            log.exception("contract check failed for CI run %s", ci_id)
        try:
            dashboards = bi.affected(project, result, base, head) + reportlineage.affected(view, result, base, head)
            if dashboards:
                bi.apply_to_impact(result, dashboards)
            label = f"PR #{ci['pr_number']}" if ci.get("pr_number") else (ci.get("head_ref") or "this branch")
            await asyncio.to_thread(alerts.dashboards_at_risk, project["id"], ci_id, label, dashboards,
                                    f"{config.public_url()}/p/{project['id']}/ci")
        except Exception:  # noqa: BLE001 - dashboards are an addition; never fail the build for them
            log.exception("dashboard impact failed for CI run %s", ci_id)
        store.update_ci_run(ci_id, impact=result)

        lint = await _lint_changed(view, result) if conf["lint"] else None
        if lint is not None:
            result["lint"] = lint
            store.update_ci_run(ci_id, impact=result)

        nothing = base is not None and not any(m["change"] != "removed" for m in result["modified"])
        if nothing:
            status = "success"
            result["note"] = "No models changed, so there was nothing to build."
            store.update_ci_run(ci_id, impact=result)
        else:
            select = conf["select"] if state else ""
            current = await runner.start(view, conf["command"], source="ci", select=select,
                                         state=state)
            run_ids.append(current)
            store.update_ci_run(ci_id, run_ids=run_ids)
            build_status = await runner.wait(current)
            current = None
            if build_status == "cancelled":
                raise asyncio.CancelledError
            status = "success" if build_status == "success" else "failed"
            if status == "failed":
                error = _failed(f"dbt {conf['command']}", run_ids[-1])
            head = artifacts.manifest(view) or head
            if base is not None and conf["data_diff"] and conf["diff_limit"]:
                diff = await asyncio.to_thread(impact.data_diff, view, base, head, result, conf["diff_limit"])
                store.update_ci_run(ci_id, data_diff=diff)
        lint = (result or {}).get("lint") or {}
        if conf["lint_blocks"] and status == "success" and lint.get("errors"):
            status, error = "failed", f"{lint['errors']} SQL style problems in the changed models (SQLFluff)"
    except asyncio.CancelledError:
        status, error = "cancelled", "Cancelled"
        if current is not None:
            await runner.cancel(current)
    except Exception as exc:  # noqa: BLE001
        status, error = "error", str(exc)
        log.warning("CI run %s failed: %s", ci_id, exc)
    finally:
        store.update_ci_run(ci_id, status=status, error=error, finished_at=store.now(), run_ids=run_ids)
        for k, (rid, _task) in list(_active.items()):
            if rid == ci_id:
                _active.pop(k, None)
    if project and status != "cancelled":
        state_word = {"success": "success", "failed": "failure"}.get(status, "error")
        final = store.get_ci_run(ci_id)
        line = _summary_line(final)
        if state_word == "success" and awaiting_approval(final):
            state_word, line = "failure", "Breaking change to a public or contracted model: waiting for admin approval"
        await asyncio.to_thread(_report, project, ci_id, state_word, line)


async def _lint_changed(view: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Lint the models this pull request adds or changes. A lint failure never fails the run."""
    files = sorted({m["path"] for m in result.get("modified") or []
                    if m.get("change") != "removed" and m.get("resource_type") == "model"
                    and (m.get("path") or "").endswith(".sql")})
    try:
        res = await asyncio.to_thread(quality.lint_files, view, files)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:300], "total": 0, "errors": 0, "checked": 0, "files": []}
    shown, budget = [], 200  # keep the stored result small
    for f in res["files"]:
        vs = [{k: v[k] for k in ("line", "col", "code", "name", "message", "warning", "fixable", "explain", "hint")}
              for v in f["violations"]][:budget]
        budget -= len(vs)
        shown.append({"file": f["file"], "count": f["count"], "fixable": f["fixable"], "violations": vs})
        if budget <= 0:
            break
    errors = sum(1 for f in res["files"] for v in f["violations"] if not v["warning"])
    return {"total": res["total"], "errors": errors, "checked": res["checked"], "fixable": res["fixable"],
            "dialect": res["dialect"], "own_config": res["own_config"], "files": shown,
            "by_rule": [{k: r[k] for k in ("code", "count", "fixable", "explain", "hint")} for r in res["by_rule"][:20]]}


def _load(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


# ---- reporting to GitHub ---------------------------------------------------------------------------

def _github(project: dict[str, Any]) -> tuple[str, str] | None:
    root = git_ops.repo_root(project)
    if not root:
        return None
    try:
        return git_ops.github_repo(git_ops.git(["remote", "get-url", "origin"], root).strip())
    except git_ops.GitError:
        return None


def run_url(ci: dict[str, Any]) -> str:
    return f"{config.public_url()}/p/{ci['project_id']}/ci/{ci['id']}"


def awaiting_approval(ci: dict[str, Any] | None) -> bool:
    gov = ((ci or {}).get("impact") or {}).get("governance") or {}
    return bool(gov.get("needs_approval") and not gov.get("approved_by"))


def approve_breaking(project: dict[str, Any], ci_id: int, user: dict[str, Any] | None) -> dict[str, Any]:
    """A project admin accepts the breaking changes of a pull request, which turns the check green."""
    ci = store.get_ci_run(ci_id)
    if not ci or ci["project_id"] != project["id"]:
        raise CIError("CI run not found")
    gov = (ci.get("impact") or {}).get("governance") or {}
    if not gov.get("needs_approval"):
        raise CIError("This run has no breaking changes that need approval")
    if not access.has(access.project_role(user, project), "admin"):
        raise CIError("Only a project admin can approve breaking changes")
    if gov.get("approved_by"):
        return public(ci)
    impact_ = ci["impact"]
    impact_["governance"] = {**gov, "approved_by": (user or {}).get("username") or "local", "approved_at": store.now()}
    store.update_ci_run(ci_id, impact=impact_)
    fresh = store.get_ci_run(ci_id)
    if fresh["status"] == "success":
        _report(project, ci_id, "success", _summary_line(fresh))
    return public(fresh)


def _summary_line(ci: dict[str, Any] | None) -> str:
    if not ci:
        return ""
    if ci["status"] in ("error", "cancelled"):
        return (ci.get("error") or ci["status"])[:130]
    c = (ci.get("impact") or {}).get("counts") or {}
    text = (f"{c.get('added', 0) + c.get('modified', 0)} changed, {c.get('downstream', 0)} downstream"
            if c else "built")
    if ci["status"] == "failed":
        text = "dbt failed; " + text
    style = ((ci.get("impact") or {}).get("lint") or {}).get("total")
    if style:
        text += f", {style} SQL style problems"
    breaking = len((ci.get("impact") or {}).get("breaking") or [])
    if breaking:
        text += f", {breaking} possibly breaking"
    gov = (ci.get("impact") or {}).get("governance") or {}
    if gov.get("breaking"):
        text += ", breaking change approved" if gov.get("approved_by") else ", breaking change needs approval"
    return text[:140]


def _report(project: dict[str, Any], ci_id: int, state: str, description: str) -> None:
    """Set the commit status and update the pull request comment. Never fails the run."""
    ci = store.get_ci_run(ci_id)
    conf = settings(project["id"])
    repo = _github(project)
    token = git_ops.api_token(repo)
    if not ci or not repo or not token:
        return
    owner, name = repo
    try:
        if conf["status_check"] and ci.get("head_sha"):
            for context in (STATUS_CONTEXT, OLD_STATUS_CONTEXT):
                git_ops._github(token, "POST", f"/repos/{owner}/{name}/statuses/{ci['head_sha']}", {
                    "state": state, "context": f"{context} ({project['name']})"[:100],
                    "description": description[:140], "target_url": run_url(ci)})
        if conf["comment"] and ci.get("pr_number") and state != "pending":
            body = report_markdown(project, ci)
            existing = git_ops._github(token, "GET", f"/repos/{owner}/{name}/issues/{ci['pr_number']}/comments"
                                                     "?per_page=100")
            of_project = f"<!-- project:{project['id']} -->"
            marker = MARKER + of_project
            mine = next((c for c in existing if isinstance(c, dict)
                         and any(m + of_project in (c.get("body") or "") for m in (MARKER, OLD_MARKER))), None)
            if mine:
                git_ops._github(token, "PATCH", f"/repos/{owner}/{name}/issues/comments/{mine['id']}",
                                {"body": marker + "\n" + body})
            else:
                git_ops._github(token, "POST", f"/repos/{owner}/{name}/issues/{ci['pr_number']}/comments",
                                {"body": marker + "\n" + body})
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not report CI run %s to GitHub: %s", ci_id, exc)


def report_markdown(project: dict[str, Any], ci: dict[str, Any]) -> str:
    icon = {"success": "✅", "failed": "❌", "error": "⚠️", "cancelled": "⏹️"}.get(ci["status"], "⏳")
    lines = [f"### {icon} Eltmo CI: {project['name']}", ""]
    res = ci.get("impact") or {}
    c = res.get("counts") or {}
    if ci.get("error"):
        lines += [f"**{ci['error']}**", ""]
    if res.get("note"):
        lines += [res["note"], ""]
    if c:
        lines.append(f"**{c.get('added', 0)}** added, **{c.get('modified', 0)}** modified, "
                     f"**{c.get('removed', 0)}** removed; **{c.get('downstream', 0)}** downstream "
                     f"({c.get('exposures', 0)} exposures, {c.get('metrics', 0)} metrics) and "
                     f"{c.get('tests', 0)} tests affected. Built in `{ci.get('schema_name')}`, compared with "
                     f"{ci.get('compare_env') or 'nothing'}.")
        lines.append("")
    if res.get("breaking"):
        lines.append("**Possibly breaking**")
        for b in res["breaking"]:
            readers = ", ".join(r.split(".")[-1] for r in b["readers"][:8])
            lines.append(f"- `{b['name']}`: {b['reason']} (read by {readers})")
        lines.append("")
    if res.get("dashboards"):
        lines.append("**Dashboards and reports that read changed models**")
        for d in res["dashboards"][:15]:
            who = f", owner {d['owner']}" if d.get("owner") else ""
            what = "; ".join(d["reasons"]) if d["reasons"] else "reads " + ", ".join(d["models"][:4])
            name = f"[{d['name']}]({d['url']})" if d.get("url") else d["name"]
            lines.append(f"- {'⚠️ ' if d['severity'] == 'breaking' else ''}{name}{who}: {what}")
        lines.append("")
    gov = res.get("governance") or {}
    if gov.get("breaking"):
        lines.append("**Breaking changes to public or contracted models**")
        for b in gov["breaking"]:
            who = (f"read by {b['reader_count']}: {', '.join(b['readers'][:6])}" if b.get("reader_count")
                   else "no registered readers")
            lines.append(f"- `{b['name']}`: {'; '.join(b['reasons'])} ({who})")
            if b.get("advice"):
                lines.append(f"  {b['advice']}")
        if gov.get("approved_by"):
            lines.append(f"\nApproved by **{gov['approved_by']}**.")
        elif gov.get("needs_approval"):
            lines.append("\n⛔ **A project admin must approve these in Eltmo before this check passes.** "
                         "Prefer a new model version with a `deprecation_date` on the old one.")
        lines.append("")
    published = (gov.get("contracts") or {}).get("changes") or []
    if published:
        lines.append("**Data contract changes**")
        for c in published:
            kind = "breaking, new major version" if c["breaking"] else "compatible"
            who = f"; consumers to tell: {', '.join(c['consumers'][:8])}" if c["consumers"] else ""
            lines.append(f"- `{c['contract']}` {c['from']} to {c['to']} ({kind}){who}")
        lines.append("")
    changed = res.get("modified") or []
    if changed:
        lines += ["| Change | Node | Type | Why |", "| --- | --- | --- | --- |"]
        for m in changed[:30]:
            lines.append(f"| {m['change']} | `{m['name']}` | {m['resource_type']} | {', '.join(m['reasons']) or ''} |")
        if len(changed) > 30:
            lines.append(f"| | and {len(changed) - 30} more | | |")
        lines.append("")
    diffs = [d for d in (ci.get("data_diff") or []) if not d.get("skipped")]
    if diffs:
        against = ci.get("compare_env") or "production"
        lines += [f"**Data diff against {against}**", "",
                  f"| Model | Rows ({against} → PR) | Added | Removed | Changed | Columns |", "| --- | --- | --- | --- | --- | --- |"]
        for d in diffs:
            if d.get("error"):
                lines.append(f"| `{d['name']}` | {d['error']} | | | | |")
                continue
            cols = []
            if d.get("columns_added"):
                cols.append("+" + ", +".join(d["columns_added"]))
            if d.get("columns_removed"):
                cols.append("-" + ", -".join(d["columns_removed"]))
            if d.get("changed_by_column"):
                cols.append("changed: " + ", ".join(f"{k} ({v})" for k, v in list(d["changed_by_column"].items())[:6]))
            fmt = lambda v: "" if v is None else f"{v:,}"  # noqa: E731
            lines.append(f"| `{d['name']}` | {fmt(d.get('base_rows'))} → {fmt(d.get('head_rows'))} | "
                         f"{fmt(d.get('added'))} | {fmt(d.get('removed'))} | {fmt(d.get('changed'))} | "
                         f"{'; '.join(cols) or d.get('note', '')} |")
        lines.append("")
    lint = res.get("lint") or {}
    if lint.get("error"):
        lines += [f"SQL style check could not run: {lint['error']}", ""]
    elif lint.get("total"):
        lines += [f"**SQL style (SQLFluff): {lint['total']} problems in the changed models**"
                  f" ({lint.get('fixable', 0)} can be fixed automatically; open the run, or use Quality → Fix in Eltmo).", "",
                  "| File | Line | Rule | What is wrong | How to fix |", "| --- | --- | --- | --- | --- |"]
        rows = 0
        for f in lint["files"]:
            for v in f["violations"]:
                if rows >= 25:
                    break
                lines.append(f"| `{f['file']}` | {v['line']} | {v['code']} | {v['message']} | {v['hint']} |".replace("\n", " "))
                rows += 1
        if lint["total"] > rows:
            lines.append(f"| | | | and {lint['total'] - rows} more | |")
        lines.append("")
    lines.append(f"[Open in Eltmo]({run_url(ci)})")
    return "\n".join(lines)


# ---- pull request closed -------------------------------------------------------------------------------

def cleanup(project: dict[str, Any], key: str) -> list[str]:
    """Drop the schemas a pull request's CI runs built, and remove its checkout. Returns the schemas."""
    conf = settings(project["id"])
    root = checkout_root(project["id"], key)
    schema = schema_for(conf, key)
    dropped: list[str] = []
    main_root = git_ops.repo_root(project)
    folder = root
    if main_root and root.exists():
        folder = root / Path(project["path"]).resolve().relative_to(main_root.resolve())
    view = None
    if folder.exists():
        try:
            base_ref = None
            if key.startswith("pr-"):
                last = store.list_ci_runs(project["id"], limit=1, pr_number=int(key[3:]))
                base_ref = last[0].get("base_ref") if last else None
            view = ci_view(project, folder, key, conf, compare_env(project["id"], conf, base_ref))
        except Exception:  # noqa: BLE001
            view = None
    if view:
        head = artifacts.manifest(view) or {}
        found = {(n.get("database"), n.get("schema")) for n in (head.get("nodes") or {}).values()
                 if str(n.get("schema") or "").lower() == schema.lower()
                 or str(n.get("schema") or "").lower().startswith(schema.lower() + "_")}
        for database, name in sorted(found, key=str):
            fold = connections.adapter_for(view)[0].relation_name
            rel = ".".join(impact._q(fold(str(p))) for p in (database, name) if p)
            try:
                connections.query(view, f"DROP SCHEMA IF EXISTS {rel} CASCADE", portable=True, write=True)
                dropped.append(name)
            except Exception as exc:  # noqa: BLE001
                log.warning("Could not drop CI schema %s: %s", rel, exc)
    shutil.rmtree(root, ignore_errors=True)
    shutil.rmtree(config.data_dir() / "profiles" / str(project["id"]) / "ci" / key, ignore_errors=True)
    return dropped


# ---- GitHub webhooks ------------------------------------------------------------------------------------

def projects_for_repo(full_name: str) -> list[dict[str, Any]]:
    out = []
    for project in store.list_projects():
        repo = _github(project)
        if repo and f"{repo[0]}/{repo[1]}".lower() == full_name.lower():
            out.append(project)
    return out


async def handle_webhook(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    auth.set_current(None)
    if event == "ping":
        return {"ok": True, "message": "pong"}
    if event != "pull_request":
        return {"ok": True, "ignored": event}
    action = payload.get("action")
    pr = payload.get("pull_request") or {}
    number = pr.get("number") or payload.get("number")
    full_name = (payload.get("repository") or {}).get("full_name") or ""
    started, cleaned, merged_jobs = [], [], []
    for project in projects_for_repo(full_name):
        conf = settings(project["id"])
        if action in ("opened", "reopened", "synchronize", "ready_for_review") and conf["enabled"]:
            if pr.get("draft") and action != "ready_for_review":
                continue
            if not wants_check(project["id"], conf, (pr.get("base") or {}).get("ref")):
                continue
            ci = await trigger(project, pr_number=int(number), sha=(pr.get("head") or {}).get("sha"),
                               title=pr.get("title"), base_ref=(pr.get("base") or {}).get("ref"),
                               author=(pr.get("user") or {}).get("login"), trigger_name="github")
            started.append(ci["id"])
        elif action == "closed":
            key = run_key(int(number), None)
            old = _active.get((project["id"], key))
            if old and not old[1].done():
                old[1].cancel()
            if conf["drop_on_close"]:
                await asyncio.to_thread(cleanup, project, key)
                cleaned.append(project["id"])
            if pr.get("merged") and conf.get("merge_job_id"):
                job = store.get_job(conf["merge_job_id"])
                if job and job["enabled"]:
                    jr = await jobs.trigger(job, "merge", f"PR #{number}")
                    merged_jobs.append(jr["id"])
    return {"ok": True, "ci_runs": started, "cleaned_projects": cleaned, "merge_job_runs": merged_jobs}


# ---- finding pull requests without a webhook --------------------------------------------------------

POLL_SECONDS = 60


def latest_by_pr(project_id: int) -> dict[int, dict[str, Any]]:
    """The newest CI run of each pull request, for the Deploy page."""
    out: dict[int, dict[str, Any]] = {}
    for r in store.list_ci_runs(project_id, limit=200):
        if r.get("pr_number") and r["pr_number"] not in out:
            out[r["pr_number"]] = r
    return out


async def poll_once() -> list[int]:
    """Check every open pull request into a checked environment's branch that has no CI run for its
    latest commit. This is how checks start when GitHub cannot reach the webhook (no public URL)."""
    auth.set_current(None)
    started: list[int] = []
    for project in store.list_projects():
        conf = settings(project["id"])
        repo = _github(project)
        token = git_ops.api_token(repo) if repo else None
        if not conf["enabled"] or not repo or not token:
            continue
        try:
            pulls = await asyncio.to_thread(git_ops._github, token, "GET",
                                            f"/repos/{repo[0]}/{repo[1]}/pulls?state=open&per_page=50")
        except Exception as exc:  # noqa: BLE001
            log.debug("CI poll of %s/%s failed: %s", repo[0], repo[1], exc)
            continue
        for pr in pulls if isinstance(pulls, list) else []:
            base = (pr.get("base") or {}).get("ref")
            sha = (pr.get("head") or {}).get("sha")
            if pr.get("draft") or not sha or not wants_check(project["id"], conf, base):
                continue
            seen = store.list_ci_runs(project["id"], limit=20, pr_number=pr["number"])
            if any(r.get("head_sha") == sha and r["status"] != "cancelled" for r in seen):
                continue
            try:
                run = await trigger(project, pr_number=int(pr["number"]), sha=sha, title=pr.get("title"), base_ref=base,
                                    author=(pr.get("user") or {}).get("login"), trigger_name="poll")
                started.append(run["id"])
            except Exception as exc:  # noqa: BLE001
                log.warning("Could not start CI for PR #%s: %s", pr.get("number"), exc)
        if conf["drop_on_close"] and isinstance(pulls, list) and len(pulls) < 50:
            await _clean_closed(project, {int(p["number"]) for p in pulls})
    return started


async def _clean_closed(project: dict[str, Any], open_numbers: set[int]) -> list[int]:
    """Drop the schemas and checkout of pull requests that are no longer open (the webhook does this
    on `closed`; without a webhook the poller notices that the pull request has gone)."""
    cleaned: list[int] = []
    for number in {r["pr_number"] for r in store.list_ci_runs(project["id"], limit=200) if r.get("pr_number")}:
        key = run_key(number, None)
        if number in open_numbers or not checkout_root(project["id"], key).exists():
            continue
        old = _active.get((project["id"], key))
        if old and not old[1].done():
            continue
        try:
            await asyncio.to_thread(cleanup, project, key)
            cleaned.append(number)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not clean up CI for closed PR #%s: %s", number, exc)
    return cleaned


async def poll_loop() -> None:
    seconds = int(config.env("ELTMO_CI_POLL_SECONDS") or POLL_SECONDS)
    if seconds <= 0:
        return
    while True:
        await asyncio.sleep(seconds)
        try:
            if await asyncio.to_thread(upgrading.paused):
                continue  # pull requests are checked right after the upgrade
            await poll_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("CI poll failed")
