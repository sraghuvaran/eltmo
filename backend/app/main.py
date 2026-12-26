"""HTTP API for Eltmo, plus the built frontend when present."""
from __future__ import annotations

import urllib.parse
import asyncio
import gzip
from datetime import datetime, timedelta, timezone
import json
import logging
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import BackgroundTasks, Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.routing import Match
from pydantic import BaseModel, ConfigDict, Field

import re

from fastapi.responses import JSONResponse
from . import (nodelabels, ai, aiprovider, aiskills, aitasks, compress, publicurl, joblineage, stewardship, incidents, targets, compare, productjoins, products, usage, deprecations, netguard, catdocs, compliance, retention, pageaccess, deploys, dbtver, dbtcmd, gallery, access, monitor, failures, advisor, bi, limits, sso, contract_checks, contracts, governance, airflow_export, alerts, artifacts, auth, ci, config, connections, dataquality, demo, elementary, entity_health, environments, onboarding,
               contractform, domains, reach, reviews, todo, explore, files, git_ops, github_access, jobfiles, github_flow, glossary, home, ide, impact, ingest, ingest_health, jobs, releases, rollbacks, sprints, metrics, reportaccess, reportfolders, semantic_api, packages, versions, migrations, upgrade, upgrading, version, profiling, quality, lineage, projects, runner, sqlquery,
               secrets_store, serversettings, store, publicdemo, pyide, reports, reportlineage,
               telemetry, templates, varsets, vault, worker, workspaces)

app = FastAPI(title="Eltmo", version=version.VERSION, dependencies=[Depends(auth.authorize)])
app.add_middleware(compress.CompressJSON)  # added first, so it is innermost and sees an answer before it is passed on in pieces


async def _move_old_logs() -> None:
    try:
        while await asyncio.to_thread(store.migrate_db_logs):
            await asyncio.sleep(0.2)
    except Exception:  # noqa: BLE001 - the app works with logs in either place
        logging.getLogger("eltmo").warning("moving old run logs to the log store failed", exc_info=True)


@app.on_event("startup")
async def _startup() -> None:
    if publicdemo.enabled():
        await asyncio.to_thread(publicdemo.prepare)  # first: it lays out the data folder and drops the server's variables
    telemetry.setup()
    try:
        store.init()  # numbered migrations; takes a verified backup first when the database is not new
    except migrations.UpgradeBlocked as exc:
        logging.getLogger("eltmo").critical("Eltmo did not start: %s", exc)
        raise
    upgrade.record_start()
    asyncio.create_task(_move_old_logs())  # older runs keep their log in the database until this has moved it
    auth.bootstrap_admin()
    auth.announce_setup()
    worker.startup_sweep()
    store.fail_stale_ci_runs()
    asyncio.create_task(ci.poll_loop())
    try:
        jobs.split_multi_env_jobs()  # one environment per job
        jobs.adopt_env_jobs()  # jobs aimed at an environment's connection run in that environment
    except Exception:  # noqa: BLE001 - never block startup on it
        logging.getLogger("eltmo").exception("could not split multi-environment jobs")
    await worker.start_embedded()
    jobs.start_scheduler()
    asyncio.create_task(asyncio.to_thread(reports.warm_up))
    await demo.bootstrap()


@app.on_event("shutdown")
async def _shutdown() -> None:
    await jobs.stop_scheduler()
    await worker.stop()
    await asyncio.to_thread(reports.stop_all)
    telemetry.shutdown()


_PROJECT_WRITE = re.compile(r"^/api/projects/(\d+)/(?!ai/|jobs\b|ci\b|metrics\b|sl\b|grants\b|access\b|approvals\b|deployments\b|alerts\b|monitor\b|releases\b|alert-channels\b|slas\b|cost\b|glossary\b|metadata\b|todo\b|sql\b|profiling\b|ide/py/(?:analyze|format)\b|dataquality/failing-rows\b|contracts/check\b|contracts/[^/]+/(?:check|consumers)\b|contract-consumers\b|deprecations/\d+/acknowledge\b|usage/sync\b|reports/view/\d+/api/query$|reports/access/now$|reports/stars$)")

_REPORT_VIEW = re.compile(r"^/api/projects/\d+/reports/view/(\d+)(?:/|$)")


_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    # forms may post to GitHub only: the GitHub App setup sends the manifest there
    "Content-Security-Policy": f"frame-ancestors 'none'; base-uri 'self'; form-action 'self' {github_access.web_url()}; object-src 'none'",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
# The page's own scripts only. Styles stay inline (React sets style attributes); images may be data:/blob: (docs assets).
# ELTMO_CSP=enforce (default) blocks what breaks the policy, "report" only logs it in the browser console, "off" omits it.
_SCRIPT_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; "
               "font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; object-src 'none'; "
               "form-action 'self' " + github_access.web_url())
_CSP_SKIP = ("/docs", "/redoc", "/openapi.json")  # FastAPI's API explorer loads its scripts from a CDN


def _is_project_settings(request: Request) -> bool:
    """Whether the request is a project setting, which ignores the environment being viewed (auth.follows_project_not_env)."""
    path = request.url.path
    if not path.startswith("/api/projects/"):
        return False
    scope = request.scope
    for route in app.router.routes:
        match, _ = route.matches(scope)
        if match == Match.FULL:
            return auth.follows_project_not_env(request.method, getattr(route, "path", ""))
    return False


@app.middleware("http")
async def _audit(request: Request, call_next):
    access.project_wide.set(_is_project_settings(request))
    env_header = next((request.headers[h] for h in environments.HEADERS if h in request.headers), "")
    env_id = int(env_header) if env_header.isdigit() else None
    in_report = _REPORT_VIEW.match(request.url.path)
    if in_report:  # a report's own requests cannot send the header, so its address names the environment (0: development)
        env_id = int(in_report.group(1)) or None
    lock = config.locked_environment()
    if lock:  # a locked install serves one environment, whatever the browser asks for
        pm = re.match(r"^/api/projects/(\d+)", request.url.path)
        env_id = await asyncio.to_thread(environments.locked_env_id, int(pm.group(1)), lock) if pm else None
    if access.project_wide.get():
        env_id = None
    environments.selected.set(env_id)
    match = _PROJECT_WRITE.match(request.url.path)
    if env_id and match and request.method not in auth.READ_METHODS:
        env = await asyncio.to_thread(environments.blocks_writes, int(match.group(1)), env_id)
        if env:
            where = "Make changes in your Development install" if lock else "Switch to Development to make changes"
            return JSONResponse({"detail": f"{env['name']} is read-only here. {where}, or change it through a job."}, status_code=403)
    started = time.perf_counter()
    if publicdemo.enabled():
        response = await publicdemo.answer(app, request, call_next)
    else:
        response = await call_next(request)
    for header, value in _SECURITY_HEADERS.items():
        if not (in_report and header == "X-Frame-Options"):  # the Reports page shows reports in a frame (same origin)
            response.headers.setdefault(header, value)
    if request.url.path.startswith("/assets/") and response.status_code == 200:
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"  # file names carry a content hash
    csp_mode = (config.env("ELTMO_CSP") or "enforce").lower()
    if csp_mode != "off" and not request.url.path.startswith(_CSP_SKIP) and not in_report and "text/html" in response.headers.get("content-type", ""):
        if csp_mode == "enforce":
            response.headers["Content-Security-Policy"] = _SCRIPT_CSP
        else:
            response.headers["Content-Security-Policy-Report-Only"] = _SCRIPT_CSP
    if request.url.path.startswith("/api/"):
        route = getattr(request.scope.get("route"), "path", None) or "unmatched"
        telemetry.http_request(request.method, route, response.status_code, time.perf_counter() - started)
    if request.url.path.startswith("/api/") and (request.method not in auth.READ_METHODS or getattr(request.state, "audit_read", False)) \
            and not request.url.path.startswith(("/api/auth/oauth", "/api/auth/login", "/api/auth/setup")):
        user = getattr(request.state, "user", None)
        detail = getattr(request.state, "audit_detail", None)
        if detail is None and request.method in ("PUT", "PATCH", "DELETE") and request.scope.get("path_params"):
            verb = {"PUT": "updated", "PATCH": "updated", "DELETE": "deleted"}[request.method]
            ids = ", ".join(f"{k}={v}" for k, v in request.scope["path_params"].items() if k != "project_id")
            detail = f"{verb} {route.rsplit('/{', 1)[0].rsplit('/', 1)[-1].replace('-', ' ')} {ids}".strip()
        try:
            await asyncio.to_thread(store.audit, user, request.method, request.url.path, response.status_code, detail)
        except Exception:  # noqa: BLE001 - never fail a request because of the audit log
            pass
    return response


def _audit_read(request: Request, project: dict[str, Any], what: str, result: dict[str, Any]) -> None:
    """Write down that data was read, in the shape the Data access report reads (also for a GET)."""
    request.state.audit_read = True
    request.state.audit_detail = (f"env={_sql_environment(project)} {what} | rows={len(result.get('rows') or [])}"
                                  + (f" masked={','.join(result['masked'])}" if result.get("masked") else ""))


def _main_project(project_id: int) -> dict[str, Any]:
    """The project's shared main checkout (for admin settings, connections and jobs)."""
    project = store.get_project(project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    return project


def _project(project_id: int) -> dict[str, Any]:
    """The project as the caller sees it: the staging or production environment they picked, or
    their own workspace (with the development environment and their credentials)."""
    project = _main_project(project_id)
    try:
        return environments.for_request(project)
    except environments.EnvError as exc:
        raise HTTPException(400, str(exc)) from exc
    except git_ops.GitError as exc:
        raise HTTPException(500, f"Could not prepare your workspace: {exc}") from exc


async def _aproject(project_id: int) -> dict[str, Any]:
    """`_project` for async handlers: it reads the database and may run git, so it must not hold the event loop."""
    return await asyncio.to_thread(_project, project_id)


async def _amain_project(project_id: int) -> dict[str, Any]:
    return await asyncio.to_thread(_main_project, project_id)


def _check_target(project: dict[str, Any], target: str | None) -> str | None:
    """A caller may point a preview at another connection of the profile, but not at the one a staging or
    production environment uses, unless that environment lets them run dbt from Develop (its "Run from
    Develop" setting): otherwise a developer's workspace could write to production and skip its review."""
    if not target or target == project.get("target"):
        return target
    env = environments.env_for_target(project["id"], target)
    if env:
        reason = environments.run_denial(env, auth.current_user())
        if reason:
            raise HTTPException(403, reason)
    return target


def _workspace_branch(project: dict[str, Any]) -> str | None:
    try:
        return git_ops.git(["rev-parse", "--abbrev-ref", "HEAD"], project["path"]).strip()
    except git_ops.GitError:
        return None


def _run_project(project_id: int, project: dict[str, Any], target: str | None,
                 command: str) -> tuple[dict[str, Any], str | None]:
    """The project a dbt command runs in, and its target. The branch checked out in Develop decides: on the branch
    of a staging or production environment that lets this person run dbt from Develop, the run uses that
    environment's connection (or their own login for it); on any other branch it uses Development. A target
    typed by hand may only name the connection the branch already selects. Every run against another
    environment is written to the audit log."""
    branch = _workspace_branch(project)
    env = environments.env_for_branch(project_id, branch)
    if env and environments.run_denial(env, auth.current_user()):
        env = None  # not allowed here: the run goes to Development, as on any other branch
    if target and target != project.get("target"):
        owner = environments.env_for_target(project_id, target)
        if owner and (not env or owner["id"] != env["id"]):
            raise HTTPException(403, f"Runs against {owner['name']} follow the branch checked out in Develop: switch to "
                                     f"{owner['branch']} (if {owner['name']} allows running dbt from Develop). "
                                     "A hand-typed --target cannot pick another environment's connection.")
    if not env:
        return project, target
    user = auth.current_user()
    try:
        view = environments.run_view(_main_project(project_id), env, user, project)
    except environments.EnvError as exc:
        raise HTTPException(403, str(exc)) from exc
    store.audit(user, "RUN", f"/api/projects/{project_id}/runs", 201,
                f"dbt {command} --target {env['target']} on {env['name']} (branch {branch}, from Develop)")
    return view, env["target"]


def _status(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Latest result per node as this user sees it: the main checkout's results (from jobs),
    overridden by results from their own workspace. In single-user mode every run counts."""
    if str(project.get("workspace", "")).startswith("env:"):
        return store.latest_node_status(project["id"], project["workspace"])
    if not workspaces.enabled():
        return store.latest_node_status(project["id"])
    status = store.latest_node_status(project["id"], workspaces.MAIN)
    if project.get("workspace") not in (None, workspaces.MAIN):
        status.update(store.latest_node_status(project["id"], project["workspace"]))
    return status


@app.middleware("http")
async def _read_only_during_upgrade(request: Request, call_next):
    """While the updater backs up and switches versions nobody may change anything, so nothing can be lost."""
    path = request.url.path
    if request.method not in auth.READ_METHODS and path.startswith("/api/") and not path.startswith("/api/auth/") \
            and await asyncio.to_thread(upgrading.locked):
        return JSONResponse({"detail": upgrading.READ_ONLY}, status_code=503, headers={"Retry-After": "60"})
    return await call_next(request)


@app.exception_handler(limits.LimitError)
async def _limit_hit(_request: Request, exc: limits.LimitError) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=429)


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(429 if isinstance(exc, limits.LimitError) else 400, str(exc))


# ---- meta -------------------------------------------------------------------

@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "executables": runner.available_executables(),
            "warehouses": list(connections.SUPPORTED_TYPES), "auth": config.auth_enabled(),
            "database": "postgres" if config.database_url() else "sqlite",
            "scheduler": jobs.scheduler_enabled(), "upgrading": (upgrading.paused() or {}).get("phase")}


@app.get("/api/ready")
def ready() -> dict[str, Any]:
    """Readiness for a load balancer: this replica can reach the app database."""
    try:
        with store.connect() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, "Database not reachable") from exc
    return {"ok": True, "instance": runner.instance_name()}


# ---- sign-in -----------------------------------------------------------------------

class LoginIn(BaseModel):
    username: str
    password: str


class SetupIn(BaseModel):
    code: str | None = None  # from the server's log; needed when the server is not opened on localhost
    username: str
    password: str
    name: str | None = None
    email: str | None = None


@app.get("/api/auth/me")
def auth_me(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    enabled = config.auth_enabled()
    empty = enabled and store.count_users() == 0 and not publicdemo.enabled()
    return {
        "auth_enabled": enabled,
        "user": auth.public(user) if user else None,
        "needs_setup": empty,
        "setup_code_needed": empty and not auth.open_first_admin_allowed(request.headers.get("host")),
        "providers": auth.providers() if enabled else [],
        "password_login": enabled and auth.password_login(),
        "locked_environment": config.locked_environment(),
        "public_demo": publicdemo.enabled(),
    }


@app.post("/api/auth/demo")
def auth_demo(request: Request, response: Response) -> dict[str, Any]:
    """Look around in a public demo (ELTMO_PUBLIC_DEMO): an account of their own for whoever asks, as a viewer."""
    if not publicdemo.enabled():
        raise HTTPException(404, "This server is not a public demo")
    user = publicdemo.new_visitor(request.client.host if request.client else "")
    auth.set_session_cookie(response, auth.new_session(user["id"]))
    return {"user": auth.public(user)}


class DevModeIn(BaseModel):
    enabled: bool


@app.put("/api/me/dev-mode")
def set_dev_mode(body: DevModeIn, request: Request) -> dict[str, Any]:
    """Turn Development mode on or off for me. On: I work on my own branch in my own workspace.
    Off: I see the main branch, read-only. Viewers are always off."""
    user = getattr(request.state, "user", None)
    if not config.auth_enabled() or not user or not user.get("id"):
        raise HTTPException(400, "Development mode needs sign-in to be on")
    if not auth.has_role(user, "developer"):
        raise HTTPException(403, "Only developers can turn on Development mode")
    updated = store.update_user(user["id"], dev_mode=1 if body.enabled else 0)
    return {"dev_mode": auth.dev_mode(updated)}


@app.post("/api/auth/login")
def auth_login(body: LoginIn, request: Request, response: Response) -> dict[str, Any]:
    if not config.auth_enabled():
        raise HTTPException(400, "Sign-in is turned off on this server")
    if not auth.password_login():
        raise HTTPException(403, "Signing in with a password is turned off here. Use single sign-on")
    key = f"{request.client.host if request.client else ''}:{body.username.lower()}"
    auth.throttle(key)
    user = store.find_user(username=body.username.strip())
    if not user or user.get("disabled") or not auth.verify_password(body.password, user.get("password_hash")):
        auth.record_failure(key)
        store.audit({"username": body.username[:64]}, "POST", "/api/auth/login", 401, "failed sign-in")
        raise HTTPException(401, "Wrong username or password")
    auth._failures.pop(key, None)
    auth.set_session_cookie(response, auth.new_session(user["id"]))
    store.audit(user, "POST", "/api/auth/login", 200, "signed in")
    return {"user": auth.public(user)}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response) -> dict[str, bool]:
    for name in (auth.SESSION_COOKIE, auth.OLD_SESSION_COOKIE):
        auth.end_session(request.cookies.get(name))
        response.delete_cookie(name, path="/")
    return {"ok": True}


def _first_admin(body: SetupIn) -> dict[str, Any]:
    try:
        auth.check_password_policy(body.password)
        if not body.username.strip():
            raise ValueError("Choose a username")
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return store.create_user(username=body.username.strip(), name=body.name or body.username, email=body.email,
                             role="admin", provider="local", password_hash=auth.hash_password(body.password))


@app.post("/api/auth/setup")
def auth_setup(body: SetupIn, request: Request, response: Response) -> dict[str, Any]:
    """Create the first admin. Only works while there are no users at all."""
    if not config.auth_enabled() or store.count_users() > 0:
        raise HTTPException(403, "Setup is already done")
    if not auth.open_first_admin_allowed(request.headers.get("host")):
        key = f"{request.client.host if request.client else ''}:first admin"
        auth.throttle(key)
        if not auth.setup_code_matches(body.code):
            auth.record_failure(key)
            raise HTTPException(403, "That is not the setup code. It is in the server's log, printed when Eltmo started")
    user = _first_admin(body)
    store.set_setting(auth.SETUP_CODE, None)
    auth.set_session_cookie(response, auth.new_session(user["id"]))
    return {"user": auth.public(user)}


@app.get("/api/auth/oauth/{provider}/start", include_in_schema=False)
def oauth_start(provider: str, link: bool = False) -> RedirectResponse:
    if provider not in {p["id"] for p in auth.providers()}:
        raise HTTPException(404, "This sign-in provider is not configured")
    url, state = auth.start_url(provider, link)
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(auth.STATE_COOKIE, state, httponly=True, samesite="lax", secure=auth.cookie_secure(),
                    max_age=600, path="/api/auth/oauth")
    return resp


@app.get("/api/auth/oauth/{provider}/callback", include_in_schema=False)
def oauth_callback(provider: str, request: Request, code: str = "", state: str = "",
                   error: str = "", error_description: str = "") -> RedirectResponse:
    cookie = request.cookies.get(auth.STATE_COOKIE)
    if auth.is_test(cookie):  # started by an admin on the Sign-in page; it signs nobody in
        user = getattr(request.state, "user", None)
        if not user or not auth.has_role(user, "admin"):
            return RedirectResponse("/login?error=Sign+in+as+an+admin+first", status_code=302)
        if error or not code:
            serversettings.record_sign_in(provider, {"ok": False, "detail": (error_description or error or "The sign-in was cancelled")[:300]})
        else:
            auth.finish_test(provider, code, state, cookie)
        resp = RedirectResponse(f"/sso?tested={provider}", status_code=302)
        resp.delete_cookie(auth.STATE_COOKIE, path="/api/auth/oauth")
        return resp
    if error or not code:
        return RedirectResponse("/login?error=" + (error or "cancelled"), status_code=302)
    try:
        user, linked = auth.finish_oauth(provider, code, state, request.cookies.get(auth.STATE_COOKIE))
    except HTTPException as exc:
        from urllib.parse import quote
        return RedirectResponse("/login?error=" + quote(str(exc.detail)), status_code=302)
    resp = RedirectResponse("/account?github=connected" if linked else "/", status_code=302)
    resp.delete_cookie(auth.STATE_COOKIE, path="/api/auth/oauth")
    if not linked:
        auth.set_session_cookie(resp, auth.new_session(user["id"]))
    store.audit(user, "GET", f"/api/auth/oauth/{provider}", 200, "linked GitHub" if linked else "signed in")
    return resp


# ---- my account --------------------------------------------------------------------

class TokenIn(BaseModel):
    name: str
    days: int | None = 90
    role: str | None = None  # cap the token below its owner's role
    project_ids: list[int] | None = None  # limit the token to these projects


class PasswordIn(BaseModel):
    current: str = ""
    new: str


def _me() -> dict[str, Any]:
    user = auth.current_user()
    if not user.get("id"):
        raise HTTPException(400, "Sign-in is turned off on this server")
    return user


@app.get("/api/me/tokens")
def my_tokens() -> list[dict[str, Any]]:
    return store.list_api_tokens(_me()["id"])  # type: ignore[return-value]


def _issue_token(owner_id: int, body: TokenIn, request: Request) -> dict[str, Any]:
    if not body.name.strip():
        raise HTTPException(400, "Name the token after what will use it")
    days = body.days if body.days and body.days > 0 else None
    request.state.audit_detail = (f"created API token {body.name.strip()[:80]} for {_principal_name('user', owner_id)}"
                                  + (f", at most {body.role}" if body.role else "")
                                  + (f", for {days} days" if days else ", without an end date"))
    try:
        return auth.new_api_token(owner_id, body.name.strip()[:80], days, body.role or None, body.project_ids)
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/me/tokens", status_code=201)
def create_token(body: TokenIn, request: Request) -> dict[str, Any]:
    if (auth.current_user().get("_token")):
        raise HTTPException(403, "Create tokens while signed in to the app, not with another token")
    return _issue_token(_me()["id"], body, request)


@app.delete("/api/me/tokens/{token_id}", status_code=204)
def delete_token(token_id: int, request: Request) -> None:
    token = store.get_api_token(token_id)
    if token and token["user_id"] == _me()["id"]:
        request.state.audit_detail = _token_note("revoked", token)
    store.delete_api_token(_me()["id"], token_id)


def _token_note(verb: str, token: dict[str, Any]) -> str:
    return f"{verb} API token {token['name']} of {_principal_name('user', token['user_id'])}"


class RotateIn(BaseModel):
    grace_hours: int = 0  # keep the old secret working this long, so the caller can switch over


def _rotate(token: dict[str, Any], grace_hours: int) -> dict[str, Any]:
    """A new secret with the same name, role cap, projects and lifetime; the old one stops
    working now or after the grace period."""
    expires = token.get("expires_at")
    days = None
    if expires:
        left = (datetime.fromisoformat(expires) - datetime.now(timezone.utc)).total_seconds() / 86400
        days = max(1, int(left + 0.999))
    new = auth.new_api_token(token["user_id"], token["name"], days, token.get("role_cap"), token.get("project_ids"))
    if grace_hours > 0:
        store.expire_api_token(token["id"], (datetime.now(timezone.utc) + timedelta(hours=min(grace_hours, 168)))
                               .isoformat(timespec="seconds"))
    else:
        store.delete_api_token(None, token["id"])
    return new


@app.post("/api/me/tokens/{token_id}/rotate", status_code=201)
def rotate_my_token(token_id: int, request: Request, body: RotateIn | None = None) -> dict[str, Any]:
    token = store.get_api_token(token_id)
    if not token or token["user_id"] != _me()["id"]:
        raise HTTPException(404, "Token not found")
    request.state.audit_detail = _token_note("renewed the secret of", token)
    return _rotate(token, (body or RotateIn()).grace_hours)


@app.get("/api/tokens")
def all_tokens() -> list[dict[str, Any]]:
    """Every API token (admins): who owns it, what it may reach, when it was last used."""
    return store.list_api_tokens(None)


@app.delete("/api/tokens/{token_id}", status_code=204)
def revoke_token(token_id: int, request: Request) -> None:
    token = store.get_api_token(token_id)
    if not token:
        raise HTTPException(404, "Token not found")
    store.delete_api_token(None, token_id)
    request.state.audit_detail = _token_note("revoked", token)


@app.post("/api/tokens/{token_id}/rotate", status_code=201)
def rotate_any_token(token_id: int, request: Request, body: RotateIn | None = None) -> dict[str, Any]:
    token = store.get_api_token(token_id)
    if not token:
        raise HTTPException(404, "Token not found")
    request.state.audit_detail = _token_note("renewed the secret of", token)
    return _rotate(token, (body or RotateIn()).grace_hours)


class ServiceAccountIn(BaseModel):
    name: str
    role: str = "developer"
    description: str | None = None


@app.post("/api/service-accounts", status_code=201)
def create_service_account(body: ServiceAccountIn, request: Request) -> dict[str, Any]:
    """A non-human user for automation (CI, an orchestrator): it cannot sign in, only use tokens."""
    if body.role not in auth.ROLES:
        raise HTTPException(400, "role must be consumer, viewer, steward, developer or admin")
    name = body.name.strip()
    if not re.match(r"^[\w][\w.\-]{1,38}$", name):
        raise HTTPException(400, "Give the account a short name (letters, numbers, '.', '-' or '_')")
    username = name if name.startswith("svc-") else f"svc-{name}"
    if store.find_user(username=username):
        raise HTTPException(400, "That account name is taken")
    request.state.audit_detail = f"added service account {username} with the {body.role} role"
    user = store.create_user(username=username, name=body.description or name, role=body.role, provider="service",
                             role_source="manual")
    return auth.public(user)


@app.post("/api/service-accounts/{user_id}/tokens", status_code=201)
def create_service_token(user_id: int, body: TokenIn, request: Request) -> dict[str, Any]:
    user = store.get_user(user_id)
    if not user or user["provider"] != "service":
        raise HTTPException(404, "Service account not found")
    return _issue_token(user_id, body, request)


@app.delete("/api/me/github", status_code=204)
def disconnect_github() -> None:
    store.update_user(_me()["id"], github_token=None, github_login=None)


@app.put("/api/me/password")
def change_password(body: PasswordIn, response: Response) -> dict[str, bool]:
    user = _me()
    if user.get("_token"):
        raise HTTPException(403, "Change your password while signed in to the app, not with an API token")
    if user.get("password_hash") and not auth.verify_password(body.current, user["password_hash"]):
        raise HTTPException(400, "Your current password is wrong")
    try:
        auth.check_password_policy(body.new)
    except ValueError as exc:
        raise _bad_request(exc) from exc
    store.update_user(user["id"], password_hash=auth.hash_password(body.new))
    store.delete_user_sessions(user["id"])  # every other sign-in ends; this one gets a fresh session
    auth.set_session_cookie(response, auth.new_session(user["id"]))
    return {"ok": True}


# ---- users and audit (admins) ----------------------------------------------------------

class UserIn(BaseModel):
    username: str
    name: str | None = None
    email: str | None = None
    role: str = "developer"
    password: str | None = None


class UserPatch(BaseModel):
    name: str | None = None
    email: str | None = None
    role: str | None = None
    disabled: bool | None = None
    password: str | None = None
    role_source: str | None = None  # "sso": let the sign-in groups manage the role again


@app.get("/api/users")
def list_users() -> list[dict[str, Any]]:
    return [auth.public(u) for u in store.list_users()]


@app.post("/api/users", status_code=201)
def create_user(body: UserIn, request: Request) -> dict[str, Any]:
    if body.role not in auth.ROLES:
        raise HTTPException(400, "role must be consumer, viewer, steward, developer or admin")
    username = body.username.strip()
    if not username or store.find_user(username=username):
        raise HTTPException(400, "That username is empty or taken")
    pw = None
    if body.password:
        try:
            auth.check_password_policy(body.password)
        except ValueError as exc:
            raise _bad_request(exc) from exc
        pw = auth.hash_password(body.password)
    request.state.audit_detail = f"added user {username} with the {body.role} role"
    return auth.public(store.create_user(username=username, name=body.name or username, email=body.email or None,
                                         role=body.role, provider="local", password_hash=pw))


def _user_changes(user: dict[str, Any], fields: dict[str, Any]) -> str:
    """What an edit of an account changes, in words for the audit log and the permission changes report."""
    out = []
    if "role" in fields and fields["role"] != user["role"]:
        out.append(f"role changed from {user['role']} to {fields['role']}")
    if "disabled" in fields and bool(fields["disabled"]) != bool(user.get("disabled")):
        out.append("account disabled" if fields["disabled"] else "account enabled")
    if "password_hash" in fields:
        out.append("password reset")
    if fields.get("role_source") == "sso":
        out.append("role handed to the sign-in groups")
    out += [f"{key} changed" for key in ("name", "email") if key in fields and fields[key] != user.get(key)]
    return ", ".join(out)


@app.patch("/api/users/{user_id}")
def patch_user(user_id: int, body: UserPatch, request: Request) -> dict[str, Any]:
    user = store.get_user(user_id)
    if not user:
        raise HTTPException(404, "User not found")
    fields: dict[str, Any] = {k: v for k, v in body.model_dump().items() if v is not None and k != "password"}
    for key in ("name", "email"):
        if key in fields:
            fields[key] = fields[key].strip() or (user["username"] if key == "name" else None)
    if fields.get("email") and any(u["id"] != user_id and (u.get("email") or "").lower() == fields["email"].lower()
                                   for u in store.list_users()):
        raise HTTPException(400, "Another user already has that email")
    if "role" in fields and fields["role"] not in auth.ROLES:
        raise HTTPException(400, "role must be consumer, viewer, steward, developer or admin")
    if "role" in fields:
        fields["role_source"] = "manual"  # an admin's choice is not overwritten by sign-in groups
    if body.role_source == "sso":  # hand the role back to the sign-in groups at the next sign-in
        fields["role_source"] = "sso"
    demoting = (fields.get("role", "admin") != "admin" or fields.get("disabled")) and user["role"] == "admin"
    if demoting and store.count_admins() <= 1:
        raise HTTPException(400, "Keep at least one active admin")
    if "disabled" in fields:
        fields["disabled"] = 1 if fields["disabled"] else 0
        if fields["disabled"]:
            store.delete_user_sessions(user_id)
    if body.password:
        try:
            auth.check_password_policy(body.password)
        except ValueError as exc:
            raise _bad_request(exc) from exc
        fields["password_hash"] = auth.hash_password(body.password)
        store.delete_user_sessions(user_id)
    request.state.audit_detail = f"user {user['username']}: " + (_user_changes(user, fields) or "no change")
    return auth.public(store.update_user(user_id, **fields))  # type: ignore[arg-type]


@app.delete("/api/users/{user_id}", status_code=204)
def delete_user(user_id: int, request: Request) -> None:
    user = store.get_user(user_id)
    if not user:
        raise HTTPException(404, "User not found")
    if user["role"] == "admin" and store.count_admins() <= 1:
        raise HTTPException(400, "Keep at least one active admin")
    if user_id == auth.current_user().get("id"):
        raise HTTPException(400, "You cannot delete yourself")
    store.delete_user(user_id)
    request.state.audit_detail = f"deleted user {user['username']} ({user['role']})"


# ---- single sign-on groups, limits and usage (admins) ----------------------------------------------

class SsoIn(BaseModel):
    groups_claim: str = "groups"
    role_groups: dict[str, list[str]] = Field(default_factory=dict)
    team_groups: dict[str, list[str]] = Field(default_factory=dict)
    project_groups: list[dict[str, Any]] = Field(default_factory=list)
    deny_unmapped: bool = False
    unmapped_role: str | None = None


@app.get("/api/sso")
def get_sso() -> dict[str, Any]:
    users = [auth.public(u) for u in store.list_users() if u.get("sso_groups")]
    seen = sorted({g for u in users for g in u["sso_groups"]})
    return {**sso.settings(), "providers": auth.providers(), "teams": [t["name"] for t in store.list_teams()],
            "projects": [{"id": p["id"], "name": p["name"]} for p in store.list_projects()],
            "groups_seen": seen, "managed_users": sum(1 for u in users if u["role_source"] == "sso"),
            "pinned_users": sum(1 for u in users if u["role_source"] == "manual")}


@app.put("/api/sso")
def put_sso(body: SsoIn, request: Request) -> dict[str, Any]:
    try:
        sso.save(body.model_dump())
    except ValueError as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = "changed which sign-in groups give which roles, teams and projects"
    return get_sso()


class SsoPreviewIn(BaseModel):
    groups: list[str]
    config: SsoIn | None = None


@app.post("/api/sso/preview")
def preview_sso(body: SsoPreviewIn) -> dict[str, Any]:
    """What someone in these groups would get, with the mapping as edited (not yet saved)."""
    try:
        return sso.preview(body.groups, body.config.model_dump() if body.config else None)
    except ValueError as exc:
        raise _bad_request(exc) from exc


class LimitsIn(BaseModel):
    model_config = {"extra": "ignore"}
    rate_per_min: int | None = None
    token_rate_per_min: int | None = None
    max_concurrent_runs: int | None = None
    max_runs_per_day: int | None = None
    max_runs_per_user_per_day: int | None = None
    max_run_minutes: int | None = None
    monthly_budget: float | None = None
    warn_at_pct: int | None = None
    budget_action: str | None = None
    budget_applies_to_jobs: bool | None = None


def _limits_body(body: LimitsIn) -> dict[str, Any]:
    return {k: v for k, v in body.model_dump().items() if v is not None}


@app.get("/api/limits")
def get_limits() -> dict[str, Any]:
    return {"settings": limits.global_settings(), "defaults": limits.DEFAULTS,
            "projects": [limits.usage(p) for p in store.list_projects()]}


@app.put("/api/limits")
def put_limits(body: LimitsIn) -> dict[str, Any]:
    try:
        limits.save_global(_limits_body(body))
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return get_limits()


# ---- compliance reports and data retention (admins) --------------------------------------------

@app.get("/api/compliance/reports")
def list_compliance_reports() -> list[dict[str, Any]]:
    return compliance.catalogue()


@app.get("/api/compliance/reports/{report_id}")
def get_compliance_report(report_id: str, request: Request, since: str | None = None, until: str | None = None,
                          project_id: int | None = None, format: str = Query("json", pattern="^(json|csv|pdf)$")):
    user = auth.current_user()
    try:
        report = compliance.build(report_id, since, until, project_id, user)
    except compliance.ReportError as exc:
        raise _bad_request(exc) from exc
    if format == "json":
        return report
    store.audit(user, "GET", request.url.path, 200, f"exported the {report['title']} report as {format.upper()}"
                + (f" ({report['since'][:10]} to {report['until'][:10]})" if report.get("since") else ""))
    name = f"eltmo-{report_id}-{store.now()[:10]}.{format}"
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if format == "csv":
        return Response(compliance.to_csv(report), media_type="text/csv; charset=utf-8", headers=headers)
    return Response(compliance.to_pdf(report), media_type="application/pdf", headers=headers)


def _retention_view() -> dict[str, Any]:
    projects = {p["id"]: p["name"] for p in store.list_projects()}
    envs = {p_id: [{"id": e["id"], "name": e["name"], "kind": e["kind"]} for e in store.list_environments(p_id)]
            for p_id in projects}
    return {"settings": retention.settings(), "kinds": [{"key": k, **{f: v[f] for f in ("label", "help")}}
                                                       for k, v in retention.APP_KINDS.items()],
            "min_audit_days": retention.MIN_AUDIT_DAYS, "history": retention.history(),
            "rules": [{**r, "project": projects.get(r["project_id"], "(deleted)")} for r in retention.rules()],
            "projects": [{"id": i, "name": n, "environments": envs[i]} for i, n in projects.items()]}


class RetentionIn(BaseModel):
    model_config = {"extra": "ignore"}
    audit_days: int | None = None
    runs_days: int | None = None
    run_log_days: int | None = None
    job_runs_days: int | None = None
    ci_days: int | None = None
    alert_days: int | None = None
    snapshot_days: int | None = None
    deployments_days: int | None = None
    hold: bool | None = None
    hold_reason: str | None = None


class RetentionRuleIn(BaseModel):
    project_id: int
    environment_id: int | None = None
    schema_name: str = Field(alias="schema")
    table: str
    column: str
    keep_days: int
    max_delete_pct: int | None = 50
    enabled: bool = True
    reason: str | None = None

    model_config = {"populate_by_name": True}

    def fields(self) -> dict[str, Any]:
        d = self.model_dump()
        d["schema"] = d.pop("schema_name")
        return d


@app.get("/api/retention")
def get_retention() -> dict[str, Any]:
    return _retention_view()


@app.put("/api/retention")
def put_retention(body: RetentionIn, request: Request) -> dict[str, Any]:
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        retention.save(fields)
    except retention.RetentionError as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = "changed the data retention policy: " + ", ".join(f"{k}={v}" for k, v in fields.items())
    return _retention_view()


@app.post("/api/retention/preview")
def preview_retention() -> dict[str, Any]:
    return retention.preview()


@app.post("/api/retention/run")
def run_retention(request: Request) -> dict[str, Any]:
    out = retention.purge_app_data(auth.current_user().get("username") or "admin")
    request.state.audit_detail = "ran the app data retention purge now"
    return out


def _rule_call(fn, *args):
    try:
        return fn(*args)
    except retention.RetentionError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/retention/rules", status_code=201)
def add_retention_rule(body: RetentionRuleIn, request: Request) -> dict[str, Any]:
    rule = _rule_call(retention.add_rule, body.fields())
    request.state.audit_detail = (f"added retention rule: keep {rule['keep_days']} days of "
                                  f"{rule['schema']}.{rule['table']} (by {rule['column']})")
    return rule


@app.put("/api/retention/rules/{rule_id}")
def update_retention_rule(rule_id: int, body: RetentionRuleIn, request: Request) -> dict[str, Any]:
    rule = _rule_call(retention.update_rule, rule_id, body.fields())
    request.state.audit_detail = f"updated retention rule {rule['schema']}.{rule['table']}: keep {rule['keep_days']} days"
    return rule


@app.delete("/api/retention/rules/{rule_id}")
def delete_retention_rule(rule_id: int, request: Request) -> dict[str, Any]:
    rule = _rule_call(retention.get_rule, rule_id)
    retention.delete_rule(rule_id)
    request.state.audit_detail = f"deleted retention rule {rule['schema']}.{rule['table']}"
    return {"ok": True}


@app.post("/api/retention/rules/{rule_id}/preview")
async def preview_retention_rule(rule_id: int) -> dict[str, Any]:
    rule = _rule_call(retention.get_rule, rule_id)
    return await asyncio.to_thread(_rule_call, retention.preview_rule, rule)


@app.post("/api/retention/rules/{rule_id}/run")
async def run_retention_rule(rule_id: int, request: Request, force: bool = False) -> dict[str, Any]:
    rule = _rule_call(retention.get_rule, rule_id)
    by = auth.current_user().get("username") or "admin"
    out = await asyncio.to_thread(_rule_call, retention.run_rule, rule, by, force)
    request.state.audit_detail = f"ran retention rule {rule['schema']}.{rule['table']}: deleted {out['deleted']} rows"
    return out


@app.get("/api/usage")
def get_usage() -> dict[str, Any]:
    day = store.ago(seconds=86400)
    return {"runs_24h": store.count_runs(since=day), "runs_active": store.count_runs(active=True),
            "by_user_24h": store.runs_by_user(None, day),
            "projects": [limits.usage(p) for p in store.list_projects()]}


@app.get("/api/projects/{project_id}/limits")
def get_project_limits(project_id: int) -> dict[str, Any]:
    return limits.usage(_main_project(project_id))


@app.put("/api/projects/{project_id}/limits")
def put_project_limits(project_id: int, body: LimitsIn) -> dict[str, Any]:
    project = _main_project(project_id)
    try:
        limits.save_project(project_id, {k: v for k, v in _limits_body(body).items() if k in limits.PROJECT_KEYS})
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return limits.usage(project)


# ---- AI: the team's own provider -----------------------------------------------------

class AISettingsIn(BaseModel):
    enabled: bool | None = None
    provider: str | None = Field(None, max_length=40)
    model: str | None = Field(None, max_length=200)
    base_url: str | None = Field(None, max_length=500)
    place: str | None = Field(None, max_length=100)
    key: str | None = Field(None, max_length=4000)  # left out: keep the stored one; "": forget it
    features: dict[str, bool] | None = None
    min_role: str | None = None
    monthly_tokens: int | None = None


class ProjectAISettingsIn(BaseModel):
    mode: str | None = None
    provider: str | None = Field(None, max_length=40)
    model: str | None = Field(None, max_length=200)
    base_url: str | None = Field(None, max_length=500)
    place: str | None = Field(None, max_length=100)
    key: str | None = Field(None, max_length=4000)
    monthly_tokens: int | None = None


async def _try_ai(call: Any, body: AISettingsIn | ProjectAISettingsIn, project_id: int | None) -> Any:
    """Test, or list the models of, what is on the form."""
    try:
        conn = await asyncio.to_thread(ai.draft, body.model_dump(), project_id)
        if call is aitasks.test and not conn.model:
            raise ai.AIError("Pick a model")
        return await call(conn)
    except (ai.AIError, aiprovider.ProviderError, secrets_store.SecretError) as exc:
        raise _bad_request(exc) from exc


def _ai_note(body: AISettingsIn | ProjectAISettingsIn) -> str:
    """What changed, for the audit log; of the key only that it changed."""
    said = {k: v for k, v in body.model_dump().items() if v is not None and k != "key"}
    return "AI settings: " + json.dumps(said) + ("" if body.key is None else " key replaced" if body.key else " key removed")


@app.get("/api/ai-settings")
def get_ai_settings() -> dict[str, Any]:
    return {**ai.settings(), "usage": ai.usage()}


@app.put("/api/ai-settings")
def put_ai_settings(body: AISettingsIn, request: Request) -> dict[str, Any]:
    request.state.audit_detail = _ai_note(body)
    try:
        ai.save(body.model_dump())
    except ai.AIError as exc:
        raise _bad_request(exc) from exc
    return get_ai_settings()


@app.post("/api/ai-settings/test")
async def test_ai_settings(body: AISettingsIn) -> dict[str, Any]:
    return await _try_ai(aitasks.test, body, None)


@app.post("/api/ai-settings/models")
async def ai_models(body: AISettingsIn) -> list[str]:
    return await _try_ai(aiprovider.models, body, None)


@app.get("/api/projects/{project_id}/ai-settings")
def get_project_ai_settings(project_id: int) -> dict[str, Any]:
    _main_project(project_id)
    return {**ai.project_settings(project_id), "usage": ai.usage(project_id)}


@app.put("/api/projects/{project_id}/ai-settings")
def put_project_ai_settings(project_id: int, body: ProjectAISettingsIn, request: Request) -> dict[str, Any]:
    _main_project(project_id)
    request.state.audit_detail = _ai_note(body)
    try:
        ai.save_project(project_id, body.model_dump())
    except ai.AIError as exc:
        raise _bad_request(exc) from exc
    return get_project_ai_settings(project_id)


@app.post("/api/projects/{project_id}/ai-settings/test")
async def test_project_ai_settings(project_id: int, body: ProjectAISettingsIn) -> dict[str, Any]:
    await _amain_project(project_id)
    return await _try_ai(aitasks.test, body, project_id)


@app.post("/api/projects/{project_id}/ai-settings/models")
async def project_ai_models(project_id: int, body: ProjectAISettingsIn) -> list[str]:
    await _amain_project(project_id)
    return await _try_ai(aiprovider.models, body, project_id)


class AIEditIn(BaseModel):
    path: str = Field(max_length=1000)
    content: str
    question: str


class AIDocsIn(BaseModel):
    uid: str = Field(max_length=500)


class AIExploreIn(BaseModel):
    question: str
    today: str = ""
    product: str = Field("", max_length=200)  # the data product it is asked of; empty: everything there is


class AIProductIn(BaseModel):
    """What the form for a data product has so far."""
    about: str = ""
    editing: str = Field("", max_length=200)  # the name it is saved under, when it is not a new one
    title: str = Field("", max_length=500)
    description: str = Field("", max_length=8000)
    audience: str = Field("", max_length=2000)
    questions: list[str] = Field([], max_length=50)
    limits: str = Field("", max_length=8000)
    domain: str = Field("", max_length=200)
    models: list[str] = Field([], max_length=200)


class AISqlIn(BaseModel):
    question: str
    sql: str = ""


async def _ai_access(project_id: int, feature: str, request: Request) -> ai.Access:
    """May this person use this feature here? Asked before anything is put together or sent."""
    env_id = environments.selected.get() or await asyncio.to_thread(access.dev_env_id, project_id)
    try:
        who = await asyncio.to_thread(ai.require, project_id, _user_or_none(), env_id, feature)
    except ai.AIOff as exc:
        raise HTTPException(403, str(exc)) from exc
    except ai.AIError as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"AI {feature}: sent to {aiprovider.host(who.connection)}, model {who.connection.model}"
    return who


async def _prompt(make: Any, *args: Any) -> Any:
    try:
        return await asyncio.to_thread(make, *args)
    except (aitasks.TaskError, sqlquery.QueryError, metrics.MetricError) as exc:
        raise _bad_request(exc) from exc


def _ai_answer(events: Any) -> StreamingResponse:
    return StreamingResponse(aitasks.lines(events), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})  # a proxy passes it on at once


@app.get("/api/projects/{project_id}/ai")
def ai_status(project_id: int) -> dict[str, Any]:
    """What the caller can use, for the buttons in the app."""
    return ai.status(project_id, _user_or_none(), environments.selected.get() or access.dev_env_id(project_id))


@app.post("/api/projects/{project_id}/ai/edit")
async def ai_edit(project_id: int, body: AIEditIn, request: Request) -> StreamingResponse:
    """A change to, or an explanation of, the file as it is in the editor. Saves nothing."""
    who = await _ai_access(project_id, "develop", request)
    project = await _aproject(project_id)
    prompt = await _prompt(aitasks.edit_prompt, project, body.path, body.content, body.question)
    return _ai_answer(aitasks.edit(who, await asyncio.to_thread(_dialect, project), body.path, prompt))


@app.post("/api/projects/{project_id}/ai/docs")
async def ai_docs(project_id: int, body: AIDocsIn, request: Request) -> StreamingResponse:
    who = await _ai_access(project_id, "docs", request)
    prompt, columns = await _prompt(aitasks.docs_prompt, await _aproject(project_id), body.uid)
    return _ai_answer(aitasks.describe(who, prompt, columns))


@app.post("/api/projects/{project_id}/ai/explore")
async def ai_explore(project_id: int, body: AIExploreIn, request: Request) -> StreamingResponse:
    """The metrics and fields that answer a question. The numbers come from the usual, masked and audited query."""
    who = await _ai_access(project_id, "explore", request)
    project, today = await _aproject(project_id), explore.safe_today(body.today)
    prompt, layer, outside = await _prompt(aitasks.explore_prompt, project, body.question, today, body.product)
    return _ai_answer(aitasks.ask_explore(who, project, _user_or_none(), prompt, layer, outside, today))


@app.post("/api/projects/{project_id}/ai/product")
async def ai_product(project_id: int, body: AIProductIn, request: Request) -> StreamingResponse:
    """Which models belong together in a data product, and what to say about it. Saves nothing."""
    who = await _ai_access(project_id, "products", request)
    prompt, known, taken = await _prompt(aitasks.product_prompt, await _aproject(project_id), body.model_dump())
    return _ai_answer(aitasks.draft_product(who, prompt, known, taken))


@app.post("/api/projects/{project_id}/ai/sql")
async def ai_sql(project_id: int, body: AISqlIn, request: Request) -> StreamingResponse:
    """A query for the SQL page. It is not run."""
    who = await _ai_access(project_id, "sql", request)
    project = await _aproject(project_id)
    prompt = await _prompt(aitasks.sql_prompt, project, body.question, body.sql)
    return _ai_answer(aitasks.write_sql(who, project, await asyncio.to_thread(_dialect, project), prompt))


@app.post("/api/runs/{run_id}/ai/explain")
async def ai_explain_run(run_id: int, request: Request) -> StreamingResponse:
    run = await asyncio.to_thread(store.get_run, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    project_id = run["project_id"]
    who = await _ai_access(project_id, "failures", request)
    mine = await _aproject(project_id)

    def make() -> Any:
        return aitasks.failure_prompt(run, aitasks.run_view(run, _main_project(project_id), mine))

    prompt, about = await _prompt(make)
    return _ai_answer(aitasks.explain_failure(who, prompt, about))


@app.get("/api/audit")
def audit_log(limit: int = Query(200, le=1000), before: int | None = None,
              username: str | None = None) -> list[dict[str, Any]]:
    return store.list_audit(limit, before, username)


# ---- runners and backups (global admins) ---------------------------------------------------

class RunnerPatch(BaseModel):
    disabled: bool


@app.get("/api/runners")
def list_runners() -> dict[str, Any]:
    from . import backup

    rows = [{**r, "online": worker.online(r)} for r in store.list_runners()]
    pools = sorted({p for r in rows for p in r["pools"]} | set(store.queue_stats()) |
                   {e["runner_pool"] for p in store.list_projects() for e in store.list_environments(p["id"])
                    if e.get("runner_pool")})
    stats = store.queue_stats()
    pool_info = [{"pool": p, **stats.get(p, {"queued": 0, "claimed": 0}),
                  "runners_online": sum(1 for r in rows if r["online"] and not r["disabled"] and p in r["pools"])}
                 for p in pools]
    leader = store.lease_holder("scheduler")
    from . import pools as pool_rules

    kinds = pool_rules.kinds_by_pool()
    for p in pool_info:
        p["kinds"] = sorted(kinds.get(p["pool"], []))
    return {"enforce_env_pools": pool_rules.enforcing(), "default_pool": pool_rules.default_pool(),
            "queue_timeout_minutes": pool_rules.queue_timeout_minutes(), "runners": rows, "pools": pool_info, "this_instance": runner.instance_name(),
            "scheduler": leader["holder"] if leader else None,
            "backups": {"schedule": backup.schedule(), "next_at": backup.next_due(), "dir": str(backup.backup_dir()),
                        "keep": backup._keep(), "status": backup.status(), "database": "PostgreSQL" if store.db.get().dialect == "postgres" else "SQLite"}}


@app.post("/api/runners/pools/{pool}/key")
def pool_key(pool: str) -> dict[str, str]:
    """The key to put on the runner VMs of one pool (ELTMO_POOL_KEY_<POOL>), in place of the master key."""
    import re as _re

    from . import vault

    if not _re.match(r"^[a-z0-9][a-z0-9_-]{0,31}$", pool):
        raise HTTPException(400, "Not a pool name")
    return {"pool": pool, "variable": vault._pool_var(pool), "key": vault.pool_key(pool)}


@app.patch("/api/runners/{runner_id}")
def patch_runner(runner_id: int, body: RunnerPatch) -> dict[str, Any]:
    if not store.get_runner(runner_id):
        raise HTTPException(404, "Runner not found")
    store.update_runner(runner_id, disabled=1 if body.disabled else 0)
    return {**store.get_runner(runner_id), "online": worker.online(store.get_runner(runner_id))}  # type: ignore[arg-type]


@app.delete("/api/runners/{runner_id}", status_code=204)
def delete_runner(runner_id: int) -> None:
    r = store.get_runner(runner_id)
    if not r:
        raise HTTPException(404, "Runner not found")
    if worker.online(r):
        raise HTTPException(400, "This runner is online; stop it first, or disable it")
    store.delete_runner(runner_id)


@app.get("/api/metrics", response_class=PlainTextResponse)
def prometheus_metrics(request: Request) -> PlainTextResponse:
    """Metrics in Prometheus text format, for a scraper with ELTMO_METRICS_TOKEN or a signed-in admin."""
    token = config.env("ELTMO_METRICS_TOKEN")
    given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    import hmac

    user = getattr(request.state, "user", None)
    if config.auth_enabled() and not (token and given and hmac.compare_digest(token, given)) \
            and not (user and auth.has_role(user, "admin")):
        raise HTTPException(401, "Send the Prometheus token (Settings, or ELTMO_METRICS_TOKEN) as a bearer token")
    return PlainTextResponse(telemetry.prometheus_text(), media_type="text/plain; version=0.0.4")


@app.get("/api/backups")
def list_backups() -> list[dict[str, Any]]:
    from . import backup

    return [{**b, "available": backup.path_of(b) is not None} for b in store.list_backups()]


@app.post("/api/backups", status_code=201)
async def create_backup() -> dict[str, Any]:
    from . import backup

    row = await asyncio.to_thread(backup.create, auth.current_user().get("username"))
    if row["status"] != "success":
        raise HTTPException(500, f"The backup failed: {row['error']}")
    return row


@app.post("/api/backups/{backup_id}/verify")
async def verify_backup(backup_id: int) -> dict[str, Any]:
    """Check again that a backup can be restored (it restores into a scratch copy, never the live data)."""
    from . import backup

    row = next((b for b in store.list_backups(1000) if b["id"] == backup_id), None)
    path = backup.path_of(row) if row else None
    if not row or not path:
        raise HTTPException(404, "Backup file not found")
    result = await asyncio.to_thread(backup.verify, path)
    store.update_backup(backup_id, verified_at=store.now(), verify_status="ok" if result["ok"] else "failed",
                        verify_detail=result["detail"][:500])
    return result


@app.get("/api/backups/{backup_id}/download")
def download_backup(backup_id: int) -> FileResponse:
    from . import backup

    row = next((b for b in store.list_backups(1000) if b["id"] == backup_id), None)
    path = backup.path_of(row) if row else None
    if not path:
        raise HTTPException(404, "Backup file not found")
    return FileResponse(path, filename=path.name, media_type="application/octet-stream")


# ---- teams and project access ---------------------------------------------------------

class TeamIn(BaseModel):
    name: str
    description: str | None = None
    member_ids: list[int] = Field(default_factory=list)


def _team_fields(body: TeamIn, team_id: int | None = None) -> tuple[str, list[int]]:
    name = body.name.strip()
    if not re.match(r"^[\w][\w .\-]{0,39}$", name):
        raise HTTPException(400, "Give the team a short name (letters, numbers, spaces, '.', '-' or '_')")
    if any(t["name"].lower() == name.lower() and t["id"] != team_id for t in store.list_teams()):
        raise HTTPException(400, f"There is already a team called {name}")
    users = {u["id"] for u in store.list_users()}
    if any(uid not in users for uid in body.member_ids):
        raise HTTPException(400, "A member is not a known user")
    return name, body.member_ids


def _member_changes(before: list[int], after: list[int]) -> str:
    """": added ann, removed bob" for the audit log, or nothing when the members stay the same."""
    parts = [f"{word} " + ", ".join(sorted(_principal_name("user", i) for i in ids))
             for word, ids in (("added", set(after) - set(before)), ("removed", set(before) - set(after))) if ids]
    return ": " + "; ".join(parts) if parts else ""


@app.get("/api/teams")
def list_teams() -> list[dict[str, Any]]:
    return store.list_teams()


@app.post("/api/teams", status_code=201)
def create_team(body: TeamIn, request: Request) -> dict[str, Any]:
    name, members = _team_fields(body)
    team = store.create_team(name, body.description or None)
    request.state.audit_detail = f"added team {name}" + _member_changes([], members)
    return store.update_team(team["id"], name, body.description or None, members)  # type: ignore[return-value]


@app.put("/api/teams/{team_id}")
def update_team(team_id: int, body: TeamIn, request: Request) -> dict[str, Any]:
    team = store.get_team(team_id)
    if not team:
        raise HTTPException(404, "Team not found")
    name, members = _team_fields(body, team_id)
    request.state.audit_detail = (f"team {team['name']}" + (f" renamed to {name}" if name != team["name"] else "")
                                  + (_member_changes([m["id"] for m in team["members"]], members) or ": same members"))
    return store.update_team(team_id, name, body.description or None, members)  # type: ignore[return-value]


@app.delete("/api/teams/{team_id}", status_code=204)
def delete_team(team_id: int, request: Request) -> None:
    team = store.get_team(team_id)
    if not team:
        raise HTTPException(404, "Team not found")
    store.delete_team(team_id)
    request.state.audit_detail = f"deleted team {team['name']}"


class AccessIn(BaseModel):
    restricted: bool


def _principal_name(principal: str, principal_id: int) -> str:
    obj = store.get_user(principal_id) if principal == "user" else store.get_team(principal_id)
    return (obj or {}).get("username" if principal == "user" else "name") or f"{principal} #{principal_id}"


def _env_name(env_id: int | None) -> str:
    return ((store.get_environment(env_id) or {}).get("name") or f"#{env_id}") if env_id else ""


class GrantIn(BaseModel):
    principal: str
    principal_id: int
    role: str
    environment_id: int | None = None


def _access(project: dict[str, Any]) -> dict[str, Any]:
    envs = store.list_environments(project["id"])
    users = [u for u in store.list_users() if not u.get("disabled")]
    out_users = []
    for u in users:
        out_users.append({"id": u["id"], "username": u["username"], "name": u.get("name"), "role": u["role"],
                          "project_role": access.project_role(u, project),
                          "environment_roles": {str(e["id"]): access.project_role(u, project, e["id"]) for e in envs}})
    return {
        "restricted": bool(project.get("restricted")),
        "grants": store.list_grants(project["id"]),
        "users": out_users,
        "teams": [{"id": t["id"], "name": t["name"], "members": t["members"]} for t in store.list_teams()],
        "environments": [environments.summary(e) for e in envs],
    }


@app.get("/api/projects/{project_id}/access")
def project_access(project_id: int) -> dict[str, Any]:
    return _access(_main_project(project_id))


@app.put("/api/projects/{project_id}/access")
def set_project_access(project_id: int, body: AccessIn, request: Request) -> dict[str, Any]:
    project = _main_project(project_id)
    if body.restricted and not access.has(access.project_role(auth.current_user(), project), "admin"):
        raise HTTPException(403, "Only a project admin can restrict the project")
    store.update_project(project_id, restricted=1 if body.restricted else 0)
    request.state.audit_detail = (f"{project['name']} is now visible " +
                                  ("only to people who were given a role in it" if body.restricted else "to everyone who can sign in"))
    return _access(_main_project(project_id))


@app.post("/api/projects/{project_id}/grants", status_code=201)
def add_grant(project_id: int, body: GrantIn, request: Request) -> dict[str, Any]:
    project = _main_project(project_id)
    user = auth.current_user()
    if body.role not in access.GRANT_ROLES:
        raise HTTPException(400, "role must be consumer, viewer, steward, developer or admin")
    if body.principal == "user":
        if not store.get_user(body.principal_id):
            raise HTTPException(400, "No such user")
    elif body.principal == "team":
        if not store.get_team(body.principal_id):
            raise HTTPException(400, "No such team")
    else:
        raise HTTPException(400, "principal must be user or team")
    if body.environment_id is not None:
        env = store.get_environment(body.environment_id)
        if not env or env["project_id"] != project_id:
            raise HTTPException(400, "That environment does not belong to this project")
    # whoever grants must hold the role they hand out, where they hand it out
    if not access.has(access.project_role(user, project, body.environment_id), "admin"):
        raise HTTPException(403, "You need the admin role there to change access")
    store.create_grant(project_id, body.environment_id, body.principal, body.principal_id, body.role,
                       user.get("username"))
    request.state.audit_detail = (f"gave {_principal_name(body.principal, body.principal_id)} the {body.role} role in "
                                  f"{project['name']}" + (f" ({_env_name(body.environment_id)} only)" if body.environment_id else ""))
    return _access(_main_project(project_id))


@app.delete("/api/grants/{grant_id}")
def remove_grant(grant_id: int, request: Request) -> dict[str, Any]:
    grant = store.get_grant(grant_id)
    if not grant:
        raise HTTPException(404, "Grant not found")
    request.state.audit_detail = (f"removed {_principal_name(grant['principal'], grant['principal_id'])}'s "
                                  f"{grant['role']} role in {(store.get_project(grant['project_id']) or {}).get('name')}")
    if not access.has(access.project_role(auth.current_user(), grant["project_id"], grant.get("environment_id")), "admin"):
        raise HTTPException(403, "You need the admin role there to change access")
    store.delete_grant(grant_id)
    return _access(_main_project(grant["project_id"]))


# ---- assigning projects to people and teams (admins) ----------------------------------------------

DEFAULT_RESTRICTED = "access:new_projects_restricted"


@app.get("/api/assignments")
def get_assignments() -> dict[str, Any]:
    """Every project against every person and team, for the one-page assignment view."""
    projects = store.list_projects()
    envs = {p["id"]: store.list_environments(p["id"]) for p in projects}
    grants = store.list_grants()
    users = [u for u in store.list_users() if not u.get("disabled") and u.get("provider") != "service"]
    return {
        "restricted_by_default": store.get_setting(DEFAULT_RESTRICTED) == "1",
        "projects": [{"id": p["id"], "name": p["name"], "restricted": bool(p.get("restricted")),
                      "environments": [{"id": e["id"], "name": e["name"]} for e in envs[p["id"]]]} for p in projects],
        "users": [{"id": u["id"], "username": u["username"], "name": u.get("name"), "role": u["role"]} for u in users],
        "teams": [{"id": t["id"], "name": t["name"], "members": len(t["members"])} for t in store.list_teams()],
        "grants": [{"id": g["id"], "project_id": g["project_id"], "environment_id": g["environment_id"],
                    "principal": g["principal"], "principal_id": g["principal_id"], "role": g["role"],
                    "source": g.get("source")} for g in grants],
    }


class AssignmentsIn(BaseModel):
    principal: str
    principal_id: int
    projects: dict[int, str | None]  # project id -> viewer | developer | admin, or null to remove access


@app.put("/api/assignments")
def put_assignments(body: AssignmentsIn, request: Request) -> dict[str, Any]:
    """Set which projects a person or team is assigned to, and their role in each, in one go.
    This sets the whole-project grant; environment grants are left alone (see a project's Access page)."""
    if body.principal not in ("user", "team"):
        raise HTTPException(400, "principal must be user or team")
    if not (store.get_user(body.principal_id) if body.principal == "user" else store.get_team(body.principal_id)):
        raise HTTPException(400, f"No such {body.principal}")
    for project_id, role in body.projects.items():
        if not store.get_project(project_id):
            raise HTTPException(400, f"There is no project #{project_id}")
        if role is not None and role not in access.GRANT_ROLES:
            raise HTTPException(400, "role must be consumer, viewer, steward, developer or admin")
    by = (auth.current_user() or {}).get("username")
    existing = {g["project_id"]: g["role"] for g in store.list_grants()
                if g["principal"] == body.principal and g["principal_id"] == body.principal_id
                and g["environment_id"] is None}
    changes = []
    for project_id, role in body.projects.items():
        if existing.get(project_id) == role:
            continue
        name = store.get_project(project_id)["name"]  # type: ignore[index]
        if role is None:
            store.delete_whole_project_grant(project_id, body.principal, body.principal_id)
            changes.append(f"removed from {name}")
        else:
            store.create_grant(project_id, None, body.principal, body.principal_id, role, by)
            changes.append(f"{role} in {name}")
    who = _principal_name(body.principal, body.principal_id)
    request.state.audit_detail = f"assigned {who}: " + "; ".join(changes) if changes else f"assigned {who}: no change"
    return get_assignments()


class AssignDefaultsIn(BaseModel):
    restricted_by_default: bool


@app.put("/api/assignments/defaults")
def put_assignment_defaults(body: AssignDefaultsIn, request: Request) -> dict[str, Any]:
    store.set_setting(DEFAULT_RESTRICTED, "1" if body.restricted_by_default else "0")
    request.state.audit_detail = ("new projects are now visible only to people assigned to them"
                                  if body.restricted_by_default else "new projects are now visible to everyone")
    return get_assignments()


# ---- projects -----------------------------------------------------------------

class ProjectIn(BaseModel):
    name: str | None = None
    path: str | None = None
    git_url: str | None = None
    git_branch: str | None = None
    subdir: str | None = None
    executable: str = "dbt"
    profiles_dir: str | None = None
    target: str | None = None


class ProjectPatch(BaseModel):
    name: str | None = None
    executable: str | None = None
    profiles_dir: str | None = None
    target: str | None = None


@app.get("/api/projects")
def list_projects() -> list[dict[str, Any]]:
    user = auth.current_user()
    out = []
    for p in store.list_projects():
        role = access.project_role(user, p)
        if not access.has(role, "consumer"):
            continue
        if role == "consumer" and not any(access.consumer_sees(user, p, e) for e in store.list_environments(p["id"])):
            continue  # nothing there for a Consumer yet (no Production environment): do not list a project that cannot be opened
        out.append({**projects.describe(workspaces.view(p, create=False)), "my_role": role})
    return out


@app.post("/api/projects", status_code=201)
def create_project(body: ProjectIn) -> dict[str, Any]:
    try:
        project = projects.register(**body.model_dump())
        if store.get_setting(DEFAULT_RESTRICTED) == "1" and not project.get("restricted"):
            project = store.update_project(project["id"], restricted=1) or project
            creator = auth.current_user()
            if creator and creator.get("id") and creator.get("role") != "admin":  # keep the creator's own access
                store.create_grant(project["id"], None, "user", creator["id"], "admin", creator.get("username"))
        return projects.describe(workspaces.view(project, create=False))
    except projects.ProjectError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}")
def get_project(project_id: int) -> dict[str, Any]:
    out = projects.describe(_project(project_id))
    user = auth.current_user()
    main = _main_project(project_id)
    env = (out.get("environment") or {}).get("id") or access.dev_env_id(project_id)
    return {**out, "restricted": bool(main.get("restricted")), "my_role": access.project_role(user, main, env),
            "my_roles": access.roles_by_environment(user, main)}


@app.patch("/api/projects/{project_id}")
def patch_project(project_id: int, body: ProjectPatch) -> dict[str, Any]:
    _main_project(project_id)
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if fields.get("executable") not in (None, *runner.SUPPORTED_EXECUTABLES):
        raise HTTPException(400, "executable must be dbt")
    for k in ("profiles_dir", "target"):
        if fields.get(k) == "":
            fields[k] = None
    if fields.get("target"):
        current = _main_project(project_id)
        candidate = {**current, **{k: v for k, v in fields.items() if k == "profiles_dir"}}
        try:
            connections.pick_target(candidate, fields["target"])
        except connections.ConnectionError_ as exc:
            raise HTTPException(400, str(exc)) from exc
    store.update_project(project_id, **fields)
    return projects.describe(_project(project_id))


@app.delete("/api/projects/{project_id}", status_code=204)
def delete_project(project_id: int) -> None:
    project = _main_project(project_id)
    for ws in workspaces.list_for(project):
        workspaces.reset(project, ws["workspace"])
    for env in store.list_environments(project_id):
        environments.remove_checkout(env)
    store.delete_project(project_id)


@app.post("/api/projects/{project_id}/pull")
def pull_project(project_id: int) -> dict[str, str]:
    try:
        return {"output": projects.pull(_main_project(project_id))}
    except projects.ProjectError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/health")
def project_health(project_id: int) -> dict[str, Any]:
    project = _project(project_id)
    return {
        **artifacts.health(project, _status(project)),
        "runs": store.project_stats(project_id, 30, workspaces.run_scopes(project))["totals"],
        # Home shows the runs of the workspace being viewed (yours, or the environment's),
        # not every job step of every environment.
        "last_runs": store.list_runs(project_id, 5, workspace=project["workspace"]),
        **home.overview(project, _status(project)),
    }


# ---- health scorecards, advisor and cost ------------------------------------------

def _days(days: int) -> int:
    return max(1, min(int(days), 90))


@app.get("/api/projects/{project_id}/scorecards")
def get_scorecards(project_id: int, days: int = 30) -> dict[str, Any]:
    return advisor.scorecards(_project(project_id), _days(days))


@app.get("/api/projects/{project_id}/advisor")
def get_advisor(project_id: int, days: int = 30) -> dict[str, Any]:
    return advisor.advise(_project(project_id), _days(days))


@app.get("/api/projects/{project_id}/cost")
def get_cost(project_id: int, days: int = 30) -> dict[str, Any]:
    return advisor.cost(_project(project_id), _days(days))


class CostSettingsIn(BaseModel):
    per_hour: float | None = None
    per_tib: float | None = None
    currency: str | None = None


@app.put("/api/projects/{project_id}/cost/settings")
def put_cost_settings(project_id: int, body: CostSettingsIn) -> dict[str, Any]:
    _project_or_404(project_id)
    try:
        return advisor.save_cost_settings(project_id, body.model_dump())
    except advisor.AdvisorError as exc:
        raise _bad_request(exc) from exc


# ---- templates and scaffolding --------------------------------------------------------

class ScaffoldIn(BaseModel):
    template: str
    spec: dict[str, Any] = Field(default_factory=dict)


class TemplateIn(BaseModel):
    label: str
    description: str = ""
    sql: str
    folder: str = ""
    prefix: str = ""
    materialized: str = "view"
    test_key: bool = True


@app.get("/api/projects/{project_id}/templates")
def get_templates(project_id: int) -> list[dict[str, Any]]:
    _project_or_404(project_id)
    return templates.list_templates(project_id)


@app.get("/api/projects/{project_id}/scaffold/describe")
async def scaffold_describe(project_id: int, name: str) -> dict[str, Any]:
    """Columns of a model or source, with a guessed key and updated-at column, for the wizards."""
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(templates.describe, project, name)
    except (templates.TemplateError, connections.ConnectionError_) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/scaffold/unit-test-inputs")
async def scaffold_unit_test_inputs(project_id: int, model: str) -> dict[str, Any]:
    """What a model reads (the inputs to mock) and the columns it returns."""
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(templates.parents, project, model)
    except (templates.TemplateError, connections.ConnectionError_) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/scaffold/schemas")
async def scaffold_schemas(project_id: int) -> list[str]:
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(templates.list_schemas, project)
    except (templates.TemplateError, connections.ConnectionError_) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/scaffold/schema-tables")
async def scaffold_schema_tables(project_id: int, schema: str, database: str = "") -> dict[str, Any]:
    """The tables in a warehouse schema, and whether it is a dlt load, for the staging wizard."""
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(templates.schema_overview, project, schema, database)
    except (templates.TemplateError, connections.ConnectionError_) as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/scaffold/preview")
async def preview_scaffold(project_id: int, body: ScaffoldIn) -> list[dict[str, Any]]:
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(templates.render, project, body.template, body.spec)
    except (templates.TemplateError, files.FileError, connections.ConnectionError_) as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/scaffold", status_code=201)
async def create_scaffold(project_id: int, body: ScaffoldIn) -> list[dict[str, Any]]:
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(templates.create, project, body.template, body.spec)
    except (templates.TemplateError, files.FileError, connections.ConnectionError_) as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/templates", status_code=201)
def create_template(project_id: int, body: TemplateIn) -> dict[str, Any]:
    _project_or_404(project_id)
    try:
        fields = templates.validate_custom(body.model_dump())
    except templates.TemplateError as exc:
        raise _bad_request(exc) from exc
    return store.save_template(project_id, None, fields, auth.current_user().get("username"))


def _template(template_id: int) -> dict[str, Any]:
    tpl = store.get_template(template_id)
    if not tpl:
        raise HTTPException(404, "Template not found")
    return tpl


@app.put("/api/templates/{template_id}")
def update_template(template_id: int, body: TemplateIn) -> dict[str, Any]:
    tpl = _template(template_id)
    try:
        fields = templates.validate_custom(body.model_dump())
    except templates.TemplateError as exc:
        raise _bad_request(exc) from exc
    return store.save_template(tpl["project_id"], template_id, fields, auth.current_user().get("username"))


@app.delete("/api/templates/{template_id}", status_code=204)
def delete_template(template_id: int) -> None:
    _template(template_id)
    store.delete_template(template_id)


# ---- business glossary ----------------------------------------------------------------

class TermIn(BaseModel):
    name: str
    definition: str = ""
    synonyms: list[str] = Field(default_factory=list)
    owner: str | None = None
    domain: str | None = None
    links: list[dict[str, Any]] = Field(default_factory=list)
    related: list[dict[str, Any]] | None = None  # other terms: {id, kind}; left out = unchanged


class TermStatusIn(BaseModel):
    status: str


def _term(term_id: int) -> dict[str, Any]:
    term = store.get_term(term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    return term


def _can_approve(project_id: int) -> bool:
    # a steward or an admin, not a developer: otherwise the author of a term could approve it
    return access.project_role(auth.current_user(), project_id, None) in ("steward", "admin")


@app.get("/api/projects/{project_id}/glossary")
def list_glossary(project_id: int) -> dict[str, Any]:
    project = _project(project_id)
    terms = store.list_terms(project_id)
    belongs = glossary.relations(terms)
    return {"terms": [glossary.describe(project, t, belongs) for t in terms],
            "can_approve": _can_approve(project_id)}


@app.post("/api/projects/{project_id}/glossary", status_code=201)
def create_term(project_id: int, body: TermIn) -> dict[str, Any]:
    project = _project(project_id)
    try:
        fields = glossary.validate(project, body.model_dump(), None)
    except glossary.GlossaryError as exc:
        raise _bad_request(exc) from exc
    fields["status"] = "draft"
    return glossary.describe(project, store.save_term(project_id, None, fields, auth.current_user().get("username")))


@app.put("/api/glossary/{term_id}")
def update_term(term_id: int, body: TermIn) -> dict[str, Any]:
    old = _term(term_id)
    project = _project(old["project_id"])
    try:
        fields = glossary.validate(project, body.model_dump(), old)
    except glossary.GlossaryError as exc:
        raise _bad_request(exc) from exc
    if old["status"] == "approved" and (fields["definition"] != old["definition"] or fields["name"] != old["name"]) \
            and not _can_approve(old["project_id"]):
        fields.update(status="draft", approved_by=None)  # a changed meaning needs approving again
    return glossary.describe(project, store.save_term(old["project_id"], term_id, fields, auth.current_user().get("username")))


@app.post("/api/glossary/{term_id}/status")
def set_term_status(term_id: int, body: TermStatusIn) -> dict[str, Any]:
    old = _term(term_id)
    if body.status not in glossary.STATUSES:
        raise HTTPException(400, f"Status is one of {', '.join(glossary.STATUSES)}")
    if body.status != "draft" and not _can_approve(old["project_id"]):
        raise HTTPException(403, "Only a data steward or project admin can approve or deprecate terms")
    user = auth.current_user().get("username")
    term = store.save_term(old["project_id"], term_id, {
        "status": body.status, "approved_by": user if body.status == "approved" else old.get("approved_by")}, user)
    if body.status == "approved":
        reviews.done(old["project_id"], "term", [str(term_id)], user)
    return glossary.describe(_project(old["project_id"]), term)


@app.delete("/api/glossary/{term_id}", status_code=204)
def delete_term(term_id: int) -> None:
    _term(term_id)
    store.delete_term(term_id)


@app.get("/api/glossary/{term_id}/suggestions")
def term_suggestions(term_id: int) -> list[dict[str, Any]]:
    term = _term(term_id)
    return glossary.suggest_links(_project(term["project_id"]), term)


@app.get("/api/projects/{project_id}/glossary/export", response_class=PlainTextResponse)
def export_glossary(project_id: int) -> PlainTextResponse:
    _project_or_404(project_id)
    return PlainTextResponse(glossary.export_yaml(project_id), media_type="application/x-yaml",
                             headers={"Content-Disposition": 'attachment; filename="glossary.yml"'})


class GlossaryImportIn(BaseModel):
    yaml: str


@app.post("/api/projects/{project_id}/glossary/import")
def import_glossary(project_id: int, body: GlossaryImportIn) -> dict[str, Any]:
    project = _project(project_id)
    try:
        return glossary.import_yaml(project, body.yaml, auth.current_user().get("username"), _can_approve(project_id))
    except glossary.GlossaryError as exc:
        raise _bad_request(exc) from exc


# ---- settings -----------------------------------------------------------------

class SettingsIn(BaseModel):
    git_author_name: str | None = None
    git_author_email: str | None = None
    github_token: str | None = None
    public_url: str | None = None


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    return {
        "git_author_name": store.get_setting("git_author_name") or "",
        "git_author_email": store.get_setting("git_author_email") or "",
        "has_github_token": bool(store.get_setting("github_token")),
        "executables": runner.available_executables(),
        "auth_enabled": config.auth_enabled(),
        "public_url": publicurl.info(),
    }


@app.put("/api/settings")
def put_settings(body: SettingsIn) -> dict[str, Any]:
    notes: list[str] = []
    if body.public_url is not None:
        try:
            notes = publicurl.set_url(body.public_url)["notes"]
        except publicurl.PublicUrlError as exc:
            raise _bad_request(exc) from exc
    for key, value in body.model_dump().items():
        if value is None or key == "public_url":
            continue  # field not sent: keep
        value = value.strip() or None
        store.set_setting(key, vault.encrypt(value) if key == "github_token" else value)
    return get_settings() | {"public_url_notes": notes}


# ---- server settings: sign-in, email, backups and limits (admins; serversettings.py) -------------------

class ServerSettingsIn(BaseModel):
    values: dict[str, str | int | bool | None]  # null: go back to the server's own value


@app.get("/api/server-settings")
def get_server_settings() -> dict[str, Any]:
    return {**serversettings.describe(), "auth_enabled": config.auth_enabled(),
            "sign_in": {p: {"redirect_uri": auth.redirect_uri(p), "ready": p in {x["id"] for x in auth.providers()},
                            "last_test": serversettings.last_test(p)} for p in ("oidc", "github")}}


@app.put("/api/server-settings")
def put_server_settings(body: ServerSettingsIn, request: Request) -> dict[str, Any]:
    try:
        names = serversettings.save(body.values)
    except serversettings.SettingError as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = "server settings: " + ", ".join(names)  # names only, never a value
    return get_server_settings()


class TestEmailIn(BaseModel):
    to: str


@app.post("/api/server-settings/test-email")
def test_email(body: TestEmailIn) -> dict[str, bool]:
    if body.to.count("@") != 1 or any(c.isspace() or c == "," for c in body.to.strip()):
        raise HTTPException(400, "Enter one email address")
    try:
        alerts._email([body.to.strip()], "Eltmo test email", f"Email from {config.public_url()} works.")
    except (alerts.AlertError, ValueError) as exc:
        raise _bad_request(exc) from exc
    return {"ok": True}


class IssuerIn(BaseModel):
    issuer: str


@app.post("/api/server-settings/check-issuer")
def check_issuer(body: IssuerIn) -> dict[str, bool]:
    try:
        clean, _ = serversettings.preview({"ELTMO_OIDC_ISSUER": body.issuer, "ELTMO_OIDC_CLIENT_SECRET": ""})
        if not clean["ELTMO_OIDC_ISSUER"]:
            raise ValueError("Enter the issuer address first")
        auth.check_issuer(clean["ELTMO_OIDC_ISSUER"])
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"ok": True}


@app.get("/api/server-settings/test-sign-in/{provider}", include_in_schema=False)
def test_sign_in(provider: str) -> RedirectResponse:
    """Sends the admin's browser to the provider; the answer is noted on the Sign-in page and signs nobody in."""
    if provider not in {p["id"] for p in auth.providers()}:
        raise HTTPException(404, "This sign-in provider is not set up")
    try:
        url, state = auth.start_url(provider, link=False, test=True)
    except HTTPException as exc:
        serversettings.record_sign_in(provider, {"ok": False, "detail": str(exc.detail)})
        return RedirectResponse(f"/sso?tested={provider}", status_code=302)
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(auth.STATE_COOKIE, state, httponly=True, samesite="lax", secure=auth.cookie_secure(),
                    max_age=600, path="/api/auth/oauth")
    return resp


@app.post("/api/server-settings/turn-on-sign-in")
def turn_on_sign_in(body: SetupIn, response: Response) -> dict[str, Any]:
    """From single-user mode to accounts: creates the first admin and requires sign-in from then on."""
    if config.auth_enabled():
        raise HTTPException(400, "Sign-in is already on")
    if store.count_users() == 0:
        user = _first_admin(body)
    else:  # sign-in was on before: an admin of that time turns it on again
        found = store.find_user(username=body.username.strip())
        if not found or found["role"] != "admin" or found.get("disabled") or not auth.verify_password(body.password, found.get("password_hash")):
            raise HTTPException(403, "This server already has accounts. Enter the username and password of one of its admins")
        user = found
    serversettings.turn_on_sign_in()
    auth.set_session_cookie(response, auth.new_session(user["id"]))
    return {"user": auth.public(user)}


# ---- how Eltmo reaches GitHub (deploy key + GitHub App) -----------------------------------

class GithubAppIn(BaseModel):
    org: str | None = None


def _project_repo(project_id: int) -> tuple[str, str]:
    try:
        return github_flow.repo_of(_main_project(project_id))
    except git_ops.GitError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/github-access")
def get_github_access_global() -> dict[str, Any]:
    return github_access.summary(None, None) | {"repo": None}


@app.get("/api/projects/{project_id}/github-access")
def get_github_access(project_id: int) -> dict[str, Any]:
    try:
        owner, repo = github_flow.repo_of(_main_project(project_id))
    except git_ops.GitError:
        return github_access.summary(None, None) | {"repo": None}
    return github_access.summary(owner, repo) | {"repo": f"{owner}/{repo}"}


@app.post("/api/projects/{project_id}/deploy-key")
def post_deploy_key(project_id: int, replace: bool = False) -> dict[str, Any]:
    owner, repo = _project_repo(project_id)
    try:
        return github_access.generate_deploy_key(owner, repo, replace=replace)
    except github_access.AccessError as exc:
        raise _bad_request(exc) from exc


@app.delete("/api/projects/{project_id}/deploy-key")
def delete_deploy_key(project_id: int) -> dict[str, Any]:
    owner, repo = _project_repo(project_id)
    github_access.delete_deploy_key(owner, repo)
    return github_access.deploy_key_status(owner, repo)


@app.post("/api/projects/{project_id}/github-access/test")
def post_github_access_test(project_id: int) -> dict[str, Any]:
    """Check that Eltmo can read (and so reach) the repository the way it is set up now."""
    owner, repo = _project_repo(project_id)
    method = ("deploy key" if github_access.ssh_env(owner, repo)
              else "GitHub App" if github_access.installation_token(owner, repo) else "token")
    try:
        git_ops.git(["ls-remote", "--heads", "--", f"https://github.com/{owner}/{repo}.git"], None, network=True, timeout=60)
    except git_ops.GitError as exc:
        raise _bad_request(exc) from exc
    return {"ok": True, "method": method}


@app.post("/api/github-app/manifest")
def post_github_app_manifest(body: GithubAppIn) -> dict[str, Any]:
    auth.require("admin")
    try:
        return github_access.manifest(body.org)
    except github_access.AccessError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/github-app/callback")
def github_app_callback(code: str = "", state: str = "") -> RedirectResponse:
    """GitHub sends the admin's browser here after they confirm the App; hand them on to install it."""
    auth.require("admin")
    try:
        app_info = github_access.finish_manifest(code, state)
    except github_access.AccessError as exc:
        return RedirectResponse(f"/settings?github_app_error={urllib.parse.quote(str(exc))}", status_code=302)
    return RedirectResponse(app_info["install_url"], status_code=302)


@app.get("/api/github-app/installed")
def github_app_installed() -> RedirectResponse:
    return RedirectResponse("/settings?github_app=installed", status_code=302)


@app.delete("/api/github-app")
def delete_github_app() -> dict[str, Any]:
    auth.require("admin")
    github_access.disconnect_app()
    return github_access.app_status()


# ---- onboarding -------------------------------------------------------------------

class DismissIn(BaseModel):
    dismissed: bool = True


class GithubCheckIn(BaseModel):
    token: str | None = None


@app.get("/api/onboarding")
def onboarding_status() -> dict[str, Any]:
    user = auth.current_user()
    visible = [p for p in store.list_projects() if access.has(access.project_role(user, p), "consumer")]
    return onboarding.status(visible)


@app.post("/api/onboarding/dismiss")
def onboarding_dismiss(body: DismissIn) -> dict[str, Any]:
    onboarding.dismiss(body.dismissed)
    return onboarding_status()


@app.post("/api/onboarding/github/check")
def onboarding_github_check(body: GithubCheckIn) -> dict[str, Any]:
    return _git_call(onboarding.check_github, body.token)


@app.post("/api/onboarding/sample", status_code=201)
async def onboarding_sample() -> dict[str, Any]:
    """Add the retail sample project (DuckDB) and build it in the background."""
    try:
        project = await asyncio.to_thread(onboarding.install_sample)
    except projects.ProjectError as exc:
        raise _bad_request(exc) from exc
    asyncio.create_task(demo._build(project))
    return projects.describe(workspaces.view(project, create=False))


# ---- git ------------------------------------------------------------------------

class BranchIn(BaseModel):
    name: str
    base: str | None = None


class CommitIn(BaseModel):
    message: str
    paths: list[str] | None = None


class PathIn(BaseModel):
    path: str


class PullRequestIn(BaseModel):
    title: str = ""
    body: str = ""
    base: str | None = None
    head: str | None = None
    draft: bool = False
    reviewers: list[str] = Field(default_factory=list)


class PushIn(BaseModel):
    force: bool = False


class SyncIn(BaseModel):
    base: str
    strategy: str = "merge"


class ResolveIn(BaseModel):
    path: str
    content: str | None = None
    side: str | None = None


class StashIn(BaseModel):
    message: str = ""


class StashApplyIn(BaseModel):
    index: int = 0
    drop: bool = False


class DeleteBranchIn(BaseModel):
    name: str
    local: bool = True
    remote: bool = False
    force: bool = False


class MergeIn(BaseModel):
    method: str = "squash"
    title: str | None = None
    message: str | None = None
    delete_branch: bool = False
    bring_back: bool = False  # merge although it returns something that was rolled back


class ReviewIn(BaseModel):
    event: str
    body: str = ""


class CommentIn(BaseModel):
    body: str


class ReviewersIn(BaseModel):
    reviewers: list[str]


class PrStateIn(BaseModel):
    state: str


class PromoteIn(BaseModel):
    from_env: int
    to_env: int
    title: str | None = None
    body: str | None = None
    reviewers: list[str] = Field(default_factory=list)
    bring_back: bool = False


class RemoteIn(BaseModel):
    url: str


def _git_call(fn, *args):
    try:
        return fn(*args)
    except rollbacks.BringsBack as exc:
        raise HTTPException(409, str(exc)) from exc
    except git_ops.GitError as exc:
        raise _bad_request(exc) from exc


class DeployKeyForUrlIn(BaseModel):
    url: str
    replace: bool = False


@app.post("/api/git/deploy-key")
def deploy_key_for_url(body: DeployKeyForUrlIn) -> dict[str, Any]:
    """Create (or show) the deploy key for a GitHub repository before the project is added, so a private
    repository can be cloned over SSH. Admin only; the same key is reused once the project exists."""
    repo = git_ops.github_repo(body.url.strip())
    if not repo:
        raise HTTPException(400, "Enter a github.com repository URL")
    try:
        if github_access.deploy_key_status(*repo)["configured"] and not body.replace:
            return github_access.deploy_key_status(*repo) | {"repo": f"{repo[0]}/{repo[1]}"}
        return github_access.generate_deploy_key(*repo, replace=body.replace) | {"repo": f"{repo[0]}/{repo[1]}"}
    except github_access.AccessError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/git/remote-branches")
def remote_branches(body: RemoteIn) -> list[str]:
    if not projects.GIT_URL.match(body.url):
        raise HTTPException(400, "Enter an https:// or SSH git URL")
    if body.url.startswith("https://"):  # keep the server from probing internal hosts or the cloud metadata address
        try:
            netguard.check(body.url, allow_private=True)  # private networks stay allowed (self-hosted Git); link-local never
        except netguard.BlockedURL as exc:
            raise HTTPException(400, str(exc)) from exc
    return _git_call(git_ops.ls_remote_branches, body.url)


@app.get("/api/projects/{project_id}/git/status")
def git_status(project_id: int) -> dict[str, Any]:
    return _git_call(git_ops.status, _project(project_id))


@app.get("/api/projects/{project_id}/git/branches")
def git_branches(project_id: int) -> dict[str, Any]:
    return _git_call(git_ops.branches, _project(project_id))


@app.post("/api/projects/{project_id}/git/fetch")
def git_fetch(project_id: int) -> dict[str, str]:
    return {"output": _git_call(git_ops.fetch, _project(project_id))}


@app.post("/api/projects/{project_id}/git/switch")
def git_switch(project_id: int, body: BranchIn) -> dict[str, str]:
    return {"output": _git_call(git_ops.switch, _project(project_id), body.name)}


@app.post("/api/projects/{project_id}/git/branch")
def git_create_branch(project_id: int, body: BranchIn) -> dict[str, str]:
    return {"output": _git_call(git_ops.create_branch, _project(project_id), body.name, body.base)}


@app.get("/api/projects/{project_id}/git/diff")
def git_diff(project_id: int, path: str) -> dict[str, Any]:
    project = _project(project_id)
    if not reportaccess.View(project).sees_in_git(git_ops.repo_root(project), path):
        raise HTTPException(404, "File not found")
    return _git_call(git_ops.diff, project, path)


@app.post("/api/projects/{project_id}/git/discard")
def git_discard(project_id: int, body: PathIn) -> dict[str, bool]:
    _git_call(git_ops.discard, _project(project_id), body.path)
    return {"ok": True}


@app.post("/api/projects/{project_id}/git/commit")
def git_commit(project_id: int, body: CommitIn) -> dict[str, str]:
    return {"output": _git_call(git_ops.commit, _project(project_id), body.message, body.paths)}


@app.post("/api/projects/{project_id}/git/push")
def git_push(project_id: int, body: PushIn | None = None) -> dict[str, str]:
    return {"output": _git_call(git_ops.push, _project(project_id), bool(body and body.force))}


@app.post("/api/projects/{project_id}/git/pull")
def git_pull(project_id: int) -> dict[str, str]:
    return {"output": _git_call(git_ops.pull, _project(project_id))}


def _can_admin_env(project_id: int):
    """Whether the caller may merge into an environment's branch: its 'who may merge' role, in that environment."""
    user = auth.current_user()
    return lambda env: access.has(access.project_role(user, project_id, env["id"]), environments.merge_role(env))


@app.get("/api/projects/{project_id}/git/pr-options")
def git_pr_options(project_id: int) -> dict[str, Any]:
    project = _project(project_id)
    head = None
    try:
        head = git_ops.status(project).get("branch")
    except git_ops.GitError:
        pass
    return _git_call(github_flow.options, project, head)


@app.post("/api/projects/{project_id}/git/pull-request")
def git_pull_request(project_id: int, body: PullRequestIn) -> dict[str, Any]:
    project = _project(project_id) if not body.head else _main_project(project_id)
    return _git_call(github_flow.create_pr, project, body.title, body.body, body.base, body.head, body.draft,
                     body.reviewers)


@app.get("/api/projects/{project_id}/git/pulls")
def git_pulls(project_id: int, state: str = "open", page: int = 1) -> dict[str, Any]:
    return _git_call(github_flow.list_prs, _main_project(project_id), state, max(1, page))


@app.get("/api/projects/{project_id}/git/pulls/{number}")
def git_pull_detail(project_id: int, number: int) -> dict[str, Any]:
    project = _main_project(project_id)
    found = _git_call(github_flow.get_pr, project, number, _can_admin_env(project_id))
    view = reportaccess.View(project)
    return {**found, "files": [f for f in found["files"] if view.sees_file(f["filename"])]}


@app.post("/api/projects/{project_id}/git/pulls/{number}/merge")
def git_pull_merge(project_id: int, number: int, body: MergeIn) -> dict[str, Any]:
    out = _git_call(github_flow.merge_pr, _main_project(project_id), number, body.method, body.title, body.message,
                    body.delete_branch, _can_admin_env(project_id), body.bring_back)
    if out.get("merged") and out.get("environment_id"):
        deploys.soon(out["environment_id"])  # jobs that run on a branch change start within seconds
    return out


@app.post("/api/projects/{project_id}/git/pulls/{number}/review")
def git_pull_review(project_id: int, number: int, body: ReviewIn) -> dict[str, Any]:
    return _git_call(github_flow.review, _main_project(project_id), number, body.event, body.body)


@app.post("/api/projects/{project_id}/git/pulls/{number}/comment")
def git_pull_comment(project_id: int, number: int, body: CommentIn) -> dict[str, Any]:
    return _git_call(github_flow.comment, _main_project(project_id), number, body.body)


@app.post("/api/projects/{project_id}/git/pulls/{number}/reviewers")
def git_pull_reviewers(project_id: int, number: int, body: ReviewersIn) -> dict[str, Any]:
    return _git_call(github_flow.request_reviewers, _main_project(project_id), number, body.reviewers)


@app.post("/api/projects/{project_id}/git/pulls/{number}/state")
def git_pull_state(project_id: int, number: int, body: PrStateIn) -> dict[str, Any]:
    return _git_call(github_flow.set_state, _main_project(project_id), number, body.state)


@app.post("/api/projects/{project_id}/git/pulls/{number}/update-branch")
def git_pull_update_branch(project_id: int, number: int) -> dict[str, Any]:
    return _git_call(github_flow.update_branch, _main_project(project_id), number)


@app.get("/api/projects/{project_id}/git/promote/paths")
def git_promote_paths(project_id: int) -> list[dict[str, Any]]:
    return github_flow.promotion_paths(_main_project(project_id))


@app.get("/api/projects/{project_id}/git/promote/preview")
def git_promote_preview(project_id: int, from_env: int, to_env: int) -> dict[str, Any]:
    return _git_call(github_flow.promote_preview, _main_project(project_id), from_env, to_env)


@app.post("/api/projects/{project_id}/git/promote")
def git_promote(project_id: int, body: PromoteIn) -> dict[str, Any]:
    return _git_call(github_flow.promote, _main_project(project_id), body.from_env, body.to_env, body.title,
                     body.body, body.reviewers, body.bring_back)


class PromoteFeatureIn(BaseModel):
    from_env: int
    to_env: int
    number: int
    title: str | None = None
    body: str | None = None
    reviewers: list[str] = Field(default_factory=list)


@app.get("/api/projects/{project_id}/git/promote/features")
def git_promote_features(project_id: int, from_env: int, to_env: int) -> dict[str, Any]:
    return _git_call(github_flow.promote_features, _main_project(project_id), from_env, to_env)


@app.post("/api/projects/{project_id}/git/promote/feature")
def git_promote_feature(project_id: int, body: PromoteFeatureIn) -> dict[str, Any]:
    return _git_call(github_flow.promote_feature, _main_project(project_id), body.from_env, body.to_env, body.number,
                     body.title, body.body, body.reviewers)


@app.get("/api/projects/{project_id}/git/workflow-template")
def git_workflow_template(project_id: int) -> dict[str, Any]:
    return {"yaml": _git_call(github_flow.workflow_template, _project(project_id)), "path": ".github/workflows/dbt-ci.yml"}


@app.post("/api/projects/{project_id}/git/workflow-template/install")
def git_workflow_install(project_id: int) -> dict[str, Any]:
    return _git_call(github_flow.install_workflow, _project(project_id))


@app.get("/api/projects/{project_id}/git/compare")
def git_compare(project_id: int, base: str) -> dict[str, Any]:
    return _git_call(git_ops.compare, _project(project_id), base)


@app.post("/api/projects/{project_id}/git/sync")
def git_sync(project_id: int, body: SyncIn) -> dict[str, Any]:
    return _git_call(git_ops.sync, _project(project_id), body.base, body.strategy)


@app.post("/api/projects/{project_id}/git/continue")
def git_continue(project_id: int) -> dict[str, Any]:
    return _git_call(git_ops.finish_operation, _project(project_id))


@app.post("/api/projects/{project_id}/git/abort")
def git_abort(project_id: int) -> dict[str, str]:
    return {"output": _git_call(git_ops.abort_operation, _project(project_id))}


@app.get("/api/projects/{project_id}/git/conflict")
def git_conflict(project_id: int, path: str) -> dict[str, Any]:
    project = _project(project_id)
    if not reportaccess.View(project).sees_in_git(git_ops.repo_root(project), path):
        raise HTTPException(404, "File not found")
    return _git_call(git_ops.conflict, project, path)


@app.post("/api/projects/{project_id}/git/conflict/resolve")
def git_conflict_resolve(project_id: int, body: ResolveIn) -> dict[str, Any]:
    return _git_call(git_ops.resolve_conflict, _project(project_id), body.path, body.content, body.side)


@app.get("/api/projects/{project_id}/git/stash")
def git_stash_list(project_id: int) -> list[dict[str, Any]]:
    return _git_call(git_ops.stashes, _project(project_id))


@app.post("/api/projects/{project_id}/git/stash")
def git_stash_push(project_id: int, body: StashIn) -> dict[str, str]:
    return {"output": _git_call(git_ops.stash_push, _project(project_id), body.message)}


@app.post("/api/projects/{project_id}/git/stash/apply")
def git_stash_apply(project_id: int, body: StashApplyIn) -> dict[str, str]:
    return {"output": _git_call(git_ops.stash_apply, _project(project_id), body.index, body.drop)}


@app.delete("/api/projects/{project_id}/git/stash/{index}")
def git_stash_drop(project_id: int, index: int) -> dict[str, str]:
    return {"output": _git_call(git_ops.stash_drop, _project(project_id), index)}


@app.post("/api/projects/{project_id}/git/discard-all")
def git_discard_all(project_id: int) -> dict[str, str]:
    return {"output": _git_call(git_ops.discard_all, _project(project_id))}


@app.get("/api/projects/{project_id}/git/branch-details")
def git_branch_details(project_id: int) -> list[dict[str, Any]]:
    return _git_call(git_ops.branch_details, _project(project_id))


@app.post("/api/projects/{project_id}/git/branch/delete")
def git_delete_branch(project_id: int, body: DeleteBranchIn) -> dict[str, str]:
    return {"output": _git_call(git_ops.delete_branch, _project(project_id), body.name, body.local, body.remote,
                                body.force)}


# ---- connections --------------------------------------------------------------

class ConnectionIn(BaseModel):
    type: str
    fields: dict[str, Any] = Field(default_factory=dict)
    make_default: bool = False
    copy_from: str | None = None  # a new connection: take blank secrets from this one


@app.get("/api/projects/{project_id}/connections")
def list_connections(project_id: int) -> dict[str, Any]:
    return connections.list_connections(_main_project(project_id))


@app.put("/api/projects/{project_id}/connections/{target}")
def put_connection(project_id: int, target: str, body: ConnectionIn) -> dict[str, Any]:
    project = _main_project(project_id)
    try:
        pdir = connections.upsert_connection(project, target, {"type": body.type, **body.fields}, body.make_default,
                                             body.copy_from)
    except (connections.ConnectionError_, ValueError) as exc:
        raise _bad_request(exc) from exc
    if not project.get("profiles_dir") and pdir == connections.managed_profiles_dir(project):
        # pin the app-managed profiles folder so dbt keeps using it
        store.update_project(project_id, profiles_dir=str(pdir))
    return connections.list_connections(_main_project(project_id))


@app.get("/api/projects/{project_id}/profile")
def profile_overview(project_id: int) -> dict[str, Any]:
    """Where profiles.yml comes from and which target each environment and job uses."""
    project = _main_project(project_id)
    return connections.overview(project, store.list_environments(project_id), store.list_jobs(project_id))


class ProfileText(BaseModel):
    text: str
    debug_target: str | None = None  # also run `dbt debug` against this target before saving


@app.get("/api/projects/{project_id}/profile/file")
def profile_file(project_id: int) -> dict[str, Any]:
    """profiles.yml for editing, with passwords and keys masked."""
    project = _main_project(project_id)
    return {"text": connections.read_profile_text(project), "mask": connections.MASK,
            "path": str(connections.profiles_dir(project) / "profiles.yml")}


@app.post("/api/projects/{project_id}/profile/check")
def check_profile_file(project_id: int, body: ProfileText) -> dict[str, Any]:
    """Check edited profiles.yml without saving it; optionally try one target with `dbt debug`."""
    project = _main_project(project_id)
    return connections.check_profile(project, body.text, body.debug_target)


@app.put("/api/projects/{project_id}/profile/file")
def save_profile_file(project_id: int, body: ProfileText) -> dict[str, Any]:
    project = _main_project(project_id)
    try:
        moved = connections.save_profile_text(project, body.text, body.debug_target)
    except connections.ConnectionError_ as exc:
        raise _bad_request(exc) from exc
    if not project.get("profiles_dir") and connections.profiles_dir(project) == connections.managed_profiles_dir(project):
        store.update_project(project_id, profiles_dir=str(connections.profiles_dir(project)))
    return {"moved_secrets": moved, "text": connections.read_profile_text(project)}


@app.post("/api/projects/{project_id}/connections/secure")
def secure_connections(project_id: int) -> dict[str, Any]:
    """Move passwords and keys typed into profiles.yml into the encrypted secret store."""
    project = _main_project(project_id)
    moved = connections.secure_all(project)
    return {"moved": moved, **connections.list_connections(project)}


@app.delete("/api/projects/{project_id}/connections/{target}")
def delete_connection(project_id: int, target: str) -> dict[str, Any]:
    project = _main_project(project_id)
    try:
        connections.delete_connection(project, target)
    except connections.ConnectionError_ as exc:
        raise _bad_request(exc) from exc
    return connections.list_connections(project)


@app.post("/api/projects/{project_id}/connections/{target}/test")
def test_connection(project_id: int, target: str) -> dict[str, Any]:
    return connections.test_connection(_main_project(project_id), target)


# ---- catalog ------------------------------------------------------------------

@app.get("/api/projects/{project_id}/pick-lists")
def pick_lists(project_id: int) -> dict[str, Any]:
    """What forms offer to pick from: people, teams, owners and domains already in use, models, sources and
    columns, so nobody has to remember and type a name the app already knows."""
    project = _project(project_id)
    main_project = _main_project(project_id)
    nodes = artifacts.catalog_list(project)
    people = []
    for u in store.list_users():
        if u.get("disabled") or u.get("service") or access.project_role(u, main_project) == "none":
            continue
        people.append({"value": u.get("email") or u["username"], "label": u.get("name") or u["username"],
                       "hint": u["username"]})
    terms = store.list_terms(project_id)
    teams = {t["name"] for t in store.list_teams()} | {n["team"] for n in nodes if n.get("team")}
    owners = {n["owner"] for n in nodes if n.get("owner")} | {t["owner"] for t in terms if t.get("owner")}
    domains = {n["domain"] for n in nodes if n.get("domain")} | {t["domain"] for t in terms if t.get("domain")}
    models = sorted({n["name"] for n in nodes if n.get("resource_type") in ("model", "seed", "snapshot") and not n.get("from_package")})
    sources = sorted({f"{n.get('source_name')}.{n['name']}" for n in nodes if n.get("resource_type") == "source" and n.get("source_name")})
    m = artifacts.manifest(project) or {}
    cat = artifacts.catalog(project) or {}
    cat_nodes = {**(cat.get("nodes") or {}), **(cat.get("sources") or {})}
    columns: dict[str, list[str]] = {}
    for uid, node in artifacts.all_nodes(m).items():
        if node.get("resource_type") not in ("model", "seed", "snapshot", "source"):
            continue
        key = node["name"] if node.get("resource_type") != "source" else f"{node.get('source_name')}.{node['name']}"
        names = {c.lower(): c for c in (cat_nodes.get(uid, {}).get("columns") or {})}
        names.update({c.lower(): c for c in (node.get("columns") or {})})
        columns[key] = sorted(names.values())
    out = {"people": sorted(people, key=lambda p: p["label"].lower()), "teams": sorted(teams), "owners": sorted(owners),
           "domains": sorted(domains), "models": models, "sources": sources, "columns": columns, "connections": []}
    if access.has(access.project_role(auth.current_user(), main_project), "developer"):
        out["connections"] = [c["name"] for c in connections.list_connections(main_project)["connections"]]
    return out


@app.get("/api/projects/{project_id}/catalog")
def catalog(project_id: int) -> dict[str, Any]:
    project = _project(project_id)
    status = _status(project)
    nodes = artifacts.catalog_list(project)
    for n in nodes:
        n["last_run"] = status.get(n["unique_id"])
    entity_health.attach(nodes, project, status)
    return {"nodes": nodes, "artifacts": artifacts.artifact_status(project)}


@app.get("/api/projects/{project_id}/env-build")
def env_build(project_id: int) -> dict[str, Any]:
    """For the empty state of the data pages: what the viewed environment's latest job run did."""
    env = store.get_environment(environments.selected.get() or 0)
    if not env or env["project_id"] != project_id or env["kind"] == "development":
        return {"environment": None, "last_run": None}
    return environments.build_status(_main_project(project_id), env)


@app.get("/api/projects/{project_id}/entity-health")
def entity_health_summary(project_id: int) -> dict[str, Any]:
    project = _project(project_id)
    return entity_health.summary(project, _status(project))


@app.get("/api/projects/{project_id}/entity-health/entity")
def entity_health_detail(project_id: int, uid: str) -> dict[str, Any]:
    project = _project(project_id)
    found = entity_health.detail(project, _status(project), uid)
    if not found:
        raise HTTPException(404, "No health for this entity: it is not in the manifest")
    return found


@app.get("/api/projects/{project_id}/monitor")
def monitor_issues(project_id: int) -> dict[str, Any]:
    """Everything broken right now in this environment, with owner, age, impact and who has it."""
    project = _project(project_id)
    return monitor.build(project, _status(project))


@app.get("/api/projects/{project_id}/monitor/people")
def monitor_people(project_id: int) -> list[dict[str, Any]]:
    """Who an issue can be assigned to: people who can work on this project."""
    _main_project(project_id)
    return _assignable(project_id)


def _assignable(project_id: int) -> list[dict[str, Any]]:
    out = []
    for u in store.list_users():
        if u.get("disabled") or u.get("provider") == "service" or (u.get("role") or "viewer") in ("viewer", "consumer", "steward"):
            continue
        if access.project_role(u, project_id) == "none":
            continue
        out.append({"username": u["username"], "name": u.get("name") or u["username"]})
    return out


class MonitorActionIn(BaseModel):
    key: str
    action: str  # acknowledge, reopen, mitigate, assign, severity, note
    assignee: str | None = None
    note: str | None = None
    level: str | None = None  # sev1, sev2, sev3 or auto


@app.post("/api/projects/{project_id}/monitor/action")
def monitor_action(project_id: int, body: MonitorActionIn) -> dict[str, Any]:
    project = _project(project_id)
    if body.assignee and body.assignee not in {p["username"] for p in _assignable(project_id)}:
        raise HTTPException(400, f"{body.assignee} cannot work on this project")
    try:
        return monitor.act(project, _status(project), body.key, body.action, auth.current_user(),
                           body.assignee, body.note, body.level)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class OnCallIn(BaseModel):
    name: str
    teams: list[str] = []
    domains: list[str] = []
    members: list[str] = []
    rotation_days: int = 7
    start_date: str | None = None
    escalate_minutes: int = 60
    channel_ids: list[int] = []


def _oncall_fields(project_id: int, body: OnCallIn) -> dict[str, Any]:
    if not body.name.strip():
        raise HTTPException(400, "Give the schedule a name")
    if not 1 <= body.rotation_days <= 90 or not 5 <= body.escalate_minutes <= 1440:
        raise HTTPException(400, "Rotation is 1 to 90 days; escalation waits 5 to 1440 minutes")
    people = {p["username"] for p in _assignable(project_id)}
    bad = [m for m in body.members if m not in people]
    if bad:
        raise HTTPException(400, f"{bad[0]} cannot work on this project")
    if body.start_date:
        try:
            datetime.fromisoformat(body.start_date)
        except ValueError as exc:
            raise HTTPException(400, "Start date must look like 2026-12-17") from exc
    channels = {c["id"] for c in store.list_channels(project_id)}
    if any(c not in channels for c in body.channel_ids):
        raise HTTPException(400, "Unknown alert channel")
    return {"name": body.name.strip(), "match": {"teams": [t.strip() for t in body.teams if t.strip()],
                                                 "domains": [d.strip() for d in body.domains if d.strip()]},
            "members": list(dict.fromkeys(body.members)), "rotation_days": body.rotation_days,
            "start_date": body.start_date, "escalate_minutes": body.escalate_minutes, "channel_ids": body.channel_ids}


@app.get("/api/projects/{project_id}/monitor/oncall")
def oncall_list(project_id: int) -> list[dict[str, Any]]:
    _main_project(project_id)
    return incidents.describe(store.list_oncall(project_id))


@app.post("/api/projects/{project_id}/monitor/oncall", status_code=201)
def oncall_create(project_id: int, body: OnCallIn) -> dict[str, Any]:
    _main_project(project_id)
    return store.save_oncall(project_id, None, **_oncall_fields(project_id, body))


@app.put("/api/projects/{project_id}/monitor/oncall/{schedule_id}")
def oncall_update(project_id: int, schedule_id: int, body: OnCallIn) -> dict[str, Any]:
    _main_project(project_id)
    if not any(s["id"] == schedule_id for s in store.list_oncall(project_id)):
        raise HTTPException(404, "Schedule not found")
    return store.save_oncall(project_id, schedule_id, **_oncall_fields(project_id, body))


@app.delete("/api/projects/{project_id}/monitor/oncall/{schedule_id}", status_code=204)
def oncall_delete(project_id: int, schedule_id: int) -> None:
    _main_project(project_id)
    store.delete_oncall(project_id, schedule_id)


@app.get("/api/projects/{project_id}/quality-targets")
async def quality_targets(project_id: int) -> dict[str, Any]:
    project = await _aproject(project_id)
    out = await asyncio.to_thread(targets.evaluate, project, _status(project))
    out["raw"] = [t for t in targets.load(project)]
    return out


class TargetsIn(BaseModel):
    targets: list[dict[str, Any]]


@app.put("/api/projects/{project_id}/quality-targets")
def quality_targets_save(project_id: int, body: TargetsIn, request: Request) -> dict[str, Any]:
    """Write the targets file in the caller's workspace; they commit it like any other change."""
    project = _project(project_id)
    try:
        saved = targets.save(project, body.targets)
    except (targets.TargetError, files.FileError) as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"saved {len(saved)} quality targets"
    return {"saved": len(saved), "file": targets.file_of(project)}


@app.get("/api/projects/{project_id}/catalog/node")
def catalog_node(project_id: int, uid: str) -> dict[str, Any]:
    project = _project(project_id)
    detail = artifacts.node_detail(project, uid)
    if not detail:
        raise HTTPException(404, "Node not found in manifest")
    detail["history"] = store.node_history(project_id, uid, 30, workspaces.run_scopes(project))
    detail["glossary"] = glossary.for_node(project_id, uid)
    entity_health.explain(detail, project, _status(project))
    return detail


@app.get("/api/projects/{project_id}/catalog/preview")
def preview(project_id: int, uid: str, request: Request, limit: int = Query(100, le=1000)) -> dict[str, Any]:
    project = _project(project_id)
    detail = artifacts.node_detail(project, uid)
    if not detail or not detail.get("relation_name"):
        raise HTTPException(404, "This node has no relation in the warehouse")
    try:
        result = connections.query(project, f"select * from {detail['relation_name']} limit {int(limit)}", limit=limit)
    except Exception as exc:  # noqa: BLE001
        raise _bad_request(exc) from exc
    usage.record_uids(project, {uid}, (_user_or_none() or {}).get("username"), "eltmo")
    governance.apply_mask(project, _user_or_none(), result, uids={uid})
    _audit_read(request, project, f"sql=preview of {detail['relation_name']}", result)
    return result


@app.get("/api/projects/{project_id}/mesh")
def mesh(project_id: int) -> dict[str, Any]:
    return artifacts.mesh_summary(_project(project_id))


# ---- governance: ownership, sensitivity, contracts, certification -------------------

class GovernanceModelIn(BaseModel):
    owner: str | None = None
    team: str | None = None
    domain: str | None = None
    certification: str | None = None
    deprecation_date: str | None = None
    tags: list[str] | None = None
    group: str | None = None
    access: str | None = None
    columns: dict[str, str | None] = {}


@app.get("/api/projects/{project_id}/governance")
def get_governance(project_id: int) -> dict[str, Any]:
    return governance.overview(_project(project_id))


@app.get("/api/projects/{project_id}/page-access")
def get_page_access(project_id: int) -> dict[str, Any]:
    _project_or_404(project_id)
    return pageaccess.describe(project_id)


@app.put("/api/projects/{project_id}/page-access")
def put_page_access(project_id: int, body: dict[str, Any], request: Request) -> dict[str, Any]:
    project = _project_or_404(project_id)
    request.state.audit_detail = f"changed which pages each role sees in {project['name']}"
    try:
        return pageaccess.save(project_id, body)
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/governance/settings")
def get_governance_settings(project_id: int) -> dict[str, Any]:
    return governance.settings(project_id)


@app.get("/api/projects/{project_id}/access/people")
def get_governance_people(project_id: int) -> dict[str, Any]:
    """The accounts and teams an admin can let see masked values."""
    main = _main_project(project_id)
    users = [u for u in store.list_users() if not u.get("disabled") and access.project_role(u, main) != "none"]
    return {"users": [{"id": u["id"], "username": u["username"], "name": u.get("name"),
                       "admin": access.has(access.project_role(u, main), "admin")} for u in users],
            "teams": [{"id": t["id"], "name": t["name"], "members": len(t["members"])} for t in store.list_teams()],
            "email": bool(config.env("ELTMO_SMTP_HOST"))}


@app.put("/api/projects/{project_id}/governance/settings")
def put_governance_settings(project_id: int, body: dict[str, Any], request: Request) -> dict[str, Any]:
    out = governance.save_settings(_main_project(project_id), body)
    def said(key: str) -> str:
        if key in ("unmask_user_ids", "unmask_team_ids"):  # an auditor reads names, not numbers
            kind = "user" if key == "unmask_user_ids" else "team"
            return f"{kind}s who see masked values: " + (", ".join(_principal_name(kind, i) for i in out[key]) or "none")
        return f"{key}={', '.join(map(str, out[key])) or 'none' if isinstance(out[key], list) else out[key]}"

    request.state.audit_detail = "governance settings: " + "; ".join(said(k) for k in body if k in out)
    return out


@app.get("/api/projects/{project_id}/governance/domains")
def get_domains(project_id: int) -> list[dict[str, Any]]:
    project = _project(project_id)
    return domains.overview(project, _status(project))


@app.get("/api/projects/{project_id}/governance/domains/{name}")
def get_domain(project_id: int, name: str) -> dict[str, Any]:
    """One domain: its products, models, terms, contracts, people, what is wrong, and the domains it reads and feeds."""
    project = _project(project_id)
    found = domains.detail(project, name, _status(project))
    if not found:
        raise HTTPException(404, f"No domain named {name}")
    return found


@app.get("/api/projects/{project_id}/governance/suggestions")
def get_governance_suggestions(project_id: int, sample: bool = False) -> dict[str, Any]:
    """Columns that look sensitive. With sample=true a few values per table are read to check them."""
    return governance.suggest(_project(project_id), sample)


@app.get("/api/projects/{project_id}/catalog/node/labels")
def get_node_labels(project_id: int, uid: str) -> dict[str, Any]:
    """Tags, group and access as the files say now, and which file sets each of them."""
    try:
        return nodelabels.read(_project(project_id), uid)
    except nodelabels.LabelError as exc:
        raise _bad_request(exc) from exc


@app.put("/api/projects/{project_id}/catalog/node/governance")
def put_model_governance(project_id: int, uid: str, body: GovernanceModelIn) -> dict[str, Any]:
    """Write owner, team, domain, certification, tags, group, access and column sensitivity into the model's YAML file."""
    project = _project(project_id)
    fields = {k: v for k, v in body.model_dump(exclude={"columns"}).items() if k in body.model_fields_set}
    try:
        out = governance.update_model(project, uid, fields, body.columns or None, _user_or_none())
    except (governance.GovernanceError, files.FileError) as exc:
        raise _bad_request(exc) from exc
    _vouched(project_id, [uid], fields)
    return out


def _vouched(project_id: int, uids: list[str], fields: dict[str, Any]) -> None:
    """Certifying something counts as looking at it, so its review date starts today."""
    if str(fields.get("certification") or "").lower() == "certified":
        reviews.done(project_id, "node", uids, auth.current_user().get("username"))


class BulkItemIn(BaseModel):
    uid: str
    columns: dict[str, str | None] = {}


class BulkIn(BaseModel):
    items: list[BulkItemIn] = Field(max_length=1000)
    owner: str | None = None
    steward: str | None = None
    team: str | None = None
    domain: str | None = None
    certification: str | None = None


def _bulk(project_id: int, body: BulkIn, request: Request, in_app: bool) -> dict[str, Any]:
    fields = {k: v for k, v in body.model_dump(exclude={"items"}).items() if k in body.model_fields_set}
    wanted = [i.model_dump() for i in body.items]
    project = _project(project_id)
    res = (todo.bulk_app(project, auth.current_user(), wanted, fields, environments.selected.get()) if in_app
           else todo.bulk_file(project, _user_or_none(), wanted, fields))
    _vouched(project_id, res["done"], fields)
    request.state.audit_detail = (f"changed {len(res['done'])} at once: " + ", ".join([*(f"{k}={v}" for k, v in fields.items()), *(["column sensitivity"] if any(w["columns"] for w in wanted) else [])])
                                  + " on " + ", ".join(u.split(".")[-1] for u in res["done"][:20]) + (f"; {len(res['failed'])} refused" if res["failed"] else ""))
    return res


@app.post("/api/projects/{project_id}/catalog/node/governance/bulk")
def bulk_model_governance(project_id: int, body: BulkIn, request: Request) -> dict[str, Any]:
    """Owner, team, domain, status or column sensitivity of many models and sources, written into their YAML files."""
    return _bulk(project_id, body, request, False)


@app.post("/api/projects/{project_id}/metadata/bulk")
def bulk_metadata(project_id: int, body: BulkIn, request: Request) -> dict[str, Any]:
    """The same for a data steward: kept in the app on top of the YAML."""
    return _bulk(project_id, body, request, True)


# ---- what governance asks of people -------------------------------------------------------------------------

class DismissIn(BaseModel):
    columns: list[dict[str, str]] = Field(max_length=500)  # unique_id and column
    dismissed: bool = True


class ReviewIn(BaseModel):
    what: str
    keys: list[str] = Field(max_length=500)


@app.get("/api/projects/{project_id}/todo")
def get_todo(project_id: int) -> dict[str, Any]:
    """Every open governance item, which are mine or nobody's, and the progress so far."""
    return todo.page(_project(project_id), auth.current_user())


@app.post("/api/projects/{project_id}/todo/not-sensitive")
def dismiss_suggestions(project_id: int, body: DismissIn, request: Request) -> dict[str, Any]:
    """Columns that only look sensitive: they are not suggested again. With dismissed=false they are."""
    project = _project(project_id)
    nodes = artifacts.all_nodes(artifacts.manifest(project) or {})
    for c in body.columns:
        uid, column = c.get("unique_id") or "", str(c.get("column") or "").lower()
        if uid not in nodes or not column:
            raise HTTPException(400, f"{uid or 'That table'} is not in the project")
        own = governance.ownership(nodes[uid])
        try:
            stewardship.check_scope(auth.current_user(), project_id, environments.selected.get(), own["domain"], own["team"])
        except stewardship.StewardError as exc:
            raise _steward_denied(exc) from exc
        key = f"{uid}::{column}"
        if body.dismissed:
            store.set_mark(project_id, todo.NOT_SENSITIVE, key, auth.current_user().get("username"))
        else:
            store.clear_mark(project_id, todo.NOT_SENSITIVE, key)
    request.state.audit_detail = ("not sensitive: " if body.dismissed else "suggest again: ") + ", ".join(f"{c['unique_id'].split('.')[-1]}.{c['column']}" for c in body.columns[:20])
    return {"changed": len(body.columns)}


@app.post("/api/projects/{project_id}/todo/review")
def confirm_review(project_id: int, body: ReviewIn, request: Request) -> dict[str, Any]:
    """Somebody looked and it is still right: the next date moves on."""
    if body.what not in reviews.WHAT:
        raise HTTPException(400, f"What is one of {', '.join(reviews.WHAT)}")
    project, user = _project(project_id), auth.current_user()
    if body.what == "user":
        if not access.has(access.project_role(user, project_id), "admin"):
            raise HTTPException(403, "Only a project admin reviews who has access")
        known = {u["username"] for u in reviews.people_with_access(_main_project(project_id))}
        found: dict[str, dict[str, Any]] = {k: {"domain": None, "team": None} for k in known}
    else:
        found = reviews.vouched(project)[body.what]
    for key in body.keys:
        if key not in found:
            raise HTTPException(400, f"{key.split('.')[-1]} has nothing to review")
        if body.what != "user":
            try:
                stewardship.check_scope(user, project_id, environments.selected.get(), found[key].get("domain"), found[key].get("team"))
            except stewardship.StewardError as exc:
                raise _steward_denied(exc) from exc
    reviews.done(project_id, body.what, body.keys, user.get("username"))
    request.state.audit_detail = f"reviewed, still right: {body.what} " + ", ".join(k.split(".")[-1] for k in body.keys[:20])
    return {"reviewed": len(body.keys)}


@app.get("/api/projects/{project_id}/access/review")
def access_review(project_id: int) -> list[dict[str, Any]]:
    return reviews.people_with_access(_main_project(project_id))


@app.post("/api/projects/{project_id}/todo/remind")
async def remind_now(project_id: int, request: Request) -> dict[str, Any]:
    """Email everybody with open items their list, now."""
    project = await _aproject(project_id)
    told = await asyncio.to_thread(todo.remind, _main_project(project_id), project)
    request.state.audit_detail = f"reminded {sum(1 for t in told if t['told'])} of {len(told)} people of their open governance items"
    return {"people": told}


# ---- data stewards: governance fields changed in any environment, no pull request -----------------

class MetadataNodeIn(BaseModel):
    uid: str
    owner: str | None = None
    steward: str | None = None
    team: str | None = None
    domain: str | None = None
    certification: str | None = None
    deprecation_date: str | None = None
    replaced_by: str | None = None
    columns: dict[str, str | None] = {}


class MetadataProductIn(BaseModel):
    name: str
    status: str | None = None
    owner: str | None = None
    steward: str | None = None
    team: str | None = None
    domain: str | None = None


class MetadataClearIn(BaseModel):
    kind: str
    key: str
    field: str | None = None


def _steward_denied(exc: Exception) -> HTTPException:
    return HTTPException(403 if str(exc).startswith(("Only a data steward", "You steward")) else 400, str(exc))


@app.put("/api/projects/{project_id}/metadata/node")
def put_metadata_node(project_id: int, body: MetadataNodeIn, request: Request) -> dict[str, Any]:
    """Owner, steward, team, domain, certification, deprecation and column sensitivity, kept in the app (audited)
    on top of the YAML, so Production can be changed without a pull request."""
    project = _project(project_id)
    fields = {k: v for k, v in body.model_dump(exclude={"uid", "columns"}).items() if k in body.model_fields_set}
    try:
        res = stewardship.set_node(project, auth.current_user(), body.uid, fields, body.columns or None,
                                   environments.selected.get())
    except stewardship.StewardError as exc:
        raise _steward_denied(exc) from exc
    request.state.audit_detail = f"steward edit of {res['name']}: " + (", ".join(res["changed"]) or "no change")
    _vouched(project_id, [body.uid], fields)
    return res


@app.put("/api/projects/{project_id}/metadata/product")
def put_metadata_product(project_id: int, body: MetadataProductIn, request: Request) -> dict[str, Any]:
    project = _project(project_id)
    fields = {k: v for k, v in body.model_dump(exclude={"name"}).items() if k in body.model_fields_set}
    try:
        res = stewardship.set_product(project, auth.current_user(), body.name, fields, environments.selected.get())
    except stewardship.StewardError as exc:
        raise _steward_denied(exc) from exc
    if "status" in res["changed"] and fields.get("status") == "active":
        reviews.done(project_id, "product", [body.name], auth.current_user().get("username"))
    request.state.audit_detail = f"steward edit of data product {body.name}: " + (", ".join(res["changed"]) or "no change")
    return res


@app.post("/api/projects/{project_id}/metadata/clear")
def clear_metadata(project_id: int, body: MetadataClearIn, request: Request) -> dict[str, Any]:
    """Go back to what the YAML says for one field (or every field of one model, column or product)."""
    project = _project(project_id)
    try:
        n = stewardship.clear(project, auth.current_user(), body.kind, body.key, body.field, environments.selected.get())
    except stewardship.StewardError as exc:
        raise _steward_denied(exc) from exc
    request.state.audit_detail = f"steward reverted {body.kind} {body.key} {body.field or ''} to the YAML".strip()
    return {"cleared": n}


@app.get("/api/projects/{project_id}/metadata/overrides")
def get_metadata_overrides(project_id: int) -> list[dict[str, Any]]:
    return stewardship.describe(_project(project_id))


@app.get("/api/projects/{project_id}/stewards")
def get_stewards(project_id: int) -> dict[str, Any]:
    """The people limited to some domains or teams, and the users who could be stewards."""
    _main_project(project_id)
    people = [{"username": u["username"], "name": u.get("name") or u["username"]} for u in store.list_users()
              if not u.get("disabled") and access.project_role(u, project_id) == "steward"]
    return {"assignments": stewardship.assignments(project_id), "stewards": people}


@app.put("/api/projects/{project_id}/stewards")
def put_stewards(project_id: int, body: dict[str, Any], request: Request) -> dict[str, Any]:
    project = _main_project(project_id)
    try:
        saved = stewardship.save_assignments(project_id, body)
    except stewardship.StewardError as exc:
        raise _bad_request(exc) from exc
    scopes = "; ".join(f"{who}: {', '.join(s['domains'] + s['teams']) or 'everything'}" for who, s in saved.items())
    request.state.audit_detail = f"changed what data stewards look after in {project['name']}: {scopes or 'no limits'}"
    return {"assignments": saved}


# ---- rich documentation: markdown descriptions, doc blocks and images ----------------------

class DescriptionIn(BaseModel):
    description: str | None = None
    columns: dict[str, str | None] = {}


class DocBlockIn(BaseModel):
    content: str


class AssetIn(BaseModel):
    name: str
    data: str


@app.get("/api/projects/{project_id}/catalog/node/description")
def get_node_description(project_id: int, uid: str) -> dict[str, Any]:
    """The description as written in YAML (doc() calls kept), for the editor."""
    try:
        return catdocs.raw_descriptions(_project(project_id), uid)
    except (catdocs.DocsError, files.FileError) as exc:
        raise _bad_request(exc) from exc


@app.put("/api/projects/{project_id}/catalog/node/description")
def put_node_description(project_id: int, uid: str, body: DescriptionIn) -> dict[str, Any]:
    """Write a markdown description for a model and its columns into the model's YAML file."""
    try:
        return catdocs.update_description(_project(project_id), uid, body.description, body.columns or None)
    except (catdocs.DocsError, files.FileError) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/catalog/docs")
def get_doc_blocks(project_id: int) -> dict[str, Any]:
    project = _project(project_id)
    return {"blocks": catdocs.list_blocks(project), "assets": catdocs.list_assets(project)}


@app.put("/api/projects/{project_id}/catalog/docs/{name}")
def put_doc_block(project_id: int, name: str, body: DocBlockIn) -> dict[str, Any]:
    try:
        return catdocs.save_block(_project(project_id), name, body.content)
    except (catdocs.DocsError, files.FileError) as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/catalog/assets")
def post_asset(project_id: int, body: AssetIn) -> dict[str, Any]:
    try:
        return catdocs.save_asset(_project(project_id), body.name, body.data)
    except (catdocs.DocsError, files.FileError) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/catalog/assets/{path:path}")
def get_asset(project_id: int, path: str) -> Response:
    """An image used in documentation. SVGs are sandboxed so scripts inside them cannot run."""
    try:
        file, mime = catdocs.find_asset(_project(project_id), path)
    except (catdocs.DocsError, files.FileError) as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(file.read_bytes(), media_type=mime, headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=60"})


# ---- reports (Evidence pages in the project's reports/ folder) -----------------------------------

class ReportIn(BaseModel):
    title: str
    model: str = ""
    folder: str = ""


class ReportPreviewIn(BaseModel):
    block: dict[str, Any]
    report: str = ""
    parent: str = Field("", pattern="^(tabs|accordion|comparison_selector)?$")


class ReportChangeIn(BaseModel):
    report: str
    rev: str
    op: dict[str, Any]


class ReportQueryIn(BaseModel):
    sql: str


@app.get("/api/projects/{project_id}/reports")
async def list_reports(project_id: int, background: BackgroundTasks, fresh: bool = False) -> dict[str, Any]:
    project = await _aproject(project_id)
    env = project.get("environment") or {}
    # the report frame's address: 0 is the caller's own development view
    view = await asyncio.to_thread(reportaccess.View, project)
    if fresh:
        await asyncio.to_thread(reports.forget, project)
    listed = await asyncio.to_thread(reports.pages, project)
    slugs = [p["slug"] for p in listed if view.sees(p["slug"])]
    folders = await asyncio.to_thread(reportfolders.listing, project, slugs, view.all)
    who = await asyncio.to_thread(reportaccess.describe, project, slugs, [f["path"] for f in folders]) if view.all else None
    stars = await asyncio.to_thread(store.report_stars, project_id, (auth.current_user() or {}).get("id") or 0)
    if slugs and reports.binary():  # the first of them is opened next
        background.add_task(reports.warm, project, view)
    return {"available": bool(reports.binary()), "pages": [p for p in listed if p["slug"] in slugs], "access": who,
            "folders": folders, "stars": [s for s in stars if s in slugs],
            "environment": _sql_environment(project),
            "view": env["id"] if env and env.get("kind") != "development" else 0}


@app.post("/api/projects/{project_id}/reports", status_code=201)
async def create_report(project_id: int, body: ReportIn) -> dict[str, str]:
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(reports.create, project, body.title, body.model, body.folder)
    except (reports.ReportError, files.FileError) as exc:
        raise _bad_request(exc) from exc


async def _report_call(project_id: int, fn, *args) -> Any:
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(fn, project, *args)
    except (reports.ReportError, files.FileError, sqlquery.QueryError) as exc:
        raise _bad_request(exc) from exc


class ReportAccessIn(BaseModel):
    report: str = ""  # a report, or with kind "folder" a folder; nothing with "project"
    kind: Literal["page", "folder", "project"] = "page"
    viewers: list[str] | None = None  # None: follow what is above it
    inherit: bool = False  # these as well as the people above, or only these


class ReportStarIn(BaseModel):
    report: str
    on: bool


@app.post("/api/projects/{project_id}/reports/organize")
async def organize_reports(project_id: int, op: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Folders, names, order, moving and deleting: changes to files, so only in Development."""
    try:
        return await _report_call(project_id, reportfolders.organize, op)
    except reportaccess.AccessError as exc:
        raise _bad_request(ValueError(f"reports/access.yaml has a mistake: {exc}. Fix it first.")) from exc


@app.put("/api/projects/{project_id}/reports/stars")
async def star_report(project_id: int, body: ReportStarIn) -> dict[str, bool]:
    await _report_call(project_id, reports.page_file, body.report)
    await asyncio.to_thread(store.star_report, project_id, (auth.current_user() or {}).get("id") or 0, body.report, body.on)
    return {"ok": True}


def _report_target(project: dict[str, Any], body: ReportAccessIn) -> None:
    listed = [p["slug"] for p in reports.pages(project)]
    if body.kind == "page" and body.report not in listed and body.viewers is not None:
        raise reports.ReportError("There is no such report in this environment")
    if body.kind == "folder" and body.viewers is not None and body.report not in [f["path"] for f in reportfolders.listing(project, listed)]:
        raise reports.ReportError("There is no such folder in this environment")


@app.put("/api/projects/{project_id}/reports/access/now")
async def set_report_access_now(project_id: int, body: ReportAccessIn, request: Request) -> dict[str, bool]:
    """An admin decides at once who sees a report in the environment they are looking at (not Development)."""
    await _report_call(project_id, _report_target, body)
    try:
        request.state.audit_detail = await _report_call(project_id, reportaccess.set_now, body.kind, body.report, body.viewers, body.inherit)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except reportaccess.AccessError as exc:
        raise _bad_request(exc) from exc
    return {"ok": True}


@app.get("/api/projects/{project_id}/reports/access/as")
async def reports_seen_by(project_id: int, who: str) -> dict[str, Any]:
    """The reports a person (email address) or team would find in this environment."""
    project = await _aproject(project_id)
    if not (await asyncio.to_thread(reportaccess.View, project)).all:
        raise HTTPException(403, "Only developers can see what others see")
    listed = await asyncio.to_thread(reports.pages, project)
    try:
        return await asyncio.to_thread(reportaccess.seen_by, project, [p["slug"] for p in listed], who)
    except reportaccess.AccessError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/reports/access")
async def report_access_choices(project_id: int) -> list[dict[str, str]]:
    """The teams and people a developer can name in reports/access.yaml."""
    project = await _aproject(project_id)
    if not (await asyncio.to_thread(reportaccess.View, project)).all:
        raise HTTPException(403, "Only developers can change who sees a report")
    return await asyncio.to_thread(reportaccess.choices)


@app.put("/api/projects/{project_id}/reports/access")
async def set_report_access(project_id: int, body: ReportAccessIn) -> dict[str, bool]:
    try:
        await _report_call(project_id, _report_target, body)
        await _report_call(project_id, reportaccess.save, body.report, body.viewers, body.kind, body.inherit)
    except reportaccess.AccessError as exc:
        raise _bad_request(exc) from exc
    return {"ok": True}


@app.get("/api/projects/{project_id}/reports/fields")
async def report_fields(project_id: int, model: str = "") -> dict[str, Any]:
    return await _report_call(project_id, reports.fields, model)


@app.get("/api/projects/{project_id}/reports/catalog")
def report_catalog(project_id: int) -> Response:
    """Every chart, filter and layout block with its settings: the same for all projects of this version."""
    _project(project_id)
    return Response(gzip.compress(reports.catalog_file().read_bytes()), media_type="application/json",
                    headers={"Content-Encoding": "gzip", "Cache-Control": "private, max-age=600"})


@app.get("/api/projects/{project_id}/reports/blocks")
async def report_blocks(project_id: int, report: str) -> dict[str, Any]:
    return await _report_call(project_id, reports.blocks, report)


@app.post("/api/projects/{project_id}/reports/blocks")
async def change_report(project_id: int, body: ReportChangeIn) -> dict[str, Any]:
    return await _report_call(project_id, reports.change, body.report, body.rev, body.op)


@app.post("/api/projects/{project_id}/reports/preview")
async def preview_report_block(project_id: int, body: ReportPreviewIn) -> dict[str, str]:
    return await _report_call(project_id, reports.preview, body.report, body.block, body.parent)


_report_slots: dict[int, asyncio.Semaphore] = {}


@app.post("/api/projects/{project_id}/reports/view/{view_env}/api/query", include_in_schema=False)
async def report_query(project_id: int, view_env: int, body: ReportQueryIn, request: Request) -> Response:
    """A chart's query, asked by the report in the browser. The SQL comes from the browser, so it gets the same
    treatment as the SQL page: read-only, masked for this person, and audited."""
    page = reports.page_of(request.headers.get("referer"))
    note = f"report={page} "
    try:
        if len(body.sql) > sqlquery.MAX_SQL:
            raise sqlquery.QueryError("That query is too long")
        project = await _aproject(project_id)
        note += f"env={_sql_environment(project)} sql=" + " ".join(body.sql.split())[:1000]
        found = await asyncio.to_thread(reports.kept, project, body.sql)
        took = "kept"
        if not found:
            # charts on a page all ask at once: a few at a time, so one page does not take every connection
            async with _report_slots.setdefault(project_id, asyncio.Semaphore(4)):
                found = await asyncio.to_thread(reports.answer, project, body.sql)
            took = f"ms={int(found.result['elapsed'] * 1000)}"
        if found.result["truncated"] and not found.metadata:
            raise sqlquery.QueryError(f"This returns more than {found.result['limit']:,} rows. Group or filter it in the report.")
        out, result = await asyncio.to_thread(reports.wire, project, _user_or_none(), found)
        # who used which model is written down after the answer is sent
        after = None if found.metadata else BackgroundTask(usage.record_sql, project, found.sql,
                                                           (_user_or_none() or {}).get("username"), "eltmo")
    except sqlquery.QueryError as exc:
        request.state.audit_detail = f"{note} | refused or failed: {str(exc)[:200]}"
        return JSONResponse({"error": str(exc)}, status_code=400)  # the shape Evidence shows in the chart's place
    request.state.audit_detail = (f"{note} | rows={result['row_count']} {took}"
                                  + (f" masked={','.join(result['masked'])}" if result.get("masked") else ""))
    headers = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
    if len(out) > 2000 and "gzip" in request.headers.get("accept-encoding", ""):  # the list of columns is large
        out = await asyncio.to_thread(gzip.compress, out, 5)
        headers["Content-Encoding"] = "gzip"
    return Response(out, media_type="application/json", headers=headers, background=after)


@app.get("/api/projects/{project_id}/reports/view/{view_env}/{path:path}", include_in_schema=False)
async def report_view(project_id: int, view_env: int, path: str, request: Request) -> Response:
    base = f"/api/projects/{project_id}/reports/view/{view_env}"
    if path == reports.SHIM_PATH:
        return Response(reports.shim(), media_type="text/javascript",
                        headers={"Cache-Control": "private, max-age=31536000, immutable" if request.query_params.get("v") else "no-cache"})
    if path == reports.FRAME_PATH:
        return HTMLResponse(reports.FRAME, headers={"Content-Security-Policy": reports.FRAME_POLICY, "Cache-Control": "no-cache"})
    if path.startswith("api/"):
        raise HTTPException(404)
    # the address as it was sent (still percent-encoded): it goes on to another server
    raw = request.scope.get("raw_path", b"").decode("latin-1").split("?", 1)[0]
    raw = raw[len(base) + 1:] if raw.startswith(base + "/") else urllib.parse.quote(path)
    project = await _aproject(project_id)
    try:
        view = await asyncio.to_thread(reportaccess.View, project)
        site = await asyncio.to_thread(reports.ensure, project, False, view)
        status, headers, content = await asyncio.to_thread(
            reports.fetch, site, raw, request.url.query, request.headers.get("accept", "*/*"),
            "gzip" in request.headers.get("accept-encoding", ""))
    except reports.ReportError as exc:
        raise _bad_request(exc) from exc
    target = headers.pop("location", None)
    if target:
        headers["Location"] = base + target if target.startswith("/") and not target.startswith("//") else base + "/"
    kind = headers.get("content-type", "")
    keep = "max-age=31536000, immutable" if raw.startswith("_app/immutable/") else "max-age=86400" if raw.startswith("fonts/") else ""
    headers["Cache-Control"] = f"private, {keep}" if keep and status == 200 else "no-store"
    if "text/html" in kind:
        content, headers["Content-Security-Policy"] = reports.rewrite_html(content, base)
    elif not raw.startswith("_app/"):  # a file from the project: an SVG opened on its own must not run scripts
        headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    return Response(content, status_code=status, headers=headers)


# ---- data products, usage analytics, deprecations ------------------------------------------------

class ProductIn(BaseModel):
    name: str
    title: str | None = None
    description: str | None = None
    audience: str | None = None
    questions: list[str] | None = None
    limits: str | None = None
    domain: str | None = None
    owner: str | None = None
    team: str | None = None
    status: str = "draft"
    models: list[str] = []
    contract: str | None = None
    targets: dict[str, Any] | None = None
    links: list[dict[str, str]] | None = None


def _product_error(exc: Exception) -> HTTPException:
    return HTTPException(404 if str(exc).startswith("No data product named") else 400, str(exc))


@app.get("/api/projects/{project_id}/products")
def products_overview(project_id: int) -> dict[str, Any]:
    return products.overview(_project(project_id))


@app.get("/api/projects/{project_id}/products/for-node")
def products_for_node(project_id: int, uid: str) -> list[dict[str, Any]]:
    return products.for_node(_project(project_id), uid)


@app.post("/api/projects/{project_id}/products", status_code=201)
def create_product(project_id: int, body: ProductIn, request: Request) -> dict[str, Any]:
    try:
        res = products.save(_project(project_id), body.model_dump(), None)
    except (products.ProductError, files.FileError) as exc:
        raise _product_error(exc) from exc
    request.state.audit_detail = f"created data product {res['name']}"
    return res


@app.get("/api/projects/{project_id}/products/{name}")
def get_product(project_id: int, name: str) -> dict[str, Any]:
    try:
        project = _project(project_id)
        return products.detail(project, name, _status(project))
    except products.ProductError as exc:
        raise _product_error(exc) from exc


@app.put("/api/projects/{project_id}/products/{name}")
def update_product(project_id: int, name: str, body: ProductIn, request: Request) -> dict[str, Any]:
    try:
        res = products.save(_project(project_id), body.model_dump(), name)
    except (products.ProductError, files.FileError) as exc:
        raise _product_error(exc) from exc
    request.state.audit_detail = f"edited data product {name}"
    return res


@app.delete("/api/projects/{project_id}/products/{name}", status_code=204)
def delete_product(project_id: int, name: str, request: Request) -> None:
    try:
        products.delete(_project(project_id), name)
    except (products.ProductError, files.FileError) as exc:
        raise _product_error(exc) from exc
    request.state.audit_detail = f"deleted data product {name}"


class ProductJoinIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    from_: str = Field(alias="from")
    from_column: str
    to: str
    to_column: str
    mark: str = ""

    def link(self) -> dict[str, str]:
        return {"from": self.from_, "from_column": self.from_column, "to": self.to, "to_column": self.to_column}


@app.post("/api/projects/{project_id}/products/{name}/connection/draft")
def draft_product_connection(project_id: int, name: str, body: ProductJoinIn) -> dict[str, Any]:
    """The YAML that lets metrics use a connection between two models of the product. Saves nothing."""
    try:
        return productjoins.draft(_project(project_id), name, body.link())
    except (products.ProductError, files.FileError) as exc:
        raise _product_error(exc) from exc


@app.post("/api/projects/{project_id}/products/{name}/connection")
def save_product_connection(project_id: int, name: str, body: ProductJoinIn, request: Request) -> dict[str, Any]:
    try:
        res = productjoins.save(_project(project_id), name, body.link(), body.mark)
    except (products.ProductError, files.FileError) as exc:
        raise _product_error(exc) from exc
    request.state.audit_detail = f"connected {body.from_.split('.')[-1]} and {body.to.split('.')[-1]} in data product {name}: {', '.join(res['files'])}"
    return res


@app.get("/api/projects/{project_id}/usage")
async def usage_report(project_id: int, days: int | None = Query(None, ge=1, le=365)) -> dict[str, Any]:
    return await asyncio.to_thread(usage.report, await _aproject(project_id), days)


@app.get("/api/projects/{project_id}/usage/sensitive")
async def usage_sensitive(project_id: int, days: int = Query(30, ge=1, le=365)) -> dict[str, Any]:
    """Where each sensitive column goes: models, reports, dashboards, and the people who read them."""
    return await asyncio.to_thread(reach.sensitive, await _aproject(project_id), project_id, days)


@app.get("/api/projects/{project_id}/usage/node")
async def usage_node(project_id: int, uid: str, days: int = Query(30, ge=1, le=365)) -> dict[str, Any]:
    return await asyncio.to_thread(usage.for_node, await _aproject(project_id), uid, days)


@app.get("/api/projects/{project_id}/usage/settings")
def get_usage_settings(project_id: int) -> dict[str, Any]:
    return usage.settings(project_id)


@app.put("/api/projects/{project_id}/usage/settings")
def put_usage_settings(project_id: int, body: dict[str, Any]) -> dict[str, Any]:
    _main_project(project_id)
    return usage.save_settings(project_id, body)


@app.post("/api/projects/{project_id}/usage/sync")
async def usage_sync(project_id: int) -> dict[str, Any]:
    """Read the warehouse's own query log now (the scheduled read does this every few hours)."""
    return await asyncio.to_thread(usage.sync_warehouse, await _aproject(project_id))


class NoticeIn(BaseModel):
    notice_days: int | None = None


class DeprecateIn(BaseModel):
    uid: str
    remove_after: str
    replaced_by: str | None = None
    reason: str | None = None
    force: bool = False


@app.get("/api/projects/{project_id}/deprecations")
async def deprecations_overview(project_id: int) -> dict[str, Any]:
    return await asyncio.to_thread(deprecations.overview, await _aproject(project_id))


@app.get("/api/projects/{project_id}/deprecations/for-node")
def deprecations_for_node(project_id: int, uid: str) -> dict[str, Any]:
    project = _project(project_id)
    return {"announced": deprecations.for_node(project, uid), "reads_deprecated": deprecations.warnings_for(project, uid)}


@app.get("/api/projects/{project_id}/deprecations/impact")
async def deprecation_impact(project_id: int, uid: str) -> dict[str, Any]:
    return await asyncio.to_thread(deprecations.impact, await _aproject(project_id), uid)


@app.put("/api/projects/{project_id}/deprecations/settings")
def put_deprecation_settings(project_id: int, body: NoticeIn) -> dict[str, Any]:
    _main_project(project_id)
    return {"notice_days": deprecations.set_notice_days(project_id, body.notice_days or 0)}


@app.post("/api/projects/{project_id}/deprecations", status_code=201)
async def start_deprecation(project_id: int, body: DeprecateIn, request: Request) -> dict[str, Any]:
    _force_needs_admin(project_id, body.force)
    project = await _aproject(project_id)
    try:
        res = await asyncio.to_thread(deprecations.start, project, body.uid, body.remove_after, body.replaced_by,
                                      body.reason, _user_or_none(), body.force)
    except (deprecations.DeprecationError, files.FileError) as exc:
        raise HTTPException(400, str(exc)) from exc
    request.state.audit_detail = f"deprecated model {res['name']}, remove after {res['remove_after']}"
    return res


@app.post("/api/projects/{project_id}/deprecations/{dep_id}/cancel")
async def cancel_deprecation(project_id: int, dep_id: int, request: Request) -> dict[str, Any]:
    project = await _aproject(project_id)
    try:
        res = await asyncio.to_thread(deprecations.cancel, project, dep_id, _user_or_none())
    except (deprecations.DeprecationError, files.FileError) as exc:
        raise HTTPException(400, str(exc)) from exc
    request.state.audit_detail = f"cancelled the deprecation of {res['name']}"
    return res


@app.post("/api/projects/{project_id}/deprecations/{dep_id}/acknowledge")
def acknowledge_deprecation(project_id: int, dep_id: int) -> dict[str, Any]:
    try:
        return deprecations.acknowledge(_main_project(project_id), dep_id, auth.current_user().get("username") or "anonymous")
    except deprecations.DeprecationError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/projects/{project_id}/deprecations/{dep_id}/tell")
def tell_deprecation(project_id: int, dep_id: int, request: Request) -> dict[str, Any]:
    """Email the people who were not reached yet."""
    try:
        row = deprecations.tell_again(_main_project(project_id), dep_id)
    except deprecations.DeprecationError as exc:
        raise HTTPException(400, str(exc)) from exc
    request.state.audit_detail = f"told people about the deprecation of {row['name']}"
    return row


# ---- data contracts (ODCS) ---------------------------------------------------------------

class ContractIn(BaseModel):
    yaml: str
    force: bool = False


class ContractGenerateIn(BaseModel):
    target: str
    direction: str | None = None


class ContractCheckIn(BaseModel):
    names: list[str] | None = None


class ConsumerIn(BaseModel):
    consumer: str
    team: str | None = None
    contact: str | None = None
    kind: str = "team"
    uses: list[str] = []
    version_pin: str | None = None
    note: str | None = None


def _force_needs_admin(project_id: int, force: bool) -> None:
    """Saving a breaking change without the major-version bump is an admin decision."""
    if not force or not config.auth_enabled():
        return
    from . import access

    user = auth.current_user()
    env_id = environments.selected.get()
    if not access.has(access.project_role(user, project_id, env_id), "admin"):
        raise HTTPException(403, "Only a project admin can save a breaking change without a new major version")


def _contract_error(exc: Exception) -> HTTPException:
    return HTTPException(404 if str(exc).startswith("No contract named") else 400, str(exc))


@app.get("/api/projects/{project_id}/contracts")
def contracts_overview(project_id: int) -> dict[str, Any]:
    return contract_checks.overview(_project(project_id))


@app.get("/api/projects/{project_id}/contracts/settings")
def get_contract_settings(project_id: int) -> dict[str, Any]:
    return contracts.settings(project_id)


@app.put("/api/projects/{project_id}/contracts/settings")
def put_contract_settings(project_id: int, body: dict[str, Any]) -> dict[str, Any]:
    _main_project(project_id)
    return contracts.save_settings(project_id, body)


@app.get("/api/projects/{project_id}/contracts/for-node")
def contracts_for_node(project_id: int, uid: str) -> list[dict[str, Any]]:
    return contract_checks.for_node(_project(project_id), uid)


@app.post("/api/projects/{project_id}/contracts/generate")
def generate_contract(project_id: int, body: ContractGenerateIn) -> dict[str, Any]:
    """Draft a contract from a model, source or dlt pipeline. Nothing is written until it is saved."""
    project = _project(project_id)
    try:
        doc = contracts.generate(project, _check_target(project, body.target), body.direction, project)
    except (contracts.ContractError, ingest.IngestError) as exc:
        raise _bad_request(exc) from exc
    text = contracts.dump(doc)
    return {"yaml": text, "name": doc["name"], "problems": contracts.validate(doc)}


@app.post("/api/projects/{project_id}/contracts/validate")
def validate_contract(project_id: int, body: ContractIn) -> dict[str, Any]:
    project = _project(project_id)
    try:
        doc = contracts.parse(body.yaml)
    except contracts.ContractError as exc:
        return {"problems": [{"level": "error", "path": "", "text": str(exc)}], "diff": None}
    old = next((c for c in contracts.discover(project) if c["name"] == doc.get("name") and c["doc"]), None)
    return {"problems": contracts.validate(doc), "diff": contracts.diff(old["doc"], doc) if old else None}


class ContractFormIn(BaseModel):
    yaml: str
    form: dict[str, Any] | None = None  # left out: only read the file


@app.post("/api/projects/{project_id}/contracts/form")
def contract_form(project_id: int, body: ContractFormIn) -> dict[str, Any]:
    """A contract file as form fields, and those fields put back into the file. Nothing is written to the project."""
    _project(project_id)
    try:
        text = contractform.apply(body.yaml, body.form) if body.form is not None else body.yaml
        return {"yaml": text, "form": contractform.read(text)}
    except contracts.ContractError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/contracts", status_code=201)
def create_contract(project_id: int, body: ContractIn, request: Request) -> dict[str, Any]:
    project = _project(project_id)
    _force_needs_admin(project_id, body.force)
    try:
        res = contracts.save(project, body.yaml, _user_or_none(), None, body.force)
        request.state.audit_detail = f"created contract {res['name']}"
        return res
    except (contracts.ContractError, files.FileError) as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/contracts/check")
async def check_contracts(project_id: int, body: ContractCheckIn | None = None) -> dict[str, Any]:
    project = await _aproject(project_id)
    try:
        done = await asyncio.to_thread(contract_checks.run, project, (body.names if body else None), "manual")
    except contracts.ContractError as exc:
        raise _contract_error(exc) from exc
    return {"checked": [{"contract": c["contract"], "status": c["status"]} for c in done]}


@app.get("/api/projects/{project_id}/contracts/{name}")
def get_contract(project_id: int, name: str) -> dict[str, Any]:
    try:
        return contract_checks.detail(_project(project_id), name)
    except contracts.ContractError as exc:
        raise _contract_error(exc) from exc


@app.put("/api/projects/{project_id}/contracts/{name}")
def update_contract(project_id: int, name: str, body: ContractIn, request: Request) -> dict[str, Any]:
    project = _project(project_id)
    _force_needs_admin(project_id, body.force)
    try:
        res = contracts.save(project, body.yaml, _user_or_none(), name, body.force)
        ch = res.get("diff") or {}
        request.state.audit_detail = (f"edited contract {name}" + (f" (renamed to {res['name']})" if res["name"] != name else "")
                                      + (", breaking change forced" if body.force and ch.get("breaking") else "")
                                      + (f", breaking: {'; '.join(ch['breaking'][:3])}" if ch.get("breaking") else ""))
        doc = contracts.parse(body.yaml)
        told = contract_checks.notify_change(project, doc, res["diff"], auth.current_user().get("username"))
        res["notified"], res["consumers_told"] = told["channels"], told["consumers"]
        return res
    except (contracts.ContractError, files.FileError) as exc:
        raise _contract_error(exc) from exc


@app.delete("/api/projects/{project_id}/contracts/{name}", status_code=204)
def delete_contract(project_id: int, name: str, request: Request) -> None:
    try:
        contracts.delete(_project(project_id), name)
        request.state.audit_detail = f"deleted contract {name}"
    except (contracts.ContractError, files.FileError) as exc:
        raise _contract_error(exc) from exc


@app.post("/api/projects/{project_id}/contracts/{name}/check")
async def check_contract(project_id: int, name: str) -> dict[str, Any]:
    project = await _aproject(project_id)
    try:
        done = await asyncio.to_thread(contract_checks.run, project, [name], "manual")
    except contracts.ContractError as exc:
        raise _contract_error(exc) from exc
    return done[0] if done else {}


@app.get("/api/projects/{project_id}/contracts/{name}/export")
async def export_contract(project_id: int, name: str, format: str = "jsonschema") -> dict[str, Any]:
    try:
        text = await asyncio.to_thread(contracts.export, await _aproject(project_id), name, format)
    except contracts.ContractError as exc:
        raise _contract_error(exc) from exc
    return {"format": format, "content": text}


@app.post("/api/projects/{project_id}/contracts/{name}/lint")
async def lint_contract(project_id: int, name: str) -> dict[str, Any]:
    try:
        text = await asyncio.to_thread(contracts.lint, await _aproject(project_id), name)
    except contracts.ContractError as exc:
        raise _contract_error(exc) from exc
    return {"output": text}


@app.post("/api/projects/{project_id}/contracts/{name}/consumers", status_code=201)
def add_contract_consumer(project_id: int, name: str, body: ConsumerIn) -> dict[str, Any]:
    """A team, dashboard or pipeline signs up as a consumer. Anyone who can see the project may."""
    taken = next((c for c in store.list_consumers(project_id, name) if c["consumer"] == body.consumer.strip()), None)
    if taken:
        _may_change_consumer(taken)
    try:
        return contract_checks.register_consumer(_project(project_id), name, body.model_dump(),
                                                 auth.current_user().get("username"))
    except contracts.ContractError as exc:
        raise _contract_error(exc) from exc


def _consumer(project_id: int, consumer_id: int) -> dict[str, Any]:
    c = store.get_consumer(consumer_id)
    if not c or c["project_id"] != project_id:
        raise HTTPException(404, "Consumer not found")
    return c


def _may_change_consumer(c: dict[str, Any]) -> None:
    """A sign-up is changed by whoever made it, and by stewards, developers and admins."""
    user = auth.current_user()
    role = access.project_role(user, c["project_id"], environments.selected.get())
    if not access.has(role, "steward") and c.get("created_by") != user.get("username"):
        raise HTTPException(403, f"{c['consumer']} was signed up by {c.get('created_by') or 'someone else'}. "
                                 "They or a data steward can change it")


@app.put("/api/projects/{project_id}/contract-consumers/{consumer_id}")
def update_contract_consumer(project_id: int, consumer_id: int, body: ConsumerIn) -> dict[str, Any]:
    c = _consumer(project_id, consumer_id)
    _may_change_consumer(c)
    try:
        return contract_checks.register_consumer(_project(project_id), c["contract"],
                                                 {**body.model_dump(), "consumer": body.consumer or c["consumer"]},
                                                 auth.current_user().get("username"), consumer_id)
    except contracts.ContractError as exc:
        raise _contract_error(exc) from exc


@app.post("/api/projects/{project_id}/contract-consumers/{consumer_id}/acknowledge")
def acknowledge_contract(project_id: int, consumer_id: int) -> dict[str, Any]:
    _consumer(project_id, consumer_id)
    try:
        return contract_checks.acknowledge(_project(project_id), consumer_id)
    except contracts.ContractError as exc:
        raise _contract_error(exc) from exc


@app.delete("/api/projects/{project_id}/contract-consumers/{consumer_id}", status_code=204)
def delete_contract_consumer(project_id: int, consumer_id: int) -> None:
    _may_change_consumer(_consumer(project_id, consumer_id))
    store.delete_consumer(consumer_id)


@app.get("/api/projects/{project_id}/lineage/sensitivity")
def lineage_sensitivity(project_id: int) -> dict[str, Any]:
    """Which columns are sensitive, tagged or fed by tagged ones, for the lineage views."""
    levels = governance.effective_levels(_project(project_id))
    return {"columns": [{"unique_id": u, "column": c, "level": i["level"], "declared": i["declared"],
                         "derived": i["derived"],
                         "inherited_from": [{"unique_id": su, "column": sc} for su, sc in i["inherited_from"]]}
                        for (u, c), i in sorted(levels.items())]}


# ---- lineage ------------------------------------------------------------------

@app.get("/api/projects/{project_id}/lineage")
def model_lineage(project_id: int, focus: str | None = None, upstream: int = 99, downstream: int = 99,
                  include_tests: bool = False) -> dict[str, Any]:
    project = _project(project_id)
    try:
        extra = ingest.graph_extras(project, artifacts.manifest(project))
    except Exception:  # noqa: BLE001 - pipelines are an addition; never break lineage
        extra = ({}, [])
    try:
        b_nodes, b_edges = bi.graph_extras(project, artifacts.manifest(project), project_id)
        extra = ({**extra[0], **b_nodes}, extra[1] + b_edges)
    except Exception:  # noqa: BLE001 - dashboards are an addition too
        pass
    try:
        r_nodes, r_edges = reportlineage.graph_extras(project)
        extra = ({**extra[0], **r_nodes}, extra[1] + r_edges)
    except Exception:  # noqa: BLE001 - and so are reports
        logging.getLogger("eltmo").exception("could not add reports to lineage")
    if not extra[0]:
        extra = None
    graph = lineage.model_graph(project, focus, upstream, downstream, include_tests, extra)
    status = _status(project)
    for n in graph["nodes"]:
        if not n["unique_id"].startswith((ingest.NODE_PREFIX, bi.NODE_PREFIX, reportlineage.NODE_PREFIX)):
            n["last_run"] = status.get(n["unique_id"])
    entity_health.attach(graph["nodes"], project, status)
    return graph


@app.get("/api/projects/{project_id}/lineage/column")
def column_lineage(project_id: int, uid: str, column: str) -> dict[str, Any]:
    project = _project(project_id)
    out = lineage.column_lineage(project, uid, column)
    pairs = {(out["focus"]["unique_id"], out["focus"]["column"])}
    for e in out["edges"]:
        pairs |= {(e["source"], e["source_column"]), (e["target"], e["target_column"])}
    try:
        out["dashboards"] = bi.dashboards_using(project, pairs, project_id)
    except Exception:  # noqa: BLE001 - dashboards are an addition
        out["dashboards"] = []
    try:
        out["reports"] = reportlineage.using(project, pairs)
    except Exception:  # noqa: BLE001 - and so are reports
        out["reports"] = []
    return out


@app.get("/api/projects/{project_id}/lineage/column-map")
def lineage_column_map(project_id: int, uids: str) -> dict[str, Any]:
    """Columns and direct column edges for a comma-separated set of nodes (expand-in-place)."""
    wanted = [u for u in uids.split(",") if u][:200]
    return lineage.column_map(_project(project_id), wanted)


@app.get("/api/projects/{project_id}/lineage/model-columns")
def model_columns(project_id: int, uid: str) -> dict[str, Any]:
    return lineage.model_column_lineage(_project(project_id), uid)


# ---- files and the model builder -----------------------------------------------

class FileIn(BaseModel):
    path: str
    content: str


class ModelIn(BaseModel):
    name: str
    folder: str = ""
    sql: str = ""
    materialized: str | None = None
    description: str = ""
    columns: list[dict[str, Any]] = Field(default_factory=list)
    tests: list[dict[str, Any]] = Field(default_factory=list)


@app.get("/api/projects/{project_id}/files")
def list_files(project_id: int) -> list[dict[str, Any]]:
    project = _project(project_id)
    view = reportaccess.View(project)
    return [f for f in files.tree(project) if view.sees_file(f["path"])]


@app.get("/api/projects/{project_id}/files/content")
def read_file(project_id: int, path: str) -> dict[str, str]:
    try:
        project = _project(project_id)
        if not reportaccess.View(project).sees_file(files.relative(project, path)):
            raise files.FileError("File not found")
        return {"path": path, "content": files.read(project, path)}
    except files.FileError as exc:
        raise _bad_request(exc) from exc


@app.put("/api/projects/{project_id}/files/content")
def write_file(project_id: int, body: FileIn) -> dict[str, str]:
    try:
        files.write(_project(project_id), body.path, body.content)
    except files.FileError as exc:
        raise _bad_request(exc) from exc
    return {"path": body.path}


@app.delete("/api/projects/{project_id}/files/content")
def delete_file(project_id: int, path: str) -> dict[str, str]:
    try:
        files.delete(_project(project_id), path)
    except files.FileError as exc:
        raise _bad_request(exc) from exc
    return {"path": path}


@app.post("/api/projects/{project_id}/models", status_code=201)
def create_model(project_id: int, body: ModelIn) -> dict[str, Any]:
    try:
        return files.scaffold_model(_project(project_id), body.model_dump())
    except files.FileError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/refs")
def refs(project_id: int) -> list[dict[str, str]]:
    return files.refs_for_autocomplete(_project(project_id))


@app.get("/api/test-library")
def test_library() -> dict[str, Any]:
    return {"column": files.TEST_LIBRARY, "model": files.MODEL_TESTS}


# ---- IDE --------------------------------------------------------------------------

class SqlIn(BaseModel):
    sql: str
    limit: int = 500
    target: str | None = None


class RenameIn(BaseModel):
    src: str
    dest: str


def _ide_call(fn, *args):
    try:
        return fn(*args)
    except (ide.IdeError, files.FileError) as exc:
        raise _bad_request(exc) from exc


def _user_or_none() -> dict[str, Any] | None:
    user = auth.current_user()
    return user if user.get("id") else None


@app.get("/api/projects/{project_id}/ide/tree")
def ide_tree(project_id: int) -> list[dict[str, Any]]:
    project = _project(project_id)
    view = reportaccess.View(project)
    return [f for f in ide.tree(project) if view.sees_file(f["path"])]


@app.get("/api/projects/{project_id}/ide/changes")
def ide_changes(project_id: int) -> dict[str, str]:
    return _git_call(git_ops.changes, _project(project_id))


@app.get("/api/projects/{project_id}/ide/completions")
def ide_completions(project_id: int) -> dict[str, Any]:
    return ide.completions(_project(project_id))


@app.get("/api/projects/{project_id}/ide/node")
def ide_node(project_id: int, path: str) -> dict[str, Any] | None:
    return ide.model_for_file(_project(project_id), path)


@app.get("/api/projects/{project_id}/ide/search")
def ide_search(project_id: int, q: str) -> list[dict[str, Any]]:
    project = _project(project_id)
    view = reportaccess.View(project)
    return [r for r in ide.search(project, q) if view.sees_file(r["path"])]


@app.post("/api/projects/{project_id}/ide/compile")
async def ide_compile(project_id: int, body: SqlIn) -> dict[str, Any]:
    try:
        project = await _aproject(project_id)
        return await ide.compile_sql(project, body.sql, _user_or_none(), _check_target(project, body.target))
    except ide.IdeError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/ide/preview")
async def ide_preview(project_id: int, body: SqlIn, request: Request) -> dict[str, Any]:
    project = await _aproject(project_id)
    try:
        result = await ide.preview_sql(project, body.sql, _user_or_none(), body.limit,
                                        _check_target(project, body.target))
    except ide.IdeError as exc:
        raise _bad_request(exc) from exc
    governance.apply_mask(project, _user_or_none(), result, result.get("compiled") or body.sql, _dialect(project))
    _audit_read(request, project, "sql=" + " ".join(body.sql.split())[:1000], result)
    return result


class CompareIn(BaseModel):
    name: str
    unique_id: str | None = None
    key: str | None = None
    max_rows: int = compare.DEFAULT_ROWS


@app.get("/api/projects/{project_id}/ide/compare/models")
async def ide_compare_models(project_id: int) -> dict[str, Any]:
    """Models of the workspace that can be compared with Production, and what Production is called."""
    project = await _aproject(project_id)
    prod = await asyncio.to_thread(compare.production, project_id)
    return {"environment": prod["name"] if prod else None,
            "models": await asyncio.to_thread(compare.candidates, project)}


@app.post("/api/projects/{project_id}/ide/compare")
async def ide_compare(project_id: int, body: CompareIn, request: Request) -> dict[str, Any]:
    """Compare a model built in the caller's workspace with the same model in Production."""
    dev = await _aproject(project_id)
    main = await _amain_project(project_id)
    try:
        out = await asyncio.to_thread(compare.compare, dev, main, _user_or_none(), body.name, body.unique_id,
                                      body.key, body.max_rows)
    except (compare.CompareError, connections.ConnectionError_) as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"compared {body.name} with {out.get('environment')} ({out.get('mode', 'new')})"
    return out


@app.post("/api/projects/{project_id}/ide/folder", status_code=201)
def ide_create_folder(project_id: int, body: PathIn) -> dict[str, str]:
    _ide_call(ide.create_folder, _project(project_id), body.path)
    return {"path": body.path}


class StarterSkillIn(BaseModel):
    name: str = Field(max_length=64)


@app.get("/api/projects/{project_id}/ide/skills")
def ai_skills(project_id: int) -> dict[str, Any]:
    """What the team wrote down for the AI in this project, and the starter skills it can add."""
    return aiskills.overview(_project(project_id))


@app.post("/api/projects/{project_id}/ide/skills", status_code=201)
def add_ai_skill(project_id: int, body: StarterSkillIn) -> dict[str, str]:
    try:
        return {"path": aiskills.add_starter(_project(project_id), body.name)}
    except files.FileError as exc:
        raise _bad_request(exc) from exc


@app.delete("/api/projects/{project_id}/ide/folder")
def ide_delete_folder(project_id: int, path: str) -> dict[str, str]:
    _ide_call(ide.delete_folder, _project(project_id), path)
    return {"path": path}


@app.post("/api/projects/{project_id}/ide/rename")
def ide_rename(project_id: int, body: RenameIn) -> dict[str, str]:
    _ide_call(ide.rename, _project(project_id), body.src, body.dest)
    return {"path": body.dest}


# ---- SQL page --------------------------------------------------------------------------

class SqlRunIn(BaseModel):
    sql: str
    limit: int = sqlquery.DEFAULT_ROWS


class SavedQueryIn(BaseModel):
    name: str
    sql: str
    shared: bool = False


def _dialect(project: dict[str, Any]) -> str | None:
    try:
        return connections.adapter_for(project)[0].dialect
    except Exception:  # noqa: BLE001
        return None


def _sql_environment(project: dict[str, Any]) -> str:
    return (project.get("environment") or {}).get("name") or "Development"


@app.post("/api/projects/{project_id}/sql/run")
async def sql_run(project_id: int, body: SqlRunIn, request: Request) -> dict[str, Any]:
    """Run a read-only query against the environment the caller is viewing; every run is audited."""
    project = await _aproject(project_id)
    env = _sql_environment(project)
    note = f"env={env} " + "sql=" + " ".join(body.sql.split())[:1000]
    try:
        compiled = await sqlquery.prepare(project, body.sql, _user_or_none())
        result = await asyncio.to_thread(sqlquery.execute, project, compiled, body.limit)
        governance.apply_mask(project, _user_or_none(), result, compiled, _dialect(project))
        await asyncio.to_thread(usage.record_sql, project, compiled, (_user_or_none() or {}).get("username"), "eltmo")
    except sqlquery.QueryError as exc:
        request.state.audit_detail = f"{note} | refused or failed: {str(exc)[:200]}"
        raise _bad_request(exc) from exc
    request.state.audit_detail = (f"{note} | rows={result['row_count']} ms={int(result['elapsed'] * 1000)}"
                                  + (f" masked={','.join(result['masked'])}" if result.get("masked") else ""))
    result["compiled"] = compiled if compiled.strip() != body.sql.strip() else None
    result["environment"] = env
    return result


@app.get("/api/projects/{project_id}/sql/schema")
async def sql_schema(project_id: int) -> dict[str, Any]:
    project = await _aproject(project_id)
    try:
        out = await asyncio.to_thread(sqlquery.schema, project)
    except sqlquery.QueryError as exc:
        raise _bad_request(exc) from exc
    out["environment"] = _sql_environment(project)
    return out


@app.get("/api/projects/{project_id}/sql/columns")
async def sql_columns(project_id: int, schema: str, table: str) -> list[dict[str, str]]:
    try:
        return await asyncio.to_thread(sqlquery.columns, await _aproject(project_id), schema, table)
    except sqlquery.QueryError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/sql/history")
def sql_history(project_id: int) -> list[dict[str, Any]]:
    """Recent runs from the audit log: your own, or everyone's for an admin."""
    user = auth.current_user()
    mine = None if access.has(access.project_role(user, project_id), "admin") else user.get("username")
    rows = store.audit_by_path(f"/api/projects/{project_id}/sql/run", mine, 50)
    return [{"id": r["id"], "at": r["at"], "username": r["username"], "status": r["status"],
             "detail": r["detail"]} for r in rows]


@app.get("/api/projects/{project_id}/sql/saved")
def sql_saved(project_id: int) -> list[dict[str, Any]]:
    _main_project(project_id)
    return store.list_saved_queries(project_id, auth.current_user().get("username"))


@app.post("/api/projects/{project_id}/sql/saved", status_code=201)
def sql_save(project_id: int, body: SavedQueryIn) -> dict[str, Any]:
    _main_project(project_id)
    name = body.name.strip()
    if not name or not body.sql.strip():
        raise HTTPException(400, "A saved query needs a name and some SQL")
    return store.save_query(project_id, None, name[:120], body.sql[:sqlquery.MAX_SQL], body.shared,
                            auth.current_user().get("username"))


def _own_query(query_id: int) -> dict[str, Any]:
    query = store.get_saved_query(query_id)
    if not query:
        raise HTTPException(404, "Saved query not found")
    user = auth.current_user()
    if query.get("owner") != user.get("username") and not access.has(
            access.project_role(user, query["project_id"]), "admin"):
        raise HTTPException(403, "Only the person who saved a query (or an admin) can change it")
    return query


@app.put("/api/sql/saved/{query_id}")
def sql_update(query_id: int, body: SavedQueryIn) -> dict[str, Any]:
    query = _own_query(query_id)
    name = body.name.strip()
    if not name or not body.sql.strip():
        raise HTTPException(400, "A saved query needs a name and some SQL")
    return store.save_query(query["project_id"], query_id, name[:120], body.sql[:sqlquery.MAX_SQL], body.shared,
                            query.get("owner"))


@app.delete("/api/sql/saved/{query_id}", status_code=204)
def sql_delete(query_id: int) -> None:
    _own_query(query_id)
    store.delete_saved_query(query_id)


# ---- runs ---------------------------------------------------------------------

class EnvVarIn(BaseModel):
    name: str
    value: str | None = ""
    secret: bool = False


class RunIn(BaseModel):
    command: str
    select: str = ""
    exclude: str = ""
    full_refresh: bool = False
    target: str | None = None
    vars: str = ""
    refresh_catalog: bool = True
    selector: str = ""
    empty: bool = False
    threads: int | None = None
    fail_fast: bool = False
    macro: str = ""
    macro_args: str = ""
    limit: int | None = None
    inline: str = ""
    env_vars: list[EnvVarIn] = Field(default_factory=list)  # one-off, never stored; values hidden in the log


# ---- ingestion (dlt pipelines) -----------------------------------------------------------------

class PipelineIn(BaseModel):
    name: str
    template: str = "rest_api"
    dataset: str = ""
    description: str = ""
    base_url: str = ""


class GenerateIn(BaseModel):
    staging: bool = True


def _ingest_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (ingest.IngestError, files.FileError, connections.ConnectionError_) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/ingest")
def ingest_overview(project_id: int, environment_id: int | None = None) -> dict[str, Any]:
    """Pipelines of the caller's workspace, or, with environment_id, of that environment's own
    checkout (what a job in it would run)."""
    project = _project(project_id)
    if environment_id is not None:
        env = store.get_environment(environment_id)
        if not env or env["project_id"] != project_id:
            raise HTTPException(404, "Environment not found")
        if env.get("branch"):
            try:
                project = environments.deploy_view(project, env)
            except Exception as exc:  # noqa: BLE001 - the checkout can fail (no network, bad branch)
                raise _bad_request(exc) from exc
            # jobs pull before they run, so list what the branch has now, not what the last run saw
            try:
                if git_ops.repo_root(project) and git_ops.status(project).get("upstream"):
                    git_ops.pull(project)
            except git_ops.GitError:
                pass  # offline or diverged: show the checkout as it is
    return ingest.overview(project)


@app.get("/api/projects/{project_id}/ingest/health")
def ingest_sync_health(project_id: int, environment_id: int | None = None) -> dict[str, Any]:
    """Sync health in your workspace (with Development's jobs), or in a staging or production
    environment: the loads its jobs ran there."""
    if environment_id is not None:
        project = _main_project(project_id)
        env = store.get_environment(environment_id)
        if not env or env["project_id"] != project_id:
            raise HTTPException(404, "Environment not found")
        if env["kind"] != "development":
            return ingest_health.health(environments.deploy_view(project, env, create=False))
    return ingest_health.health(_project(project_id))


@app.post("/api/projects/{project_id}/ingest", status_code=201)
def ingest_create(project_id: int, body: PipelineIn) -> dict[str, Any]:
    return _ingest_call(ingest.create, _project(project_id), body.model_dump())


@app.delete("/api/projects/{project_id}/ingest/{name}", status_code=204)
def ingest_delete(project_id: int, name: str, request: Request) -> None:
    out = _ingest_call(ingest.delete, _project(project_id), name)
    request.state.audit_detail = f"deleted dlt pipeline {out['path']}"


class PipelineRunIn(BaseModel):
    resources: list[str] = Field(default_factory=list)  # load only these resources
    limit: int | None = None  # stop each resource after this many pages of items
    refresh: str | None = None  # drop_resources | drop_data | drop_sources: reset tables and incremental state first


async def _ingest_start(project_id: int, name: str, body: PipelineRunIn | None, request: Request, test: bool) -> dict[str, int]:
    project = await _aproject(project_id)
    body = body or PipelineRunIn()
    try:
        run_id = await ingest.start(project, name, user=_user_or_none(), test=test, resources=body.resources,
                                    limit=body.limit, refresh=body.refresh)
    except (ingest.IngestError, connections.ConnectionError_, ValueError) as exc:
        raise _bad_request(exc) from exc
    if body.refresh:
        request.state.audit_detail = f"ran dlt pipeline {name} with {body.refresh} (reset tables and incremental state)"
    return {"id": run_id}


@app.post("/api/projects/{project_id}/ingest/{name}/run", status_code=201)
async def ingest_run(project_id: int, name: str, request: Request, body: PipelineRunIn | None = None) -> dict[str, int]:
    return await _ingest_start(project_id, name, body, request, test=False)


@app.post("/api/projects/{project_id}/ingest/{name}/test", status_code=201)
async def ingest_test(project_id: int, name: str, request: Request, body: PipelineRunIn | None = None) -> dict[str, int]:
    """Run a pipeline into a throwaway DuckDB file (ELTMO_TEST_MODE=1), leaving the warehouse alone."""
    return await _ingest_start(project_id, name, body, request, test=True)


@app.post("/api/projects/{project_id}/ingest/{name}/install", status_code=201)
async def ingest_install(project_id: int, name: str) -> dict[str, int]:
    """Build the pipeline's Python environment from its requirements now."""
    try:
        return {"id": await ingest.install_requirements(await _aproject(project_id), name, user=_user_or_none())}
    except (ingest.IngestError, connections.ConnectionError_, ValueError) as exc:
        raise _bad_request(exc) from exc


def _py_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (pyide.PyError, ingest.IngestError, files.FileError, connections.ConnectionError_) as exc:
        raise _bad_request(exc) from exc


class PyIn(BaseModel):
    path: str
    content: str = ""


@app.post("/api/projects/{project_id}/ide/py/analyze")
async def py_analyze(project_id: int, body: PyIn) -> dict[str, Any]:
    """Problems, resources, secrets and state for an open Python file (nothing is written or run)."""
    return await asyncio.to_thread(_py_call, pyide.analyze, await _aproject(project_id), body.path, body.content)


@app.post("/api/projects/{project_id}/ide/py/format")
async def py_format(project_id: int, body: PyIn) -> dict[str, Any]:
    return await asyncio.to_thread(_py_call, pyide.format_source, await _aproject(project_id), body.path, body.content)


@app.get("/api/projects/{project_id}/ide/py/members")
async def py_members(project_id: int, module: str = "", attr: str = "", pipeline: str = "") -> list[dict[str, Any]]:
    return await asyncio.to_thread(_py_call, pyide.members, await _aproject(project_id), pipeline or None, module, attr)


@app.get("/api/projects/{project_id}/ingest/{name}/requirements")
def ingest_requirements(project_id: int, name: str) -> dict[str, Any]:
    return _py_call(pyide.requirements_info, _project(project_id), name)


@app.post("/api/projects/{project_id}/ingest/{name}/requirements/check")
def ingest_requirements_check(project_id: int, name: str, body: PyIn) -> list[dict[str, Any]]:
    _project(project_id)
    return _py_call(pyide.check_requirements, body.content)


class RequirementIn(BaseModel):
    package: str = ""
    module: str = ""


@app.post("/api/projects/{project_id}/ingest/{name}/requirements/add")
def ingest_requirements_add(project_id: int, name: str, body: RequirementIn) -> dict[str, Any]:
    """Add one package (or the package that provides a missing module) to the pipeline's requirements file."""
    return _py_call(pyide.add_requirement, _project(project_id), name, body.package, body.module)


@app.get("/api/projects/{project_id}/ingest/{name}/preview")
async def ingest_preview(project_id: int, name: str, request: Request, table: str = "", limit: int = 100) -> dict[str, Any]:
    """Tables, schema and rows of the last test load, with sensitive columns masked like everywhere else."""
    project = await _aproject(project_id)
    out = await asyncio.to_thread(_py_call, pyide.preview, project, name, table or None, limit)
    if out.get("rows"):
        await asyncio.to_thread(governance.mask_load, project, _user_or_none(), out["rows"])
        _audit_read(request, project, f"sql=test load of {name}, table {out['rows']['table']}", out["rows"])
    return out


@app.get("/api/projects/{project_id}/ingest/{name}/runs")
def ingest_runs(project_id: int, name: str) -> list[dict[str, Any]]:
    return _py_call(pyide.runs, _project(project_id), name)


class GalleryIn(BaseModel):
    source: str
    name: str
    dataset: str = ""
    values: dict[str, Any] = Field(default_factory=dict)
    environments: list[int] = Field(default_factory=list)  # environments that get the pipeline's secrets
    preview: bool = False  # only show the code that would be written


@app.get("/api/projects/{project_id}/ingest/gallery")
def ingest_gallery(project_id: int) -> dict[str, Any]:
    """The sources a pipeline can be made from, and the environments the caller may save secrets to."""
    project = _main_project(project_id)
    user = auth.current_user()
    envs = [{"id": e["id"], "name": e["name"], "kind": e["kind"]} for e in store.list_environments(project_id)
            if access.has(access.project_role(user, project, e["id"]), "admin") or e["kind"] == "development"]
    return {"sources": gallery.public_catalog(),
            "environments": [{"id": gallery.PERSONAL, "name": "Only me", "kind": "personal"}, *envs]}


@app.post("/api/projects/{project_id}/ingest/gallery", status_code=201)
def ingest_gallery_create(project_id: int, body: GalleryIn, request: Request) -> dict[str, Any]:
    project = _main_project(project_id)
    view = _project(project_id)
    if view.get("read_only"):
        raise HTTPException(400, "Switch to your workspace (development) to add a pipeline")
    user = auth.current_user()
    allowed = {gallery.PERSONAL, *(e["id"] for e in store.list_environments(project_id)
                                   if access.has(access.project_role(user, project, e["id"]), "admin")
                                   or e["kind"] == "development")}
    try:
        if body.preview:
            out = gallery.generate(body.source, body.name, body.dataset, body.values)
            return {"code": out["code"], "requirements": out["requirements"],
                    "secrets": [ingest.env_name(f"sources.{body.name}.{k}") for k in out["secrets"]]}
        out = gallery.create(view, project, user, body.model_dump(), allowed)
    except (gallery.GalleryError, ingest.IngestError, files.FileError) as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"added dlt pipeline {out['path']} from the {body.source} gallery source"
    return out


@app.post("/api/projects/{project_id}/ingest/{name}/dbt")
def ingest_generate_dbt(project_id: int, name: str, body: GenerateIn) -> dict[str, Any]:
    return _ingest_call(ingest.generate_dbt, _project(project_id), name, body.staging)


# ---- BI dashboards ---------------------------------------------------------------------------------

class BIConnectionIn(BaseModel):
    name: str
    kind: str
    config: dict[str, Any] = Field(default_factory=dict)
    sync_minutes: int = 0


def _bi_connection(bi_id: int) -> dict[str, Any]:
    conn = store.get_bi_connection(bi_id)
    if not conn:
        raise HTTPException(404, "BI connection not found")
    return conn


def _bi_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (bi.BIError, files.FileError) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/bi")
def bi_overview(project_id: int) -> dict[str, Any]:
    return bi.overview(_project(project_id), project_id)


@app.post("/api/projects/{project_id}/bi-connections", status_code=201)
def bi_create(project_id: int, body: BIConnectionIn, request: Request) -> dict[str, Any]:
    _main_project(project_id)
    if not body.name.strip():
        raise HTTPException(400, "Give the connection a name")
    cfg = _bi_call(bi.validate, body.kind, body.config)
    if not 0 <= body.sync_minutes <= bi.MAX_SYNC_MINUTES:
        raise HTTPException(400, "Sync interval must be between 0 (manual) and one week")
    conn = store.save_bi_connection(project_id, None, body.name.strip(), body.kind, cfg, body.sync_minutes)
    request.state.audit_detail = f"added {body.kind} connection {conn['name']}"
    return bi.public(conn)


@app.put("/api/bi-connections/{bi_id}")
def bi_update(bi_id: int, body: BIConnectionIn, request: Request) -> dict[str, Any]:
    old = _bi_connection(bi_id)
    if body.kind != old["kind"]:
        raise HTTPException(400, "A connection can't change its BI tool; add a new one")
    cfg = _bi_call(bi.validate, body.kind, body.config, old["config"])
    if not 0 <= body.sync_minutes <= bi.MAX_SYNC_MINUTES:
        raise HTTPException(400, "Sync interval must be between 0 (manual) and one week")
    conn = store.save_bi_connection(old["project_id"], bi_id, body.name.strip() or old["name"], body.kind, cfg, body.sync_minutes)
    request.state.audit_detail = f"updated {conn['kind']} connection {conn['name']}"
    return bi.public(conn)


@app.delete("/api/bi-connections/{bi_id}", status_code=204)
def bi_delete(bi_id: int, request: Request) -> None:
    conn = _bi_connection(bi_id)
    store.delete_bi_connection(bi_id)
    request.state.audit_detail = f"deleted {conn['kind']} connection {conn['name']}"


@app.post("/api/bi-connections/{bi_id}/test")
async def bi_test(bi_id: int) -> dict[str, Any]:
    conn = _bi_connection(bi_id)
    return await asyncio.to_thread(_bi_call, bi.test, conn)


@app.post("/api/bi-connections/{bi_id}/sync")
async def bi_sync(bi_id: int, request: Request) -> dict[str, Any]:
    conn = _bi_connection(bi_id)
    out = await asyncio.to_thread(_bi_call, bi.sync, conn, await _amain_project(conn["project_id"]))
    request.state.audit_detail = f"synced {out['dashboards']} dashboards from {conn['name']}"
    return out


@app.post("/api/bi-connections/{bi_id}/exposures")
def bi_exposures(bi_id: int, request: Request) -> dict[str, Any]:
    conn = _bi_connection(bi_id)
    out = _bi_call(bi.export_exposures, _project(conn["project_id"]), bi_id, conn["project_id"])
    request.state.audit_detail = f"wrote {out['exposures']} dbt exposures to {out['path']}"
    return out


@app.get("/api/commands")
def commands() -> dict[str, Any]:
    return {"commands": list(runner.COMMANDS), "selectable": sorted(runner.SELECTABLE)}


NO_DEPS_NEEDED = {"deps", "clean", "debug", "init"}


@app.post("/api/projects/{project_id}/runs", status_code=201)
async def start_run(project_id: int, body: RunIn) -> dict[str, int]:
    project = await _aproject(project_id)
    project, run_target = await asyncio.to_thread(_run_project, project_id, project, body.target, body.command)
    if body.env_vars and project.get("_run_env"):
        # environment variables can repoint a profile's connection (host, database, password): never on a run
        # aimed at Staging or Production
        raise HTTPException(400, f"Extra environment variables are not allowed on a run against {project['_run_env']}")
    if body.env_vars:
        try:
            items = varsets.clean_env_vars([{**v.model_dump(), "secret": False} for v in body.env_vars])
        except varsets.VarsError as exc:
            raise _bad_request(exc) from exc
        project = {**project, "_env_vars": {**project.get("_env_vars", {}), **varsets.env_dict(items)}}
        environments.add_secret_names(project, [v["name"] for v in items])
    state = None
    user = auth.current_user() if auth.current_user().get("id") else None
    if body.command not in NO_DEPS_NEEDED and not project.get("read_only") \
            and await asyncio.to_thread(packages.deps_stale, project):
        # packages are missing, from another branch or changed in packages.yml: install them first instead of failing
        deps_id = await runner.start(project, "deps", user=user)
        if await runner.wait(deps_id, timeout=600) != "success":
            return {"id": deps_id}
        await asyncio.to_thread(packages.mark_installed, project)
    try:
        run_id = await runner.start(
            project, body.command, refresh_catalog=body.refresh_catalog, select=body.select,
            user=auth.current_user() if auth.current_user().get("id") else None,
            exclude=body.exclude, full_refresh=body.full_refresh, target=run_target, extra_vars=body.vars,
            selector=body.selector, empty=body.empty, threads=body.threads, fail_fast=body.fail_fast,
            macro=body.macro, macro_args=body.macro_args, state=state,
            limit=body.limit, inline=body.inline,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"id": run_id}


class CommandIn(BaseModel):
    text: str
    refresh_catalog: bool = False  # typed commands do exactly what was typed; no hidden docs generate afterwards


@app.get("/api/projects/{project_id}/runs/targets")
def run_targets(project_id: int) -> list[dict[str, Any]]:
    """The staging and production environments this person may aim a dbt command at from Develop, and why not."""
    main = _main_project(project_id)
    user = auth.current_user()
    out = []
    for env in store.list_environments(project_id):
        if env["kind"] == "development" or not env.get("target"):
            continue
        if not access.has(access.project_role(user, main, env["id"]), "viewer") \
                or access.project_role(user, main, env["id"]) == "consumer":
            continue
        out.append({"id": env["id"], "name": env["name"], "kind": env["kind"], "target": env["target"],
                    "branch": env.get("branch"), "mode": environments.develop_run_mode(env),
                    "denied": environments.run_denial(env, user),
                    "personal": bool(user.get("id") and store.get_env_credentials(user["id"], env["id"]))})
    return out


@app.get("/api/projects/{project_id}/runs/destination")
def run_destination(project_id: int) -> dict[str, Any]:
    """Which environment a dbt command from Develop would hit right now: the branch checked out decides."""
    project = _project(project_id)
    branch = _workspace_branch(project)
    env = environments.env_for_branch(project_id, branch)
    out = {"branch": branch, "environment": None, "target": project.get("target"), "personal": False, "note": None}
    if env:
        reason = environments.run_denial(env, auth.current_user())
        if reason:
            out["note"] = f"{branch} is {env['name']}'s branch, but {reason[0].lower()}{reason[1:]} Runs use Development."
        else:
            user = auth.current_user()
            out.update(environment=env["name"], target=env["target"],
                       personal=bool(user.get("id") and store.get_env_credentials(user["id"], env["id"])))
    return out


@app.get("/api/projects/{project_id}/runs/command-spec")
def command_spec(project_id: int) -> dict[str, Any]:
    _project(project_id)
    return dbtcmd.spec()


@app.post("/api/projects/{project_id}/runs/command", status_code=201)
async def start_command(project_id: int, body: CommandIn) -> dict[str, Any]:
    """Run a typed dbt command (e.g. "dbt seed --select raw_customers") in the caller's workspace.
    Only dbt subcommands and known flags are accepted; nothing goes through a shell."""
    try:
        parsed = dbtcmd.parse(body.text)
    except dbtcmd.CommandError as exc:
        raise _bad_request(exc) from exc
    run = await start_run(project_id, RunIn(**parsed, refresh_catalog=body.refresh_catalog))
    return {**run, "command": parsed["command"]}


@app.get("/api/projects/{project_id}/runs")
def list_runs(project_id: int, limit: int = 100, scope: str = "all") -> list[dict[str, Any]]:
    """scope: all, mine (my workspace) or main (jobs and the shared checkout)."""
    project = _project(project_id)
    workspace = {"mine": project["workspace"], "main": workspaces.MAIN}.get(scope)
    if project.get("read_only"):
        workspace = project["workspace"]  # an environment shows its own runs
    return store.list_runs(project_id, limit, workspace=workspace)


@app.post("/api/projects/{project_id}/runs/import")
def import_run(project_id: int) -> dict[str, Any]:
    """Import the project's current target/run_results.json (e.g. from a run outside the app)."""
    project = _project(project_id)
    results = artifacts.run_results(project)
    if not results:
        raise HTTPException(404, "No run_results.json in the target folder")
    run_id = store.import_run(project_id, results, artifacts.resource_types(artifacts.manifest(project)))
    return {"id": run_id, "imported": run_id is not None}


@app.get("/api/runs/{run_id}")
def get_run(run_id: int) -> dict[str, Any]:
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    return {**run, "failure": failures.summarize(run)}


class RerunIn(BaseModel):
    only_failed: bool = True


@app.post("/api/projects/{project_id}/runs/{run_id}/rerun", status_code=201)
async def rerun(project_id: int, run_id: int, body: RerunIn | None = None) -> dict[str, int]:
    """Start the same command again, or only the models that failed or were skipped."""
    project = await _aproject(project_id)
    run = store.get_run(run_id)
    if not run or run["project_id"] != project_id:
        raise HTTPException(404, "Run not found")
    if run.get("source") == "job" or str(run.get("workspace") or "").startswith(("env:", "ci:")):
        raise HTTPException(400, "This run belongs to a job. Rerun it from the job's run page.")
    tokens = (run["command"] or "").split()
    command = tokens[1] if len(tokens) > 1 else ""
    if command not in failures.RERUNNABLE:
        raise HTTPException(400, f"Rerun is not supported for '{command}' runs")
    only_failed = body.only_failed if body else True
    info = failures.summarize(run)
    select = ""
    if only_failed:
        if not info or not info["retry_select"]:
            raise HTTPException(400, "There is nothing to retry: no failed or skipped models in this run")
        select = info["retry_select"]
    elif "--select" in tokens:
        i = tokens.index("--select") + 1
        sel: list[str] = []
        while i < len(tokens) and not tokens[i].startswith("--"):
            sel.append(tokens[i])
            i += 1
        select = " ".join(sel)
    target = tokens[tokens.index("--target") + 1] if "--target" in tokens and tokens.index("--target") + 1 < len(tokens) else None
    project, target = await asyncio.to_thread(_run_project, project_id, project, target, command)
    try:
        new_id = await runner.start(
            project, command, select=select, target=target,
            user=auth.current_user() if auth.current_user().get("id") else None,
            full_refresh="--full-refresh" in tokens and not only_failed,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"id": new_id}


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: int) -> dict[str, bool]:
    row = store.get_run_row(run_id)
    if not row:
        raise HTTPException(404, "Run not found")
    if row.get("job_run_id"):  # a step of a job: stopping it stops the job, so the job's rule applies
        jr = store.get_job_run_row(row["job_run_id"]) or {}
        _check_run_by_hand(row["project_id"], jr.get("environment_id"), "cancel")
    return {"cancelled": await runner.cancel(run_id)}


@app.get("/api/runs/{run_id}/stream")
async def stream_run(run_id: int) -> StreamingResponse:
    if not store.get_run(run_id):
        raise HTTPException(404, "Run not found")

    async def events():
        async for chunk in runner.follow(run_id):
            yield f"data: {json.dumps(chunk)}\n\n"
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---- observability -------------------------------------------------------------

@app.get("/api/projects/{project_id}/observability")
def observability(project_id: int, days: int = 30) -> dict[str, Any]:
    project = _project(project_id)
    return store.project_stats(project_id, days, workspaces.run_scopes(project))


@app.get("/api/projects/{project_id}/observability/elementary")
def observability_elementary(project_id: int, days: int = 30) -> dict[str, Any]:
    return elementary.overview(_project(project_id), days)


@app.post("/api/projects/{project_id}/observability/elementary/setup", status_code=202)
async def elementary_setup(project_id: int, request: Request) -> dict[str, Any]:
    """One click: add Elementary to packages.yml and dbt_project.yml, then run deps, the Elementary models and a build."""
    user = auth.current_user() if auth.current_user().get("id") else None
    try:
        out = await elementary.start_setup(await _aproject(project_id), user)
    except ValueError as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = "set up Elementary: " + (", ".join(out["changed"]) or "files already configured")
    return out


@app.get("/api/projects/{project_id}/observability/elementary/test")
def elementary_test(project_id: int, uid: str) -> list[dict[str, Any]]:
    project = _project(project_id)
    return elementary.test_history(project, uid, samples=governance.can_see_sensitive(_user_or_none(), project))


# ---- data profiling and data quality -------------------------------------------------

class ProfileRunIn(BaseModel):
    uids: list[str] | None = None
    all: bool = False
    sample_rows: int | None = None
    max_columns: int | None = None
    full: bool = False  # every row again, even where only new rows would be read


class ProfileSettingsIn(BaseModel):
    enabled: bool | None = None
    schedule: str | None = None
    sample_rows: int | None = None
    max_columns: int | None = None
    max_models: int | None = None
    include_views: bool | None = None
    include_sources: bool | None = None
    environment_id: int | None = None
    incremental: bool | None = None
    full_every_days: int | None = None
    watermarks: dict[str, str | None] | None = None  # node -> column, "" for always full, None for automatic
    all_tables: bool | None = None  # the schedule profiles every table, not only the picked ones
    tables: dict[str, dict[str, Any] | None] | None = None  # node -> {scheduled, schedule, sample_rows}; None forgets it


def _who() -> str | None:
    user = _user_or_none()
    return (user or {}).get("username")


def _mask_profile(project: dict[str, Any], profile: dict[str, Any] | None) -> dict[str, Any] | None:
    """Hide the values a profile holds (min, max, top values) for sensitive columns from people who may not see
    them, and note columns whose names look sensitive but are not tagged yet."""
    if not profile:
        return profile
    try:
        uid = profile.get("unique_id")
        hide = set() if governance.can_see_sensitive(_user_or_none(), project) \
            else governance.masked_names(project, {uid} if uid else None)
    except Exception:  # noqa: BLE001 - when it cannot be told what is sensitive, hide every value
        hide = {c["name"].lower() for c in profile.get("columns") or []}
    for c in profile.get("columns") or []:
        guess = governance.classify_name(c["name"])
        if guess and not c.get("pii_guess"):
            c["pii_guess"] = guess[0]
        if c["name"].lower() in hide:
            for k in ("min", "max", "top", "hist", "mean", "stddev"):
                c.pop(k, None)
            c["masked"] = True
    return profile


@app.get("/api/projects/{project_id}/profiling")
async def profiling_overview(project_id: int) -> dict[str, Any]:
    return await asyncio.to_thread(profiling.overview, await _aproject(project_id))


@app.get("/api/projects/{project_id}/profiling/node")
async def profiling_node(project_id: int, uid: str, all_environments: bool = False) -> dict[str, Any]:
    project = await _aproject(project_id)
    env = None if all_environments else (project.get("environment") or {}).get("name") or "Development"
    out = await asyncio.to_thread(profiling.history, project_id, uid, env)
    _mask_profile(project, out.get("latest"))
    return out


@app.post("/api/projects/{project_id}/profiling/run")
async def profiling_run(project_id: int, body: ProfileRunIn, request: Request) -> dict[str, Any]:
    """Profile one node now, or start a background run for several (poll /profiling)."""
    project = await _aproject(project_id)
    try:
        if body.uids and len(body.uids) == 1 and not body.all:
            profile = await asyncio.to_thread(profiling.profile_node, project, body.uids[0], body.sample_rows,
                                              body.max_columns, _who(), None, body.full)
            request.state.audit_detail = f"profiled {body.uids[0]} rows={profile['row_count']} ({profile['mode']})"
            return {"profile": _mask_profile(project, profile), "batch": None}
        uids = profiling.candidates(project, uids=None if body.all else body.uids or [])
        if not uids:
            raise profiling.ProfileError("There is nothing to profile. Build the project first.")
        request.state.audit_detail = f"profiling {len(uids)} nodes"
        return {"profile": None, "batch": profiling.start_batch(project, uids, _who(), body.full)}
    except profiling.ProfileError as exc:
        raise _bad_request(exc) from exc


@app.put("/api/projects/{project_id}/profiling/settings")
async def profiling_settings(project_id: int, body: ProfileSettingsIn) -> dict[str, Any]:
    """Settings of the environment being viewed: each environment has its own schedule."""
    project = await _aproject(project_id)
    try:
        return profiling.save_settings(project_id, body.model_dump(exclude_unset=True), profiling.env_of(project)["id"],
                                       (_user_or_none() or {}).get("id"))
    except profiling.ProfileError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/profiling/watermark")
async def profiling_watermark(project_id: int, uid: str) -> dict[str, Any]:
    """Which column tells new rows apart for a node, so only they are profiled."""
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(profiling.watermark_info, project, uid)
    except profiling.ProfileError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/dataquality/scores")
async def dq_scores(project_id: int) -> dict[str, Any]:
    project = await _aproject(project_id)
    return await asyncio.to_thread(dataquality.scores, project, _status(project), True)


@app.get("/api/projects/{project_id}/dataquality/tests")
def dq_tests(project_id: int) -> dict[str, Any]:
    """Every test with the result of its latest run, for the failure drill-down."""
    project = _project(project_id)
    m = artifacts.manifest(project)
    if not m:
        return {"built": False, "tests": []}
    status, out = _status(project), []
    names = {u: n.get("name") for u, n in (m.get("nodes") or {}).items()}
    for target, tests in dataquality._tests(m).items():
        for t in tests:
            res = status.get(t["unique_id"]) or {}
            out.append({**t, "model_unique_id": target, "model": names.get(target) or target.split(".")[-1],
                        "status": res.get("status"), "at": res.get("started_at"), "seconds": res.get("execution_time")})
    out.sort(key=lambda t: ({"fail": 0, "error": 0, "warn": 1}.get(t["status"] or "", 3), t["model"] or "", t["name"] or ""))
    return {"built": True, "tests": out, "packages": dataquality.packages(m)}


@app.get("/api/projects/{project_id}/dataquality/suggestions")
async def dq_suggestions(project_id: int, uid: str) -> dict[str, Any]:
    try:
        project = await _aproject(project_id)
        out = await asyncio.to_thread(dataquality.suggest, project, uid)
        try:  # values from a masked column must not leak through accepted_values
            if not governance.can_see_sensitive(_user_or_none(), project):
                hide = governance.masked_names(project, {uid})
                out["suggestions"] = [s for s in out["suggestions"]
                                      if not (s["test"] == "accepted_values" and (s["column"] or "").lower() in hide)]
        except Exception:  # noqa: BLE001 - it cannot be told what is sensitive
            out["suggestions"] = [s for s in out["suggestions"] if s["test"] != "accepted_values"]
        return out
    except dataquality.QualityError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/dataquality/monitors")
async def dq_monitors(project_id: int, uid: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(dataquality.monitors, await _aproject(project_id), uid)
    except dataquality.QualityError as exc:
        raise _bad_request(exc) from exc


class TestItem(BaseModel):
    test: str
    column: str | None = None
    args: dict[str, Any] = {}
    package: str | None = None


class AddTestsIn(BaseModel):
    uid: str
    items: list[TestItem]


@app.post("/api/projects/{project_id}/dataquality/tests")
def dq_add_tests(project_id: int, body: AddTestsIn, request: Request) -> dict[str, Any]:
    """Write suggested tests or Elementary monitors into the node's YAML in the caller's workspace."""
    try:
        out = dataquality.apply_tests(_project(project_id), body.uid, [i.model_dump() for i in body.items])
    except dataquality.QualityError as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"added {len(out['added'])} tests to {out['file']}"
    return out


class FailingRowsIn(BaseModel):
    test_uid: str
    limit: int = 50


@app.post("/api/projects/{project_id}/dataquality/failing-rows")
async def dq_failing_rows(project_id: int, body: FailingRowsIn, request: Request) -> dict[str, Any]:
    """The rows a test fails on, read-only. Audited, because the rows are real data."""
    project = await _aproject(project_id)
    try:
        out = await asyncio.to_thread(dataquality.failing_rows, project, body.test_uid, body.limit)
    except dataquality.QualityError as exc:
        request.state.audit_detail = f"failing rows of {body.test_uid} refused or failed: {str(exc)[:200]}"
        raise _bad_request(exc) from exc
    governance.apply_mask(project, _user_or_none(), out, out["sql"], _dialect(project))
    _audit_read(request, project, f"sql=failing rows of {body.test_uid}", out)
    return out


# ---- workspaces ----------------------------------------------------------------------

@app.get("/api/projects/{project_id}/workspace")
def workspace_info(project_id: int) -> dict[str, Any]:
    project = _project(project_id)
    main = _main_project(project_id)
    return {"workspace": project["workspace"], "enabled": workspaces.enabled(), "path": project["path"],
            "main_path": main["path"], "is_git": bool(git_ops.repo_root(main))}


@app.post("/api/projects/{project_id}/workspace/reset")
def workspace_reset(project_id: int) -> dict[str, Any]:
    """Throw away my workspace (uncommitted changes too) and start again from the main checkout."""
    project = _project(project_id)
    try:
        workspaces.reset(_main_project(project_id), project["workspace"])
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return workspace_info(project_id)


@app.get("/api/projects/{project_id}/workspaces")
def workspace_list(project_id: int) -> list[dict[str, Any]]:
    auth.require("admin")
    return workspaces.list_for(_main_project(project_id))


# ---- jobs (orchestration) -------------------------------------------------------------------

class StepIn(BaseModel):
    command: str
    pipeline: str = ""  # for command "dlt": the pipeline in the project's ingest/ folder
    select: str = ""
    exclude: str = ""
    full_refresh: bool = False
    vars: str = ""
    on_failure: str = "stop"  # "stop" (default) or "continue" with the next step
    parallel: bool = False  # dlt steps only: run together with the previous dlt step
    changed_only: bool = False  # dbt steps: only what changed since the environment's last good build


class JobIn(BaseModel):
    name: str
    description: str | None = None
    steps: list[StepIn]
    target: str | None = None
    environment_id: int | None = None
    environment_ids: list[int] = Field(default_factory=list)
    run_on_change: bool = False
    schedule: str | None = None
    timezone: str = "UTC"
    depends_on: list[int] = Field(default_factory=list)
    retries: int = 0
    retry_delay: int = 60
    timeout_minutes: int | None = None
    notify_url: str | None = None
    notify_on: str = "failure"
    enabled: bool = True
    pull_first: bool = True
    deps_first: bool = False
    profile_after: bool = False
    data_triggers: list[dict[str, str]] = Field(default_factory=list)
    min_gap_minutes: int = 5
    publish_mode: str = "direct"
    alert_channel_ids: list[int] = Field(default_factory=list)
    env_vars: list[EnvVarIn] = Field(default_factory=list)


class TriggerIn(BaseModel):
    wait_downstream: bool = False
    environment_id: int | None = None


def _job(job_id: int) -> dict[str, Any]:
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return job


def _job_fields(body: JobIn, project_id: int, job_id: int | None = None) -> dict[str, Any]:
    data = body.model_dump()
    data["steps"] = [s for s in data["steps"]]
    try:
        return jobs.validate(data, job_id, project_id)
    except (jobs.JobError, ValueError) as exc:
        raise _bad_request(exc) from exc


def _job_run_out(jr: dict[str, Any] | None) -> dict[str, Any]:
    if not jr:
        raise HTTPException(404, "Job run not found")
    return {**jr, "url": f"/p/{jr['project_id']}/jobs/runs/{jr['id']}"}


@app.get("/api/projects/{project_id}/jobs")
def list_jobs(project_id: int) -> list[dict[str, Any]]:
    project = _main_project(project_id)
    last = store.last_job_runs(project_id)
    user = auth.current_user()
    return [{**jobs.describe(j, last.get(j["id"])), "my_role": access.project_role(user, project, j.get("environment_id"))}
            for j in _locked_jobs(project_id, store.list_jobs(project_id))]


def _locked_jobs(project_id: int, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """On an install locked to one environment, only the jobs that run there."""
    lock = config.locked_environment()
    if not lock:
        return rows
    all_envs = store.list_environments(project_id)
    mine = {e["id"] for e in all_envs if environments.in_lock(e, lock, all_envs)}
    def runs_here(j: dict[str, Any]) -> bool:
        ids = set(j.get("environment_ids") or ([j["environment_id"]] if j.get("environment_id") else []))
        return bool(ids & mine) or (not ids and lock == "development")  # no environment: the shared checkout
    return [j for j in rows if runs_here(j)]


def _check_job_write(project_id: int, env_id: int | None, deleting: dict[str, Any] | None = None) -> None:
    """Who may create, change or delete a job in an environment: developers in the development
    environment, admins of the environment (or project) anywhere else, including jobs with no
    environment, which run on the shared checkout."""
    user = auth.current_user()
    env = store.get_environment(env_id) if env_id is not None else None
    role = access.project_role(user, project_id, env_id)
    if jobfiles.locked(env) and not (deleting and deleting.get("source") != jobfiles.REPO):  # a paused or hand-made job may be cleaned up
        raise HTTPException(409, f"Jobs in {env['name']} are files in the repo ({jobfiles.folder(env)}/), so changes are reviewed on "
                                 "the pull request. Build the job in Development, use Save as file, and merge it here.")
    if env and env["kind"] == "development":
        if not access.has(role, "developer"):
            raise HTTPException(403, f"You need the developer role in {env['name']} to schedule jobs there")
    elif not access.has(role, "admin"):
        where = f"in {env['name']} " if env else ""
        raise HTTPException(403, f"You need the admin role {where}to create or change jobs there; "
                                 "developers can schedule jobs in the development environment")


@app.post("/api/projects/{project_id}/jobs", status_code=201)
def create_job(project_id: int, body: JobIn) -> dict[str, Any]:
    _main_project(project_id)
    fields = _job_fields(body, project_id)
    for env_id in jobs.envs_of(fields):
        _check_job_write(project_id, env_id)
    return jobs.describe(store.create_job(project_id, auth.current_user().get("username"), **fields))


@app.post("/api/projects/{project_id}/jobs/propose")
def propose_job(project_id: int, body: JobIn, job_id: int | None = None) -> dict[str, Any]:
    """Save a Staging or Production job: it is a file, so this opens a pull request that adds or changes it."""
    project = _main_project(project_id)
    env_id = (body.environment_ids or [body.environment_id])[0] if (body.environment_ids or body.environment_id) else None
    env = store.get_environment(env_id) if env_id else None
    if not env or env["project_id"] != project_id or not jobfiles.locked(env):
        raise HTTPException(400, "Only jobs of Staging and Production are proposed as pull requests; Development jobs save directly")
    if not access.has(access.project_role(auth.current_user(), project_id, env["id"]), "developer"):
        raise HTTPException(403, f"You need the developer role in {env['name']} to propose a job there")
    existing = _job(job_id) if job_id else None
    if existing and existing["project_id"] != project_id:
        raise HTTPException(404, "Job not found")
    try:
        return jobfiles.propose(project, env, body.model_dump(), existing)
    except (jobfiles.JobFileError, git_ops.GitError) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/jobs")
def all_jobs() -> list[dict[str, Any]]:
    """Every job in every project, for the cross-project DAG of jobs."""
    user = auth.current_user()
    names = {p["id"]: p["name"] for p in store.list_projects() if access.can_see(user, p)}
    return [{**jobs.describe(j), "project_name": names[j["project_id"]]} for j in store.list_jobs()
            if j["project_id"] in names]


@app.get("/api/jobs/{job_id}")
def get_job(job_id: int) -> dict[str, Any]:
    job = _job(job_id)
    runs = store.list_job_runs(job_id=job_id, limit=50)
    return {**jobs.describe(job, runs[0] if runs else None), "runs": runs,
            "my_role": access.project_role(auth.current_user(), job["project_id"], job.get("environment_id"))}


@app.get("/api/jobs/{job_id}/lineage")
async def job_lineage(job_id: int, job_run_id: int | None = None, environment_id: int | None = None) -> dict[str, Any]:
    """The models a job's dbt steps cover, as a graph. With a run, how each model did in it."""
    job = _job(job_id)
    jr = None
    if job_run_id is not None:
        jr = store.get_job_run(job_run_id)
        if not jr or jr["job_id"] != job_id:
            raise HTTPException(404, "Job run not found")
    env_id = (jr or {}).get("environment_id") or environment_id or job.get("environment_id")
    env = store.get_environment(env_id) if env_id else None
    project = await asyncio.to_thread(joblineage.view_for, job, env)
    if not project:
        return {"ready": False, "message": "This environment has no checkout yet. Run the job once, then the graph can show what it covers."}
    try:
        plan = await joblineage.resolve(job, project, env)
    except joblineage.PlanError as exc:
        return {"ready": False, "message": str(exc)}
    if not plan:
        return {"ready": False, "message": "This job has no dbt steps that run models (only dlt loads or maintenance commands)."}
    return await asyncio.to_thread(joblineage.build, job, project, plan, jr)


@app.put("/api/jobs/{job_id}")
def update_job(job_id: int, body: JobIn) -> dict[str, Any]:
    job = _job(job_id)
    if job.get("kind") == "deploy":
        raise HTTPException(400, "This is an environment's built-in deploy; change it on the Deploy page")
    fields = _job_fields(body, job["project_id"], job_id)
    for env_id in {*jobs.envs_of(job), *jobs.envs_of(fields)}:  # the job as it is now, and where it will run
        _check_job_write(job["project_id"], env_id)
    return jobs.describe(store.update_job(job_id, **fields))  # type: ignore[arg-type]


@app.post("/api/jobs/{job_id}/save-as-file")
def save_job_as_file(job_id: int) -> dict[str, str]:
    """Write the job as .eltmo/jobs/<name>.yml into the user's own workspace, to commit and send up
    for review like any other change."""
    job = _job(job_id)
    if not access.has(access.project_role(auth.current_user(), job["project_id"], None), "developer"):
        raise HTTPException(403, "You need the developer role to save a job as a file")
    return jobfiles.save_to_workspace(_main_project(job["project_id"]), auth.current_user(), job)


@app.post("/api/projects/{project_id}/environments/{env_id}/jobs/sync")
async def sync_env_jobs(project_id: int, env_id: int) -> dict[str, Any]:
    """Read the jobs from the files on an environment's branch now, instead of waiting for the next look."""
    project = _main_project(project_id)
    env = store.get_environment(env_id)
    if not env or env["project_id"] != project_id or not jobfiles.locked(env):
        raise HTTPException(400, "Only staging and production jobs come from files")
    if not access.has(access.project_role(auth.current_user(), project_id, env_id), "admin"):
        raise HTTPException(403, "Only an admin of this environment can sync its jobs")
    try:
        return await asyncio.to_thread(jobfiles.sync_env, project, env)
    except jobfiles.JobFileError as exc:
        raise HTTPException(409, str(exc)) from exc


class JobEnabledIn(BaseModel):
    enabled: bool


@app.post("/api/jobs/{job_id}/enabled")
def set_job_enabled(job_id: int, body: JobEnabledIn) -> dict[str, Any]:
    """Pause or resume a job. In an environment whose jobs are files, only a job that no file defines (one made by
    hand before jobs became files, or whose file was removed) may be paused here; a file's job changes through its file."""
    job = _job(job_id)
    if job.get("kind") == "deploy":
        raise HTTPException(400, "This is an environment's built-in deploy; change it on the Deploy page")
    for env_id in jobs.envs_of(job):
        _check_job_write(job["project_id"], env_id, deleting=job)  # the same rule as deleting a job that no file defines
    # a paused job has no next run; resuming starts from the next scheduled time, not a missed one
    nxt = jobs.next_run(job["schedule"], job.get("timezone") or "UTC") if body.enabled and job.get("schedule") else None
    return jobs.describe(store.update_job(job_id, enabled=body.enabled, next_run_at=nxt))  # type: ignore[arg-type]


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: int) -> None:
    job = _job(job_id)
    if job.get("kind") == "deploy":
        raise HTTPException(400, "This is an environment's built-in deploy; it goes away with the environment")
    for env_id in jobs.envs_of(job):
        _check_job_write(job["project_id"], env_id, deleting=job)
    dependents = [j["name"] for j in store.list_jobs() if job_id in j["depends_on"]]
    if dependents:
        raise HTTPException(400, "Other jobs depend on this one: " + ", ".join(dependents))
    store.delete_job(job_id)


def _check_run_by_hand(project_id: int, env_id: int | None, what: str = "run") -> None:
    """By hand, developers may run (and rerun, and cancel) jobs in development and staging; production needs an admin there."""
    env = store.get_environment(env_id) if env_id is not None else None
    if env and env["kind"] == "production" and \
            not access.has(access.project_role(auth.current_user(), project_id, env_id), "admin"):
        raise HTTPException(403, f"Only an admin can {what} jobs in {env['name']} by hand")


@app.post("/api/jobs/{job_id}/propose-removal")
def propose_job_removal(job_id: int) -> dict[str, Any]:
    """Delete a job that a file defines: opens a pull request that removes its file."""
    job = _job(job_id)
    env = next((e for e in map(store.get_environment, filter(None, jobs.envs_of(job))) if e), None)
    if not env or not jobfiles.locked(env):
        raise HTTPException(400, "This job can be deleted directly")
    if not access.has(access.project_role(auth.current_user(), job["project_id"], env["id"]), "developer"):
        raise HTTPException(403, f"You need the developer role in {env['name']} to propose a change there")
    try:
        return jobfiles.propose_removal(_main_project(job["project_id"]), env, job)
    except (jobfiles.JobFileError, git_ops.GitError) as exc:
        raise _bad_request(exc) from exc


class JobAppSettingsIn(BaseModel):
    env_vars: list[EnvVarIn] = Field(default_factory=list)
    notify_url: str | None = None


@app.put("/api/jobs/{job_id}/app-settings")
def update_job_app_settings(job_id: int, body: JobAppSettingsIn) -> dict[str, Any]:
    """The parts of a job that are never in its file: its variables (secrets) and its alert webhook."""
    job = _job(job_id)
    if job.get("kind") == "deploy":
        raise HTTPException(400, "This is an environment's built-in deploy; change it on the Deploy page")
    for env_id in jobs.envs_of(job):
        env = store.get_environment(env_id) if env_id is not None else None
        need = "developer" if env and env["kind"] == "development" else "admin"
        if not access.has(access.project_role(auth.current_user(), job["project_id"], env_id), need):
            raise HTTPException(403, f"You need the {need} role in {env['name'] if env else 'this project'} to change a job's variables")
    url = (body.notify_url or "").strip() or None
    if url and not url.startswith("https://"):
        raise HTTPException(400, "The alert webhook must be an https:// URL")
    try:
        env_vars = varsets.clean_env_vars([v.model_dump() for v in body.env_vars], job.get("env_vars"))
    except varsets.VarsError as exc:
        raise _bad_request(exc) from exc
    return jobs.describe(store.update_job(job_id, env_vars=env_vars, notify_url=url))  # type: ignore[arg-type]


@app.post("/api/jobs/{job_id}/trigger", status_code=201)
async def trigger_job(job_id: int, request: Request, body: TriggerIn | None = None) -> dict[str, Any]:
    via = getattr(request.state, "via", "")
    job = _job(job_id)
    env_id = body.environment_id if body else None
    if env_id is not None and env_id not in jobs.envs_of(job):
        raise HTTPException(400, "This job does not run in that environment")
    for eid in ([env_id] if env_id is not None else jobs.envs_of(job)):
        _check_run_by_hand(job["project_id"], eid)
    jr = await jobs.trigger(job, "api" if via == "token" else "manual", auth.current_user().get("username"),
                            environment_id=env_id)
    return _job_run_out(jr)


@app.get("/api/projects/{project_id}/job-runs")
def list_job_runs(project_id: int, job_id: int | None = None, status: str | None = None,
                  limit: int = Query(100, le=500)) -> list[dict[str, Any]]:
    _main_project(project_id)
    rows = store.list_job_runs(project_id=project_id, job_id=job_id, status=status, limit=limit)
    if config.locked_environment():
        keep = {j["id"] for j in _locked_jobs(project_id, store.list_jobs(project_id))}
        rows = [r for r in rows if r.get("job_id") in keep]
    return rows


@app.get("/api/job-runs/{job_run_id}")
def get_job_run(job_run_id: int) -> dict[str, Any]:
    jr = _job_run_out(store.get_job_run(job_run_id))
    for step in jr.get("steps") or []:  # say what broke in each failed step
        if step.get("status") == "error":
            step["failure"] = failures.summarize(store.get_run(step["id"]) or {})
    return {**jr, **_approval_info(jr), "can_resume": jobs.can_resume(jr)}


@app.post("/api/job-runs/{job_run_id}/rerun", status_code=201)
async def rerun_job_run(job_run_id: int) -> dict[str, Any]:
    """Run the job again from the step that failed, retrying only its failed and skipped models."""
    jr = store.get_job_run(job_run_id)
    if not jr:
        raise HTTPException(404, "Job run not found")
    _check_run_by_hand(jr["project_id"], jr.get("environment_id"))
    new = await jobs.trigger(_job(jr["job_id"]), "resume", auth.current_user().get("username"), resume_from=job_run_id)
    return _job_run_out(new)


def _approval_info(jr: dict[str, Any]) -> dict[str, Any]:
    """The run's environment, plus sign-offs recorded before job runs stopped needing them."""
    env = store.get_environment(jr["environment_id"]) if jr.get("environment_id") else None
    return {"environment": environments.summary(env) if env else None, "approvals": store.list_approvals(jr["id"])}


@app.get("/api/projects/{project_id}/deployments")
def list_deployments(project_id: int, environment_id: int | None = None, changes_only: bool = False,
                     limit: int = Query(100, le=500)) -> list[dict[str, Any]]:
    project = _main_project(project_id)
    user = auth.current_user()
    visible = {e["id"] for e in store.list_environments(project_id)
               if access.has(access.project_role(user, project, e["id"]), "viewer")}
    rows = [d for d in store.list_deployments(project_id, environment_id, limit * (3 if changes_only else 1))
            if d["environment_id"] in visible]
    if changes_only:
        rows = [d for d in rows if d["commits"] or not d["previous_sha"]][:limit]
    return rows


# ---- release notes -----------------------------------------------------------------------------------------

class ReleaseIn(BaseModel):
    title: str
    notes: str


class BackfillIn(BaseModel):
    environment_id: int
    count: int = 10


def _visible_env_ids(project_id: int, project: dict[str, Any]) -> list[int]:
    user = auth.current_user()
    return [e["id"] for e in store.list_environments(project_id)
            if e["kind"] != "development" and access.has(access.project_role(user, project, e["id"]), "viewer")]


@app.get("/api/projects/{project_id}/releases")
def list_releases(project_id: int, environment_id: int | None = None, since: str | None = None, until: str | None = None,
                  limit: int = Query(100, le=500)) -> list[dict[str, Any]]:
    """Release notes of Staging and Production (the environments the caller may see), newest first."""
    project = _main_project(project_id)
    ids = _visible_env_ids(project_id, project)
    if environment_id is not None:
        ids = [i for i in ids if i == environment_id]
    envs = {e["id"]: e for e in store.list_environments(project_id)}
    rows = store.list_releases(project_id, ids, since, until, limit)
    undone = rollbacks.by_release(project_id)
    return [{**r, "rollback": undone.get(r["id"]), "environment": _env_label(envs[r["environment_id"]])}
            for r in rows if r["environment_id"] in envs]


def _env_label(env: dict[str, Any]) -> dict[str, Any]:
    return {"id": env["id"], "name": env["name"], "kind": env["kind"]}


@app.get("/api/projects/{project_id}/releases/changelog")
def releases_changelog(project_id: int, environment_id: int | None = None) -> Response:
    project = _main_project(project_id)
    ids = _visible_env_ids(project_id, project)
    if environment_id is not None:
        ids = [i for i in ids if i == environment_id]
    envs = {e["id"]: e["name"] for e in store.list_environments(project_id)}
    text = releases.changelog(project, store.list_releases(project_id, ids, limit=500), envs)
    return Response(text, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="changelog.md"'})


@app.post("/api/projects/{project_id}/releases/backfill")
def releases_backfill(project_id: int, body: BackfillIn) -> dict[str, Any]:
    """Write notes for an environment's recent history (it had no releases before this feature, or the app was off)."""
    project = _main_project(project_id)
    env = _environment(body.environment_id)
    if env["project_id"] != project_id or env["kind"] == "development":
        raise HTTPException(400, "Pick Staging or Production")
    _release_editor(project_id, env["id"])
    made = releases.backfill(project, env, body.count)
    return {"created": len(made)}


def _release_editor(project_id: int, env_id: int) -> None:
    """Writing about an environment's releases, or proposing to undo one, takes the developer role there."""
    if not access.has(access.project_role(auth.current_user(), project_id, env_id), "developer"):
        env = store.get_environment(env_id)
        raise HTTPException(403, f"You need the developer role in {env['name'] if env else 'that environment'} for this")


# ---- sprint releases

class SprintIn(BaseModel):
    name: str
    environment_id: int
    starts_on: str
    ends_on: str
    leave_out: list[str] = Field(default_factory=list)


class SprintEditIn(BaseModel):
    """Either new wording (name, notes), or `rewrite` to write the draft again, for the same or another period."""
    name: str | None = None
    notes: str | None = None
    rewrite: bool = False
    starts_on: str | None = None
    ends_on: str | None = None
    leave_out: list[str] | None = None


class ShareIn(BaseModel):
    channel_ids: list[int]


def _sprint_out(sprint: dict[str, Any]) -> dict[str, Any]:
    env = store.get_environment(sprint["environment_id"])
    return {**sprint, "environment": _env_label(env) if env else None, "missing": sprints.missing(sprint)}


def _sprint(project_id: int, sprint_id: int, edit: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _main_project(project_id)
    sprint = store.get_sprint(sprint_id)
    if not sprint or sprint["project_id"] != project_id or sprint["environment_id"] not in _visible_env_ids(project_id, project):
        raise HTTPException(404, "Sprint release not found")
    if edit:
        _release_editor(project_id, sprint["environment_id"])
    return project, sprint


def _sprint_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (sprints.SprintError, git_ops.GitError) as exc:
        raise _bad_request(exc) from exc


def _release_env(project_id: int, env_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _main_project(project_id)
    if env_id not in _visible_env_ids(project_id, project):
        raise HTTPException(404, "Environment not found")
    return project, _environment(env_id)


@app.get("/api/projects/{project_id}/releases/sprints")
def list_sprints(project_id: int) -> list[dict[str, Any]]:
    """The releases a team wrote for a sprint or another period, latest first."""
    ids = _visible_env_ids(project_id, _main_project(project_id))
    return [_sprint_out(s) for s in store.list_sprints(project_id) if s["environment_id"] in ids]


@app.get("/api/projects/{project_id}/releases/sprints/changes")
def sprint_changes(project_id: int, environment_id: int, starts_on: str, ends_on: str) -> dict[str, Any]:
    """What a sprint release of this period would hold, to pick from before it is made."""
    project, env = _release_env(project_id, environment_id)
    _sprint_call(sprints.check_period, starts_on, ends_on)
    data = _sprint_call(sprints.gather, project, env, starts_on, ends_on)
    return {"changes": data["changes"], "releases": len(data["release_ids"])}


@app.get("/api/projects/{project_id}/releases/waiting")
def releases_waiting(project_id: int, environment_id: int) -> dict[str, Any]:
    """What is in the environment below and has not reached this one, as of now."""
    project, env = _release_env(project_id, environment_id)
    return _sprint_call(sprints.waiting, project, env) or {"environment": None, "changes": []}


@app.post("/api/projects/{project_id}/releases/sprints", status_code=201)
def create_sprint(project_id: int, body: SprintIn) -> dict[str, Any]:
    project, env = _release_env(project_id, body.environment_id)
    _release_editor(project_id, env["id"])
    return _sprint_out(_sprint_call(sprints.create, project, body.name, env["id"], body.starts_on, body.ends_on, body.leave_out,
                                    (auth.current_user() or {}).get("username")))


@app.put("/api/projects/{project_id}/releases/sprints/{sprint_id}")
def edit_sprint(project_id: int, sprint_id: int, body: SprintEditIn) -> dict[str, Any]:
    project, sprint = _sprint(project_id, sprint_id, edit=True)
    if body.rewrite:
        return _sprint_out(_sprint_call(sprints.rewrite, project, sprint, name=body.name, starts_on=body.starts_on, ends_on=body.ends_on,
                                        leave_out=body.leave_out))
    name = _sprint_call(sprints._name, body.name if body.name is not None else sprint["name"])
    fields: dict[str, Any] = {"name": name}
    if body.notes is not None and body.notes != sprint["notes"]:  # a new name alone keeps the draft following new releases
        fields.update(notes=body.notes[:50000], edited=True, edited_by=(auth.current_user() or {}).get("username"))
    return _sprint_out(store.update_sprint(sprint_id, **fields) or sprint)


@app.delete("/api/projects/{project_id}/releases/sprints/{sprint_id}", status_code=204)
def delete_sprint(project_id: int, sprint_id: int) -> Response:
    _sprint(project_id, sprint_id, edit=True)
    store.delete_sprint(sprint_id)
    return Response(status_code=204)


@app.post("/api/projects/{project_id}/releases/sprints/{sprint_id}/share")
def share_sprint(project_id: int, sprint_id: int, body: ShareIn) -> dict[str, Any]:
    project, sprint = _sprint(project_id, sprint_id, edit=True)
    results = _sprint_call(sprints.share, project, sprint, body.channel_ids)
    return {"results": results}


@app.get("/api/projects/{project_id}/releases/sprints/{sprint_id}/notes.md")
def sprint_markdown(project_id: int, sprint_id: int) -> Response:
    project, sprint = _sprint(project_id, sprint_id)
    name = re.sub(r"[^a-z0-9]+", "-", sprint["name"].lower()).strip("-") or "release"
    return Response(sprints.markdown(project, sprint), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.md"'})


# ---- rolling a release back

class RollbackIn(BaseModel):
    scope: str = "only"  # only this release, or "since": this one and everything after it
    below: bool = True  # also undo it in the environments below that still have it
    reason: str = ""


def _project_release(project_id: int, release_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    rel = _release(release_id)
    if rel["project_id"] != project_id:
        raise HTTPException(404, "Release not found")
    return _main_project(project_id), rel


@app.get("/api/projects/{project_id}/releases/{release_id}/rollback")
def preview_rollback(project_id: int, release_id: int) -> dict[str, Any]:
    """What undoing a release would change, and what it leaves as it is."""
    project, rel = _project_release(project_id, release_id)
    return _git_call(rollbacks.preview, project, rel)


@app.post("/api/projects/{project_id}/releases/{release_id}/rollback", status_code=201)
def open_rollback(project_id: int, release_id: int, body: RollbackIn) -> dict[str, Any]:
    """Open the pull request that undoes a release. Nothing changes until it is merged."""
    project, rel = _project_release(project_id, release_id)
    _release_editor(project_id, rel["environment_id"])
    return _git_call(rollbacks.open_pull_requests, project, rel, body.scope, body.below, body.reason,
                     (auth.current_user() or {}).get("username"))


def _release(release_id: int) -> dict[str, Any]:
    rel = store.get_release(release_id)
    if not rel:
        raise HTTPException(404, "Release not found")
    project = _main_project(rel["project_id"])
    if rel["environment_id"] not in _visible_env_ids(rel["project_id"], project):
        raise HTTPException(404, "Release not found")
    return rel


@app.get("/api/releases/{release_id}")
def get_release(release_id: int) -> dict[str, Any]:
    return _release(release_id)


@app.put("/api/releases/{release_id}")
def edit_release(release_id: int, body: ReleaseIn) -> dict[str, Any]:
    rel = _release(release_id)
    _release_editor(rel["project_id"], rel["environment_id"])
    user = auth.current_user() or {}
    title = body.title.strip()
    if not title:
        raise HTTPException(400, "Give the release a title")
    return store.update_release(rel["id"], title=title[:200], notes=body.notes[:50000], edited=True,
                                edited_by=user.get("username")) or rel


@app.post("/api/releases/{release_id}/regenerate")
def regenerate_release(release_id: int) -> dict[str, Any]:
    rel = _release(release_id)
    _release_editor(rel["project_id"], rel["environment_id"])
    try:
        return releases.regenerate(_main_project(rel["project_id"]), rel, (auth.current_user() or {}).get("username"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/environments/{env_id}/history")
def environment_history(env_id: int) -> dict[str, Any]:
    """What an environment ran and shipped, and who changed its settings or access."""
    env = _environment(env_id)
    paths = [f"/api/environments/{env_id}", f"/api/projects/{env['project_id']}/grants",
             f"/api/projects/{env['project_id']}/access"]
    changes = [a for a in store.audit_for_paths(paths) if a["method"] in ("PUT", "POST", "DELETE")]
    return {"environment": environments.public(env),
            "deployments": store.list_deployments(env["project_id"], env_id, 200),
            "settings_changes": changes}


@app.post("/api/job-runs/{job_run_id}/cancel")
async def cancel_job_run(job_run_id: int) -> dict[str, bool]:
    jr = store.get_job_run_row(job_run_id)
    if not jr:
        raise HTTPException(404, "Job run not found")
    _check_run_by_hand(jr["project_id"], jr.get("environment_id"), "cancel")
    return {"cancelled": await jobs.cancel(job_run_id)}


@app.get("/api/projects/{project_id}/jobs/airflow")
def airflow_dags(project_id: int, style: str = "cosmos", job_id: int | None = None) -> PlainTextResponse:
    project = _main_project(project_id)
    try:
        source = airflow_export.export(project, style, job_id)
    except ValueError as exc:
        raise _bad_request(exc) from exc
    name = f"eltmo_{airflow_export._ident(project['name'])}_dags.py"
    return PlainTextResponse(source, headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---- environments -----------------------------------------------------------------

class EnvironmentIn(BaseModel):
    name: str
    kind: str = "production"
    branch: str | None = None
    target: str | None = None
    threads: int | None = None
    dbt_vars: str | None = None
    env_vars: list[EnvVarIn] = Field(default_factory=list)
    runner_pool: str | None = None
    merge_role: str | None = None
    develop_run: str | None = None


def _environment(env_id: int) -> dict[str, Any]:
    env = store.get_environment(env_id)
    if not env:
        raise HTTPException(404, "Environment not found")
    return env


@app.get("/api/projects/{project_id}/deploy")
def deploy_overview(project_id: int) -> dict[str, Any]:
    """Dev -> staging -> production: what is live in each, what waits, and the next step."""
    return deploys.overview(_main_project(project_id), auth.current_user())


class StartBranchIn(BaseModel):
    name: str


@app.post("/api/projects/{project_id}/deploy/start-branch")
def deploy_start_branch(project_id: int, body: StartBranchIn) -> dict[str, Any]:
    """A new branch for the caller's next change, started from what is in Staging now."""
    return _git_call(deploys.start_branch, _main_project(project_id), auth.current_user(), body.name)


@app.get("/api/projects/{project_id}/environments")
def list_environments(project_id: int) -> list[dict[str, Any]]:
    project = _main_project(project_id)
    user = auth.current_user()
    out = []
    lock = config.locked_environment()
    all_envs = store.list_environments(project_id)
    for e in all_envs:
        if lock and not environments.in_lock(e, lock, all_envs):
            continue
        role = access.project_role(user, project, e["id"])
        if role == "consumer":
            if access.consumer_sees(user, project, e):  # a consumer sees that it exists, nothing about how it is run
                out.append({**environments.summary(e), "project_id": project_id, "state_at": environments.public(e).get("state_at"),
                            "role": role})
        elif access.has(role, "viewer"):
            out.append({**environments.public(e), "role": role})
    return out


@app.post("/api/projects/{project_id}/environments", status_code=201)
def create_environment(project_id: int, body: EnvironmentIn) -> dict[str, Any]:
    project = _main_project(project_id)
    try:
        fields = environments.validate(project, body.model_dump())
    except (environments.EnvError, git_ops.GitError) as exc:
        raise _bad_request(exc) from exc
    between = [e["sort_order"] for e in store.list_environments(project_id) if e["kind"] not in ("development", "production")]
    return environments.public(store.create_environment(project_id, **fields, sort_order=max(between, default=0) + 1))  # last before Production


class EnvironmentOrderIn(BaseModel):
    ids: list[int]


@app.put("/api/projects/{project_id}/environments/order")
def order_environments(project_id: int, body: EnvironmentOrderIn) -> list[dict[str, Any]]:
    """Set the promotion order of the environments between Development and Production."""
    _main_project(project_id)
    between = [e for e in store.list_environments(project_id) if e["kind"] not in ("development", "production")]
    if sorted(body.ids) != sorted(e["id"] for e in between):
        raise HTTPException(400, "Send every environment between Development and Production, once each")
    for i, env_id in enumerate(body.ids, start=1):
        store.update_environment(env_id, sort_order=i)
    return [environments.public(e) for e in store.list_environments(project_id)]


@app.put("/api/environments/{env_id}")
def update_environment(env_id: int, body: EnvironmentIn) -> dict[str, Any]:
    env = _environment(env_id)
    project = _main_project(env["project_id"])
    try:
        fields = environments.validate(project, body.model_dump(), env_id)
    except (environments.EnvError, git_ops.GitError) as exc:
        raise _bad_request(exc) from exc
    if fields["branch"] != env.get("branch"):
        environments.remove_checkout(env)  # re-cloned on the new branch when next used
    return environments.public(store.update_environment(env_id, **fields))  # type: ignore[arg-type]


class PackagesIn(BaseModel):
    packages: str = ""


@app.get("/api/environments/{env_id}/packages")
def get_environment_packages(env_id: int) -> dict[str, Any]:
    _environment(env_id)
    return {"packages": environments.packages(env_id)}


@app.put("/api/environments/{env_id}/packages")
def put_environment_packages(env_id: int, body: PackagesIn, request: Request) -> dict[str, Any]:
    _environment(env_id)
    try:
        cleaned = versions.save_packages(env_id, body.packages, (_user_or_none() or {}).get("username"))
    except environments.EnvError as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"set {len(cleaned.splitlines())} central Python package(s)"
    return {"packages": cleaned}


@app.post("/api/environments/{env_id}/packages/install", status_code=201)
async def install_environment_packages(env_id: int) -> dict[str, int]:
    env = _environment(env_id)
    project = await _amain_project(env["project_id"])
    user = _user_or_none()
    view = environments.dev_view(project, user) if env["kind"] == "development" else environments.deploy_view(project, env)
    try:
        return {"id": await ingest.install_packages(view, user)}
    except (ingest.IngestError, ValueError) as exc:
        raise _bad_request(exc) from exc


# ---- versions: dbt, dlt and packages (admins) ---------------------------------------------------

class PinIn(BaseModel):
    version: str | None = None


class RollbackIn(BaseModel):
    index: int


class DbtPackageIn(BaseModel):
    package: str
    version: str | None = None


def _who() -> str | None:
    return (_user_or_none() or {}).get("username")


@app.get("/api/upgrade")
async def get_upgrade(refresh: bool = False) -> dict[str, Any]:
    """This Eltmo's version, schema state, release notes, the latest release and the last upgrade backup."""
    return await asyncio.to_thread(upgrade.overview, refresh)


class UpgradeIn(BaseModel):
    version: str
    accept_breaking: bool = False


@app.post("/api/upgrade/start", status_code=202)
async def start_upgrade(body: UpgradeIn, request: Request) -> dict[str, Any]:
    """Ask the updater on the server to install a release (see upgrading.py)."""
    try:
        rid = await asyncio.to_thread(upgrading.request, body.version, _who(), body.accept_breaking)
    except upgrading.UpgradeError as exc:
        raise HTTPException(409, str(exc)) from exc
    request.state.audit_detail = f"asked for an upgrade from {version.VERSION} to {body.version}"
    return {"id": rid}


@app.post("/api/upgrade/cancel", status_code=202)
async def cancel_upgrade(request: Request) -> dict[str, Any]:
    """Call off an upgrade that is still building or waiting for runs."""
    try:
        await asyncio.to_thread(upgrading.cancel)
    except upgrading.UpgradeError as exc:
        raise HTTPException(409, str(exc)) from exc
    request.state.audit_detail = "cancelled the upgrade"
    return {"ok": True}


@app.post("/api/upgrade/check", status_code=202)
async def check_for_release() -> dict[str, Any]:
    """Have the updater look for a newer release now."""
    try:
        await asyncio.to_thread(upgrading.check_again)
    except upgrading.UpgradeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@app.get("/api/versions")
async def get_versions() -> dict[str, Any]:
    """Installed and latest dbt/dlt versions, and every environment's pinned Python packages."""
    def build() -> dict[str, Any]:
        t = versions.tools()
        envs = []
        for project in store.list_projects():
            for env in store.list_environments(project["id"]):
                envs.append(versions.env_overview(env, project["name"], _user_or_none()))
        return {"tools": t, "environments": envs, "latest_known": any(x["latest"] for x in t)}
    return await asyncio.to_thread(build)


@app.put("/api/versions/environments/{env_id}/pin/{name}")
def pin_environment_package(env_id: int, name: str, body: PinIn, request: Request) -> dict[str, Any]:
    env = _environment(env_id)
    try:
        versions.set_pin(env_id, name, (body.version or "").strip() or None, _who())
    except (versions.VersionError, environments.EnvError) as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"{'pinned' if body.version else 'unpinned'} {name}{'==' + body.version if body.version else ''} in {env['name']}"
    return versions.env_overview(env, store.get_project(env["project_id"])["name"])  # type: ignore[index]


class PinFileIn(BaseModel):
    text: str = ""


@app.put("/api/versions/environments/{env_id}/pin-file")
async def put_pin_file(env_id: int, body: PinFileIn, request: Request) -> dict[str, Any]:
    env = _environment(env_id)
    try:
        cleaned = await asyncio.to_thread(versions.set_pin_file, env, body.text, _user_or_none())
    except (versions.VersionError, dbtver.PinError) as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"set version pins in {env['name']}: {', '.join(cleaned.split()) or 'none'}"
    return {"file": cleaned}


@app.post("/api/versions/environments/{env_id}/rollback")
def rollback_environment_packages(env_id: int, body: RollbackIn, request: Request) -> dict[str, Any]:
    env = _environment(env_id)
    try:
        versions.rollback(env_id, body.index, _who())
    except (versions.VersionError, environments.EnvError) as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"rolled back the Python packages of {env['name']}"
    return versions.env_overview(env, store.get_project(env["project_id"])["name"])  # type: ignore[index]


@app.get("/api/versions/projects/{project_id}/dbt-packages")
async def get_dbt_package_versions(project_id: int) -> dict[str, Any]:
    project = await _amain_project(project_id)
    return {"packages": await asyncio.to_thread(versions.dbt_packages, project)}


@app.post("/api/versions/projects/{project_id}/dbt-packages")
async def upgrade_dbt_package(project_id: int, body: DbtPackageIn, request: Request) -> dict[str, Any]:
    project = await _amain_project(project_id)
    try:
        await asyncio.to_thread(versions.upgrade_dbt_package, project, body.package, body.version)
    except (versions.VersionError, packages.PackageError) as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"moved dbt package {body.package} to {body.version or 'latest'} in {project['name']}"
    return {"packages": await asyncio.to_thread(versions.dbt_packages, project)}


@app.get("/api/versions/environments/{env_id}/dbt-packages")
async def get_env_dbt_package_versions(env_id: int) -> dict[str, Any]:
    """The dbt Hub packages of the environment's own branch (packages.yml there), installed vs latest."""
    env = _environment(env_id)
    view = await asyncio.to_thread(versions._env_view, env, _user_or_none())  # noqa: SLF001
    if not view:
        return {"packages": [], "checkout": False}
    return {"packages": await asyncio.to_thread(versions.dbt_packages, view), "checkout": True}


@app.post("/api/versions/environments/{env_id}/dbt-packages")
async def upgrade_env_dbt_package(env_id: int, body: DbtPackageIn, request: Request) -> dict[str, Any]:
    """Move one Hub package in packages.yml. Development only: other environments get it by merging."""
    env = _environment(env_id)
    if env["kind"] != "development":
        raise _bad_request("Packages are changed in Development and reach this environment when its branch is merged.")
    project = store.get_project(env["project_id"])
    view = environments.dev_view(project, _user_or_none())  # type: ignore[arg-type]
    try:
        await asyncio.to_thread(versions.upgrade_dbt_package, view, body.package, body.version)
    except (versions.VersionError, packages.PackageError) as exc:
        raise _bad_request(exc) from exc
    request.state.audit_detail = f"moved dbt package {body.package} to {body.version or 'latest'} in {env['name']}"
    return {"packages": await asyncio.to_thread(versions.dbt_packages, view), "checkout": True}


@app.post("/api/environments/{env_id}/refresh")
def refresh_environment(env_id: int) -> dict[str, Any]:
    """Pull the latest code of an environment's branch into its checkout (done when someone switches to it)."""
    env = _environment(env_id)
    if env["kind"] == "development":
        return {"state": "none"}
    project = _main_project(env["project_id"])
    return environments.pull_latest(environments.deploy_view(project, env), env)


@app.delete("/api/environments/{env_id}", status_code=204)
def delete_environment(env_id: int) -> None:
    env = _environment(env_id)
    project_jobs = store.list_jobs(env["project_id"])
    here = [j for j in project_jobs if env_id in jobs.envs_of(j)]
    # jobs that files define go with the environment: the files stay on its branch
    from_files = {j["id"] for j in here if j.get("source") in (jobfiles.REPO, jobfiles.GONE) or j.get("kind") == "deploy"}
    used = [j["name"] for j in here if j["id"] not in from_files]
    if used:
        raise HTTPException(400, "Jobs run in this environment, delete them first: " + ", ".join(used))
    outside = [j["name"] for j in project_jobs if j["id"] not in from_files and from_files & set(j["depends_on"])]
    if outside:
        raise HTTPException(400, "Jobs in other environments run after jobs of this one: " + ", ".join(outside))
    if any(jobs.is_active(j["id"]) for j in here):
        raise HTTPException(409, "A job is running in this environment. Wait for it, or cancel it first")
    for job_id in from_files:
        store.delete_job(job_id)
    environments.remove_checkout(env)
    store.delete_env_grants(env_id)
    store.delete_environment(env_id)


class CredentialsIn(BaseModel):
    user: str | None = None
    password: str | None = None
    schema_: str | None = Field(None, alias="schema")


@app.get("/api/projects/{project_id}/dev-credentials")
def get_dev_credentials(project_id: int) -> dict[str, Any]:
    user = auth.current_user()
    if not user.get("id"):
        raise HTTPException(400, "Sign-in is off, so everyone shares the project's connection")
    return environments.credentials_public(_main_project(project_id), user)


@app.put("/api/projects/{project_id}/dev-credentials")
def put_dev_credentials(project_id: int, body: CredentialsIn) -> dict[str, Any]:
    user = auth.current_user()
    if not user.get("id"):
        raise HTTPException(400, "Sign-in is off, so everyone shares the project's connection")
    project = _main_project(project_id)
    try:
        environments.set_credentials(project, user, body.model_dump(by_alias=True))
    except environments.EnvError as exc:
        raise _bad_request(exc) from exc
    return environments.credentials_public(project, user)


class PersonalVarsIn(BaseModel):
    dbt_vars: str | None = None
    env_vars: list[EnvVarIn] = Field(default_factory=list)


@app.get("/api/projects/{project_id}/my-vars")
def get_my_vars(project_id: int) -> dict[str, Any]:
    user = auth.current_user()
    if not user.get("id"):
        raise HTTPException(400, "Sign-in is off, so there is one shared development environment; edit its vars instead")
    return environments.personal_vars_public(_main_project(project_id), user)


@app.put("/api/projects/{project_id}/my-vars")
def put_my_vars(project_id: int, body: PersonalVarsIn) -> dict[str, Any]:
    user = auth.current_user()
    if not user.get("id"):
        raise HTTPException(400, "Sign-in is off, so there is one shared development environment; edit its vars instead")
    project = _main_project(project_id)
    try:
        environments.set_personal_vars(project, user, body.dbt_vars, [v.model_dump() for v in body.env_vars])
    except environments.EnvError as exc:
        raise _bad_request(exc) from exc
    return environments.personal_vars_public(project, user)


def _credential_env(project_id: int, env_id: int) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    user = auth.current_user()
    if not user.get("id"):
        raise HTTPException(400, "Sign-in is off, so everyone shares the environment's connection")
    env = _environment(env_id)
    if env["project_id"] != project_id or env["kind"] == "development":
        raise HTTPException(404, "Environment not found")
    return _main_project(project_id), env, user


@app.get("/api/projects/{project_id}/env-credentials/{env_id}")
def get_env_credentials(project_id: int, env_id: int) -> dict[str, Any]:
    project, env, user = _credential_env(project_id, env_id)
    return environments.env_credentials_public(project, user, env)


@app.put("/api/projects/{project_id}/env-credentials/{env_id}")
def put_env_credentials(project_id: int, env_id: int, body: CredentialsIn) -> dict[str, Any]:
    project, env, user = _credential_env(project_id, env_id)
    try:
        environments.set_env_credentials(user, env, body.model_dump(by_alias=True))
    except environments.EnvError as exc:
        raise _bad_request(exc) from exc
    return environments.env_credentials_public(project, user, env)


@app.delete("/api/projects/{project_id}/env-credentials/{env_id}", status_code=204)
def delete_env_credentials(project_id: int, env_id: int) -> None:
    _, env, user = _credential_env(project_id, env_id)
    environments.set_env_credentials(user, env, None)


@app.delete("/api/projects/{project_id}/dev-credentials", status_code=204)
def delete_dev_credentials(project_id: int) -> None:
    user = auth.current_user()
    if user.get("id"):
        environments.set_credentials(_main_project(project_id), user, None)


# ---- CI for pull requests, impact analysis ------------------------------------------------

class CISettingsIn(BaseModel):
    enabled: bool | None = None
    check_envs: list[int] | None = None
    compare_env_id: int | None = None
    target: str | None = None
    schema_prefix: str | None = None
    command: str | None = None
    select: str | None = None
    data_diff: bool | None = None
    diff_limit: int | None = None
    lint: bool | None = None
    lint_blocks: bool | None = None
    comment: bool | None = None
    status_check: bool | None = None
    merge_job_id: int | None = None
    drop_on_close: bool | None = None


class CIRunIn(BaseModel):
    branch: str | None = None
    pr_number: int | None = None


def _ci_run(ci_id: int) -> dict[str, Any]:
    ci_run = store.get_ci_run(ci_id)
    if not ci_run:
        raise HTTPException(404, "CI run not found")
    return ci_run


@app.get("/api/projects/{project_id}/ci")
def get_ci(project_id: int) -> dict[str, Any]:
    project = _main_project(project_id)
    conf = ci.settings(project_id)
    env = ci.compare_env(project_id, conf)
    repo = ci._github(project)
    return {
        "settings": conf,
        "compare_env": environments.summary(env) if env else None,
        "has_state": bool(env and (environments.state_dir(env) / "manifest.json").exists()),
        "github": {"owner": repo[0], "repo": repo[1]} if repo else None,
        "has_token": git_ops.has_git_access(repo),
        "webhook": {"url": f"{config.public_url()}/api/github/webhook", "secret_set": bool(ci.webhook_secret())},
        "runs": [ci.public(r) for r in store.list_ci_runs(project_id, limit=50)],
    }


@app.get("/api/projects/{project_id}/ci/pulls")
def get_ci_pulls(project_id: int) -> dict[str, Any]:
    """The newest CI result of each pull request (a pull request is checked once its commit has a run)."""
    _project(project_id)
    conf = ci.settings(project_id)
    return {"enabled": conf["enabled"], "pulls": {
        str(n): {"id": r["id"], "status": r["status"], "head_sha": r["head_sha"], "summary": ci._summary_line(r)}
        for n, r in ci.latest_by_pr(project_id).items()}}


@app.put("/api/projects/{project_id}/ci/settings")
def put_ci_settings(project_id: int, body: CISettingsIn) -> dict[str, Any]:
    project = _main_project(project_id)
    try:
        return ci.save_settings(project, body.model_dump(exclude_unset=True))
    except (ci.CIError, ValueError) as exc:
        raise _bad_request(exc) from exc


@app.post("/api/ci/webhook-secret")
def post_webhook_secret() -> dict[str, Any]:
    return {"secret": ci.new_webhook_secret(), "url": f"{config.public_url()}/api/github/webhook"}


@app.post("/api/projects/{project_id}/ci/runs")
async def post_ci_run(project_id: int, body: CIRunIn) -> dict[str, Any]:
    project = await _amain_project(project_id)
    title = None
    sha = base = author = None
    if body.pr_number:
        repo = ci._github(project)
        token = git_ops.api_token(repo)
        if repo and token:
            try:
                pr = await asyncio.to_thread(git_ops._github, token, "GET",
                                             f"/repos/{repo[0]}/{repo[1]}/pulls/{body.pr_number}")
                title, sha = pr.get("title"), (pr.get("head") or {}).get("sha")
                base, author = (pr.get("base") or {}).get("ref"), (pr.get("user") or {}).get("login")
            except git_ops.GitError:
                pass
    try:
        return await ci.trigger(project, pr_number=body.pr_number, branch=None if body.pr_number else body.branch,
                                sha=sha, title=title, base_ref=base, author=author,
                                trigger_name=f"manual:{auth.current_user().get('username') or 'local'}")
    except (ci.CIError, git_ops.GitError, ValueError) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/ci/runs/{ci_id}")
def get_ci_run(ci_id: int) -> dict[str, Any]:
    ci_run = _ci_run(ci_id)
    project = _main_project(ci_run["project_id"])
    runs = {r["id"]: r for r in store.list_runs(project["id"], limit=500) if r["id"] in ci_run["run_ids"]}
    return {**ci.public(ci_run), "runs": [runs[i] for i in ci_run["run_ids"] if i in runs],
            "markdown": ci.report_markdown(project, ci_run), "project_name": project["name"]}


@app.post("/api/ci/runs/{ci_id}/approve-breaking")
def approve_ci_breaking(ci_id: int) -> dict[str, Any]:
    """A project admin accepts the breaking changes in a CI run; the commit status turns green."""
    run = store.get_ci_run(ci_id)
    if not run:
        raise HTTPException(404, "CI run not found")
    try:
        return ci.approve_breaking(_main_project(run["project_id"]), ci_id, _user_or_none())
    except ci.CIError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/ci/runs/{ci_id}/cancel")
async def cancel_ci_run(ci_id: int) -> dict[str, Any]:
    _ci_run(ci_id)
    return {"cancelled": await ci.cancel(ci_id)}


@app.post("/api/ci/runs/{ci_id}/cleanup")
async def cleanup_ci_run(ci_id: int) -> dict[str, Any]:
    ci_run = _ci_run(ci_id)
    project = await _amain_project(ci_run["project_id"])
    key = ci.run_key(ci_run["pr_number"], None if ci_run["pr_number"] else ci_run["head_ref"])
    return {"dropped": await asyncio.to_thread(ci.cleanup, project, key)}


@app.post("/api/github/webhook")
async def github_webhook(request: Request) -> dict[str, Any]:
    body = await request.body()
    if not ci.verify_signature(body, request.headers.get("x-hub-signature-256")):
        raise HTTPException(401, "Bad or missing webhook signature")
    try:
        payload = json.loads(body or b"{}")
    except ValueError as exc:
        raise HTTPException(400, "The body is not JSON") from exc
    return await ci.handle_webhook(request.headers.get("x-github-event", ""), payload)


@app.post("/api/projects/{project_id}/impact")
async def post_impact(project_id: int) -> dict[str, Any]:
    """The impact of the caller's uncommitted and unmerged changes, against production."""
    project = await _aproject(project_id)
    state = project.get("_compare_state")
    if not project.get("read_only") and await asyncio.to_thread(packages.deps_stale, project):
        # parse needs the packages: install them first (missing, from another branch or changed in packages.yml)
        deps_id = await runner.start(project, "deps", user=project.get("_user"))
        if await runner.wait(deps_id, 600) != "success":
            raise HTTPException(400, f"Installing the dbt packages failed; see run #{deps_id}")
        await asyncio.to_thread(packages.mark_installed, project)
    try:
        run_id = await runner.start(project, "parse", user=project.get("_user"))
    except ValueError as exc:
        raise _bad_request(exc) from exc
    if await runner.wait(run_id, 600) != "success":
        raise HTTPException(400, f"dbt parse failed; see run #{run_id}")
    head = artifacts.manifest(project) or {}
    base = None
    if state:
        try:
            base = json.loads((Path(state) / "manifest.json").read_text())
        except (OSError, ValueError):
            base = None
    result = impact.analyze(base, head)
    try:
        found = await asyncio.to_thread(lambda: bi.affected(project, result, base, head, project_id)
                                        + reportlineage.affected(project, result, base, head))
        if found:
            bi.apply_to_impact(result, found)
    except Exception:  # noqa: BLE001 - dashboards and reports are an addition
        logging.getLogger("eltmo").exception("could not work out the impact on dashboards and reports")
    result["compared_with"] = project.get("compare_to")
    result["run_id"] = run_id
    return result


# ---- code quality, docs site, packages ------------------------------------------------------

class LintIn(BaseModel):
    path: str
    content: str | None = None
    rules: list[str] | None = None


class LintFixProjectIn(BaseModel):
    rules: list[str] | None = None
    files: list[str] | None = None


class LintConfigIn(BaseModel):
    text: str | None = None
    form: dict[str, Any] | None = None
    ignore: str | None = None


class PackagesIn(BaseModel):
    packages: list[dict[str, Any]]


@app.post("/api/projects/{project_id}/lint")
async def lint_file(project_id: int, body: LintIn) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(quality.lint_file, await _aproject(project_id), body.path, body.content)
    except (quality.LintError, OSError) as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/lint/fix")
async def lint_fix(project_id: int, body: LintIn) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(quality.fix_file, await _aproject(project_id), body.path, body.content, body.rules)
    except (quality.LintError, OSError) as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/lint/fix/project")
async def lint_fix_project(project_id: int, body: LintFixProjectIn) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(quality.fix_project, await _aproject(project_id), body.rules, body.files)
    except (quality.LintError, OSError) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/lint/config")
async def lint_config(project_id: int) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(quality.get_config, await _aproject(project_id))
    except (quality.LintError, OSError) as exc:
        raise _bad_request(exc) from exc


@app.put("/api/projects/{project_id}/lint/config")
async def save_lint_config(project_id: int, body: LintConfigIn) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(quality.save_config, await _aproject(project_id), body.text, body.form, body.ignore)
    except (quality.LintError, OSError) as exc:
        raise _bad_request(exc) from exc


@app.delete("/api/projects/{project_id}/lint/config")
async def reset_lint_config(project_id: int) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(quality.reset_config, await _aproject(project_id))
    except (quality.LintError, OSError) as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/lint/project")
async def lint_project(project_id: int) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(quality.lint_project, await _aproject(project_id))
    except quality.LintError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/checks")
def project_checks(project_id: int) -> dict[str, Any]:
    return quality.checks(_project(project_id))


@app.get("/api/projects/{project_id}/packages")
def get_packages(project_id: int) -> dict[str, Any]:
    try:
        return packages.read(_project(project_id))
    except packages.PackageError as exc:
        raise _bad_request(exc) from exc


@app.put("/api/projects/{project_id}/packages")
def put_packages(project_id: int, body: PackagesIn) -> dict[str, Any]:
    try:
        return packages.write(_project(project_id), body.packages)
    except packages.PackageError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/packages/search")
async def search_packages(q: str = "") -> dict[str, Any]:
    return await asyncio.to_thread(packages.search, q)


# ---- semantic layer: metrics explorer -----------------------------------------------------------

class MetricQueryIn(BaseModel):
    metrics: list[str] = []
    group_by: list[str] = []
    grain: str | None = None
    filters: list[dict[str, Any]] = []
    start: str | None = None
    end: str | None = None
    order: list[str] = []
    limit: int = 500
    saved_query: str | None = None


class ExplorationIn(BaseModel):
    name: str
    spec: dict[str, Any]


class ExploreIn(BaseModel):
    spec: dict[str, Any]
    today: str | None = None  # the date where the person is, for "this month"


class ExploreReportIn(ExploreIn):
    chart: str = "table"
    title: str = ""
    report: str = ""  # an existing report, or else a new one called new_title
    new_title: str = ""
    into: list[int] = []  # the row, tab or section of the report it goes to
    path: list[int] = []  # the chart it replaces, and what tells that chart from others
    mark: str = ""


def _query_metrics(project: dict[str, Any], spec: dict[str, Any], request: Request | None = None) -> dict[str, Any]:
    result = metrics.query(project, spec)
    governance.apply_mask(project, _user_or_none(), result, result["sql"], _dialect(project))
    if request:
        asked = ", ".join(str(m) for m in spec.get("metrics") or [])
        by = ", ".join(str(g) for g in spec.get("group_by") or [])
        _audit_read(request, project, f"sql=metrics {asked}" + (f" by {by}" if by else ""), result)
    return result


@app.get("/api/projects/{project_id}/metrics")
def get_metrics(project_id: int) -> dict[str, Any]:
    project = _project(project_id)
    return {**metrics.catalog(project), "explorations": store.list_explorations(project_id)}


@app.post("/api/projects/{project_id}/metrics/query")
async def query_metrics(project_id: int, body: MetricQueryIn, request: Request) -> dict[str, Any]:
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(_query_metrics, project, body.model_dump(), request)
    except metrics.MetricError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/metrics/explore")
async def explore_catalog(project_id: int) -> dict[str, Any]:
    """The metrics and fields to drag, and what people saved."""
    project = await _aproject(project_id)
    saved = await asyncio.to_thread(store.list_explorations, project_id)
    ready = (await asyncio.to_thread(metrics.catalog, project))["saved_queries"]
    out = await asyncio.to_thread(explore.catalog, project, saved, ready)
    try:
        terms = await asyncio.to_thread(glossary.for_fields, project)
    except Exception:  # noqa: BLE001 - what the words mean is an addition
        logging.getLogger("eltmo").exception("could not read the glossary for the metrics of project %s", project_id)
        terms = {}
    return {**out, "terms": terms, "environment": _sql_environment(project),
            "reports": bool(reports.binary()) and (project.get("environment") or {}).get("kind") in (None, "development")}


@app.post("/api/projects/{project_id}/metrics/explore")
async def explore_metrics(project_id: int, body: ExploreIn, request: Request) -> dict[str, Any]:
    project = await _aproject(project_id)
    note = f"env={_sql_environment(project)} explore=" + json.dumps(body.spec)[:1000]
    try:
        out = await asyncio.to_thread(explore.query, project, _user_or_none(), body.spec, explore.safe_today(body.today))
    except (sqlquery.QueryError, metrics.MetricError) as exc:
        request.state.audit_detail = f"{note} | refused or failed: {str(exc)[:200]}"
        raise _bad_request(exc) from exc
    request.state.audit_detail = (f"{note} | rows={len(out['rows'])} ms={int(out['elapsed'] * 1000)}"
                                  + (f" masked={','.join(out['masked'])}" if out["masked"] else ""))
    return out


@app.get("/api/projects/{project_id}/metrics/values")
async def explore_values(project_id: int, field: str, request: Request, search: str = "") -> dict[str, Any]:
    project = await _aproject(project_id)
    try:
        out = await asyncio.to_thread(explore.values_of, project, _user_or_none(), field, search)
        _audit_read(request, project, f"sql=values of {field}", {"rows": out["values"]})
        return out
    except sqlquery.QueryError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/projects/{project_id}/metrics/explore/report", status_code=201)
async def explore_to_report(project_id: int, body: ExploreReportIn) -> dict[str, str]:
    return await _report_call(project_id, explore.add_to_report, body.spec, body.chart, body.title, body.report,
                              body.new_title, explore.safe_today(body.today), body.into, body.path, body.mark)


@app.get("/api/projects/{project_id}/reports/explore")
async def report_chart_to_explore(project_id: int, report: str, path: str, today: str = "") -> dict[str, Any]:
    """A chart of a report as something to change in Explore, when Explore can show everything it does."""
    project = await _aproject(project_id)
    if not (await asyncio.to_thread(reportaccess.View, project)).all:
        raise HTTPException(403, "Only developers can change reports")
    if not re.fullmatch(r"\d{1,4}(\.\d{1,4}){0,20}", path):
        raise HTTPException(400, "That block is not there any more")
    return await _report_call(project_id, explore.from_report, report, [int(p) for p in path.split(".")], explore.safe_today(today))


def _exploration(body: ExplorationIn) -> tuple[str, dict[str, Any]]:
    name = body.name.strip()
    if not name or len(name) > 80:
        raise HTTPException(400, "Give the exploration a name of up to 80 characters")
    try:
        return name, explore.upgrade(body.spec)
    except (sqlquery.QueryError, metrics.MetricError) as exc:
        raise _bad_request(exc) from exc


def _own_exploration(exp_id: int, verb: str) -> dict[str, Any]:
    exp = store.get_exploration(exp_id)
    if not exp:
        raise HTTPException(404, "Not found")
    user = auth.current_user()
    if exp["created_by"] != user.get("username") and not access.has(access.project_role(user, exp["project_id"]), "admin"):
        raise HTTPException(403, f"Only its author or an admin can {verb} it")
    return exp


@app.post("/api/projects/{project_id}/metrics/explorations", status_code=201)
def save_exploration(project_id: int, body: ExplorationIn) -> dict[str, Any]:
    _main_project(project_id)
    name, spec = _exploration(body)
    return store.create_exploration(project_id, name, spec, auth.current_user().get("username"))


@app.put("/api/metric-explorations/{exp_id}")
def update_exploration(exp_id: int, body: ExplorationIn) -> dict[str, Any]:
    _own_exploration(exp_id, "change")
    return store.update_exploration(exp_id, *_exploration(body))


@app.delete("/api/metric-explorations/{exp_id}", status_code=204)
def delete_exploration(exp_id: int) -> None:
    _own_exploration(exp_id, "delete")
    store.delete_exploration(exp_id)


# ---- semantic layer API for BI tools --------------------------------------------------------------

class SlQueryIn(MetricQueryIn):
    format: str = "json"
    compile_only: bool = False


class SlSqlIn(BaseModel):
    sql: str
    format: str = "json"
    compile_only: bool = False


def _sl_reply(project: dict[str, Any], spec: dict[str, Any], fmt: str, compile_only: bool,
              columns: list[str] | None = None, request: Request | None = None) -> Any:
    try:
        if fmt not in semantic_api.FORMATS:
            raise metrics.MetricError(f"format must be one of {', '.join(semantic_api.FORMATS)}")
        if compile_only:
            return {"sql": metrics.compile_sql(project, spec)}
        result = semantic_api.project_columns(_query_metrics(project, spec, request), columns)
        out = semantic_api.shape(result, fmt)
    except metrics.MetricError as exc:
        raise _bad_request(exc) from exc
    return PlainTextResponse(out, media_type="text/csv") if fmt == "csv" else out


@app.get("/api/projects/{project_id}/sl/metrics")
def sl_metrics(project_id: int) -> dict[str, Any]:
    cat = metrics.catalog(_project(project_id))
    return {"available": cat["available"], "grains": cat["grains"], "saved_queries": cat["saved_queries"],
            "metrics": [{k: m[k] for k in ("name", "label", "description", "type")}
                        | {"dimensions": [d["name"] for d in m["dimensions"]]} for m in cat["metrics"]]}


@app.get("/api/projects/{project_id}/sl/query")
async def sl_query_get(project_id: int, request: Request, metrics_: str = Query("", alias="metrics"), group_by: str = "",
                       grain: str | None = None, filter: list[str] = Query([]), start: str | None = None,
                       end: str | None = None, order: str = "", limit: int = 500, saved_query: str | None = None,
                       format: str = "json", compile: bool = False) -> Any:
    project = await _aproject(project_id)
    try:
        spec = semantic_api.spec_from_params(
            metrics_=metrics_, group_by=group_by, grain=grain, filters=filter, start=start, end=end,
            order=order, limit=limit, saved_query=saved_query)
    except metrics.MetricError as exc:
        raise _bad_request(exc) from exc
    return await asyncio.to_thread(_sl_reply, project, spec, format, compile, None, request)


@app.post("/api/projects/{project_id}/sl/query")
async def sl_query_post(project_id: int, body: SlQueryIn, request: Request) -> Any:
    project = await _aproject(project_id)
    spec = body.model_dump(exclude={"format", "compile_only"})
    return await asyncio.to_thread(_sl_reply, project, spec, body.format, body.compile_only, None, request)


@app.post("/api/projects/{project_id}/sl/sql")
async def sl_sql(project_id: int, body: SlSqlIn, request: Request) -> Any:
    project = await _aproject(project_id)
    try:
        spec = semantic_api.parse_sql(body.sql)
    except metrics.MetricError as exc:
        raise _bad_request(exc) from exc
    columns = spec.pop("columns")
    return await asyncio.to_thread(_sl_reply, project, spec, body.format, body.compile_only, columns, request)


@app.get("/api/projects/{project_id}/sl/dimension-values")
async def sl_dimension_values(project_id: int, request: Request, metric: str, dimension: str, limit: int = 200) -> dict[str, Any]:
    project = await _aproject(project_id)
    try:
        return await asyncio.to_thread(semantic_api.dimension_values, project, metric, dimension, limit,
                                       lambda p, s: _query_metrics(p, s, request))
    except metrics.MetricError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/projects/{project_id}/sl/connect")
def sl_connect(project_id: int, request: Request) -> dict[str, Any]:
    cat = metrics.catalog(_project(project_id))
    first = cat["metrics"][0] if cat["metrics"] else None
    example = None
    if first:
        cat_dim = next((d["name"] for d in first["dimensions"] if d["type"] != "time"), None)
        example = {"metric": first["name"], "dimension": cat_dim}
    return semantic_api.connect_info(str(request.base_url), project_id, example)


# ---- alerts and SLAs ---------------------------------------------------------------

class ChannelIn(BaseModel):
    name: str
    kind: str
    config: dict[str, Any] = Field(default_factory=dict)


class SlaIn(BaseModel):
    kind: str
    target: str
    environment_id: int | None = None
    max_age_minutes: int | None = None
    deadline: str | None = None
    timezone: str = "UTC"
    channel_ids: list[int] = Field(default_factory=list)
    enabled: bool = True


def _project_or_404(project_id: int) -> dict[str, Any]:
    project = store.get_project(project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    return project


@app.get("/api/projects/{project_id}/alerts")
def get_alerts(project_id: int) -> dict[str, Any]:
    project = _project(project_id)
    channels = {c["id"]: c for c in store.list_channels(project_id)}
    # SLAs and alerts belong to an environment; show the one being viewed (those with none apply to all)
    viewing = (project.get("environment") or {}).get("id") or access.dev_env_id(project_id)
    mine = lambda env_id: env_id is None or env_id == viewing  # noqa: E731
    slas = {s["id"]: s for s in store.list_slas(project_id) if mine(s.get("environment_id"))}
    job_env = {}
    def event_env(ev: dict[str, Any]) -> int | None:
        if ev.get("sla_id"):
            sla = store.get_sla(ev["sla_id"])
            return sla.get("environment_id") if sla else None
        if ev.get("job_run_id"):
            if ev["job_run_id"] not in job_env:
                jr = store.get_job_run_row(ev["job_run_id"])
                job_env[ev["job_run_id"]] = jr.get("environment_id") if jr else None
            return job_env[ev["job_run_id"]]
        return None
    events = [e for e in store.list_alert_events(project_id, 300) if mine(event_env(e))][:100]
    for ev in events:
        ev["channel"] = channels[ev["channel_id"]]["name"] if ev.get("channel_id") in channels else None
        ev["sla_target"] = slas[ev["sla_id"]]["target"] if ev.get("sla_id") in slas else None
    return {
        "channels": [alerts.public_channel(c) for c in channels.values()],
        "slas": [alerts.describe_sla(s) for s in slas.values()],
        "events": events,
        "kinds": list(alerts.KINDS), "event_types": alerts.EVENTS, "sla_kinds": list(alerts.SLA_KINDS),
        "email_ready": bool(config.env("ELTMO_SMTP_HOST")),
        "my_role": access.project_role(auth.current_user(), project_id, None),
    }


def _channel(channel_id: int) -> dict[str, Any]:
    ch = store.get_channel(channel_id)
    if not ch:
        raise HTTPException(404, "Alert channel not found")
    return ch


@app.post("/api/projects/{project_id}/alert-channels", status_code=201)
def create_channel(project_id: int, body: ChannelIn) -> dict[str, Any]:
    _project_or_404(project_id)
    if not body.name.strip():
        raise HTTPException(400, "Give the channel a name")
    try:
        cfg = alerts.validate_channel(body.kind, body.config, None)
    except (alerts.AlertError, secrets_store.SecretError) as exc:
        raise _bad_request(exc) from exc
    return alerts.public_channel(store.save_channel(project_id, None, body.name.strip(), body.kind, cfg))


@app.put("/api/alert-channels/{channel_id}")
def update_channel(channel_id: int, body: ChannelIn) -> dict[str, Any]:
    ch = _channel(channel_id)
    try:
        cfg = alerts.validate_channel(body.kind, body.config, ch["config"] if body.kind == ch["kind"] else None)
    except (alerts.AlertError, secrets_store.SecretError) as exc:
        raise _bad_request(exc) from exc
    return alerts.public_channel(store.save_channel(ch["project_id"], channel_id, body.name.strip() or ch["name"],
                                                    body.kind, cfg))


@app.delete("/api/alert-channels/{channel_id}", status_code=204)
def delete_channel(channel_id: int) -> None:
    _channel(channel_id)
    store.delete_channel(channel_id)


@app.post("/api/alert-channels/{channel_id}/test")
async def test_channel(channel_id: int) -> dict[str, Any]:
    ch = _channel(channel_id)
    try:
        await asyncio.to_thread(alerts.test_channel, ch)
    except (alerts.AlertError, secrets_store.SecretError) as exc:
        store.add_alert_event(project_id=ch["project_id"], channel_id=channel_id, kind="test", status="failed",
                              detail=str(exc)[:1000])
        return {"ok": False, "error": str(exc)}
    store.add_alert_event(project_id=ch["project_id"], channel_id=channel_id, kind="test", status="sent",
                          detail="Test alert sent")
    return {"ok": True}


def _sla(sla_id: int) -> dict[str, Any]:
    sla = store.get_sla(sla_id)
    if not sla:
        raise HTTPException(404, "SLA not found")
    return sla


@app.post("/api/projects/{project_id}/slas", status_code=201)
async def create_sla(project_id: int, body: SlaIn) -> dict[str, Any]:
    _project_or_404(project_id)
    try:
        fields = alerts.validate_sla(project_id, body.model_dump())
    except alerts.AlertError as exc:
        raise _bad_request(exc) from exc
    sla = store.save_sla(project_id, None, auth.current_user().get("username"), **fields)
    sla = await asyncio.to_thread(alerts.check, sla)
    return alerts.describe_sla(sla)


@app.put("/api/slas/{sla_id}")
async def update_sla(sla_id: int, body: SlaIn) -> dict[str, Any]:
    sla = _sla(sla_id)
    try:
        fields = alerts.validate_sla(sla["project_id"], body.model_dump())
    except alerts.AlertError as exc:
        raise _bad_request(exc) from exc
    sla = store.save_sla(sla["project_id"], sla_id, **fields)
    sla = await asyncio.to_thread(alerts.check, sla)
    return alerts.describe_sla(sla)


@app.delete("/api/slas/{sla_id}", status_code=204)
def delete_sla(sla_id: int) -> None:
    _sla(sla_id)
    store.delete_sla(sla_id)


@app.post("/api/slas/{sla_id}/check")
async def check_sla(sla_id: int) -> dict[str, Any]:
    sla = await asyncio.to_thread(alerts.check, _sla(sla_id))
    return alerts.describe_sla(sla)


# ---- frontend -------------------------------------------------------------------

_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _dist.exists():
    app.mount("/assets", compress.BuiltAssets(directory=_dist / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            raise HTTPException(404)
        candidate = (_dist / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(_dist):
            return FileResponse(candidate, headers={"Cache-Control": "no-cache"})
        # browsers must check the page on every load: cached heuristically, it kept the old app after a deploy
        return FileResponse(_dist / "index.html", headers={"Cache-Control": "no-cache"})
