"""Who may do what, per project and per environment.

Everyone has a global role (consumer < viewer < developer < admin). On top of it, a project can give
people or teams their own role, for the whole project or for one environment:

* an environment grant wins over a project grant, which wins over the global role, so
  someone can be a developer in development but only a viewer in production;
* a grant can raise a role as well as lower it (a global viewer can develop in one project);
* a project admin manages that project's jobs, environments, connections and access, but not
  users, teams, global settings or other projects;
* a consumer only reads Production: the catalog, lineage, dashboards and read-only SQL;
* a restricted project is hidden from everyone without a grant on it;
* global admins can always do everything.

When several grants of the same scope apply (a person's own and their teams'), the highest wins.
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from . import config, store

# True for project settings (access, connections, ...): they belong to the whole project, so the
# environment someone is viewing neither limits who may change them nor makes them read-only.
project_wide: ContextVar[bool] = ContextVar("eltmo_project_wide", default=False)
ROLES = {"none": 0, "consumer": 1, "viewer": 2, "steward": 3, "developer": 4, "admin": 5}
GRANT_ROLES = ("consumer", "viewer", "steward", "developer", "admin")


def _max(roles: list[str]) -> str:
    return max(roles, key=lambda r: ROLES.get(r, 0))


def project_role(user: dict[str, Any] | None, project: dict[str, Any] | int,
                 env_id: int | None = None) -> str:
    """The role a person has in a project, in one environment of it when env_id is given.

    An API token can be narrower than its owner: limited to some projects, and capped at a role."""
    role = _project_role(user, project, env_id)
    token = (user or {}).get("_token")
    if token and role != "none":
        project_id = project if isinstance(project, int) else project["id"]
        if token.get("project_ids") is not None and project_id not in token["project_ids"]:
            return "none"
        cap = token.get("role_cap")
        if cap and ROLES.get(role, 0) > ROLES.get(cap, 0):
            return cap
    return role


def _project_role(user: dict[str, Any] | None, project: dict[str, Any] | int,
                  env_id: int | None = None) -> str:
    if not config.auth_enabled():
        return "admin"
    if not user or not user.get("id"):
        return "none"
    if user.get("role") == "admin":
        return "admin"
    if isinstance(project, int):
        project = store.get_project(project) or {"id": project}
    grants = store.grants_for(user["id"], store.user_team_ids(user["id"]), project["id"])
    if env_id is not None:
        env_grants = [g["role"] for g in grants if g.get("environment_id") == env_id]
        if env_grants:
            return _max(env_grants)
    project_grants = [g["role"] for g in grants if g.get("environment_id") is None]
    if project_grants:
        return _max(project_grants)
    if project.get("restricted"):
        # people granted an environment only can still see the project
        return "viewer" if grants else "none"
    return user.get("role") or "viewer"


def consumer_sees(user: dict[str, Any] | None, project: dict[str, Any] | int, env: dict[str, Any]) -> bool:
    """A Consumer reads Production, and any other environment an admin granted them by name."""
    if env["kind"] == "production":
        return True
    if not user or not user.get("id"):
        return False
    project_id = project if isinstance(project, int) else project["id"]
    grants = store.grants_for(user["id"], store.user_team_ids(user["id"]), project_id)
    return any(g.get("environment_id") == env["id"] for g in grants)


def has(role: str, need: str) -> bool:
    return ROLES.get(role, 0) >= ROLES.get(need, 9)


def can_see(user: dict[str, Any] | None, project: dict[str, Any]) -> bool:
    return has(project_role(user, project), "consumer")


def roles_by_environment(user: dict[str, Any] | None, project: dict[str, Any]) -> dict[str, Any]:
    """The caller's role in the project and in each of its environments, for the UI."""
    envs = store.list_environments(project["id"])
    return {"project": project_role(user, project),
            "environments": {str(e["id"]): project_role(user, project, e["id"]) for e in envs}}


def dev_env_id(project_id: int) -> int | None:
    env = next((e for e in store.list_environments(project_id) if e["kind"] == "development"), None)
    return env["id"] if env else None


# ---- what a request is about --------------------------------------------------------------

def scope_of(path_params: dict[str, Any], selected_env: int | None) -> tuple[int | None, int | None]:
    """(project id, environment id) that a route's path parameters point at.

    Project routes are about the environment the caller is viewing (the header), or
    development; job, job run and environment routes about their own environment.
    """
    def _int(key: str) -> int | None:
        value = path_params.get(key)
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    if (env_id := _int("env_id")) is not None:
        env = store.get_environment(env_id)
        return (env["project_id"], env_id) if env else (None, None)
    if (job_id := _int("job_id")) is not None:
        job = store.get_job(job_id)
        return (job["project_id"], job.get("environment_id")) if job else (None, None)
    if (jr_id := _int("job_run_id")) is not None:
        jr = store.get_job_run_row(jr_id)
        return (jr["project_id"], jr.get("environment_id")) if jr else (None, None)
    project_id = _int("project_id")
    if project_id is None:
        for key, getter in (("run_id", store.get_run_row), ("ci_id", store.get_ci_run),
                            ("exp_id", store.get_exploration), ("grant_id", store.get_grant),
                            ("channel_id", store.get_channel), ("sla_id", store.get_sla), ("bi_id", store.get_bi_connection),
                            ("template_id", store.get_template), ("term_id", store.get_term),
                            ("query_id", store.get_saved_query)):
            if (obj_id := _int(key)) is not None:
                row = getter(obj_id)
                project_id = row["project_id"] if row else None
                break
    if project_id is None:
        return None, None
    if project_wide.get():
        return project_id, None  # settings: the role is the person's project role, whatever environment is picked
    if selected_env:
        env = store.get_environment(selected_env)
        if env and env["project_id"] == project_id:
            return project_id, selected_env
    return project_id, dev_env_id(project_id)
