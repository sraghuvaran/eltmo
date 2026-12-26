"""Runs in their own Kubernetes pods (k8s_executor), one-run pods, and runner draining."""
from __future__ import annotations

import asyncio
import json
import sys

import pytest


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    from app import store

    store.init()
    return store


TEMPLATE = {
    "apiVersion": "batch/v1", "kind": "Job",
    "metadata": {"generateName": "x-", "labels": {"app.kubernetes.io/name": "eltmo"}},
    "spec": {"template": {"spec": {"serviceAccountName": "eltmo-run", "containers": [{
        "name": "run", "image": "eltmo:1", "resources": {"limits": {"cpu": "2", "memory": "4Gi"}},
        "env": [{"name": "ELTMO_RUNNER_EXECUTOR", "value": "kubernetes"}]}]}}},
}


def _claimed_run(store, tmp_path, cmd):
    from app import runner, vault

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir(exist_ok=True)
    pid = store.create_project(name="p", path=str(proj_dir))["id"]
    project = store.get_project(pid)
    run_id = store.create_run(pid, "dlt pipeline")
    rid = store.upsert_runner("k8s-runner", kind="remote", pools=["prod"])["id"]
    payload = {"project": runner._portable(project), "cmd": cmd, "command": "dlt", "cwd": str(proj_dir),
               "extra_env": {}, "key": str(proj_dir), "user": None}
    store.enqueue_run(run_id, "prod", vault.encrypt(json.dumps(payload)), status="claimed", runner_id=rid)
    return run_id


def test_job_for_uses_the_template_and_runs_one_run():
    from app import k8s_executor

    job = k8s_executor.job_for(42, "Prod Pool!", TEMPLATE)
    assert job["metadata"]["name"].startswith("eltmo-run-42-") and "generateName" not in job["metadata"]
    assert job["metadata"]["labels"]["eltmo.dev/run-id"] == "42"
    assert job["metadata"]["labels"]["eltmo.dev/pool"] == "Prod-Pool"
    assert job["spec"]["backoffLimit"] == 0 and job["spec"]["ttlSecondsAfterFinished"] == 3600
    pod = job["spec"]["template"]
    assert pod["spec"]["restartPolicy"] == "Never" and pod["metadata"]["labels"]["eltmo.dev/run-id"] == "42"
    c = pod["spec"]["containers"][0]
    assert c["command"] == ["python", "-m", "app.worker"] and c["args"] == ["--run-one", "42"]
    assert c["resources"]["limits"]["memory"] == "4Gi"
    assert {"name": "ELTMO_RUNNER_EXECUTOR", "value": "local"} in c["env"]
    assert all(e["value"] != "kubernetes" for e in c["env"])
    assert TEMPLATE["spec"]["template"]["spec"]["containers"][0].get("args") is None  # template untouched


def test_a_pod_that_dies_fails_its_run_with_the_reason(db, tmp_path, monkeypatch):
    from app import k8s_executor

    run_id = _claimed_run(db, tmp_path, ["python", "-c", "print(1)"])
    db.set_run_status(run_id, "running")
    created = []
    monkeypatch.setattr(k8s_executor, "POLL", 0)
    monkeypatch.setattr(k8s_executor, "template", lambda: TEMPLATE)
    monkeypatch.setattr(k8s_executor, "namespace", lambda: "runs")
    monkeypatch.setattr(k8s_executor, "create_job", lambda ns, body: created.append((ns, body)) or body)
    states = iter([{"status": {"active": 1}}, {"status": {"failed": 1}}])
    monkeypatch.setattr(k8s_executor, "get_job", lambda ns, name: next(states))
    monkeypatch.setattr(k8s_executor, "job_pods", lambda ns, name: [{"status": {"containerStatuses": [
        {"state": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}}]}}])
    asyncio.run(k8s_executor.run_in_pod(db.queue_entry(run_id), str(tmp_path)))
    assert created and created[0][0] == "runs"
    run = db.get_run(run_id)
    assert run["status"] == "error"
    assert "Started in Kubernetes Job runs/eltmo-run-" in run["log"]
    assert "OOMKilled (exit code 137)" in run["log"]
    assert db.queue_entry(run_id)["status"] == "done"
    assert not k8s_executor._keys


def test_a_finished_pod_leaves_its_result_and_a_bad_template_fails_cleanly(db, tmp_path, monkeypatch):
    from app import k8s_executor

    real_template = k8s_executor.template
    run_id = _claimed_run(db, tmp_path, ["python", "-c", "print(1)"])
    monkeypatch.setattr(k8s_executor, "POLL", 0)
    monkeypatch.setattr(k8s_executor, "template", lambda: TEMPLATE)
    monkeypatch.setattr(k8s_executor, "create_job", lambda ns, body: body)

    def finished(ns, name):
        db.finish_run(run_id, "success", 0, 1.0)  # what the pod writes
        return {"status": {"conditions": [{"type": "Complete", "status": "True"}]}}

    monkeypatch.setattr(k8s_executor, "get_job", finished)
    asyncio.run(k8s_executor.run_in_pod(db.queue_entry(run_id), None))
    assert db.get_run(run_id)["status"] == "success" and db.queue_entry(run_id)["status"] == "done"

    other = db.create_run(db.get_run(run_id)["project_id"], "dbt build")
    db.set_run_status(other, "running")
    db.enqueue_run(other, "prod", None, status="claimed", runner_id=db.queue_entry(run_id)["runner_id"])
    monkeypatch.setenv("ELTMO_K8S_JOB_TEMPLATE", str(tmp_path / "missing.json"))
    monkeypatch.setattr(k8s_executor, "template", real_template)
    asyncio.run(k8s_executor.run_in_pod(db.queue_entry(other), None))
    assert db.get_run(other)["status"] == "error"
    assert "Could not read the Job template" in db.get_run(other)["log"]


def test_run_one_runs_a_claimed_run_in_this_process(db, tmp_path, monkeypatch):
    from app import worker

    run_id = _claimed_run(db, tmp_path, [sys.executable, "-c", "print('hello from the pod')"])
    assert asyncio.run(worker.run_one(run_id)) == 0
    run = db.get_run(run_id)
    assert run["status"] == "success" and "hello from the pod" in run["log"]
    assert db.queue_entry(run_id)["status"] == "done"
    assert asyncio.run(worker.run_one(run_id)) == 1  # not claimed any more


def test_a_stopping_runner_finishes_its_runs_first(db, monkeypatch):
    from app import worker

    async def scenario():
        finished = []

        async def slow():
            await asyncio.sleep(0.2)
            finished.append(True)

        worker._active[999] = asyncio.create_task(slow())
        await worker.drain()
        worker._active.pop(999, None)
        return finished

    assert asyncio.run(scenario()) == [True]
    assert worker.executor() == "local"
    monkeypatch.setenv("ELTMO_RUNNER_EXECUTOR", "kubernetes")
    assert worker.executor() == "kubernetes"
