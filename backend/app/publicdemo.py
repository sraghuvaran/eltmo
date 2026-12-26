"""A public demo: anyone may open this server, look around as a viewer and query sample data.

ELTMO_PUBLIC_DEMO=on turns a server into a demo and nothing else (docs/public-demo.md):

* It never touches a real install. The data folder is a scratch folder that is wiped and filled from a
  snapshot at every start, and every other setting is ignored: a database address, a password or a client
  secret that happens to be set on the server is not read and is dropped from the environment.
* There is no admin and no way to sign in. "Look around" gives each visitor an account of their own with the
  viewer role, which is deleted a few hours later.
* What a visitor may call is a list (READS, WRITES); everything else is refused, new routes included. Nothing on
  the list runs dbt, Python or git, writes a file or contacts another server.
* Queries are limited in time, memory and number, and expensive requests wait for each other.

The snapshot is made while the image is built: ``python -m app.publicdemo build`` runs the sample project through
the app a few times, so the demo opens with run history, test results and a failure that was fixed.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from starlette.routing import Match

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "examples" / "retail_demo"
EXTRAS = ROOT / "examples" / "public_demo"
MARKER = ".eltmo-public-demo"
VISITOR = "visitor"  # users.provider of a visitor's account

SESSION_HOURS = 4
MAX_VISITORS = 2000  # accounts kept at once; the oldest make room
VISITORS_PER_HOUR = 30  # new ones from one address: a class or an office shares one
REQUESTS_PER_MIN = 400  # per visitor; one page makes 10 to 20
QUERIES_PER_MIN = 20  # per visitor
QUERIES_AT_ONCE = 3  # on the whole server
QUERY_WAIT = 10  # seconds a query waits for a free place
MAX_BODY = 64_000

# The only settings a demo has. Any other ELTMO_ setting reads as not set, whatever the server's variables say.
SETTINGS = {
    "ELTMO_AUTH": "on", "ELTMO_PASSWORD_LOGIN": "false", "ELTMO_ALLOW_SIGNUP": "false", "ELTMO_SCHEDULER": "off",
    "ELTMO_BACKUP_SCHEDULE": "off", "ELTMO_UPDATE_CHECK": "false", "ELTMO_REPORTS": "off",
    "ELTMO_SESSION_HOURS": str(SESSION_HOURS), "ELTMO_SQL_TIMEOUT": "10", "ELTMO_SQL_MAX_ROWS": "1000",
    "ELTMO_ALLOW_SHARED_DATABASE": "on",
}
FROM_SERVER = {"ELTMO_PUBLIC_URL", "ELTMO_COMMIT", "ELTMO_CSP"}
# variables of the process that stay; the rest is removed at start, so not even a bug can show it
KEEP_ENV = re.compile(r"^(PATH|HOME|USER|LANG|LC_\w+|TZ|TMPDIR|PORT|HOSTNAME|PWD|VIRTUAL_ENV|PYTHON\w+|SSL_CERT_\w+|"
                      r"FORWARDED_ALLOW_IPS|DO_NOT_TRACK|DBT_SEND_ANONYMOUS_USAGE_STATS|RUNTIME__DLTHUB_TELEMETRY|"
                      r"(ELTMO|ELTMO_IMAGE)_(PUBLIC_\w+|COMMIT|CSP))$")

MAX_ANSWER = 2_000_000  # characters
QUERY_MEMORY = 400_000_000  # bytes a query's process may hold

# DuckDB's own limits, for every connection of the server: no spilling to disk, little memory, few threads
DUCKDB = {"memory_limit": "200MB", "threads": "2", "max_temp_directory_size": "0KB"}


def enabled() -> bool:
    return (os.environ.get("ELTMO_PUBLIC_DEMO") or "").strip().lower() in ("1", "on", "true", "yes")


def setting(name: str) -> tuple[bool, str | None]:
    """(whether the demo decides this setting, its value). Called by config.env for every setting."""
    if not name.startswith("ELTMO_") or name in FROM_SERVER:
        return False, None
    return True, SETTINGS.get(name)


def live_dir() -> Path:
    """The scratch data folder. The snapshot holds its path (dbt writes full paths), so building and
    running must agree on it."""
    return Path(os.environ.get("ELTMO_PUBLIC_DEMO_DIR") or "/tmp/eltmo-public-demo")


def snapshot_dir() -> Path:
    return Path(os.environ.get("ELTMO_PUBLIC_DEMO_SNAPSHOT") or ROOT / "demo-snapshot" / "data")


# ---- starting ----------------------------------------------------------------------------------------

class DemoError(RuntimeError):
    """The demo cannot start."""


def _empty_live() -> Path:
    live = live_dir()
    if live.exists():
        if any(live.iterdir()) and not (live / MARKER).is_file():
            raise DemoError(f"{live} holds files that are not a demo's. Point ELTMO_PUBLIC_DEMO_DIR at an empty folder")
        shutil.rmtree(live)
    live.mkdir(parents=True, mode=0o700)
    (live / MARKER).touch()
    return live


def prepare() -> None:
    """Before anything reads the data folder: drop the server's variables and lay out a fresh copy of the snapshot."""
    for name in [n for n in os.environ if not KEEP_ENV.match(n)]:
        del os.environ[name]
    snapshot = snapshot_dir()
    info = snapshot / MARKER
    if not info.is_file():
        raise DemoError(f"There is no demo in {snapshot}. Make it with: python -m app.publicdemo build")
    made = json.loads(info.read_text())
    if made["live_dir"] != str(live_dir()):
        raise DemoError(f"The demo in {snapshot} was made for {made['live_dir']}, not for {live_dir()}. Build it again")
    live = _empty_live()
    shutil.copytree(snapshot, live, dirs_exist_ok=True)
    # the snapshot was made with the image: move its history to now, so the last run is not weeks old
    since = datetime.fromisoformat(made["from"])
    until = datetime.fromisoformat(made["until"])
    by = datetime.now(timezone.utc) - until - timedelta(minutes=5)
    move_times(live, since, until, by)
    _plan_jobs(live)
    threading.Thread(target=_stay_recent, args=(live, since + by, until + by), daemon=True, name="demo-times").start()


def _plan_jobs(folder: Path) -> None:
    """When the jobs would run next. Nothing starts them (the scheduler is off), but the pages show the time."""
    from . import jobs

    conn = sqlite3.connect(folder / "studio.db", timeout=30)
    try:
        for job_id, schedule, tz in conn.execute("SELECT id, schedule, timezone FROM jobs WHERE enabled = 1").fetchall():
            conn.execute("UPDATE jobs SET next_run_at = ? WHERE id = ?", (jobs.next_run(schedule, tz or "UTC"), job_id))
        conn.commit()
    finally:
        conn.close()


def _stay_recent(folder: Path, since: datetime, until: datetime) -> None:
    """A demo that runs for weeks: once a day its history moves on by a day."""
    day = timedelta(days=1)
    while True:
        time.sleep(day.total_seconds())
        try:
            move_times(folder, since, until, day)
            _plan_jobs(folder)
            since, until = since + day, until + day
        except Exception as exc:  # noqa: BLE001 - older dates are no reason to stop a demo
            print(f"The demo's history could not be moved on: {exc}", file=sys.stderr, flush=True)


_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d")


def _moved(text: str, since: datetime, until: datetime, by: timedelta) -> str:
    def one(m: re.Match[str]) -> str:
        raw = m.group(0)
        try:
            at = datetime.fromisoformat(raw).replace(tzinfo=timezone.utc)
        except ValueError:
            return raw
        return (at + by).strftime(f"%Y-%m-%d{raw[10]}%H:%M:%S") if since <= at <= until else raw

    return _TIME.sub(one, text)


def move_times(folder: Path, since: datetime, until: datetime, by: timedelta) -> None:
    """Shift every moment between `since` and `until` that the app wrote down (its database, dbt's result files)."""
    conn = sqlite3.connect(folder / "studio.db", timeout=30)
    try:
        conn.create_function("moved", 1, lambda v: _moved(v, since, until, by) if isinstance(v, str) else v,
                             deterministic=True)
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        for table in tables:
            cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")') if "TEXT" in (r[2] or "").upper()]
            if cols:
                conn.execute(f'UPDATE "{table}" SET ' + ", ".join(f'"{c}" = moved("{c}")' for c in cols))
        conn.commit()
    finally:
        conn.close()
    for path in folder.rglob("*.json"):
        if path.parent.name == "target" or "state" in path.parts:
            text = path.read_text()
            fresh = path.with_name(path.name + ".new")  # swapped in, so a page never reads half a file
            fresh.write_text(_moved(text, since, until, by))
            fresh.replace(path)


# ---- what a visitor may do ---------------------------------------------------------------------------

_P = "/api/projects/{project_id}"
# Everything below these paths may be read, except REFUSED. tests/test_public_demo.py fails when a route is in
# neither, so whoever adds one decides.
READS = (
    "/api/health", "/api/ready", "/api/auth/me", "/api/projects", "/api/jobs", "/api/job-runs/{job_run_id}",
    "/api/runs/{run_id}", "/api/releases/{release_id}", "/api/environments/{env_id}/history",
    "/api/environments/{env_id}/packages", "/api/glossary/{term_id}/suggestions", "/api/onboarding", "/api/commands",
    "/api/test-library", "/api/upgrade", "/api/settings",
)
REFUSED = (
    # start another program, or contact another server
    _P + "/contracts/{name}/export", _P + "/lint", _P + "/checks", _P + "/ide/compare", _P + "/ide/py", _P + "/ide/node",
    _P + "/ingest", _P + "/ci", _P + "/git/pulls", _P + "/git/pr-options", _P + "/git/promote", _P + "/git/conflict",
    _P + "/git/compare", _P + "/git/workflow-template", _P + "/reports", _P + "/sl/query", _P + "/sl/dimension-values",
    _P + "/observability/elementary", _P + "/scaffold", _P + "/deploy", _P + "/releases", _P + "/impact",
    # about setting a project up, or about people
    _P + "/access", _P + "/connections/{target}", _P + "/profile", _P + "/limits", _P + "/ai-settings", _P + "/github-access",
    _P + "/dev-credentials", _P + "/env-credentials", _P + "/my-vars", _P + "/usage", _P + "/workspaces",
    _P + "/todo", _P + "/monitor/people",
)
WRITES = {
    ("POST", "/api/auth/demo"), ("POST", "/api/auth/logout"),
    ("POST", "/api/environments/{env_id}/refresh"),  # the sample has no remote, so this only says so
    ("POST", _P + "/sql/run"), ("POST", _P + "/metrics/explore"),
}
# these make the server work: they are counted per visitor and only a few run at once
QUERIES = {
    ("POST", _P + "/sql/run"), ("POST", _P + "/metrics/explore"),
    ("GET", _P + "/metrics/values"), ("GET", _P + "/catalog/preview"), ("GET", _P + "/lineage/column"),
    ("GET", _P + "/lineage/column-map"), ("GET", _P + "/lineage/model-columns"),
}


# pages of the menu that need something a visitor may not do
HIDDEN_PAGES = ("git", "develop", "ingest", "quality", "deploy", "releases", "ci", "reports", "dashboards", "alerts", "todo",
                "usage", "packages", "environments", "connections", "access", "settings")


def _under(route: str, paths: tuple[str, ...]) -> bool:
    return any(route == p or route.startswith(p + "/") for p in paths)


def may(method: str, route: str) -> bool:
    if method in ("GET", "HEAD", "OPTIONS"):
        return _under(route, READS) and not _under(route, REFUSED)
    return (method, route) in WRITES


_counts: dict[str, tuple[int, int]] = {}


def _count(key: str, window: int, most: int, say: str) -> None:
    """Refuse the caller's request number `most` + 1 within a window of `window` seconds. One server process, so memory will do."""
    now = int(time.time() // window)
    if len(_counts) > 20_000:
        _counts.clear()
    seen, n = _counts.get(key, (now, 0))
    n = n + 1 if seen == now else 1
    _counts[key] = (now, n)
    if n > most:
        raise HTTPException(429, say, headers={"Retry-After": str(min(window, 60))})


NOT_HERE = "This is a public demo, so that is switched off here. Everything works in a copy of your own."


def check(method: str, route: str, user: dict[str, Any] | None) -> None:
    """Called for every API request, before the ordinary role checks (which still apply)."""
    if not may(method, route):
        raise HTTPException(403, NOT_HERE)
    if not user:
        return
    _touch_visit()
    _count(f"all:{user['id']}", 60, REQUESTS_PER_MIN, "That was a lot at once. Wait a minute, then go on")
    if (method, route) in QUERIES:
        _count(f"query:{user['id']}", 60, QUERIES_PER_MIN,
               f"The demo allows {QUERIES_PER_MIN} queries a minute. Wait a moment, then go on")


_touched = 0.0


def _touch_visit() -> None:
    """Tell the front door (demodoor.py) that a visitor is here. Robots have no session, so they do not count."""
    global _touched
    if time.monotonic() - _touched > 15:
        _touched = time.monotonic()
        live = live_dir()
        live.with_name(live.name + ".visit").touch()


_places: asyncio.Semaphore | None = None


def _route(app: Any, request: Request) -> str:
    for route in app.router.routes:
        if route.matches(request.scope)[0] == Match.FULL:
            return getattr(route, "path", "")
    return ""


async def answer(app: Any, request: Request, call_next: Any) -> Response:
    """Pass a request on, unless its body is large; a query first waits for one of the few places."""
    global _places
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        size = request.headers.get("content-length", "")
        if "transfer-encoding" in request.headers or (size and (not size.isdigit() or int(size) > MAX_BODY)):
            return JSONResponse({"detail": "That is too large for the demo"}, status_code=413)
    if not request.url.path.startswith("/api/") or (request.method, _route(app, request)) not in QUERIES:
        return await call_next(request)
    if _places is None:
        _places = asyncio.Semaphore(QUERIES_AT_ONCE)
    try:
        await asyncio.wait_for(_places.acquire(), QUERY_WAIT)
    except asyncio.TimeoutError:
        return JSONResponse({"detail": "Many people are using the demo right now. Try again in a moment"},
                            status_code=503, headers={"Retry-After": "5"})
    try:
        return await call_next(request)
    finally:
        _places.release()


# ---- running a visitor's query ---------------------------------------------------------------------------

_apart = threading.BoundedSemaphore(QUERIES_AT_ONCE)  # Explore asks several queries for one table


def run_apart(path: str, sql: str, rows: int, seconds: int) -> tuple[list[str], list[list[Any]]]:
    """The columns and rows of a query, run by demoquery.py in a process that is killed when it takes too long."""
    from . import sqlquery

    ask = {"path": path, "sql": sql, "rows": rows, "seconds": seconds, "memory": QUERY_MEMORY,
           "settings": DUCKDB, "most": MAX_ANSWER}
    with _apart:
        try:
            done = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("demoquery.py"))], env={},
                                  cwd="/", input=json.dumps(ask), capture_output=True, text=True,
                                  timeout=seconds + 1, check=False)
        except subprocess.TimeoutExpired:
            raise sqlquery.QueryError(f"The demo stops a query after {seconds} seconds. Add filters or a LIMIT") from None
    try:
        got = json.loads(done.stdout)
    except ValueError:
        got = {"error": "That query needs more than the demo allows. Add filters or a LIMIT"}
    if "error" in got:
        raise sqlquery.QueryError(got["error"])
    return got["columns"], got["rows"]


# ---- templates on the SQL page -------------------------------------------------------------------------

_REF = re.compile(r"\{\{\s*ref\(\s*(['\"])(\w+)\1\s*\)\s*\}\}")
_SOURCE = re.compile(r"\{\{\s*source\(\s*(['\"])(\w+)\1\s*,\s*(['\"])(\w+)\3\s*\)\s*\}\}")


def fill_in(project: dict[str, Any], sql: str) -> str:
    """ref() and source() looked up in the manifest. A visitor's template never reaches dbt or Jinja."""
    from . import artifacts, sqlquery

    m = artifacts.manifest(project) or {}

    def ref(match: re.Match[str]) -> str:
        for node in (m.get("nodes") or {}).values():
            if node.get("name") == match.group(2) and node.get("resource_type") in ("model", "seed", "snapshot"):
                return node["relation_name"]
        raise sqlquery.QueryError(f"There is no model called {match.group(2)}")

    def source(match: re.Match[str]) -> str:
        for node in (m.get("sources") or {}).values():
            if node.get("source_name") == match.group(2) and node.get("name") == match.group(4):
                return node["relation_name"]
        raise sqlquery.QueryError(f"There is no source called {match.group(2)}.{match.group(4)}")

    out = _SOURCE.sub(source, _REF.sub(ref, sql))
    if re.search(r"\{\{|\{%|\{#", out):
        raise sqlquery.QueryError("In the demo a query can use {{ ref('model') }} and {{ source('name', 'table') }}, "
                                  "and no other templates")
    return out


# ---- visitors ----------------------------------------------------------------------------------------

def new_visitor(address: str) -> dict[str, Any]:
    from . import store

    _count(f"visitor:{address}", 3600, VISITORS_PER_HOUR, "Many people opened the demo from your network. Try again later")
    forget_visitors()
    code = secrets.token_hex(5)
    return store.create_user(username=f"visitor-{code}", name="Visitor", role="viewer", provider=VISITOR)


def forget_visitors() -> None:
    """Delete accounts whose session is over, what they left behind, and the oldest when there are too many."""
    from . import store

    cutoff = (datetime.now(timezone.utc) - timedelta(hours=SESSION_HOURS)).isoformat(timespec="seconds")
    with store.connect() as conn:
        old = ("SELECT id FROM users WHERE provider = ? AND (created_at < ? OR id NOT IN "
               "(SELECT id FROM users WHERE provider = ? ORDER BY id DESC LIMIT ?))")
        args = (VISITOR, cutoff, VISITOR, MAX_VISITORS - 1)
        conn.execute(f"DELETE FROM sessions WHERE user_id IN ({old})", args)
        conn.execute(f"DELETE FROM users WHERE id IN ({old})", args)
        conn.execute("DELETE FROM audit_log WHERE at < ? OR id < (SELECT MAX(id) - 20000 FROM audit_log)", (cutoff,))
        conn.execute("DELETE FROM usage_daily WHERE username LIKE 'visitor-%' AND last_at < ?", (cutoff,))


# ---- making the snapshot ---------------------------------------------------------------------------------

DAYS = 6  # production runs in the history, one a day


def _sample(dest: Path) -> None:
    """The sample project as a git repository, with a Production database of its own and a few files that show more pages."""
    from . import demo

    shutil.copytree(SAMPLE, dest, ignore=demo.IGNORE)
    shutil.copytree(EXTRAS, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("glossary.yml", "README.md"))
    profiles = dest / "profiles.yml"
    profiles.write_text("""retail_demo:
  target: dev
  outputs:
    dev: {type: duckdb, path: retail_demo.duckdb, schema: main, threads: 4}
    prod: {type: duckdb, path: retail_demo_prod.duckdb, schema: main, threads: 4}
""")
    demo._git(["init", "-q", "-b", "main"], dest)
    demo._git(["add", "-A"], dest)
    demo._git(["commit", "-q", "-m", "Retail demo project"], dest)


def _call(base: str, method: str, path: str, body: Any = None, env: int | None = None) -> Any:
    import urllib.error
    import urllib.request

    headers = {"Content-Type": "application/json", "X-Requested-With": "eltmo"}
    if env is not None:
        headers["X-Eltmo-Environment"] = str(env)
    req = urllib.request.Request(base + path, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=120) as res:
            return json.loads(res.read() or b"null")
    except urllib.error.HTTPError as exc:
        raise DemoError(f"{method} {path}: {exc.code} {exc.read().decode(errors='replace')[:500]}") from exc


def _until_done(base: str, path: str) -> dict[str, Any]:
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        found = _call(base, "GET", path)
        if found["status"] not in ("queued", "pending", "running"):
            return found
        time.sleep(0.5)
    raise DemoError(f"{path} did not finish")


def _fill(base: str, project_dir: Path) -> list[tuple[datetime, datetime]]:
    """Use the app the way a team does. Returns when each day of the history began and ended."""
    import yaml

    project = _call(base, "POST", "/api/projects", {"path": str(project_dir), "name": "Retail demo", "target": "dev"})
    pid = project["id"]
    p = f"/api/projects/{pid}"
    _call(base, "POST", p + "/environments", {"name": "Development", "kind": "development", "target": "dev"})
    prod = {"name": "Production", "kind": "production", "branch": "main", "target": "prod"}
    env = _call(base, "POST", p + "/environments", prod)
    for term in yaml.safe_load((EXTRAS / "glossary.yml").read_text()):
        made = _call(base, "POST", p + "/glossary", term)
        _call(base, "POST", f"/api/glossary/{made['id']}/status", {"status": "approved"})
    _call(base, "POST", f"{p}/environments/{env['id']}/jobs/sync")
    job = next(j for j in _call(base, "GET", p + "/jobs") if j["name"] == "Daily build")
    days = []
    for day in range(DAYS):
        began = datetime.now(timezone.utc)
        bad = day == DAYS - 3  # a bad load from the shop system: duplicate and negative payments; fixed the day after
        _call(base, "PUT", f"/api/environments/{env['id']}", {**prod, "dbt_vars": "{demo_inject_issues: true}" if bad else ""})
        done = _until_done(base, f"/api/job-runs/{_call(base, 'POST', '/api/jobs/%d/trigger' % job['id'], {})['id']}")
        print(f"day {day + 1} of {DAYS}: {done['status']}", flush=True)
        if (done["status"] == "success") == bad:
            raise DemoError(f"The run of day {day + 1} ended as {done['status']}: {done.get('error')}")
        if day == DAYS - 1:  # Development is built too, for the people who switch to it
            for command in ("seed", "build", "docs generate"):
                run = _call(base, "POST", p + "/runs", {"command": command, "refresh_catalog": False})
                if _until_done(base, f"/api/runs/{run['id']}")["status"] != "success":
                    raise DemoError(f"dbt {command} failed in Development")
        if not bad:
            _call(base, "POST", p + "/profiling/run", {"all": True}, env=env["id"])
            while _call(base, "GET", p + "/profiling", env=env["id"])["batch"]["state"] == "running":
                time.sleep(0.5)  # dbt cannot write the DuckDB file while it is being read
            _call(base, "POST", p + "/contracts/check", {}, env=env["id"])
        time.sleep(1.1)  # times are kept in whole seconds: no two days may share one
        days.append((began, datetime.now(timezone.utc)))
    return days


def build() -> None:
    """Make the snapshot (while the image is built; about three minutes)."""
    import socket

    live = _empty_live()
    _sample(live / "project" / "retail_demo")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if KEEP_ENV.match(k) and not k.startswith("ELTMO_PUBLIC")}
    env.update(ELTMO_AUTH="none", ELTMO_DATA_DIR=str(live), ELTMO_SCHEDULER="off", ELTMO_UPDATE_CHECK="false",
               ELTMO_REPORTS="off", ELTMO_BACKUP_SCHEDULE="off", DBT_SEND_ANONYMOUS_USAGE_STATS="false")
    base = f"http://127.0.0.1:{port}"
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port),
                               "--log-level", "warning"], cwd=ROOT / "backend", env=env)
    try:
        for _ in range(240):
            try:
                _call(base, "GET", "/api/health")
                break
            except (OSError, DemoError):
                if server.poll() is not None:
                    raise DemoError("The server did not start") from None
                time.sleep(0.5)
        days = _fill(base, live / "project" / "retail_demo")
    finally:
        server.terminate()
        server.wait(60)
    for n, (began, ended) in enumerate(days[:-1]):  # spread the runs over the past days
        floor = began.replace(microsecond=0)
        move_times(live, floor, ended.replace(microsecond=0) - timedelta(seconds=1), -timedelta(days=DAYS - 1 - n))
    (live / "secret.key").unlink(missing_ok=True)  # every server makes its own
    first = days[0][0] - timedelta(days=DAYS)
    (live / MARKER).write_text(json.dumps({"live_dir": str(live), "from": first.isoformat(), "until": days[-1][1].isoformat()}))
    dest = snapshot_dir()
    if dest.exists():
        if not (dest / MARKER).is_file():
            raise DemoError(f"{dest} is not a demo, so it is not replaced")
        shutil.rmtree(dest)
    shutil.copytree(live, dest)
    print(f"The demo is in {dest}", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] != ["build"]:
        sys.exit("usage: python -m app.publicdemo build")
    build()
