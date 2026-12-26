"""The graph of what a job's dbt steps cover and how each model did in a run."""
from __future__ import annotations

import time

from test_api import _build, _register, client, project_dir  # noqa: F401


def _wait_jr(client, jr_id, timeout=240):
    deadline = time.time() + timeout
    while time.time() < deadline:
        jr = client.get(f"/api/job-runs/{jr_id}").json()
        if jr["status"] not in ("queued", "running"):
            return jr
        time.sleep(0.5)
    raise AssertionError("job run did not finish")


def test_job_graph_plans_and_shows_results(client, project_dir):  # noqa: F811
    pid = _register(client, project_dir)["id"]
    _build(client, pid)  # a manifest to read the edges from
    job = client.post(f"/api/projects/{pid}/jobs", json={
        "name": "Staging only", "steps": [{"command": "build", "select": "path:models/staging"}],
    }).json()

    plan = client.get(f"/api/jobs/{job['id']}/lineage").json()
    assert plan["ready"], plan
    names = {n["name"] for n in plan["nodes"]}
    assert {"stg_customers", "stg_orders", "stg_payments"} <= names
    assert "customers" not in names and "orders" not in names
    assert {n["status"] for n in plan["nodes"]} == {"planned"}
    assert plan["steps"][0]["count"] == len(plan["nodes"])

    # a graph operator reaches the models downstream of a staging model, with edges between them
    wide = client.post(f"/api/projects/{pid}/jobs", json={
        "name": "Everything after customers", "steps": [{"command": "build", "select": "stg_customers+"}],
    }).json()
    g = client.get(f"/api/jobs/{wide['id']}/lineage").json()
    assert "customers" in {n["name"] for n in g["nodes"]} and g["edges"]

    jr = client.post(f"/api/jobs/{job['id']}/trigger", json={}).json()
    done = _wait_jr(client, jr["id"])
    assert done["status"] == "success"
    ran = client.get(f"/api/jobs/{job['id']}/lineage", params={"job_run_id": jr["id"]}).json()
    assert {n["status"] for n in ran["nodes"]} == {"success"}
    assert ran["counts"] == {"success": len(ran["nodes"])}
    cust = next(n for n in ran["nodes"] if n["name"] == "stg_customers")
    assert cust["run_id"] and cust["seconds"] is not None


def test_job_graph_explains_a_bad_selector(client, project_dir):  # noqa: F811
    pid = _register(client, project_dir)["id"]
    _build(client, pid)
    job = client.post(f"/api/projects/{pid}/jobs", json={
        "name": "Nothing", "steps": [{"command": "build", "select": "no_such_model"}]}).json()
    plan = client.get(f"/api/jobs/{job['id']}/lineage").json()
    assert plan["ready"] and plan["nodes"] == []
    dlt_only = client.post(f"/api/projects/{pid}/jobs", json={
        "name": "Deps", "steps": [{"command": "deps"}]}).json()
    assert client.get(f"/api/jobs/{dlt_only['id']}/lineage").json()["ready"] is False


def test_concurrent_plan_requests_share_one_dbt_ls(monkeypatch, tmp_path):
    """The page polls while a run is live: slow `dbt ls` calls must not pile up."""
    import asyncio
    from app import joblineage
    calls = []

    async def fake_ls(project, step, state, target):
        calls.append(step["command"])
        await asyncio.sleep(0.2)
        return ["model.p.a"]

    monkeypatch.setattr(joblineage, "_ls", fake_ls)
    monkeypatch.setattr(joblineage, "_head", lambda path: "abc")
    joblineage._cache.clear()
    project = {"path": str(tmp_path), "id": 1}
    job = {"steps": [{"command": "build", "select": "tag:x"}, {"command": "build", "select": "tag:x"}]}

    async def go():
        return await asyncio.gather(*(joblineage.resolve(job, project, None) for _ in range(4)))

    out = asyncio.run(go())
    assert calls == ["build"]  # four requests, two identical steps, one dbt ls
    assert all(o[1]["uids"] == ["model.p.a"] for o in out)
