"""Environments: staging and production each with their own branch and database, jobs that
run in them, read-only environment views, comparing changes with production, and developers' own
credentials."""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_enterprise import H, SAMPLE, _close_clients, _login, _setup, _wait_job_run, _why, repo, sh  # noqa: F401


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    from app import auth, main

    auth._failures.clear()
    with TestClient(main.app) as c:
        yield c


def _run(c, pid, headers=None, **body):
    res = c.post(f"/api/projects/{pid}/runs", headers={**H, **(headers or {})}, json={"refresh_catalog": False, **body})
    assert res.status_code == 201, res.text
    deadline = time.time() + 180
    while time.time() < deadline:
        run = c.get(f"/api/runs/{res.json()['id']}").json()
        if run["status"] not in ("running", "queued"):
            return run
        time.sleep(0.5)
    raise AssertionError("run did not finish")


def test_environments_jobs_views_compare_and_credentials(client, repo, tmp_path):
    from app import main

    # a stage branch with a model that only exists there and reads env vars and dbt vars
    sh("git", "checkout", "-b", "stage", cwd=repo)
    (repo / "analytics" / "models" / "stage_only.sql").write_text(
        "select '{{ env_var(\"SHOP_MODE\") }}' as mode, '{{ var(\"region\") }}' as region,"
        " {{ env_var('API_KEY') | length }} as key_length\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-m", "stage model", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    dev = _login(main.app, "dev", "password-123")
    viewer = _login(main.app, "val", "password-123")
    for target in ("staging", "prod"):
        res = client.put(f"{base}/connections/{target}", headers=H,
                         json={"type": "duckdb", "fields": {"path": f"{target}.duckdb", "threads": 2}})
        assert res.status_code == 200, res.text

    # validation and roles
    envs = f"{base}/environments"
    assert dev.post(envs, headers=H, json={"name": "Production", "branch": "main"}).status_code == 403
    assert client.post(envs, headers=H, json={"name": "Production"}).json()["detail"].startswith("Choose the git")
    assert "no connection" in client.post(envs, headers=H, json={"name": "P", "branch": "main", "target": "nope"}
                                          ).json()["detail"]
    res = client.post(envs, headers=H, json={"name": "Development", "kind": "development", "target": "dev"})
    assert res.status_code == 201, res.text
    assert client.post(envs, headers=H, json={"name": "Dev 2", "kind": "development"}).status_code == 400
    stage = client.post(envs, headers=H, json={
        "name": "Staging", "kind": "staging", "branch": "stage", "target": "staging", "dbt_vars": "{region: eu}",
        "env_vars": [{"name": "SHOP_MODE", "value": "stage"}, {"name": "API_KEY", "value": "s3cret", "secret": True}],
    }).json()
    prod = client.post(envs, headers=H, json={"name": "Production", "kind": "production", "branch": "main",
                                               "target": "prod", "threads": 2}).json()
    listed = viewer.get(envs).json()
    assert [e["kind"] for e in listed] == ["development", "staging", "production"]
    secret = next(v for v in listed[1]["env_vars"] if v["name"] == "API_KEY")
    assert secret["value"] == "********" and "s3cret" not in str(listed)
    # saving with the mask keeps the stored secret
    keep = {**{k: stage[k] for k in ("name", "kind", "branch", "target", "dbt_vars")},
            "env_vars": listed[1]["env_vars"]}
    assert client.put(f"/api/environments/{stage['id']}", headers=H, json=keep).status_code == 200

    # jobs run in an environment: its branch, its database, its vars and secrets
    bad = client.post(f"{base}/jobs", headers=H, json={"name": "x", "steps": [{"command": "build"}]})
    assert bad.status_code == 400 and "Every job runs in an environment" in bad.json()["detail"]
    jobs = {}
    for env in (stage, prod):
        job = client.post(f"{base}/jobs", headers=H, json={
            "name": f"Deploy {env['name']}", "environment_id": env["id"],
            "steps": [{"command": "seed"}, {"command": "build"}]}).json()
        assert job["environment_id"] == env["id"]
        jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
        done = _wait_job_run(client, jr["id"])
        assert done["status"] == "success", _why(client, done)
        assert {s["workspace"] for s in done["steps"]} == {f"env:{env['name']}"}
        jobs[env["name"]] = job
    data = Path(client.get(f"{base}").json()["main_path"]).parents[1]  # noqa: F841 - main checkout unchanged
    env_root = tmp_path / "data" / "environments" / str(pid)
    assert (env_root / str(prod["id"]) / "analytics" / "prod.duckdb").exists()
    assert (env_root / str(stage["id"]) / "analytics" / "staging.duckdb").exists()
    assert not (repo / "analytics" / "prod.duckdb").exists()
    compiled = (env_root / str(stage["id"]) / "analytics" / "target" / "compiled" / "sample_shop" / "models"
                / "stage_only.sql").read_text()
    assert "'stage' as mode" in compiled and "'eu' as region" in compiled and "6 as key_length" in compiled
    assert client.get(envs).json()[2]["state_at"]

    # viewing an environment shows what its jobs built, read-only
    ph, sh_ = {"X-Eltmo-Environment": str(prod["id"])}, {"X-Eltmo-Environment": str(stage["id"])}
    p = viewer.get(base, headers=ph).json()
    assert p["workspace"] == "env:Production" and p["target"] == "prod" and p["environment"]["read_only"]
    assert not any(k.startswith("_") for k in p) and "s3cret" not in str(viewer.get(base, headers=sh_).json())
    names = lambda h: {n["name"] for n in viewer.get(f"{base}/catalog", headers=h).json()["nodes"]}  # noqa: E731
    assert "stage_only" in names(sh_) and "stage_only" not in names(ph)
    runs = viewer.get(f"{base}/runs", headers=ph).json()
    assert runs and {r["workspace"] for r in runs} == {"env:Production"}
    blocked = dev.put(f"{base}/files/content", headers={**H, **ph}, json={"path": "models/x.sql", "content": "x"})
    assert blocked.status_code == 403 and "read-only" in blocked.json()["detail"]
    assert dev.post(f"{base}/runs", headers={**H, **ph}, json={"command": "build"}).status_code == 403
    # admins still run production through its jobs
    assert client.post(f"/api/jobs/{jobs['Production']['id']}/trigger", headers={**H, **ph}, json={}).status_code == 201

    # developers: their own schema, and builds that rebuild everything they select (no --defer)
    creds = dev.get(f"{base}/dev-credentials").json()
    assert creds["type"] == "duckdb" and creds["allowed"] == ["schema"] and creds["suggested_schema"] == "dbt_dev"
    assert dev.put(f"{base}/dev-credentials", headers=H, json={"schema": "bad schema"}).status_code == 400
    assert dev.put(f"{base}/dev-credentials", headers=H, json={"schema": "dbt_dev"}).json()["fields"] == {
        "schema": "dbt_dev"}
    run = _run(dev, pid, command="build", select="+orders +customers")
    assert run["status"] == "success", run["log"][-2000:]
    assert "--defer" not in run["command"]
    assert "dbt_dev.orders" in run["log"], run["log"][-2000:]
    me = dev.get(base).json()
    assert me["workspace"] == "dev" and me["compare_to"] == "Production" and me["environment"]["kind"] == "development"
    assert dev.delete(f"{base}/dev-credentials", headers=H).status_code == 204
    assert dev.get(f"{base}/dev-credentials").json()["fields"] == {}

    # an environment with jobs cannot be deleted
    assert client.delete(f"/api/environments/{prod['id']}", headers=H).status_code == 400


def test_environment_pipeline_list_has_the_branchs_latest_commits(client, repo):
    """A job pulls before it runs, so the job form's pipeline list must too: a pipeline merged into
    the environment's branch after its checkout was made shows up without running a job first."""
    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H,
                        json={"name": "Staging", "kind": "staging", "branch": "stage"}).json()
    names = lambda: [p["name"] for p in client.get(f"{base}/ingest", params={"environment_id": stage["id"]}).json()["pipelines"]]  # noqa: E731
    assert names() == []  # the checkout now exists, without the pipeline

    (repo / "analytics" / "ingest").mkdir(exist_ok=True)
    (repo / "analytics" / "ingest" / "weather.py").write_text(
        "import dlt\n\npipeline = dlt.pipeline(pipeline_name='weather', dataset_name='raw_weather')\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-m", "weather pipeline", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    assert names() == ["weather"]


def test_restore_state_and_build_status(tmp_path, monkeypatch):
    """A checkout that lost its manifest shows the one saved after the last job."""
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    from app import environments

    env = {"id": 7, "project_id": 3, "name": "Staging"}
    view = {"path": str(tmp_path / "proj")}
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "dbt_project.yml").write_text("name: p\n")
    saved = environments.state_dir(env)
    saved.mkdir(parents=True)
    (saved / "manifest.json").write_text('{"nodes": {}}')
    environments.restore_state(view, env)
    assert (tmp_path / "proj" / "target" / "manifest.json").read_text() == '{"nodes": {}}'


def test_job_on_an_environments_connection_joins_that_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    from app import jobs, store

    store.init()
    p = store.create_project(name="p", path=str(tmp_path))
    env = store.create_environment(p["id"], name="Staging", kind="staging", branch="stage", target="stage")
    loose = store.create_job(p["id"], "t", name="dbt", steps=[{"command": "build"}], target="stage")
    other = store.create_job(p["id"], "t", name="other", steps=[{"command": "build"}], target="dev")
    dev = store.create_environment(p["id"], name="Development", kind="development", target="dev")
    assert jobs.adopt_env_jobs() == 2
    assert store.get_job(loose["id"])["environment_ids"] == [env["id"]]
    assert store.get_job(other["id"])["environment_ids"] == [dev["id"]]
    import pytest
    with pytest.raises(jobs.JobError, match="environment"):
        jobs.validate({"name": "x", "steps": [{"command": "build"}]}, None, p["id"])
