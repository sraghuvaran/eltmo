"""What the app shows when a run or job fails: the error, the failing models, a hint, and retry."""
from __future__ import annotations

import time

from app import failures
from test_enterprise import H, _setup, _wait_job_run, app_db, client, repo, sh  # noqa: F401

DB_LOG = """12:00:01  Running with dbt=1.8
12:00:03  1 of 3 ERROR creating sql table model public.a ... [ERROR in 0.1s]
12:00:03  Database Error in model a (models/a.sql)
  relation "public.raw_x" does not exist
  LINE 3: from public.raw_x
12:00:04  Finished running
"""


def _run(**kw):
    return {"status": "error", "command": "dbt build --select a+", "log": "", "nodes": [], **kw}


def test_summary_of_failed_nodes():
    nodes = [
        {"unique_id": "model.p.a", "resource_type": "model", "status": "error", "message": 'relation "public.raw_x" does not exist'},
        {"unique_id": "model.p.b", "resource_type": "model", "status": "skipped"},
        {"unique_id": "test.p.not_null_b_id.abc123", "resource_type": "test", "status": "skipped"},
        {"unique_id": "model.p.ok", "resource_type": "model", "status": "success"},
    ]
    info = failures.summarize(_run(log=DB_LOG, nodes=nodes))
    assert info["headline"] == "1 failed: a (model); 2 skipped because of it"
    assert info["kind"] == "missing_relation" and "upstream" in info["hint"]
    assert info["retry_select"] == "a b"  # tests come back with their models in a build
    assert info["log_error"].startswith("Database Error in model a")
    assert [n["name"] for n in info["failed"]] == ["a"]


def test_summary_when_dbt_never_started_nodes():
    log = "12:00:00  Running\nEncountered an error:\nRuntime Error\n  Could not find profile named 'x'\n"
    info = failures.summarize(_run(command="dbt run", log=log))
    assert info["scope"] == "startup" and info["kind"] == "profile"
    assert "Could not find profile named 'x'" in info["headline"]
    assert info["retry_select"] == ""


def test_summary_kinds_and_non_failures():
    assert failures.classify("password authentication failed for user x")[0] == "credentials"
    assert failures.classify("connection refused")[0] == "connection"
    assert failures.classify("Compilation Error in model m")[0] == "compile"
    kind, hint = failures.classify("Compilation Error\n  dbt expects 3 package(s) based on packages specified in packages.yml, "
                                   "but found only 0 package(s) installed in dbt_packages. Run \"dbt deps\" to install package dependencies.")
    assert kind == "packages" and "deps step" in hint
    kind, hint = failures.classify("Compilation Error in test x\n  'elementary' is undefined. This can happen when calling a macro")
    assert kind == "reference" and "Elementary package is not installed" in hint
    kind, hint = failures.classify("Runtime Error\n  This version of dbt is not supported with the 'jaffle_shop' package.\n  Required version of dbt for 'jaffle_shop': ['>=2.0.0']")
    assert kind == "dbt_version" and "require-dbt-version" in hint
    assert failures.classify("something odd") == ("other", None)
    assert failures.summarize({"status": "success", "nodes": []}) is None
    assert failures.summarize({"status": "cancelled", "nodes": []}) is None
    t = failures.summarize(_run(command="dbt test", nodes=[
        {"unique_id": "test.p.unique_a_id.1", "resource_type": "test", "status": "fail", "message": "Got 3 results"}]))
    assert t["retry_select"] == "unique_a_id"


def test_failed_job_explains_itself_and_resumes(client, repo):  # noqa: F811
    _setup(client)
    (repo / "analytics" / "models" / "broken_model.sql").write_text("select * from table_that_is_not_there\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-m", "add a broken model", cwd=repo)
    sh("git", "push", "origin", "main", cwd=repo)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]

    job = client.post(f"/api/projects/{pid}/jobs", headers=H, json={
        "name": "Nightly", "steps": [{"command": "seed"}, {"command": "build", "select": "broken_model"}],
    }).json()
    jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    done = _wait_job_run(client, jr["id"])
    assert done["status"] == "error"
    assert "Step 'build" in done["error"] and "broken_model" in done["error"]  # the alert text names the model
    failed_step = [s for s in done["steps"] if s["status"] == "error"][0]
    info = failed_step["failure"]
    assert info["failed"][0]["name"] == "broken_model" and info["log_error"]
    assert done["can_resume"] is True

    # the run page's failure block and an in-workspace retry of just the failed model
    run = client.get(f"/api/runs/{failed_step['id']}").json()
    assert run["failure"]["retry_select"] == "broken_model"
    redo = client.post(f"/api/projects/{pid}/runs/{failed_step['id']}/rerun", headers=H, json={})
    assert redo.status_code == 400  # a job's run is rerun from the job

    # resuming skips the step that already passed
    again = client.post(f"/api/job-runs/{jr['id']}/rerun", headers=H).json()
    assert again["trigger"] == "resume" and again["upstream_job_run_id"] == jr["id"]
    done2 = _wait_job_run(client, again["id"])
    assert [s["command"].split()[1] for s in done2["steps"]] == ["build", "docs"]
    assert "--select broken_model" in done2["steps"][0]["command"]
    from app import jobs, store  # a resumed run that fails again is picked up at the same step, not at the start
    assert jobs._resume_plan(store.get_job(job["id"]), again["id"])["index"] == 1

    # a developer's own run can be retried from the Runs page
    started = client.post(f"/api/projects/{pid}/runs", headers=H, json={"command": "build", "select": "broken_model"}).json()
    deadline = time.time() + 120
    while time.time() < deadline and client.get(f"/api/runs/{started['id']}").json()["status"] == "running":
        time.sleep(0.5)
    ide = client.get(f"/api/runs/{started['id']}").json()
    assert ide["status"] == "error" and ide["failure"]["failed"][0]["name"] == "broken_model"
    nxt = client.post(f"/api/projects/{pid}/runs/{started['id']}/rerun", headers=H, json={"only_failed": True})
    assert nxt.status_code == 201 and nxt.json()["id"] != started["id"]
    while time.time() < deadline and client.get(f"/api/runs/{nxt.json()['id']}").json()["status"] == "running":
        time.sleep(0.5)


def test_missing_python_module_is_explained():
    log = ("$ python3.13 -u dlt_launch.py ingest/p.py\nTraceback (most recent call last):\n"
           "ModuleNotFoundError: No module named 'sqlalchemy'\n\nDuring handling of the above exception:\n"
           "ModuleNotFoundError: No module named 'psycopg2.extras'\n")
    f = failures.summarize(_run(command="dlt p run", log=log))
    assert f["kind"] == "python_package" and f["missing_module"] == "psycopg2"
    assert "psycopg2-binary" in f["hint"]
    assert failures.summarize(_run(log=DB_LOG))["missing_module"] is None


def test_postgres_scheme_hint_for_sqlalchemy():
    log = "Traceback (most recent call last):\nsqlalchemy.exc.NoSuchModuleError: Can't load plugin: sqlalchemy.dialects:postgres\n"
    f = failures.summarize(_run(command="dlt p run", log=log))
    assert f["kind"] == "connection_url" and "postgresql://" in f["hint"]


def test_psycopg3_maps_to_binary_package():
    from app.pkgmap import pip_name

    assert pip_name("psycopg") == "psycopg[binary]>=3.1" and pip_name("psycopg2.extras") == "psycopg2-binary"
