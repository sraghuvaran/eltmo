"""Team features: sign-in and roles, API tokens, audit log, per-developer workspaces,
jobs (schedules, DAGs, retries) and Airflow export. Runs on SQLite, and on PostgreSQL as
the app database when a server is reachable."""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"
H = {"X-Requested-With": "eltmo"}
PG_URL = os.environ.get("TEST_APP_DATABASE_URL", "postgresql://dbt:dbt@localhost:5432/studio_test")
if os.environ.get("PYTEST_XDIST_WORKER"):  # the tests empty this database, so parallel workers each need their own
    PG_URL += "_" + os.environ["PYTEST_XDIST_WORKER"]
PG_NAME = PG_URL.rsplit("/", 1)[1]


def sh(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@x", "PATH": os.environ["PATH"], "HOME": str(cwd or "/tmp")})


def _pg_available() -> bool:
    try:
        import psycopg2

        admin = PG_URL.rsplit("/", 1)[0] + "/postgres"
        conn = psycopg2.connect(admin, connect_timeout=3)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (PG_NAME,))
            if not cur.fetchone():
                cur.execute(f'CREATE DATABASE "{PG_NAME}"')
        conn.close()
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture(params=["sqlite", "postgres"])
def app_db(request, monkeypatch):
    if request.param == "postgres":
        if not _pg_available():
            pytest.skip("PostgreSQL is not available")
        import psycopg2

        conn = psycopg2.connect(PG_URL)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        conn.close()
        monkeypatch.setenv("ELTMO_DATABASE_URL", PG_URL)
    else:
        monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    return request.param


@pytest.fixture()
def client(tmp_path, monkeypatch, app_db):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    from app import auth, main

    auth._failures.clear()
    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    sh("git", "init", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    shutil.copytree(SAMPLE, seed / "analytics", ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    sh("git", "init", "-b", "main", cwd=seed)
    sh("git", "add", "-A", cwd=seed)
    sh("git", "commit", "-m", "initial", cwd=seed)
    sh("git", "remote", "add", "origin", str(origin), cwd=seed)
    sh("git", "push", "origin", "main", cwd=seed)
    work = tmp_path / "work"
    sh("git", "clone", str(origin), str(work))
    return work


_open: list[TestClient] = []


def _login(app, username, password):
    """A second browser signed in as someone else (kept open so its background tasks live)."""
    c = TestClient(app)
    c.__enter__()
    _open.append(c)
    res = c.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return c


@pytest.fixture(autouse=True)
def _close_clients():
    yield
    while _open:
        _open.pop().__exit__(None, None, None)


def _setup(client):
    me = client.get("/api/auth/me").json()
    assert me["auth_enabled"] and me["needs_setup"] and me["user"] is None
    assert client.get("/api/projects").status_code == 401
    assert client.post("/api/auth/setup", json={"username": "ada", "password": "short"}).status_code == 400
    res = client.post("/api/auth/setup", json={"username": "ada", "password": "correct horse 1", "name": "Ada",
                                               "email": "ada@example.com"})
    assert res.status_code == 200 and res.json()["user"]["role"] == "admin"
    assert client.post("/api/auth/setup", json={"username": "eve", "password": "correct horse 2"}).status_code == 403
    for name, role in (("dev", "developer"), ("val", "viewer")):
        res = client.post("/api/users", headers=H, json={"username": name, "role": role, "password": "password-123",
                                                          "email": f"{name}@example.com"})
        assert res.status_code == 201, res.text


def _wait_job_run(c, jr_id, timeout=240):
    deadline = time.time() + timeout
    while time.time() < deadline:
        jr = c.get(f"/api/job-runs/{jr_id}").json()
        if jr["status"] not in ("queued", "running"):
            return jr
        time.sleep(0.5)
    raise AssertionError("job run did not finish")


def _why(c, jr):
    logs = [c.get(f"/api/runs/{s['id']}").json()["log"][-3000:] for s in jr["steps"]]
    return jr["error"], logs


def test_sign_in_roles_tokens_and_audit(client, repo):
    from app import main

    _setup(client)
    # mutating requests from the browser need the CSRF header
    assert client.post("/api/projects", json={"path": str(repo / "analytics")}).status_code == 403
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]

    viewer = _login(main.app, "val", "password-123")
    assert viewer.get(f"/api/projects/{pid}/catalog").status_code == 200
    assert viewer.post(f"/api/projects/{pid}/runs", headers=H, json={"command": "parse"}).status_code == 403
    assert viewer.get("/api/users").status_code == 403

    dev = _login(main.app, "dev", "password-123")
    assert dev.post("/api/projects", headers=H, json={"path": str(repo)}).status_code == 403
    assert dev.put(f"/api/projects/{pid}/connections/dev", headers=H,
                   json={"type": "duckdb", "fields": {"path": "x.duckdb"}}).status_code == 403
    assert dev.get(f"/api/projects/{pid}/connections").status_code == 200

    # wrong password, then throttling
    bad = TestClient(main.app)
    for _ in range(5):
        assert bad.post("/api/auth/login", json={"username": "dev", "password": "nope"}).status_code == 401
    assert bad.post("/api/auth/login", json={"username": "dev", "password": "password-123"}).status_code == 429

    # API tokens for machines: no cookie and no CSRF header needed
    tok = dev.post("/api/me/tokens", headers=H, json={"name": "airflow", "days": 30}).json()
    assert tok["token"].startswith("dkln_") and "token" not in dev.get("/api/me/tokens").json()[0]
    machine = TestClient(main.app)
    auth_h = {"Authorization": f"Bearer {tok['token']}"}
    assert machine.get("/api/auth/me", headers=auth_h).json()["user"]["username"] == "dev"
    res = machine.post(f"/api/projects/{pid}/runs", headers=auth_h, json={"command": "parse"})
    assert res.status_code == 201, res.text
    assert machine.get("/api/projects", headers={"Authorization": "Bearer dkln_wrong"}).status_code == 401
    dev.delete(f"/api/me/tokens/{tok['id']}", headers=H)
    assert machine.get("/api/projects", headers=auth_h).status_code == 401

    # admins manage users; the last admin cannot be removed or demoted
    users = {u["username"]: u for u in client.get("/api/users").json()}
    assert client.patch(f"/api/users/{users['ada']['id']}", headers=H, json={"role": "viewer"}).status_code == 400
    assert client.patch(f"/api/users/{users['val']['id']}", headers=H, json={"disabled": True}).status_code == 200
    assert viewer.get("/api/projects").status_code == 401  # sessions ended

    audit = client.get("/api/audit").json()
    paths = {(a["username"], a["path"]) for a in audit}
    assert ("dev", f"/api/projects/{pid}/runs") in paths and ("ada", "/api/projects") in paths
    assert any(a["detail"] == "failed sign-in" for a in audit)
    assert dev.get("/api/audit").status_code == 403

    dev.post("/api/auth/logout", headers=H)
    assert dev.get("/api/projects").status_code == 401


def test_developer_workspaces_are_isolated(client, repo):
    from app import main

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    dev = _login(main.app, "dev", "password-123")

    ws = dev.get(f"/api/projects/{pid}/workspace").json()
    assert ws["workspace"] == "dev" and ws["path"] != ws["main_path"] and Path(ws["path"], "profiles.yml").exists()

    assert dev.post(f"/api/projects/{pid}/git/branch", headers=H, json={"name": "feature/dev-work"}).status_code == 200
    dev.put(f"/api/projects/{pid}/files/content", headers=H,
            json={"path": "models/staging/stg_dev.sql", "content": "select 1 as id\n"})
    # the admin's own workspace and the shared main checkout are untouched
    assert client.get(f"/api/projects/{pid}/git/status").json()["branch"] == "main"
    assert not (repo / "analytics/models/staging/stg_dev.sql").exists()
    assert subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, capture_output=True,
                          text=True).stdout.strip() == "main"

    # commits carry the developer's identity, and push goes to the real origin
    res = dev.post(f"/api/projects/{pid}/git/commit", headers=H, json={"message": "Add stg_dev"})
    assert res.status_code == 200, res.text
    st = dev.get(f"/api/projects/{pid}/git/status").json()
    assert st["log"][0]["author"] == "dev"
    assert dev.post(f"/api/projects/{pid}/git/push", headers=H).status_code == 200
    origin = repo.parent / "origin.git"
    assert "feature/dev-work" in subprocess.run(["git", "branch"], cwd=origin, capture_output=True, text=True).stdout

    # runs are tagged with who ran them and where
    run_id = dev.post(f"/api/projects/{pid}/runs", headers=H, json={"command": "parse"}).json()["id"]
    deadline = time.time() + 120
    while dev.get(f"/api/runs/{run_id}").json()["status"] == "running" and time.time() < deadline:
        time.sleep(0.5)
    mine = dev.get(f"/api/projects/{pid}/runs", params={"scope": "mine"}).json()
    assert mine[0]["id"] == run_id and mine[0]["username"] == "dev" and mine[0]["git_branch"] == "feature/dev-work"
    assert client.get(f"/api/projects/{pid}/runs", params={"scope": "main"}).json() == []

    assert dev.post(f"/api/projects/{pid}/workspace/reset", headers=H).status_code == 200
    assert dev.get(f"/api/projects/{pid}/git/status").json()["branch"] == "main"
    assert {w["workspace"] for w in client.get(f"/api/projects/{pid}/workspaces").json()} >= {"ada", "dev"}


def test_jobs_dag_retries_and_airflow_export(client, repo, monkeypatch):
    from app import main

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    dev = _login(main.app, "dev", "password-123")

    bad = {"name": "x", "steps": [{"command": "build"}], "schedule": "every day"}
    assert client.post(f"/api/projects/{pid}/jobs", headers=H, json=bad).json()["detail"].startswith("'every day'")
    assert client.post(f"/api/projects/{pid}/jobs", headers=H,
                       json={"name": "x", "steps": [{"command": "rm -rf"}]}).status_code == 400
    assert dev.post(f"/api/projects/{pid}/jobs", headers=H,
                    json={"name": "x", "steps": [{"command": "build"}]}).status_code == 403

    daily = client.post(f"/api/projects/{pid}/jobs", headers=H, json={
        "name": "Daily build", "schedule": "0 6 * * *", "timezone": "America/Chicago",
        "steps": [{"command": "seed"}, {"command": "build", "select": "tag:nightly +customers"}],
    }).json()
    assert daily["next_run_at"] and daily["steps"][1]["select"] == "tag:nightly +customers"
    report = client.post(f"/api/projects/{pid}/jobs", headers=H, json={
        "name": "Reports", "steps": [{"command": "test", "select": "customers"}], "depends_on": [daily["id"]],
    }).json()
    # cycles are refused
    cyc = {**{k: daily[k] for k in ("name", "steps", "schedule", "timezone")}, "depends_on": [report["id"]]}
    assert client.put(f"/api/jobs/{daily['id']}", headers=H, json=cyc).json()["detail"].startswith("These dep")
    assert client.delete(f"/api/jobs/{daily['id']}", headers=H).status_code == 400

    # a developer can trigger; the downstream job runs after the upstream one succeeds
    jr = dev.post(f"/api/jobs/{daily['id']}/trigger", headers=H, json={}).json()
    assert jr["trigger"] == "manual" and jr["triggered_by"] == "dev"
    done = _wait_job_run(dev, jr["id"])
    assert done["status"] == "success", _why(client, done)
    assert [s["command"].split()[1] for s in done["steps"]] == ["seed", "build", "docs"]
    assert all(s["workspace"] == "main" for s in done["steps"])
    deadline = time.time() + 120
    while time.time() < deadline:
        runs = client.get(f"/api/projects/{pid}/job-runs", params={"job_id": report["id"]}).json()
        if runs and runs[0]["status"] not in ("queued", "running"):
            break
        time.sleep(0.5)
    assert runs[0]["trigger"] == "upstream" and runs[0]["upstream_job_run_id"] == jr["id"]
    assert runs[0]["status"] == "success"

    # a failing step is retried, then the job fails
    flaky = client.post(f"/api/projects/{pid}/jobs", headers=H, json={
        "name": "Broken", "retries": 1, "retry_delay": 0,
        "steps": [{"command": "run", "select": "does_not_exist_model", "vars": "{bad yaml"}],
    }).json()
    jr = client.post(f"/api/jobs/{flaky['id']}/trigger", headers=H, json={}).json()
    done = _wait_job_run(client, jr["id"])
    assert done["status"] == "error" and done["attempt"] == 2 and len([s for s in done["steps"] if "docs generate" not in s["command"]]) == 2

    # the scheduler starts due jobs
    from app import jobs, store

    store.update_job(daily["id"], next_run_at="2000-01-01T00:00:00+00:00")
    client.portal.call(jobs._tick)
    runs = client.get(f"/api/projects/{pid}/job-runs", params={"job_id": daily["id"]}).json()
    assert runs[0]["trigger"] == "schedule"
    assert store.get_job(daily["id"])["next_run_at"] > store.now()
    _wait_job_run(client, runs[0]["id"])

    # Airflow export, both styles, is valid Python with the job DAG wired through assets
    for style in ("cosmos", "api"):
        res = client.get(f"/api/projects/{pid}/jobs/airflow", params={"style": style})
        assert res.status_code == 200
        ast.parse(res.text)
        assert "dbt_sample_shop__daily_build" in res.text and f"/job/{daily['id']}" in res.text
    cosmos = client.get(f"/api/projects/{pid}/jobs/airflow", params={"style": "cosmos"}).text
    assert "DbtTaskGroup(" in cosmos and "'0 6 * * *'" in cosmos and "--select customers" in cosmos


def test_development_mode_toggle(client, repo):
    from app import main

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    dev = _login(main.app, "dev", "password-123")
    viewer = _login(main.app, "val", "password-123")
    base = f"/api/projects/{pid}"

    # on by default: the developer's own workspace and branch
    assert dev.get("/api/auth/me").json()["user"]["dev_mode"] is True
    assert dev.post(f"{base}/git/branch", headers=H, json={"name": "feature/x"}).status_code == 200
    assert dev.get(f"{base}/git/status").json()["branch"] == "feature/x"
    assert dev.get(base).json()["workspace"] == "dev"

    # the old on/off switch no longer takes developers out of their workspace
    assert dev.put("/api/me/dev-mode", headers=H, json={"enabled": False}).json() == {"dev_mode": True}
    assert dev.get(base).json()["workspace"] == "dev"
    assert dev.get(f"{base}/git/status").json()["branch"] == "feature/x"

    # viewers are always off and cannot turn it on
    assert viewer.get("/api/auth/me").json()["user"]["dev_mode"] is False
    assert viewer.put("/api/me/dev-mode", headers=H, json={"enabled": True}).status_code == 403
