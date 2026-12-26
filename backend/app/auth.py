"""Sign-in, sessions, API tokens and role checks.

Modes
-----
* ELTMO_AUTH=none (default): single-user local mode; everyone is an admin.
* ELTMO_AUTH=on: people sign in with a local password, GitHub, or any OpenID Connect
  provider (Google, Okta, Microsoft Entra ID, Keycloak...). Machines use API tokens.

Roles: viewer (read only) < developer (edit, run, git in their own workspace) < admin
(projects, connections, jobs, users, audit log).
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import hmac
import json
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import config, limits, netguard, publicdemo, secrets_store, serversettings, sso, store, vault

ROLES = {"consumer": 1, "viewer": 2, "steward": 3, "developer": 4, "admin": 5}
SESSION_COOKIE = "eltmo_session"
OLD_SESSION_COOKIE = "datakiln_session"  # from before the rename: people stay signed in until it expires
STATE_COOKIE = "eltmo_oauth"
CSRF_HEADER = "x-requested-with"
TOKEN_PREFIX = "dkln_"
LOCAL_USER = {"id": None, "username": "local", "name": "Local user", "email": None, "role": "admin",
              "provider": "none", "github_login": None}

_current: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("eltmo_user", default=None)


def current_user() -> dict[str, Any]:
    """The signed-in user for this request (the local user when sign-in is off)."""
    return _current.get() or LOCAL_USER


def set_current(user: dict[str, Any] | None) -> contextvars.Token:
    return _current.set(user)


def public(user: dict[str, Any]) -> dict[str, Any]:
    """A user as the API shows it: never the password hash or tokens."""
    return {
        "id": user.get("id"), "username": user.get("username"), "name": user.get("name"),
        "email": user.get("email"), "role": user.get("role"), "provider": user.get("provider"),
        "github_login": user.get("github_login"), "has_github_token": bool(user.get("github_token")),
        "disabled": bool(user.get("disabled")), "created_at": user.get("created_at"),
        "last_login_at": user.get("last_login_at"), "dev_mode": dev_mode(user),
        "service": user.get("provider") == "service", "role_source": user.get("role_source"),
        "sso_groups": json.loads(user["sso_groups"]) if user.get("sso_groups") else [],
    }


def has_role(user: dict[str, Any], role: str) -> bool:
    return ROLES.get(user.get("role") or "", 0) >= ROLES[role]


def dev_mode(user: dict[str, Any] | None) -> bool:
    """Does this person work in their own workspace? Developers always do (the old on/off switch
    confused more than it helped); viewers never do and see main, read-only. Without sign-in
    everyone works in the one checkout."""
    if not config.auth_enabled():
        return True
    return bool(user and user.get("id") and has_role(user, "developer"))


# ---- passwords ----------------------------------------------------------------------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    _, n, r, p, salt, digest = stored.split("$")
    test = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                          dklen=len(base64.b64decode(digest)))
    return hmac.compare_digest(test, base64.b64decode(digest))


def check_password_policy(password: str) -> None:
    if len(password or "") < 10:
        raise ValueError("Use a password of at least 10 characters")


_failures: dict[str, list[float]] = {}


def throttle(key: str) -> None:
    """``key`` is "ip:username". Five failures per ip and name, and twenty per name from anywhere (the
    address can be spoofed behind a proxy that trusts forwarded headers), pause sign-in for 5 minutes."""
    # failures are counted in the app database (5-minute windows), so every app replica sees them
    since = int(time.time() // 300) - 1
    for k, limit in ((key, 5), ("name:" + key.split(":", 1)[-1], 20)):
        try:
            total = store.counter_total("login:" + k, since)
        except Exception:  # noqa: BLE001
            total = len([t for t in _failures.get(k, []) if t > time.time() - 300])
        if total >= limit:
            raise HTTPException(429, "Too many failed sign-in attempts. Try again in a few minutes.")


def record_failure(key: str) -> None:
    window = int(time.time() // 300)
    for k in (key, "name:" + key.split(":", 1)[-1]):
        _failures.setdefault(k, []).append(time.time())
        try:
            store.bump_counter("login:" + k, window, keep_before=window - 3)
        except Exception:  # noqa: BLE001
            pass


# ---- sessions and API tokens ----------------------------------------------------------

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def session_hours() -> int:
    return int(config.env("ELTMO_SESSION_HOURS", "12") or 12)


def new_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(hours=session_hours())
    store.create_session(_hash_token(token), user_id, expires.isoformat(timespec="seconds"))
    store.update_user(user_id, last_login_at=store.now())
    return token


def end_session(token: str | None) -> None:
    if token:
        store.delete_session(_hash_token(token))


def token_max_days() -> int | None:
    """ELTMO_TOKEN_MAX_DAYS: the longest an API token may live (tokens never expire when unset)."""
    value = int(config.env("ELTMO_TOKEN_MAX_DAYS", "0") or 0)
    return value if value > 0 else None


def new_api_token(user_id: int, name: str, days: int | None, role_cap: str | None = None,
                  project_ids: list[int] | None = None) -> dict[str, Any]:
    """A new API token for a person or service account. It can be capped at a role (never above
    its owner's) and limited to some projects."""
    owner = store.get_user(user_id)
    if not owner:
        raise ValueError("No such user")
    if role_cap:
        if role_cap not in ROLES:
            raise ValueError("The token's role must be consumer, viewer, steward, developer or admin")
        if ROLES[role_cap] > ROLES.get(owner["role"], 0):
            raise ValueError(f"The token cannot have more access than its owner, who is a {owner['role']}")
        if role_cap == owner["role"]:
            role_cap = None
    if project_ids is not None:
        project_ids = sorted({int(p) for p in project_ids})
        known = {p["id"] for p in store.list_projects()}
        if not project_ids or not set(project_ids) <= known:
            raise ValueError("Pick at least one project, all of which exist")
    limit = token_max_days()
    if limit and (not days or days > limit):
        days = limit
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds") if days else None
    row = store.create_api_token(user_id, name, _hash_token(token), token[:12], expires, role_cap, project_ids)
    return {**row, "token": token}


def cookie_secure() -> bool:
    return config.public_url().startswith("https://")


def set_session_cookie(response: Any, token: str) -> None:
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=cookie_secure(),
                        max_age=session_hours() * 3600, path="/")
    response.delete_cookie(OLD_SESSION_COOKIE, path="/")


def session_cookie(request: Request) -> str | None:
    return request.cookies.get(SESSION_COOKIE) or request.cookies.get(OLD_SESSION_COOKIE)


def identify(request: Request) -> tuple[dict[str, Any] | None, str]:
    """Return (user, how) where how is 'token', 'session' or ''."""
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        user = store.api_token_user(_hash_token(header[7:].strip()))
        if not user:
            raise HTTPException(401, "Invalid or expired API token")
        cap = (user.get("_token") or {}).get("role_cap")
        if cap and ROLES.get(cap, 0) < ROLES.get(user.get("role") or "", 0):
            user = {**user, "role": cap}
        return user, "token"
    cookie = session_cookie(request)
    if cookie:
        user = store.session_user(_hash_token(cookie))
        if user:
            return user, "session"
    return None, ""


# ---- authorization -----------------------------------------------------------------

PUBLIC = {"/api/health", "/api/auth/demo", "/api/ready", "/api/auth/me", "/api/auth/login", "/api/auth/logout", "/api/auth/setup",
          "/api/auth/oauth/{provider}/start", "/api/auth/oauth/{provider}/callback",
          "/api/github/webhook",  # the webhook checks its own signature
          "/api/metrics"}  # checks a scrape token or an admin session itself
ADMIN_ROUTES = {
    ("POST", "/api/projects"),
    ("POST", "/api/git/deploy-key"),
    ("PATCH", "/api/projects/{project_id}"),
    ("DELETE", "/api/projects/{project_id}"),
    ("PUT", "/api/projects/{project_id}/connections/{target}"),
    ("DELETE", "/api/projects/{project_id}/connections/{target}"),
    ("PUT", "/api/settings"),
    ("PUT", "/api/projects/{project_id}/page-access"),
    ("POST", "/api/projects/{project_id}/monitor/oncall"),
    ("PUT", "/api/projects/{project_id}/monitor/oncall/{schedule_id}"),
    ("DELETE", "/api/projects/{project_id}/monitor/oncall/{schedule_id}"),
    ("POST", "/api/projects/{project_id}/deploy-key"),
    ("DELETE", "/api/projects/{project_id}/deploy-key"),
    ("POST", "/api/projects/{project_id}/github-access/test"),
    ("PUT", "/api/projects/{project_id}/environments/order"),
    ("POST", "/api/onboarding/dismiss"),
    ("POST", "/api/onboarding/github/check"),
    ("POST", "/api/onboarding/sample"),
    ("POST", "/api/projects/{project_id}/pull"),
    ("POST", "/api/projects/{project_id}/environments"),
    ("PUT", "/api/environments/{env_id}"),
    ("DELETE", "/api/environments/{env_id}"),
    ("PUT", "/api/environments/{env_id}/packages"),  # they run in that environment's jobs, Production included
    ("POST", "/api/environments/{env_id}/packages/install"),
    ("PUT", "/api/projects/{project_id}/ci/settings"),
    ("POST", "/api/ci/webhook-secret"),
    ("POST", "/api/ci/runs/{ci_id}/cleanup"),
    ("GET", "/api/projects/{project_id}/access"),
    ("PUT", "/api/projects/{project_id}/access"),
    ("POST", "/api/projects/{project_id}/grants"),
    ("DELETE", "/api/grants/{grant_id}"),
    ("POST", "/api/projects/{project_id}/connections/secure"),
    ("GET", "/api/projects/{project_id}/profile/file"),
    ("PUT", "/api/projects/{project_id}/profile/file"),
    ("POST", "/api/projects/{project_id}/profile/check"),
    ("POST", "/api/projects/{project_id}/alert-channels"),
    ("PUT", "/api/alert-channels/{channel_id}"),
    ("DELETE", "/api/alert-channels/{channel_id}"),
    ("POST", "/api/alert-channels/{channel_id}/test"),
    ("POST", "/api/projects/{project_id}/bi-connections"),
    ("PUT", "/api/bi-connections/{bi_id}"),
    ("DELETE", "/api/bi-connections/{bi_id}"),
    ("POST", "/api/bi-connections/{bi_id}/test"),
    ("POST", "/api/projects/{project_id}/slas"),
    ("PUT", "/api/slas/{sla_id}"),
    ("DELETE", "/api/slas/{sla_id}"),
    ("PUT", "/api/projects/{project_id}/cost/settings"),
    ("POST", "/api/projects/{project_id}/templates"),
    ("PUT", "/api/templates/{template_id}"),
    ("DELETE", "/api/templates/{template_id}"),
    ("DELETE", "/api/glossary/{term_id}"),
    ("PUT", "/api/projects/{project_id}/governance/settings"),
    ("PUT", "/api/projects/{project_id}/contracts/settings"),
    ("PUT", "/api/projects/{project_id}/usage/settings"),
    ("PUT", "/api/projects/{project_id}/deprecations/settings"),
    ("PUT", "/api/projects/{project_id}/limits"),
    ("PUT", "/api/projects/{project_id}/stewards"),
    ("GET", "/api/projects/{project_id}/limits"),
    ("GET", "/api/projects/{project_id}/access/people"),
    ("GET", "/api/projects/{project_id}/access/review"),
    ("POST", "/api/projects/{project_id}/todo/remind"),
    ("GET", "/api/projects/{project_id}/ai-settings"),
    ("PUT", "/api/projects/{project_id}/ai-settings"),
    ("POST", "/api/projects/{project_id}/ai-settings/test"),
    ("POST", "/api/projects/{project_id}/ai-settings/models"),
}
ADMIN_PREFIXES = ("/api/users", "/api/audit", "/api/teams", "/api/assignments", "/api/runners", "/api/backups", "/api/sso",
                  "/api/limits", "/api/usage", "/api/compliance", "/api/retention", "/api/versions", "/api/upgrade", "/api/tokens", "/api/service-accounts", "/api/ai-settings", "/api/server-settings")
# admin routes that a project admin may not use: they reach beyond one project
GLOBAL_ADMIN_ROUTES = {
    ("POST", "/api/projects"),
    ("PATCH", "/api/projects/{project_id}"),
    ("DELETE", "/api/projects/{project_id}"),
    ("PUT", "/api/settings"),
    ("POST", "/api/onboarding/dismiss"),
    ("POST", "/api/onboarding/github/check"),
    ("POST", "/api/onboarding/sample"),
    ("POST", "/api/ci/webhook-secret"),
}
# writes that viewers may make: exploring metrics is self-serve
# Governance work that needs no code access: a data steward does it in any environment, Production included
STEWARD_WRITES = {
    ("PUT", "/api/projects/{project_id}/metadata/node"),
    ("PUT", "/api/projects/{project_id}/metadata/product"),
    ("POST", "/api/projects/{project_id}/metadata/clear"),
    ("POST", "/api/projects/{project_id}/metadata/bulk"),
    ("POST", "/api/projects/{project_id}/todo/not-sensitive"),
    ("POST", "/api/projects/{project_id}/todo/review"),
    ("POST", "/api/projects/{project_id}/glossary"),
    ("PUT", "/api/glossary/{term_id}"),
    ("POST", "/api/glossary/{term_id}/status"),
    ("POST", "/api/projects/{project_id}/contracts/{name}/consumers"),
    ("POST", "/api/projects/{project_id}/contract-consumers/{consumer_id}/acknowledge"),
}
VIEWER_WRITES = {
    ("POST", "/api/environments/{env_id}/refresh"),  # looking at an environment brings its checkout up to date
    ("POST", "/api/projects/{project_id}/metrics/query"),
    ("POST", "/api/projects/{project_id}/metrics/explore"),
    ("POST", "/api/projects/{project_id}/sl/query"),
    ("POST", "/api/projects/{project_id}/sl/sql"),
    # asking the AI saves nothing and runs nothing; what an admin allows (feature, role) is checked by the route
    ("POST", "/api/runs/{run_id}/ai/explain"),
    ("POST", "/api/projects/{project_id}/ai/explore"),
    ("POST", "/api/projects/{project_id}/ai/sql"),
    # checking a Python file reads it and writes nothing
    ("POST", "/api/projects/{project_id}/ide/py/analyze"),
    ("POST", "/api/projects/{project_id}/ide/py/format"),
    ("POST", "/api/projects/{project_id}/ingest/{name}/requirements/check"),
    ("POST", "/api/projects/{project_id}/metrics/explorations"),
    ("PUT", "/api/metric-explorations/{exp_id}"),  # their own
    ("DELETE", "/api/metric-explorations/{exp_id}"),
    # read-only, masked, audited SQL on the environment they are viewing, and their own saved queries
    ("POST", "/api/projects/{project_id}/sql/run"),
    ("POST", "/api/projects/{project_id}/reports/view/{view_env}/api/query"),
    ("PUT", "/api/projects/{project_id}/reports/stars"),  # their own favourites
    ("POST", "/api/projects/{project_id}/sql/saved"),
    ("PUT", "/api/sql/saved/{query_id}"),
    ("DELETE", "/api/sql/saved/{query_id}"),
    # creating, changing and deleting jobs: the route checks the job's environment (developers in
    # development; admins of the environment elsewhere)
    ("POST", "/api/projects/{project_id}/jobs"),
    ("PUT", "/api/jobs/{job_id}"),
    ("DELETE", "/api/jobs/{job_id}"),
    ("POST", "/api/jobs/{job_id}/save-as-file"),
    ("POST", "/api/projects/{project_id}/environments/{env_id}/jobs/sync"),
    # a team signs itself up as a consumer of a contract, and confirms it has read a new version
    ("POST", "/api/projects/{project_id}/contracts/{name}/consumers"),
    ("PUT", "/api/projects/{project_id}/contract-consumers/{consumer_id}"),  # their own sign-up; a steward any
    ("DELETE", "/api/projects/{project_id}/contract-consumers/{consumer_id}"),
    ("POST", "/api/projects/{project_id}/deprecations/{dep_id}/acknowledge"),
    ("POST", "/api/projects/{project_id}/contract-consumers/{consumer_id}/acknowledge"),
}
ANY_SIGNED_IN = ("/api/me",)
# routes a project-limited API token may use even though they are not about one project
TOKEN_GLOBAL_OK = {"/api/projects", "/api/commands"}


def _has_project(request: Request) -> bool:
    from . import access, environments

    return access.scope_of(request.path_params, environments.selected.get())[0] is not None
READ_METHODS = {"GET", "HEAD", "OPTIONS"}

# What a Consumer (a business user who only reads Production) may call: browsing the catalog, lineage,
# glossary, dashboards and metrics, read-only Monitor and Govern pages, and read-only, audited SQL.
# Nothing that builds, runs, commits or changes the project.
_P = "/api/projects/{project_id}"
CONSUMER_READS = (_P + "/catalog", _P + "/env-build", _P + "/lineage", _P + "/entity-health", _P + "/glossary", _P + "/bi", _P + "/reports", _P + "/metrics",
                  _P + "/sl", _P + "/profiling", _P + "/sql/schema", _P + "/sql/columns", _P + "/sql/saved",
                  _P + "/contracts/for-node", _P + "/ide/search", _P + "/ide/completions",
                  # Monitor and Govern, read-only
                  _P + "/monitor", _P + "/health", _P + "/scorecards", _P + "/advisor", _P + "/cost", _P + "/observability",
                  _P + "/dataquality", _P + "/governance", _P + "/contracts", _P + "/contract-consumers", _P + "/products", _P + "/deprecations", _P + "/alerts",
                  _P + "/slas", _P + "/mesh", _P + "/page-access", _P + "/quality-targets", _P + "/ai")
CONSUMER_WRITES = {("POST", _P + "/sql/run"), ("POST", _P + "/reports/view/{view_env}/api/query"), ("PUT", _P + "/reports/stars"), ("POST", _P + "/metrics/query"), ("POST", _P + "/metrics/explore"), ("POST", _P + "/sl/query"),
                   ("POST", _P + "/sl/sql"), ("POST", _P + "/ai/explore"), ("POST", _P + "/ai/sql"),
                   # signing up for a contract, and saying that a notice was read
                   ("POST", _P + "/contracts/{name}/consumers"), ("PUT", _P + "/contract-consumers/{consumer_id}"),
                   ("DELETE", _P + "/contract-consumers/{consumer_id}"), ("POST", _P + "/contract-consumers/{consumer_id}/acknowledge"),
                   ("POST", _P + "/deprecations/{dep_id}/acknowledge")}


def consumer_ok(method: str, route: str) -> bool:
    if method in READ_METHODS:
        if route in ("/api/projects", _P, _P + "/environments", "/api/onboarding"):
            return True
        return any(route == p or route.startswith(p + "/") for p in CONSUMER_READS)
    return (method, route) in CONSUMER_WRITES


# ---- which routes follow the environment picker -------------------------------------------------
# Every route under /api/projects/{project_id}/ belongs to one of two groups, and tests/test_access.py fails when a
# new one is in neither, so a new settings endpoint cannot silently depend on the picked environment:
#  - project-wide: settings and setup. The role is the person's role in the project, and the picked environment
#    neither limits them nor makes the write read-only.
#  - per environment: code and data. These answer to the picked environment (its role, read-only for Staging etc.).
PROJECT_WIDE_SEGMENTS = {
    "access", "grants", "page-access", "connections", "environments", "deploy-key", "github-access", "profile",
    "limits", "bi-connections", "templates", "alert-channels", "dev-credentials", "env-credentials", "my-vars", "pull",
    "stewards", "ai-settings",
}
PER_ENV_SEGMENTS = {
    "ai", "advisor", "alerts", "bi", "catalog", "checks", "ci", "contract-consumers", "contracts", "cost", "dataquality",
    "deploy", "deployments", "entity-health", "env-build", "files", "git", "glossary", "governance", "health", "ide", "impact",
    "ingest", "job-runs", "jobs", "lineage", "lint", "mesh", "metadata", "metrics", "models", "monitor", "observability", "quality-targets",
    "packages", "pick-lists", "products", "profiling", "refs", "releases", "reports", "runs", "scaffold", "scorecards", "sl", "slas", "sql", "todo", "usage", "workspace", "workspaces", "deprecations",
}
# reads that still need the picked environment, so a Consumer is held to the environments they may see
_PROJECT_WIDE_READS_BY_ENV = {"environments", "page-access"}


def follows_project_not_env(method: str, route: str) -> bool:
    """Whether a route template is a project setting (see above) rather than code or data of one environment."""
    if route == _P:
        return method in ("PATCH", "DELETE")
    if not route.startswith(_P + "/"):
        return False
    parts = route.split("/")
    seg = parts[4]
    if seg in PROJECT_WIDE_SEGMENTS:
        return not (method in READ_METHODS and seg in _PROJECT_WIDE_READS_BY_ENV and len(parts) == 5)
    if parts[-1] == "settings" and seg != "profiling":  # governance, contracts, cost and ci settings
        return True  # (profiling settings belong to each environment: its own schedule and tables)
    return seg not in PER_ENV_SEGMENTS and required_role(method, route) == "admin"  # new admin routes are settings


def required_role(method: str, route: str) -> str:
    if route.startswith(ADMIN_PREFIXES) or (method, route) in ADMIN_ROUTES:
        return "admin"
    if route.startswith(ANY_SIGNED_IN) or method in READ_METHODS or (method, route) in VIEWER_WRITES:
        return "viewer"
    if (method, route) in STEWARD_WRITES:
        return "steward"
    return "developer"


def _dev_mode_routes() -> set[tuple[str, str]]:
    from . import workspaces

    return workspaces.DEV_MODE_ROUTES


async def authorize(request: Request) -> None:
    """FastAPI dependency on every route: identify the caller and check their role.

    The checks read the app database several times, so they run in a worker thread: done on the event
    loop, every request would stall all the others while it waited for the database."""
    box: dict[str, Any] = {}
    try:
        await run_in_threadpool(_authorize, request, box)
    finally:
        if "user" in box:  # a context change made in the worker thread does not reach this request
            set_current(box["user"])


def _authorize(request: Request, box: dict[str, Any]) -> None:
    route = getattr(request.scope.get("route"), "path", request.url.path)
    if not route.startswith("/api/"):
        set_current(None)
        box["user"] = None
        return
    if not config.auth_enabled():
        set_current(dict(LOCAL_USER))
        box["user"] = current_user()
        request.state.user = LOCAL_USER
        return
    try:
        user, how = identify(request)
    except HTTPException:
        if route != "/api/metrics":  # a scraper's bearer token is not an API token
            raise
        user, how = None, ""
    request.state.user = user
    request.state.via = how
    set_current(user)
    box["user"] = user
    if publicdemo.enabled():
        publicdemo.check(request.method, route, user)
    if route in PUBLIC:
        return
    if not user:
        raise HTTPException(401, "Sign in to continue")
    limits.rate_check(user, how)
    token = user.get("_token") or {}
    if token:
        request.state.audit_detail = f"via API token {token.get('name')}"
        if token.get("project_ids") is not None and route not in TOKEN_GLOBAL_OK and not route.startswith(ANY_SIGNED_IN) \
                and not _has_project(request):
            raise HTTPException(403, "This API token is limited to certain projects")
    if how == "session" and request.method not in READ_METHODS \
            and request.headers.get(CSRF_HEADER) not in ("eltmo", "datakiln", "dbt-studio"):
        raise HTTPException(403, "Missing request header; reload the page and try again")
    need = required_role(request.method, route)
    if route.startswith(ADMIN_PREFIXES) or (request.method, route) in GLOBAL_ADMIN_ROUTES:
        project_id = None
    else:
        from . import access, environments

        project_id, env_id = access.scope_of(request.path_params, environments.selected.get())
    if project_id is None:
        if route.startswith(ANY_SIGNED_IN):  # their own account: password, tokens, GitHub link
            return
        if user.get("role") == "consumer" and request.method in READ_METHODS and route in ("/api/projects", "/api/onboarding"):
            return
        if not has_role(user, need):
            raise HTTPException(403, f"This needs the {need} role; you are a {user.get('role')}")
        return
    role = access.project_role(user, project_id, env_id)
    if role == "none":
        raise HTTPException(404, "Project not found")
    if role == "consumer":
        env = store.get_environment(env_id) if env_id is not None else None
        if not consumer_ok(request.method, route):
            raise HTTPException(403, "Consumers can browse Discover, Monitor and Govern pages, run read-only SQL and sign up for contracts; nothing else")
        if route != _P + "/environments" and not (env and access.consumer_sees(user, project_id, env)):
            raise HTTPException(403, "Consumers see Production, and any environment an admin granted them")
        return
    if not access.has(role, need):
        where = ""
        if env_id is not None:
            env = store.get_environment(env_id)
            where = f" in {env['name']}" if env else ""
        raise HTTPException(403, f"This needs the {need} role{where}; you are a {role} there")
    if (request.method, route) in _dev_mode_routes() and role != "viewer" and not dev_mode(user) \
            and has_role(user, "developer"):
        raise HTTPException(403, "Development mode is off, so you are viewing the main branch read-only. "
                                 "Turn Development mode on to make changes.")


def require(role: str) -> dict[str, Any]:
    user = current_user()
    if not has_role(user, role):
        raise HTTPException(403, f"This needs the {role} role")
    return user


# ---- first admin -----------------------------------------------------------------------

def bootstrap_admin() -> None:
    """Create the first admin from ELTMO_ADMIN_USER / ELTMO_ADMIN_PASSWORD."""
    username = config.env("ELTMO_ADMIN_USER")
    password = config.env("ELTMO_ADMIN_PASSWORD")
    if username and password and not store.find_user(username=username):
        store.create_user(username=username, name=username, role="admin", provider="local",
                          password_hash=hash_password(password))


SETUP_CODE = "setup_code"


def setup_code(create: bool = False) -> str | None:
    """The one-time code that lets someone create the first admin on a server with a public address. It is
    printed in the server's log, which only the person who runs the server can read."""
    code = vault.decrypt(store.get_setting(SETUP_CODE))
    if not code and create:
        letters = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        store.set_setting(SETUP_CODE, vault.encrypt("-".join("".join(secrets.choice(letters) for _ in range(5)) for _ in range(4))))
        code = vault.decrypt(store.get_setting(SETUP_CODE))  # as stored: replicas that start together end up with the same one
    return code


def announce_setup() -> None:
    """At start-up, while nobody can sign in yet: say in the log how to create the first admin."""
    if config.auth_enabled() and store.count_users() == 0 and not publicdemo.enabled():
        code = setup_code(create=True)
        print(f"\n  Eltmo has no admin yet. Open {config.public_url()} (or the address of this server) and create one"
              f"\n  with this setup code: {code}\n", file=sys.stderr, flush=True)


def setup_code_matches(given: str | None) -> bool:
    code = setup_code()
    plain = "".join(c for c in (given or "").upper() if c.isalnum())
    return bool(code and plain) and hmac.compare_digest(code.replace("-", ""), plain)


def password_login() -> bool:
    return (config.env("ELTMO_PASSWORD_LOGIN") or "true").strip().lower() != "false"


# ---- OAuth / OpenID Connect -----------------------------------------------------------

def providers() -> list[dict[str, str]]:
    out = []
    if config.env("ELTMO_GITHUB_CLIENT_ID") and config.env("ELTMO_GITHUB_CLIENT_SECRET"):
        out.append({"id": "github", "label": "GitHub"})
    if config.env("ELTMO_OIDC_ISSUER") and config.env("ELTMO_OIDC_CLIENT_ID"):
        out.append({"id": "oidc", "label": config.env("ELTMO_OIDC_NAME", "Single sign-on") or "SSO"})
    return out


def _http_json(url: str, data: dict[str, str] | None = None, headers: dict[str, str] | None = None) -> Any:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"Accept": "application/json", **(headers or {})})
    # an address typed in the app may be on the private network (Keycloak often is), but never a cloud's metadata service
    typed = serversettings.saved("ELTMO_OIDC_ISSUER") and not url.startswith(("https://github.com/", "https://api.github.com/"))
    try:
        with (netguard.urlopen(req, timeout=20, allow_private=True) if typed else urllib.request.urlopen(req, timeout=20)) as resp:
            return json.loads(resp.read().decode() or "null")
    except ValueError as exc:
        raise HTTPException(502, "The sign-in provider's answer could not be read") from exc
    except urllib.error.HTTPError as exc:
        refused = " It did not accept the request: check the client ID, the client secret and the redirect address" \
            if data is not None and exc.code in (400, 401, 403) else ""
        raise HTTPException(502, f"Sign-in provider error ({exc.code}).{refused}") from exc
    except urllib.error.URLError as exc:
        raise HTTPException(502, "Could not reach the sign-in provider") from exc


_discovery: dict[str, tuple[float, dict]] = {}


def _oidc_config() -> dict[str, Any]:
    issuer = (config.env("ELTMO_OIDC_ISSUER") or "").rstrip("/")
    cached = _discovery.get(issuer)
    if cached and cached[0] > time.time():
        return cached[1]
    doc = _http_json(issuer + "/.well-known/openid-configuration")
    _discovery[issuer] = (time.time() + 3600, doc)
    return doc


def check_issuer(issuer: str) -> dict[str, Any]:
    """Ask a provider for its OpenID Connect description, before the address is saved."""
    issuer = issuer.strip().rstrip("/")
    req = urllib.request.Request(issuer + "/.well-known/openid-configuration", headers={"Accept": "application/json"})
    try:
        with netguard.urlopen(req, timeout=15, allow_private=True) as resp:
            doc = json.loads(resp.read(1 << 20).decode() or "null")
    except urllib.error.HTTPError as exc:
        raise ValueError(f"{issuer} has no OpenID Connect description (it answered {exc.code}). Check the issuer address") from exc
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None)
        raise ValueError(f"Could not read the OpenID Connect description of {issuer}" + (f": {reason}" if reason else "")) from exc
    missing = [k for k in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint") if not isinstance(doc, dict) or not doc.get(k)]
    if missing:
        raise ValueError(f"{issuer} does not offer what Eltmo needs ({', '.join(missing)})")
    return doc


def _secret(name: str) -> str:
    """A client secret; it may be a reference to a vault, like connection passwords."""
    try:
        return secrets_store.resolve(config.env(name) or "") or ""
    except ValueError as exc:
        raise HTTPException(502, f"Could not read the client secret: {exc}") from exc


def redirect_uri(provider: str) -> str:
    return f"{config.public_url()}/api/auth/oauth/{provider}/callback"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def start_url(provider: str, link: bool, test: bool = False) -> tuple[str, str]:
    """The provider's authorization URL and the value to keep in the state cookie."""
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    cookie = json.dumps({"state": state, "verifier": verifier, "link": link, "test": test, "provider": provider})
    if provider == "github":
        need_orgs = config.env("ELTMO_GITHUB_ORG") or sso.configured()
        scope = "read:user user:email" + ("" if test else " repo") + (" read:org" if need_orgs else "")
        params = {"client_id": config.env("ELTMO_GITHUB_CLIENT_ID"), "redirect_uri": redirect_uri("github"),
                  "scope": scope, "state": state, "allow_signup": "false"}
        return "https://github.com/login/oauth/authorize?" + urllib.parse.urlencode(params), cookie
    if provider == "oidc":
        doc = _oidc_config()
        params = {"client_id": config.env("ELTMO_OIDC_CLIENT_ID"), "redirect_uri": redirect_uri("oidc"),
                  "response_type": "code", "scope": config.env("ELTMO_OIDC_SCOPES", "openid email profile"),
                  "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
        return doc["authorization_endpoint"] + "?" + urllib.parse.urlencode(params), cookie
    raise HTTPException(404, "Unknown sign-in provider")


def _github_identity(code: str) -> dict[str, Any]:
    token = _http_json("https://github.com/login/oauth/access_token", {
        "client_id": config.env("ELTMO_GITHUB_CLIENT_ID") or "",
        "client_secret": _secret("ELTMO_GITHUB_CLIENT_SECRET"),
        "code": code, "redirect_uri": redirect_uri("github")})
    access = (token or {}).get("access_token")
    if not access:
        raise HTTPException(400, "GitHub did not return a token")
    headers = {"Authorization": f"Bearer {access}", "Accept": "application/vnd.github+json"}
    profile = _http_json("https://api.github.com/user", headers=headers)
    # only the primary email GitHub has verified: it may link this sign-in to an account an admin made
    emails = _http_json("https://api.github.com/user/emails", headers=headers) or []
    primary = [e for e in emails if e.get("primary") and e.get("verified")]
    email = primary[0]["email"] if primary else None
    org = config.env("ELTMO_GITHUB_ORG")
    if org:
        orgs = {o.get("login", "").lower() for o in _http_json("https://api.github.com/user/orgs", headers=headers)}
        if org.lower() not in orgs:
            raise HTTPException(403, f"Your GitHub account is not a member of {org}")
    groups: list[str] = []
    if sso.configured():  # organization teams, as "org/team-slug"
        try:
            teams = _http_json("https://api.github.com/user/teams?per_page=100", headers=headers) or []
            groups = [f"{t['organization']['login']}/{t['slug']}" for t in teams]
        except HTTPException:
            groups = []
    return {"subject": str(profile["id"]), "username": profile["login"], "name": profile.get("name") or
            profile["login"], "email": email, "github_login": profile["login"], "github_token": access,
            "groups": groups}


def _id_token_claims(id_token: str | None) -> dict[str, Any]:
    """The claims of the ID token that came straight from the provider's token endpoint over TLS
    (so its signature need not be checked again here). Only used to read group claims."""
    try:
        payload = (id_token or "").split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


def _oidc_identity(code: str, verifier: str) -> dict[str, Any]:
    doc = _oidc_config()
    token = _http_json(doc["token_endpoint"], {
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri("oidc"),
        "client_id": config.env("ELTMO_OIDC_CLIENT_ID") or "",
        "client_secret": _secret("ELTMO_OIDC_CLIENT_SECRET"), "code_verifier": verifier})
    access = (token or {}).get("access_token")
    if not access:
        raise HTTPException(400, "The sign-in provider did not return a token")
    # The userinfo endpoint is called over TLS with the access token, so its answer can be
    # trusted without verifying the ID token's signature here.
    info = _http_json(doc["userinfo_endpoint"], headers={"Authorization": f"Bearer {access}"})
    claims = {**_id_token_claims((token or {}).get("id_token")), **info}
    claim = sso.settings()["groups_claim"]
    # groups may be in the ID token, the userinfo answer, or both
    groups = sorted(set(sso.claim_groups(_id_token_claims((token or {}).get("id_token")), claim)) |
                    set(sso.claim_groups(info, claim)))
    email = info.get("email")
    if email and info.get("email_verified") is not True:  # an unverified (or unstated) email proves nothing
        email = None
    domains = [d.strip().lower() for d in (config.env("ELTMO_OIDC_ALLOWED_DOMAINS") or "").split(",") if d.strip()]
    if domains and (not email or email.rsplit("@", 1)[-1].lower() not in domains):
        raise HTTPException(403, "Your account's email domain is not allowed here")
    username = info.get("preferred_username") or (email.split("@")[0] if email else info["sub"])
    return {"subject": info["sub"], "username": username, "name": info.get("name") or claims.get("name") or username,
            "email": email, "groups": groups}


def _unique_username(base: str) -> str:
    base = "".join(c for c in base if c.isalnum() or c in "-_.").strip(".") or "user"
    name, n = base, 1
    while store.find_user(username=name):
        n += 1
        name = f"{base}{n}"
    return name


def _admin_emails() -> set[str]:
    return {e.strip().lower() for e in (config.env("ELTMO_ADMIN_EMAILS") or "").split(",") if e.strip()}


def open_first_admin_allowed(host: str | None = None) -> bool:
    """Whether the first visitor may become admin (setup page, first OAuth sign-in). Only on a local
    install (public address and the address being browsed both localhost), or when
    ELTMO_ALLOW_OPEN_SETUP=true; otherwise the setup page asks for the code in the server's log."""
    if (config.env("ELTMO_ALLOW_OPEN_SETUP") or "").lower() == "true":
        return True
    if host is not None and host.rsplit(":", 1)[0].strip("[]").lower() not in ("localhost", "127.0.0.1", "::1"):
        return False
    return config.is_local_install()


def signup_allowed(provider: str) -> bool:
    """May a stranger who signs in with this provider get an account? ELTMO_ALLOW_SIGNUP=true/false
    decides when set. Unset: GitHub sign-in needs ELTMO_GITHUB_ORG (else anyone with a GitHub account
    could get in), OIDC trusts the identity provider's own user list."""
    setting = (config.env("ELTMO_ALLOW_SIGNUP") or "").lower()
    if setting in ("true", "false"):
        return setting == "true"
    return not (provider == "github" and not config.env("ELTMO_GITHUB_ORG"))


def _role_for_new_user(email: str | None) -> str:
    admins = _admin_emails()
    if (store.count_users() == 0 and open_first_admin_allowed()) or (email and email.lower() in admins):
        return "admin"
    role = config.env("ELTMO_DEFAULT_ROLE", "viewer") or "viewer"
    return role if role in ROLES else "viewer"


def _account_of(provider: str, ident: dict[str, Any]) -> dict[str, Any] | None:
    """The account a provider's identity signs in to, if there is one."""
    user = store.find_user(provider=provider, subject=ident["subject"])
    if not user and ident.get("email"):
        # An email may claim an account only when an admin pre-created it and nobody has signed in to
        # it yet. Never take over an account that has a password or is bound to another identity.
        pre = store.find_user(email=ident["email"])
        if pre and not pre.get("subject") and not pre.get("password_hash") and pre.get("provider") == "local" \
                and not pre.get("last_login_at"):
            user = pre
    return user


def _check_new(provider: str, email: str | None) -> None:
    if not signup_allowed(provider) and (email or "").lower() not in _admin_emails():
        raise HTTPException(403, "Ask an admin to add your account first")


def _new_role(email: str | None, groups: list[str]) -> tuple[str, str | None]:
    role = _role_for_new_user(email)
    if role == "admin":  # the first person and ELTMO_ADMIN_EMAILS stay admins whatever their groups say
        return role, "manual"
    return sso.new_user_role(groups, role)


def finish_test(provider: str, code: str, state: str, cookie: str | None) -> None:
    """The end of an admin's test sign-in: work out what would happen and note it. Nobody is signed in and no
    account changes."""
    try:
        saved = _oauth_state(provider, state, cookie)
        ident = _github_identity(code) if provider == "github" else _oidc_identity(code, saved["verifier"])
        groups = ident["groups"]
        sso.check_allowed(groups)
        user = _account_of(provider, ident)
        if user and user.get("disabled"):
            raise HTTPException(403, "This account is disabled in Eltmo")
        if user:
            cfg = sso.settings()
            mapped = sso.decide(groups, cfg)["role"] or cfg.get("unmapped_role") if sso.configured(cfg) else None
            role = mapped if mapped and user.get("role_source") != "manual" else user["role"]
        else:
            _check_new(provider, ident.get("email"))
            role, _ = _new_role(ident.get("email"), groups)
    except HTTPException as exc:
        serversettings.record_sign_in(provider, {"ok": False, "detail": str(exc.detail)})
        return
    except (KeyError, TypeError, ValueError) as exc:
        serversettings.record_sign_in(provider, {"ok": False, "detail": f"The provider's answer is missing something ({exc})"})
        return
    serversettings.record_sign_in(provider, {
        "ok": True, "detail": "", "username": ident["username"], "email": ident.get("email"), "groups": groups[:50],
        "role": role, "user_id": user["id"] if user else None})


def _oauth_state(provider: str, state: str, cookie: str | None) -> dict[str, Any]:
    try:
        saved = json.loads(cookie or "{}")
    except ValueError:
        saved = {}
    if not saved or saved.get("provider") != provider or not hmac.compare_digest(saved.get("state", ""), state):
        raise HTTPException(400, "Sign-in expired or was started in another browser; try again")
    return saved


def is_test(cookie: str | None) -> bool:
    """Whether the sign-in under way in this browser is a test an admin started from the settings page."""
    try:
        return bool(json.loads(cookie or "{}").get("test"))
    except (ValueError, AttributeError):
        return False


def finish_oauth(provider: str, code: str, state: str, cookie: str | None) -> tuple[dict[str, Any], bool]:
    """Complete a sign-in (or a GitHub link for the signed-in user). Returns (user, linked)."""
    saved = _oauth_state(provider, state, cookie)
    ident = _github_identity(code) if provider == "github" else _oidc_identity(code, saved["verifier"])
    groups = ident.pop("groups", [])
    token = vault.encrypt(ident.pop("github_token", None))
    if saved.get("link"):
        user = _current.get()
        if not user or not user.get("id"):
            raise HTTPException(401, "Sign in first, then connect GitHub")
        return store.update_user(user["id"], github_login=ident.get("github_login"), github_token=token), True  # type: ignore[return-value]
    user = _account_of(provider, ident)
    sso.check_allowed(groups)
    if user:
        if user.get("disabled"):
            raise HTTPException(403, "Your account is disabled")
        fields: dict[str, Any] = {"provider": provider, "subject": ident["subject"]}
        if provider == "github":
            fields.update(github_login=ident["github_login"], github_token=token)
        user = sso.sync(store.update_user(user["id"], **fields), groups)  # type: ignore[arg-type]
    else:
        first = store.count_users() == 0
        if first and not open_first_admin_allowed() and not (ident.get("email") or "").lower() in _admin_emails():
            raise HTTPException(403, "This server has no admin yet. Create one on the sign-in page first, with the setup code "
                                     "from the server's log")
        _check_new(provider, ident.get("email"))
        role, source = _new_role(ident.get("email"), groups)
        user = store.create_user(
            username=_unique_username(ident["username"]), name=ident.get("name"), email=ident.get("email"),
            role=role, role_source=source, provider=provider, subject=ident["subject"],
            github_login=ident.get("github_login"), github_token=token)
        user = sso.sync(user, groups)
    if user and user["role"] == "admin":  # as good as a test sign-in: password sign-in may be turned off now
        serversettings.record_sign_in(provider, {
            "ok": True, "detail": "", "username": user["username"], "email": user.get("email"), "groups": groups[:50],
            "role": "admin", "user_id": user["id"]}, only_if_new=True)
    return user, False  # type: ignore[return-value]


def user_github_token(user: dict[str, Any] | None) -> str | None:
    return vault.decrypt((user or {}).get("github_token"))
