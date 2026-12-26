"""dlt ingestion: discover pipelines, run them into the project's connection, link them in
lineage, generate dbt sources and staging models, and run them as job steps before dbt."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("dlt")

from test_enterprise import repo  # noqa: E402,F401  (fixture)

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"
PIPELINE = '''"""Support desk API.

Tickets from the support desk.
"""
import os

import dlt


@dlt.resource(name="tickets", primary_key="id", write_disposition="merge")
def tickets():
    yield [{"id": 1, "subject": "Late order", "status": "open", "token": os.environ.get("SOURCES__SUPPORT__TOKEN")},
           {"id": 2, "subject": "Refund", "status": "closed", "token": None}]


@dlt.resource(name="agents", write_disposition="replace")
def agents():
    yield [{"agent_id": 7, "name": "Sam"}]


if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="support", dataset_name="raw_support")
    print(pipeline.run([tickets(), agents()]))
'''


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    from app import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def project(client, tmp_path):
    dest = tmp_path / "sample_shop"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    (dest / "ingest").mkdir()
    (dest / "ingest" / "support.py").write_text(PIPELINE)
    (dest / "ingest" / "_helpers.py").write_text("import dlt\nx = dlt.pipeline(pipeline_name='no')\n")
    pid = client.post("/api/projects", json={"path": str(dest)}).json()["id"]
    return pid, dest


def _wait(client, run_id):
    deadline = time.time() + 180
    while time.time() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] != "running":
            return run
        time.sleep(0.5)
    raise AssertionError("run did not finish")


def test_pipeline_runs_into_the_projects_warehouse(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    info = client.get(f"{base}/ingest").json()
    assert info["destination"]["type"] == "duckdb"
    assert [p["name"] for p in info["pipelines"]] == ["support"]
    p = info["pipelines"][0]
    assert p["dataset"] == "raw_support" and p["source"] == "Support desk API" and p["tables"] == []

    res = client.post(f"{base}/ingest/support/run")
    assert res.status_code == 201, res.text
    run = _wait(client, res.json()["id"])
    assert run["status"] == "success", run["log"]
    assert run["command"] == "dlt run support"

    con = duckdb.connect(str(dest / "sample_shop.duckdb"), read_only=True)
    assert con.execute("select count(*) from raw_support.tickets").fetchone()[0] == 2
    con.close()

    p = client.get(f"{base}/ingest").json()["pipelines"][0]
    assert {t["name"] for t in p["tables"]} == {"tickets", "agents"}
    assert p["last_run"]["status"] == "success"

    # unknown pipelines and bad names are refused
    assert client.post(f"{base}/ingest/nope/run").status_code == 400
    assert client.post(f"{base}/ingest/Bad-Name/run").status_code in (400, 404)

    # lineage before dbt knows the tables: pipeline -> raw tables
    _wait(client, client.post(f"{base}/runs", json={"command": "parse", "refresh_catalog": False}).json()["id"])
    graph = client.get(f"{base}/lineage").json()
    ids = {n["unique_id"]: n for n in graph["nodes"]}
    assert ids["dlt.support"]["resource_type"] == "dlt_pipeline"
    assert ids["dlt.support.tickets"]["resource_type"] == "raw_table"

    # generate dbt sources and staging models from what was loaded
    out = client.post(f"{base}/ingest/support/dbt", json={"staging": True}).json()
    assert "models/staging/support/_support__sources.yml" in out["written"]
    assert "models/staging/support/stg_support__tickets.sql" in out["written"]
    again = client.post(f"{base}/ingest/support/dbt", json={"staging": True}).json()
    assert again["written"] == [] and len(again["skipped"]) == 3

    run = _wait(client, client.post(f"{base}/runs", json={"command": "build", "select": "stg_support__tickets",
                                                          "refresh_catalog": False}).json()["id"])
    assert run["status"] == "success", run["log"]
    graph = client.get(f"{base}/lineage", params={"focus": "dlt.support"}).json()
    uids = {n["unique_id"] for n in graph["nodes"]}
    assert {"dlt.support", "source.sample_shop.support.tickets", "model.sample_shop.stg_support__tickets"} <= uids
    assert "dlt.support.tickets" not in uids  # now a dbt source
    assert {"source": "dlt.support", "target": "source.sample_shop.support.tickets"} in graph["edges"]

    # a dbt source that already reads the schema is reused, not declared twice
    (dest / "models/staging/support/stg_support__agents.sql").unlink()
    again = client.post(f"{base}/ingest/support/dbt", json={"staging": True}).json()
    assert again["source"] == "support" and again["written"] == ["models/staging/support/stg_support__agents.sql"]
    assert "source support (already declared)" in again["skipped"]


def test_new_pipeline_from_template(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    res = client.post(f"{base}/ingest", json={"name": "github", "template": "rest_api",
                                               "base_url": "https://api.github.com/"})
    assert res.status_code == 201, res.text
    text = (dest / "ingest" / "github.py").read_text()
    assert 'dataset_name="raw_github"' in text and "https://api.github.com/" in text and "destination=" not in text
    compile(text, "github.py", "exec")
    # the first pipeline also leaves a README and a commented pipelines.yml (and never overwrites them)
    assert "dbt ignores this folder" in (dest / "ingest" / "README.md").read_text()
    assert "# github:" in (dest / "ingest" / "pipelines.yml").read_text()
    for template in ("sql_database", "python"):
        assert client.post(f"{base}/ingest", json={"name": f"x_{template}", "template": template}).status_code == 201
        compile((dest / "ingest" / f"x_{template}.py").read_text(), "t.py", "exec")
    assert client.post(f"{base}/ingest", json={"name": "github"}).status_code == 400
    assert client.post(f"{base}/ingest", json={"name": "Bad"}).status_code == 400
    assert client.post(f"{base}/ingest", json={"name": "y", "base_url": "javascript:x"}).status_code == 400
    names = {p["name"] for p in client.get(f"{base}/ingest").json()["pipelines"]}
    assert names == {"support", "github", "x_sql_database", "x_python"}


def test_python_template_runs(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    client.post(f"{base}/ingest", json={"name": "events_feed", "template": "python"})
    run = _wait(client, client.post(f"{base}/ingest/events_feed/run").json()["id"])
    assert run["status"] == "success", run["log"]
    con = duckdb.connect(str(dest / "sample_shop.duckdb"), read_only=True)
    assert con.execute("select count(*) from raw_events_feed.events").fetchone()[0] == 2
    con.close()


def test_job_runs_dlt_before_dbt(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    assert client.post(f"{base}/jobs", json={"name": "x", "steps": [{"command": "dlt"}]}).status_code == 400
    job = client.post(f"{base}/jobs", json={"name": "Load and build", "steps": [
        {"command": "dlt", "pipeline": "support"}, {"command": "seed"}, {"command": "build"}]}).json()
    assert job["steps"][0] == {"command": "dlt", "pipeline": "support"}
    jr = client.post(f"/api/jobs/{job['id']}/trigger", json={}).json()
    deadline = time.time() + 240
    while time.time() < deadline:
        jr = client.get(f"/api/job-runs/{jr['id']}").json()
        if jr["status"] not in ("queued", "running"):
            break
        time.sleep(0.5)
    assert jr["status"] == "success", jr
    assert [s["command"] for s in jr["steps"]][0] == "dlt run support"

    res = client.get(f"{base}/jobs/airflow", params={"style": "cosmos"})
    assert "step_1_dlt_support" in res.text and "python -u support.py" in res.text
    compile(res.text, "dag.py", "exec")


def test_destination_env_for_each_warehouse(tmp_path):
    from app import ingest

    view = {"path": str(tmp_path), "id": 1}

    def env_for(out):
        import app.connections as c

        orig = c.resolve
        c.resolve = lambda v, t=None: {**out, "_target": "t"}
        try:
            return ingest.destination_env(view)[0]
        finally:
            c.resolve = orig

    pg = env_for({"type": "postgres", "host": "db", "port": 5433, "user": "u@x", "password": "p:/w", "dbname": "w",
                  "sslmode": "require"})
    assert pg["DESTINATION_TYPE"] == "postgres"
    assert pg["DESTINATION__POSTGRES__CREDENTIALS"] == "postgresql://u%40x:p%3A%2Fw@db:5433/w?sslmode=require"
    rs = env_for({"type": "redshift", "host": "r", "user": "u", "password": "p", "dbname": "d"})
    assert rs["DESTINATION__REDSHIFT__CREDENTIALS"] == "redshift://u:p@r:5439/d"
    with pytest.raises(ingest.IngestError):
        env_for({"type": "redshift", "method": "iam", "host": "r", "user": "u", "dbname": "d"})
    bq = env_for({"type": "bigquery", "method": "service-account-json", "project": "p", "location": "EU",
                  "keyfile_json": {"type": "service_account", "project_id": "p"}})
    assert bq["DESTINATION_TYPE"] == "bigquery" and '"project_id": "p"' in bq["DESTINATION__BIGQUERY__CREDENTIALS"]
    assert bq["DESTINATION__BIGQUERY__LOCATION"] == "EU"
    adc = env_for({"type": "bigquery", "method": "oauth", "project": "p"})
    assert adc["DESTINATION__BIGQUERY__CREDENTIALS__PROJECT_ID"] == "p"
    duck = env_for({"type": "duckdb", "path": "x.duckdb"})
    assert duck["DESTINATION__DUCKDB__CREDENTIALS"] == str((tmp_path / "x.duckdb").resolve())
    with pytest.raises(ingest.IngestError):
        env_for({"type": "mysql"})


def test_production_job_loads_prod_database_on_its_runner(tmp_path, monkeypatch, repo):
    """A job in a production environment whose runs go to a separate runner pool: the dlt step
    is queued like a dbt step, and loads the production connection's database."""
    import os
    import subprocess
    import sys

    from test_enterprise import H, _setup, _wait_job_run, _why, sh

    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    (repo / "analytics" / "ingest").mkdir()
    (repo / "analytics" / "ingest" / "support.py").write_text(PIPELINE)
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-m", "add pipeline", cwd=repo)
    sh("git", "push", "origin", "main", cwd=repo)
    from app import auth, main

    auth._failures.clear()
    with TestClient(main.app) as client:
        _setup(client)
        pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
        base = f"/api/projects/{pid}"
        client.put(f"{base}/connections/prod", headers=H, json={"type": "duckdb", "fields": {"path": "prod.duckdb"}})
        prod = client.post(f"{base}/environments", headers=H, json={
            "name": "Production", "kind": "production", "branch": "main", "target": "prod",
            "runner_pool": "prod"}).json()
        job = client.post(f"{base}/jobs", headers=H, json={"name": "Load", "environment_id": prod["id"], "steps": [
            {"command": "dlt", "pipeline": "support"}, {"command": "seed"}]}).json()
        jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
        env = {**os.environ, "ELTMO_DATA_DIR": str(tmp_path / "data")}
        proc = subprocess.Popen([sys.executable, "-m", "app.worker", "--name", "prod-runner", "--pools", "prod"],
                                cwd=Path(__file__).resolve().parents[1], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        try:
            done = _wait_job_run(client, jr["id"])
            assert done["status"] == "success", _why(client, done)
            log = client.get(f"/api/runs/{done['steps'][0]['id']}").json()["log"]
            assert "Picked up by runner prod-runner" in log
        finally:
            proc.terminate()
            proc.communicate(timeout=10)
        prod_db = next((tmp_path / "data" / "environments").rglob("prod.duckdb"))
        con = duckdb.connect(str(prod_db), read_only=True)
        assert con.execute("select count(*) from raw_support.tickets").fetchone()[0] == 2
        con.close()
        assert not (repo / "analytics" / "prod.duckdb").exists()
        # viewing Production shows the pipeline with the tables its job loaded
        info = client.get(f"{base}/ingest", headers={**H, "X-Eltmo-Environment": str(prod["id"])}).json()
        assert {t["name"] for t in info["pipelines"][0]["tables"]} == {"tickets", "agents"}
        assert info["read_only"]
        res = client.post(f"{base}/ingest/support/run", headers={**H, "X-Eltmo-Environment": str(prod["id"])})
        assert res.status_code == 403


def test_delete_pipeline_removes_its_file_and_is_audited(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    assert client.post(f"{base}/ingest", json={"name": "tmp_pipe"}).status_code == 201
    assert (dest / "ingest" / "tmp_pipe.py").exists()
    assert client.delete(f"{base}/ingest/tmp_pipe").status_code == 204
    assert not (dest / "ingest" / "tmp_pipe.py").exists()
    assert client.delete(f"{base}/ingest/tmp_pipe").status_code == 400
    audit = client.get("/api/audit").json()
    assert any(a["method"] == "DELETE" and "ingest/tmp_pipe.py" in (a["detail"] or "") for a in audit)


def test_job_step_flow_options(client, project):
    pid, _ = project
    base = f"/api/projects/{pid}"
    steps = [{"command": "dlt", "pipeline": "support"},
             {"command": "dlt", "pipeline": "support", "parallel": True, "on_failure": "continue"},
             {"command": "build", "on_failure": "continue"}]
    job = client.post(f"{base}/jobs", json={"name": "Flow", "steps": steps}).json()
    assert job["steps"][1] == {"command": "dlt", "pipeline": "support", "on_failure": "continue", "parallel": True}
    assert job["steps"][2]["on_failure"] == "continue" and "parallel" not in job["steps"][2]
    # parallel needs a dlt step right before it, and only dlt steps can run side by side
    bad = [{"command": "build"}, {"command": "dlt", "pipeline": "support", "parallel": True}]
    assert client.post(f"{base}/jobs", json={"name": "Bad", "steps": bad}).status_code == 400
    assert client.post(f"{base}/jobs", json={"name": "Bad2", "steps": [
        {"command": "dlt", "pipeline": "support"}, {"command": "build", "parallel": True}]}).json()["steps"][1].get("parallel") is None
    assert client.post(f"{base}/jobs", json={"name": "Bad3", "steps": [
        {"command": "build", "on_failure": "explode"}]}).status_code == 400


def test_job_keep_going_and_parallel_dlt(client, project, monkeypatch):
    """A failed 'keep going' step does not stop the job; dlt steps marked parallel overlap."""
    import asyncio

    from app import ingest, jobs, runner

    pid, _ = project
    job = client.post(f"/api/projects/{pid}/jobs", json={"name": "Flow", "pull_first": False, "steps": [
        {"command": "dlt", "pipeline": "support"},
        {"command": "dlt", "pipeline": "support", "parallel": True, "on_failure": "continue"},
        {"command": "build"}]}).json()
    live, peak, started = {"n": 0}, {"n": 0}, []

    async def fake_ingest_start(view, name, **kw):
        started.append("dlt")
        return len(started)

    async def fake_runner_start(view, command, **kw):
        started.append(command)
        return len(started)

    async def fake_wait(run_id, timeout=None):
        live["n"] += 1
        peak["n"] = max(peak["n"], live["n"])
        await asyncio.sleep(0.05)
        live["n"] -= 1
        return "error" if run_id == 2 else "success"  # the parallel dlt step fails

    monkeypatch.setattr(ingest, "start", fake_ingest_start)
    monkeypatch.setattr(runner, "start", fake_runner_start)
    monkeypatch.setattr(runner, "wait", fake_wait)
    jr = client.post(f"/api/jobs/{job['id']}/trigger", json={}).json()
    deadline = time.time() + 20
    while time.time() < deadline:
        jr = client.get(f"/api/job-runs/{jr['id']}").json()
        if jr["status"] not in ("queued", "running"):
            break
        time.sleep(0.2)
    assert jr["status"] == "success", jr
    assert "support" in (jr["error"] or "") and started == ["dlt", "dlt", "build", "docs generate"]
    assert peak["n"] == 2
    assert not jobs.can_resume(jr)


def test_ingest_overview_for_an_environment(client, project):
    pid, _ = project
    base = f"/api/projects/{pid}"
    assert client.get(f"{base}/ingest", params={"environment_id": 9999}).status_code == 404
    env = client.post(f"{base}/environments", json={"name": "Dev2", "kind": "development"}).json()
    res = client.get(f"{base}/ingest", params={"environment_id": env["id"]})
    assert res.status_code == 200 and "pipelines" in res.json()  # no branch: the caller's own workspace
