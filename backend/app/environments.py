"""Deployment environments: development, staging and production.

Each environment pairs a git branch with a dbt target (its own database connection), plus
dbt vars, environment variables and secrets. Staging and production each get their own
checkout of their branch (data_dir/environments/<project>/<env>), where their jobs run, so
the catalog, lineage, runs and observability of an environment always show what its jobs
last built. Viewing them in the app is read-only.

The development environment applies to developers' own workspaces: its target, vars and
env vars, plus each developer's own credentials (their user, password and schema).

After a successful job, an environment's manifest is kept as its "state", which developer
runs and pull request CI compare their changes with.
"""
from __future__ import annotations

import os
import re
import shutil
import threading
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import yaml

from . import artifacts, config, connections, filelock, git_ops, store, varsets, vault, workspaces

KINDS = ("development", "staging", "production")
MASK = "********"
NAME_OK = re.compile(r"^[A-Za-z0-9][\w \-]{0,39}$")
VAR_OK = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
CRED_FIELDS = ("user", "password", "schema")
CRED_SECRETS = {"password"}
HEADERS = ("x-eltmo-environment", "x-datakiln-environment")  # the second is from before the rename

# the environment a request asked to see (set from the request header)
selected: ContextVar[int | None] = ContextVar("eltmo_environment", default=None)
_locks: dict[str, threading.Lock] = {}


class EnvError(ValueError):
    pass


# ---- validation and display -------------------------------------------------------------

def validate(project: dict[str, Any], fields: dict[str, Any], env_id: int | None = None) -> dict[str, Any]:
    existing = store.get_environment(env_id) if env_id else None
    others = [e for e in store.list_environments(project["id"]) if e["id"] != env_id]
    name = (fields.get("name") or "").strip()
    if not NAME_OK.match(name):
        raise EnvError("Give the environment a short name (letters, numbers, spaces, '-' or '_')")
    if any(e["name"].lower() == name.lower() for e in others):
        raise EnvError(f"There is already an environment called {name}")
    kind = fields.get("kind") or "production"
    if kind not in KINDS:
        raise EnvError(f"Kind must be one of {', '.join(KINDS)}")
    if kind == "development" and any(e["kind"] == "development" for e in others):
        raise EnvError("A project has one development environment")
    if kind == "production" and any(e["kind"] == "production" for e in others):
        raise EnvError("A project has one Production environment. Add the others as Staging, QA, UAT and so on "
                       "(kind Staging): they sit between Development and Production in the order you set")
    branch = (fields.get("branch") or "").strip() or None
    if branch:
        branch = git_ops.valid_branch(branch)
    if kind != "development" and not branch and git_ops.repo_root(project):
        raise EnvError("Choose the git branch this environment deploys, e.g. main for production")
    target = (fields.get("target") or "").strip() or None
    if target:
        names = [c["name"] for c in connections.list_connections(project)["connections"]]
        if target not in names:
            raise EnvError(f"There is no connection called {target!r}; add it under Connections first")
    threads = fields.get("threads")
    threads = max(1, min(int(threads), 64)) if threads not in (None, "") else None
    dbt_vars = (fields.get("dbt_vars") or "").strip() or None
    if dbt_vars:
        try:
            parsed = yaml.safe_load(dbt_vars)
        except yaml.YAMLError as exc:
            raise EnvError(f"dbt vars are not valid YAML: {exc}") from exc
        if not isinstance(parsed, dict):
            raise EnvError("dbt vars must be a mapping, e.g. {start_date: '2024-01-01'}")
    try:
        env_vars = varsets.clean_env_vars(fields.get("env_vars"), (existing or {}).get("env_vars"))
    except varsets.VarsError as exc:
        raise EnvError(str(exc)) from exc
    pool = (fields.get("runner_pool") or "").strip() or None
    if pool and not re.match(r"^[a-z0-9][a-z0-9_-]{0,31}$", pool):
        raise EnvError("A runner pool name is lowercase letters, numbers, '-' and '_'")
    # each environment writes to a database of its own (a Development that already shares one can still be edited)
    settled = kind == "development" and existing and (existing.get("target") or None) == target
    if not settled and not shared_database_allowed():
        clash = shares_database(project, {"id": env_id, "target": target}, others)
        if clash:
            raise EnvError(f"{name} would write to the same database as {', '.join(clash)}. Give each environment "
                           "its own database: add a connection for it under Connections, then pick it here")
    merge_role = fields.get("merge_role") or None
    if merge_role not in (None, "developer", "admin"):
        raise EnvError("Who may merge must be developer or admin")
    develop_run = fields.get("develop_run") or None
    if develop_run not in (None, "off", "admin", "developer"):
        raise EnvError("Run from Develop must be off, admin or developer")
    from . import pools

    try:
        pools.check_environment(kind, pool, env_id)
    except pools.PoolError as exc:
        raise EnvError(str(exc)) from exc
    return {"name": name, "kind": kind, "branch": branch, "target": target, "threads": threads,
            "dbt_vars": dbt_vars, "env_vars": env_vars, 
            "approval": "none", "approvers": [], "approvals_needed": 1, "runner_pool": pool,
            "merge_role": merge_role, "develop_run": develop_run}  # no run sign-offs


def database_of(project: dict[str, Any], target: str | None) -> tuple | None:
    """Which database a connection writes to: (type, host, port, database). None when unknown."""
    try:
        out = connections.resolve(project, target)
    except Exception:  # noqa: BLE001 - no profile yet: nothing to compare
        return None
    db = out.get("dbname") or out.get("database") or out.get("path") or out.get("project") or out.get("catalog")
    return (str(out.get("type") or ""), str(out.get("host") or out.get("account") or ""),
            str(out.get("port") or ""), str(db or ""))


def shared_database_allowed() -> bool:
    """Only for demos and tests: let environments write to one database."""
    return (config.env("ELTMO_ALLOW_SHARED_DATABASE") or "").lower() in ("1", "on", "true", "yes")


def shares_database(project: dict[str, Any], env: dict[str, Any], envs: list[dict[str, Any]]) -> list[str]:
    """Names of the other environments that write to the same database as this one."""
    mine = database_of(project, env.get("target"))
    if not mine:
        return []
    return [e["name"] for e in envs if e["id"] != env.get("id") and database_of(project, e.get("target")) == mine]


def merge_role(env: dict[str, Any]) -> str:
    """The least role that may merge a pull request into this environment's branch: by default developers for
    the environments before Production and admins for Production. GitHub's own branch rules still apply."""
    return env.get("merge_role") or ("admin" if env["kind"] == "production" else "developer")


def develop_run_mode(env: dict[str, Any]) -> str:
    """Who may run dbt commands from Develop against this environment's connection: off, admin or developer.
    Production defaults to off and the environments before it to admins only."""
    return env.get("develop_run") or ("off" if env["kind"] == "production" else "admin")


def env_for_target(project_id: int, target: str | None) -> dict[str, Any] | None:
    """The staging or production environment that owns a connection, if any."""
    if not target:
        return None
    return next((e for e in store.list_environments(project_id)
                 if e["kind"] != "development" and e.get("target") == target), None)


def env_for_branch(project_id: int, branch: str | None) -> dict[str, Any] | None:
    """The staging or production environment deployed from a branch, if it has a connection."""
    if not branch:
        return None
    return next((e for e in store.list_environments(project_id)
                 if e["kind"] != "development" and e.get("branch") == branch and e.get("target")), None)


def run_denial(env: dict[str, Any], user: dict[str, Any]) -> str | None:
    """Why this person may not run dbt from Develop against the environment, or None when they may."""
    from . import access

    mode = develop_run_mode(env)
    if mode == "off":
        return (f"Running dbt from Develop is turned off for {env['name']}. An admin can allow it under "
                f"Environments > {env['name']} > Run from Develop. Until then, changes to it go through "
                "that environment's jobs.")
    role = access.project_role(user, env["project_id"], env["id"])
    if not access.has(role, "admin" if mode == "admin" else "developer"):
        who = "admins" if mode == "admin" else "developers"
        return f"{env['name']} lets only {who} run dbt from Develop. Ask an admin, or use that environment's jobs."
    return None


def run_view(main: dict[str, Any], env: dict[str, Any], user: dict[str, Any], dev: dict[str, Any]) -> dict[str, Any]:
    """The project a dbt command from Develop runs in when the person's workspace is on an environment's branch
    and that environment lets them run dbt from Develop.

    `dev` is the caller's own development view: their workspace and its code (the environment's branch). The
    environment's connection, variables and threads apply instead of Development's, and the caller's personal
    login for the environment replaces its shared one. Only that environment's connection is ever used."""
    reason = run_denial(env, user)
    if reason:
        raise EnvError(reason)
    if not shared_database_allowed():
        # a run aimed at one environment must never write to another's database, whatever the connection is called
        devname = next((e["name"] for e in store.list_environments(main["id"]) if e["kind"] == "development"), None)
        clash = [n for n in shares_database(main, env, store.list_environments(main["id"])) if n != devname]
        if clash:
            raise EnvError(f"The connection of {env['name']} writes to the same database as {', '.join(clash)}, so "
                           "dbt will not run against it from Develop. Give each environment its own database.")
    view = _apply(workspaces.view(main, user), env)
    view.pop("environment", None)
    view["workspace"] = dev.get("workspace")
    view["_run_env"] = env["name"]
    if user.get("id"):
        creds = store.get_env_credentials(user["id"], env["id"])
        if creds:
            _overlay_credentials(view, user, creds, prefix="ELTMO_ENVCRED", name=f"env{env['id']}")
    return view


def public(env: dict[str, Any]) -> dict[str, Any]:
    from . import jobfiles

    state = state_dir(env) / "manifest.json"
    return {
        "jobs_from_files": jobfiles.locked(env),
        "jobs_folder": jobfiles.folder(env) if jobfiles.locked(env) else None,
        **{k: v for k, v in env.items() if k != "env_vars"},
        "env_vars": varsets.mask_env_vars(env.get("env_vars")),
        "read_only": env["kind"] != "development",
        "merge_role": merge_role(env) if env["kind"] != "development" else None,
        "develop_run": develop_run_mode(env) if env["kind"] != "development" else None,
        "state_at": store_time(state),
    }


def store_time(path: Path) -> str | None:
    if not path.exists():
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")


def env_vars(env: dict[str, Any] | None) -> dict[str, str]:
    return varsets.env_dict((env or {}).get("env_vars"))


def summary(env: dict[str, Any]) -> dict[str, Any]:
    return {"id": env["id"], "name": env["name"], "kind": env["kind"], "branch": env.get("branch"),
            "target": env.get("target"), "read_only": env["kind"] != "development"}


# ---- state for comparing changes ---------------------------------------------------------------------

def state_dir(env: dict[str, Any]) -> Path:
    return config.data_dir() / "state" / str(env["project_id"]) / str(env["id"])


def save_state(view: dict[str, Any], env: dict[str, Any]) -> None:
    """Keep the environment's latest manifest after a successful job, to compare changes with."""
    src = artifacts.target_dir(view) / "manifest.json"
    if not src.exists():
        return
    dest = state_dir(env)
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / "manifest.json.tmp"
    shutil.copy2(src, tmp)
    os.replace(tmp, dest / "manifest.json")


def restore_state(view: dict[str, Any], env: dict[str, Any]) -> None:
    """If the checkout has lost its manifest (a re-cloned checkout, a cleaned target folder), show the one saved
    after the environment's last successful job instead of an empty Catalog."""
    dest = artifacts.target_dir(view) / "manifest.json"
    saved = state_dir(env) / "manifest.json"
    if dest.exists() or not saved.exists():
        return
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved, dest)
    except OSError:
        pass


def build_status(project: dict[str, Any], env: dict[str, Any]) -> dict[str, Any]:
    """Why an environment has nothing to show yet: what its latest job run did."""
    runs = [r for r in store.list_job_runs(project_id=project["id"], limit=50) if r.get("environment_id") == env["id"]]
    last = runs[0] if runs else None
    return {"environment": env["name"], "branch": env.get("branch"),
            "last_run": {"id": last["id"], "job_id": last["job_id"], "job": last.get("job_name"), "status": last["status"],
                         "error": (last.get("error") or "")[:400], "finished_at": last.get("finished_at")} if last else None}


def compare_source(project_id: int, dev: dict[str, Any] | None) -> dict[str, Any] | None:
    """The environment changes are compared with: production."""
    envs = store.list_environments(project_id)
    return next((e for e in envs if e["kind"] == "production"), None)


# ---- checkouts --------------------------------------------------------------------------------

def checkout(project: dict[str, Any], env: dict[str, Any], create: bool = True) -> Path:
    """The dbt project folder of an environment's own checkout of its branch.

    Projects that are not in git, or environments without a branch, use the main checkout.
    """
    main_root = git_ops.repo_root(project)
    if not main_root or not env.get("branch"):
        return Path(project["path"])
    sub = Path(project["path"]).resolve().relative_to(main_root.resolve())
    root = config.data_dir() / "environments" / str(project["id"]) / str(env["id"])
    if not root.exists() and create:
        _clone(project, main_root, root, env["branch"])
    return root / sub


def _clone(project: dict[str, Any], main_root: Path, root: Path, branch: str) -> None:
    with filelock.locked(root):
        if root.exists():
            return
        root.parent.mkdir(parents=True, exist_ok=True)
        tmp = root.with_name(root.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        git_ops.git(["clone", "--quiet", "--no-checkout", "--", str(main_root), str(tmp)], None, timeout=600)
        origin = None
        try:
            origin = git_ops.git(["remote", "get-url", "origin"], main_root).strip()
        except git_ops.GitError:
            pass
        has_remote = False
        if origin:
            git_ops.git(["remote", "set-url", "origin", origin], tmp)
            try:
                git_ops.git(["fetch", "--quiet", "origin", branch], tmp, network=True, timeout=300)
                has_remote = True
            except git_ops.GitError:
                pass
        try:
            if has_remote:
                git_ops.git(["checkout", "--quiet", "-B", branch, "FETCH_HEAD"], tmp)
                git_ops.git(["branch", "--quiet", "--set-upstream-to", f"origin/{branch}", branch], tmp)
            else:  # a local branch of the main checkout (the clone's origin before set-url)
                git_ops.git(["checkout", "--quiet", "-B", branch, f"refs/remotes/origin/{branch}"], tmp)
        except git_ops.GitError as exc:
            shutil.rmtree(tmp, ignore_errors=True)
            raise EnvError(f"Branch {branch!r} was not found in the repository") from exc
        sub = Path(project["path"]).resolve().relative_to(main_root.resolve())
        for name in ("package-lock.yml",):
            src, dst = Path(project["path"]) / name, tmp / sub / name
            if src.exists() and not dst.exists():
                shutil.copy2(src, dst)
        src = Path(project["path"]) / "dbt_packages"
        if src.is_dir() and not (tmp / sub / "dbt_packages").exists():
            shutil.copytree(src, tmp / sub / "dbt_packages", symlinks=True)
        tmp.rename(root)


def remove_checkout(env: dict[str, Any]) -> None:
    shutil.rmtree(config.data_dir() / "environments" / str(env["project_id"]) / str(env["id"]), ignore_errors=True)
    shutil.rmtree(state_dir(env), ignore_errors=True)


# ---- the project as seen in an environment ---------------------------------------------------

def _apply(view: dict[str, Any], env: dict[str, Any] | None) -> dict[str, Any]:
    if not env:
        return view
    view["environment"] = summary(env)
    if env.get("target"):
        view["target"] = env["target"]
    view["_env_vars"] = {**view.get("_env_vars", {}), **env_vars(env)}
    add_secret_names(view, varsets.secret_names(env.get("env_vars")))
    if env.get("dbt_vars"):
        view["_dbt_vars"] = env["dbt_vars"]
    if env.get("threads"):
        view["_threads"] = env["threads"]
    if env.get("runner_pool"):
        view["_runner_pool"] = env["runner_pool"]
    from . import dbtver
    view["_env_packages"] = dbtver.merge_python(packages(env["id"]), view["path"]) if view.get("path") else packages(env["id"])
    return view


def add_secret_names(view: dict[str, Any], names: list[str]) -> None:
    """Remember which environment variables hold secrets, so the runner can hide them in logs."""
    if names:
        view["_secret_env"] = sorted(set(view.get("_secret_env", [])) | set(names))


def deploy_view(project: dict[str, Any], env: dict[str, Any], create: bool = True) -> dict[str, Any]:
    """The project as a staging or production environment's jobs build it."""
    view = {**project, "main_path": project["path"], "workspace": f"env:{env['name']}", "_user": None,
            "read_only": True}
    view["profiles_dir"] = project.get("profiles_dir") or str(connections.profiles_dir(project))
    view["path"] = str(checkout(project, env, create))
    return _apply(view, env)


def dev_view(project: dict[str, Any], user: dict[str, Any] | None = None, create: bool = True) -> dict[str, Any]:
    """The project as a developer works on it: their workspace, the development environment and
    their own credentials, and the environment their changes are compared with."""
    view = workspaces.view(project, user, create=create)
    envs = store.list_environments(project["id"])
    dev = next((e for e in envs if e["kind"] == "development"), None)
    view = _apply(view, dev)
    source = compare_source(project["id"], dev)
    if source and (state_dir(source) / "manifest.json").exists():
        view["_compare_state"] = str(state_dir(source))
        view["compare_to"] = source["name"]
    user = view.get("_user")
    if user and user.get("id"):
        creds = store.get_dev_credentials(user["id"], project["id"])
        if creds:
            _overlay_credentials(view, user, creds)
        _overlay_personal_vars(view, store.get_dev_vars(user["id"], project["id"]))
    return view


_refreshed: dict[int, float] = {}
_refreshing: set[int] = set()
_refresh_lock = __import__("threading").Lock()


def refresh_checkout(view: dict[str, Any], env: dict[str, Any], every: float = 20.0) -> None:
    """Bring an environment's checkout up to the tip of its branch, so Develop shows what was merged.

    Merging only moves code and no job runs, so nothing else would pull it. At most every `every`
    seconds."""
    import threading
    import time
    if time.monotonic() - _refreshed.get(env["id"], -1e9) < every:
        return
    with _refresh_lock:
        if env["id"] in _refreshing or time.monotonic() - _refreshed.get(env["id"], -1e9) < every:
            return
        _refreshing.add(env["id"])

    def work() -> None:
        try:
            pull_latest(view, env)
        except Exception:  # noqa: BLE001 - a refresh that fails is retried at the next request
            pass
        finally:
            with _refresh_lock:
                _refreshing.discard(env["id"])

    # a fetch goes over the network and can take seconds: the page shows the checkout as it is now
    # and the next request sees the update
    import contextvars
    threading.Thread(target=contextvars.copy_context().run, args=(work,), name=f"refresh-env-{env['id']}",
                     daemon=True).start()


def pull_latest(view: dict[str, Any], env: dict[str, Any]) -> dict[str, Any]:
    """Fetch the environment's branch now and move its checkout to the tip.

    Returns {state: updated | current | busy | offline | none, head, subject, previous}. Skipped while a job
    of this environment is running (it builds a pinned commit). The checkout is read-only, so local
    changes (dbt deps rewrites package-lock.yml) are discarded."""
    import time
    if not env.get("branch"):
        return {"state": "none"}
    _refreshed[env["id"]] = time.monotonic()
    from . import jobs
    if any(eid == env["id"] for (_, eid) in list(jobs._active)):
        return {"state": "busy"}
    root = git_ops.repo_root(view)
    if not root:
        return {"state": "none"}

    def head() -> tuple[str, str]:
        sha, _, subject = git_ops.git(["log", "-1", "--format=%H%x00%s"], root).strip().partition("\x00")
        return sha, subject

    try:
        if not git_ops.git(["remote"], root).strip():
            return {"state": "none"}
        before = head()[0]
        git_ops.git(["fetch", "--quiet", "origin", env["branch"]], root, network=True, timeout=60)
        if before != git_ops.git(["rev-parse", "FETCH_HEAD"], root).strip():
            git_ops.git(["checkout", "--quiet", "-f", "-B", env["branch"], "FETCH_HEAD"], root)
        sha, subject = head()
        return {"state": "updated" if sha != before else "current", "head": sha[:7], "subject": subject,
                "previous": before[:7]}
    except git_ops.GitError:
        return {"state": "offline"}  # offline or the branch is gone: keep showing the last checkout


def for_request(project: dict[str, Any]) -> dict[str, Any]:
    env_id = selected.get()
    if env_id:
        env = store.get_environment(env_id)
        if env and env["project_id"] == project["id"] and env["kind"] != "development":
            view = deploy_view(project, env)
            restore_state(view, env)
            refresh_checkout(view, env)
            return view
    return dev_view(project)


def in_lock(env: dict[str, Any], lock: str, envs: list[dict[str, Any]]) -> bool:
    """Whether an environment is the one a locked install serves. The lock is a kind (the first
    environment of that kind, in promotion order) or the name of any environment."""
    if lock in KINDS:
        first = next((e for e in envs if e["kind"] == lock), None)
        return bool(first) and first["id"] == env["id"]
    return env["name"].lower() == lock


def locked_env_id(project_id: int, lock: str) -> int | None:
    """The environment a locked install serves, or None for development (the caller's own workspace)."""
    if lock == "development":
        return None
    envs = store.list_environments(project_id)
    env = next((e for e in envs if in_lock(e, lock, envs)), None)
    return env["id"] if env else None


def blocks_writes(project_id: int, env_id: int | None) -> dict[str, Any] | None:
    """The read-only environment a request is viewing, if any."""
    if not env_id:
        return None
    env = store.get_environment(env_id)
    if env and env["project_id"] == project_id and env["kind"] != "development":
        return env
    return None


# ---- developers' own credentials ----------------------------------------------------------------

def credentials_public(project: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    creds = store.get_dev_credentials(user["id"], project["id"])
    view = dev_view(project, user, create=False)
    target = view.get("target")
    try:
        out = connections.resolve({**project, "profiles_dir": project.get("profiles_dir")}, target)
        wtype, target = out.get("type"), out.get("_target")
    except connections.ConnectionError_:
        wtype = None
    return {
        "target": target, "type": wtype,
        "fields": {k: (MASK if k in CRED_SECRETS and v else v) for k, v in creds.items()},
        "allowed": [f for f in CRED_FIELDS if wtype == "postgres" or f == "schema"],
        "suggested_schema": f"dbt_{re.sub(r'[^a-z0-9_]', '_', user['username'].lower())}",
    }


def env_credentials_public(project: dict[str, Any], user: dict[str, Any], env: dict[str, Any]) -> dict[str, Any]:
    """A developer's own login for one staging or production environment (used by their dbt runs from Develop)."""
    creds = store.get_env_credentials(user["id"], env["id"])
    try:
        out = connections.resolve(project, env.get("target"))
        wtype = out.get("type")
    except connections.ConnectionError_:
        wtype = None
    return {
        "environment": env["name"], "target": env.get("target"), "type": wtype,
        "fields": {k: (MASK if k in CRED_SECRETS and v else v) for k, v in creds.items()},
        "allowed": [f for f in CRED_FIELDS if wtype == "postgres" or f == "schema"],
        "denied": run_denial(env, user),
    }


def set_env_credentials(user: dict[str, Any], env: dict[str, Any], fields: dict[str, Any] | None) -> None:
    if not fields:
        store.set_env_credentials(user["id"], env["id"], None)
        return
    old = store.get_env_credentials(user["id"], env["id"])
    out = {}
    for key in CRED_FIELDS:
        value = fields.get(key)
        if value in (None, ""):
            continue
        value = str(value).strip()
        if key == "schema" and not re.match(r"^[A-Za-z_][\w]{0,62}$", value):
            raise EnvError("A schema name is letters, numbers and _")
        if key in CRED_SECRETS:
            value = old.get(key) if value == MASK else vault.encrypt(value)
        out[key] = value
    store.set_env_credentials(user["id"], env["id"], out or None)


def set_credentials(project: dict[str, Any], user: dict[str, Any], fields: dict[str, Any] | None) -> None:
    if not fields:
        store.set_dev_credentials(user["id"], project["id"], None)
        return
    old = store.get_dev_credentials(user["id"], project["id"])
    out = {}
    for key in CRED_FIELDS:
        value = fields.get(key)
        if value in (None, ""):
            continue
        value = str(value).strip()
        if key == "schema" and not re.match(r"^[A-Za-z_][\w]{0,62}$", value):
            raise EnvError("A schema name is letters, numbers and _")
        if key in CRED_SECRETS:
            value = old.get(key) if value == MASK else vault.encrypt(value)
        if value:
            out[key] = value
    store.set_dev_credentials(user["id"], project["id"], out or None)


# ---- developers' own vars and environment variables -----------------------------------------------

def personal_vars_public(project: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    mine = store.get_dev_vars(user["id"], project["id"])
    dev = next((e for e in store.list_environments(project["id"]) if e["kind"] == "development"), None)
    return {"dbt_vars": mine.get("dbt_vars") or "", "env_vars": varsets.mask_env_vars(mine.get("env_vars")),
            "environment_dbt_vars": (dev or {}).get("dbt_vars") or "",
            "environment_env_vars": [v["name"] for v in (dev or {}).get("env_vars", [])]}


def set_personal_vars(project: dict[str, Any], user: dict[str, Any], dbt_vars: str | None,
                      env_vars_in: list[dict[str, Any]] | None) -> None:
    """Save a developer's own dbt vars and environment variables for their IDE session. They apply
    on top of the development environment's, only to this developer's runs."""
    try:
        parsed = varsets.parse_dbt_vars(dbt_vars, "Your dbt vars")
        old = store.get_dev_vars(user["id"], project["id"])
        clean = varsets.clean_env_vars(env_vars_in, old.get("env_vars"))
    except varsets.VarsError as exc:
        raise EnvError(str(exc)) from exc
    text = (dbt_vars or "").strip() if parsed else ""
    store.set_dev_vars(user["id"], project["id"], text or None, clean)


def _overlay_personal_vars(view: dict[str, Any], mine: dict[str, Any]) -> None:
    if not mine:
        return
    items = mine.get("env_vars") or []
    if items:
        view["_env_vars"] = {**view.get("_env_vars", {}), **varsets.env_dict(items)}
        add_secret_names(view, varsets.secret_names(items))
    if mine.get("dbt_vars"):
        view["_user_dbt_vars"] = mine["dbt_vars"]


def _overlay_credentials(view: dict[str, Any], user: dict[str, Any], creds: dict[str, Any],
                         prefix: str = "ELTMO_DEV", name: str | None = None) -> None:
    """Write a profiles.yml for this developer whose dev target uses their own credentials.
    Secrets are passed to dbt as environment variables, never written to disk."""
    pdir = Path(view.get("profiles_dir") or connections.profiles_dir(view))
    file = pdir / "profiles.yml"
    if not file.exists():
        return
    data = yaml.safe_load(file.read_text()) or {}
    name = connections.profile_name(view)
    profile = data.get(name) or {}
    target = view.get("target") or profile.get("target")
    output = (profile.get("outputs") or {}).get(target)
    if not output:
        return
    output = dict(output)
    extra = {}
    for key, value in creds.items():
        if key in CRED_SECRETS:
            var = f"{prefix}_{key.upper()}"
            extra[var] = vault.decrypt(value) or ""  # may be a ${vault:...} reference, read later
            output[key] = "{{ env_var('" + var + "') }}"
        else:
            output[key] = value
    profile = {**profile, "outputs": {**profile.get("outputs", {}), target: output}}
    out_dir = config.data_dir() / "profiles" / str(view["id"]) / "users" / re.sub(r"[^\w.-]", "_", user["username"])
    if name:  # a separate file, so a personal login for one environment never changes another run's profile
        out_dir = out_dir / name
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "profiles.yml"
    text = yaml.safe_dump({name: profile}, sort_keys=False)
    if not out_file.exists() or out_file.read_text() != text:
        out_file.write_text(text)
        os.chmod(out_file, 0o600)
    view["profiles_dir"] = str(out_dir)
    view["_env_vars"] = {**view.get("_env_vars", {}), **extra}


# ---- what a deployment would ship ----------------------------------------------------------------

def head_to_deploy(project: dict[str, Any], env: dict[str, Any], max_age: float = 0) -> tuple[str | None, str | None]:
    """The commit (sha, subject) an environment's next job would deploy: the tip of its branch
    on the remote, else of its local checkout. (None, None) for projects outside git."""
    view = deploy_view(project, env)
    root = git_ops.repo_root(view)
    if not root:
        return None, None
    ref = "HEAD"
    try:
        if env.get("branch") and git_ops.git(["remote"], root).strip():
            if max_age:  # a read-only page: a fetch from a few seconds ago is fresh enough
                git_ops.fetch_recent(root, env["branch"], max_age, timeout=300)
                ref = f"origin/{env['branch']}"
            else:
                git_ops.git(["fetch", "--quiet", "origin", env["branch"]], root, network=True, timeout=300)
                ref = "FETCH_HEAD"
    except git_ops.GitError:
        ref = "HEAD"
    try:
        out = git_ops.git(["log", "-1", "--format=%H%x00%s", ref], root).strip()
    except git_ops.GitError:
        return None, None
    sha, _, subject = out.partition("\x00")
    return sha or None, subject or None


def pin_commit(view: dict[str, Any], env: dict[str, Any], sha: str) -> None:
    """Make an environment's checkout build exactly the approved commit."""
    root = git_ops.repo_root(view)
    if not root:
        return
    if git_ops.git(["rev-parse", "HEAD"], root).strip() == sha:
        return
    try:
        git_ops.git(["cat-file", "-e", f"{sha}^{{commit}}"], root)
    except git_ops.GitError:
        git_ops.git(["fetch", "--quiet", "origin", env.get("branch") or "HEAD"], root, network=True, timeout=300)
    git_ops.git(["checkout", "--quiet", "-B", env.get("branch") or "deploy", sha], root)


def changes_between(view: dict[str, Any], old: str | None, new: str | None) -> dict[str, Any]:
    """Commits and files between two deployed commits (the first deployment lists none)."""
    root = git_ops.repo_root(view)
    out: dict[str, Any] = {"commits": [], "files": [], "message": None}
    if not root or not new:
        return out
    try:
        out["message"] = git_ops.git(["log", "-1", "--format=%s", new], root).strip() or None
        if old and old != new:
            log = git_ops.git(["log", "--format=%H%x00%an%x00%aI%x00%s", "-n", "50", f"{old}..{new}"], root)
            for line in log.splitlines():
                sha, author, at, subject = (line.split("\x00") + ["", "", "", ""])[:4]
                out["commits"].append({"sha": sha, "author": author, "at": at, "subject": subject})
            files = git_ops.git(["diff", "--name-status", old, new], root)
            for line in files.splitlines()[:300]:
                status, _, path = line.partition("\t")
                out["files"].append({"status": status[:1], "path": path.split("\t")[-1]})
    except git_ops.GitError:
        pass
    return out


# ---- central Python packages -------------------------------------------------------------------
# One requirements list per environment, installed once and shared by every dlt pipeline that runs
# there (pipelines can still add their own on top). Kept as a setting so it needs no migration.

_PKG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[\w,.-]+\])?\s*([<>=!~]=?=?\s*[^\s,;#]+(\s*,\s*[<>=!~]=?=?\s*[^\s,;#]+)*)?\s*(;[^#]*)?$")


def packages(env_id: int) -> str:
    return store.get_setting(f"env_packages:{env_id}") or ""


def clean_packages(text: str | None) -> str:
    lines = []
    for raw in (text or "").splitlines():
        line = raw.split(" #")[0].strip()
        if not line or line.startswith("#"):
            continue
        if not _PKG.match(line):
            raise EnvError(f"Not a package requirement: {raw.strip()!r}. Use names with optional versions, "
                           "e.g. requests==2.32.3 or pandas>=2.2 (set PIP_INDEX_URL in the environment's "
                           "variables for a private index).")
        lines.append(line)
    return "\n".join(lines)


def set_packages(env_id: int, text: str | None) -> str:
    cleaned = clean_packages(text)
    store.set_setting(f"env_packages:{env_id}", cleaned or None)
    return cleaned
