"""Runner pools per environment: enforcement, fail-closed, pool keys, secrets scoped to a target."""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from test_enterprise import H, _setup, _wait_job_run, _why, repo  # noqa: F401
from test_runners import BACKEND, client  # noqa: F401


def test_pool_keys_are_separate_and_isolating(client, monkeypatch):
    from app import vault

    secret = vault.encrypt_for_pool("prod", '{"a": 1}')
    assert vault.decrypt_for_pool("prod", secret) == '{"a": 1}'
    assert vault.decrypt_for_pool("stage", secret) is None  # another pool's key can't read it
    assert vault.pool_key("prod") != vault.pool_key("stage")
    # a runner with only the prod key
    key = vault.pool_key("prod")
    stored = vault.encrypt("master secret")
    monkeypatch.delenv("ELTMO_SECRET_KEY", raising=False)
    monkeypatch.setenv("ELTMO_POOL_KEY_PROD", key)
    monkeypatch.setattr(vault, "_isolated", True)
    assert vault.decrypt_for_pool("prod", secret) == '{"a": 1}'
    assert vault.decrypt(stored) is None          # master-key secrets stay unreadable
    assert vault.decrypt_for_pool("stage", vault.POOL_PREFIX + "x") is None


def test_enforcement_rules_and_fail_closed(client, repo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ELTMO_ENFORCE_ENV_POOLS", "on")
    monkeypatch.setenv("ELTMO_DEFAULT_POOL", "dev")
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.put(f"{base}/connections/prod", headers=H, json={"type": "duckdb", "fields": {"path": "prod.duckdb"}})
    # production must name a pool; and can't share the developers' pool
    no_pool = client.post(f"{base}/environments", headers=H, json={
        "name": "Production", "kind": "production", "branch": "main", "target": "prod"})
    assert no_pool.status_code == 400 and "runner pool" in no_pool.text
    shared = client.post(f"{base}/environments", headers=H, json={
        "name": "Production", "kind": "production", "branch": "main", "target": "prod", "runner_pool": "dev"})
    assert shared.status_code == 400 and "pool of its own" in shared.text
    prod = client.post(f"{base}/environments", headers=H, json={
        "name": "Production", "kind": "production", "branch": "main", "target": "prod", "runner_pool": "prod"})
    assert prod.status_code in (200, 201), prod.text
    stage = client.post(f"{base}/environments", headers=H, json={
        "name": "Stage", "kind": "staging", "branch": "main", "target": "prod", "runner_pool": "prod"})
    assert stage.status_code == 400

    # no runner is online for 'prod': the job fails closed instead of waiting or running on the web app
    job = client.post(f"{base}/jobs", headers=H, json={"name": "Deploy", "environment_id": prod.json()["id"],
                                                      "steps": [{"command": "build"}]}).json()
    jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    done = _wait_job_run(client, jr["id"])
    assert done["status"] == "error" and "No runner is online for the 'prod' pool" in (done.get("error") or "")
    info = client.get("/api/runners").json()
    assert info["enforce_env_pools"] and next(p for p in info["pools"] if p["pool"] == "prod")["kinds"] == ["production"]
    key = client.post("/api/runners/pools/prod/key", headers=H).json()
    assert key["variable"] == "ELTMO_POOL_KEY_PROD" and key["key"].startswith("dkp1_")


def test_queued_runs_expire_without_a_runner(client, monkeypatch):
    from app import pools, store

    _setup(client)
    monkeypatch.setenv("ELTMO_QUEUE_TIMEOUT_MINUTES", "1")
    pid = store.create_project(name="x", path="/tmp/x")["id"]
    run = store.create_run(pid, "dbt build")
    store.set_run_status(run, "queued")
    store.enqueue_run(run, "prod", "x")
    with store.connect() as conn:
        conn.execute("UPDATE run_queue SET queued_at = ? WHERE run_id = ?", (store.ago(seconds=600), run))
    assert pools.expire_queued() == 1
    assert store.get_run(run)["status"] == "error" and "No runner took this run" in store.get_run(run)["log"]


def test_secrets_are_scoped_to_the_runs_target(client, repo):  # noqa: F811
    from app import connections, secrets_store, store

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.put(f"{base}/connections/dev", headers=H, json={"type": "duckdb", "fields": {"path": "dev.duckdb"}})
    client.put(f"{base}/connections/prod", headers=H, json={"type": "duckdb", "fields": {"path": "prod.duckdb"}})
    secrets_store.put(secrets_store.var_name(pid, "dev", "password"), "dev-pw")
    secrets_store.put(secrets_store.var_name(pid, "prod", "password"), "prod-pw")
    project = store.get_project(pid)
    dev = connections.secrets_for_target(project, "dev")
    prod = connections.secrets_for_target(project, "prod")
    assert "dev-pw" in dev.values() and "prod-pw" not in dev.values()
    assert "prod-pw" in prod.values() and "dev-pw" not in prod.values()


def test_runner_with_only_a_pool_key_runs_prod(client, repo, tmp_path):  # noqa: F811
    from app import vault

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.put(f"{base}/connections/prod", headers=H, json={"type": "duckdb", "fields": {"path": "prod.duckdb"}})
    prod = client.post(f"{base}/environments", headers=H, json={
        "name": "Production", "kind": "production", "branch": "main", "target": "prod", "runner_pool": "prod"}).json()
    job = client.post(f"{base}/jobs", headers=H, json={"name": "Deploy", "environment_id": prod["id"],
                                                      "steps": [{"command": "seed"}, {"command": "build"}]}).json()
    jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    env = {k: v for k, v in os.environ.items() if k != "ELTMO_SECRET_KEY"}
    env.update({"ELTMO_DATA_DIR": str(tmp_path / "data"), "ELTMO_POOL_KEY_PROD": vault.pool_key("prod")})
    # holding the key of one pool but not the other it serves: refuses to start
    bad = subprocess.run([sys.executable, "-m", "app.worker", "--name", "x", "--pools", "prod,stage"], cwd=BACKEND,
                         env=env, capture_output=True, text=True, timeout=60)
    assert bad.returncode != 0 and "ELTMO_POOL_KEY_STAGE" in (bad.stderr + bad.stdout)
    proc = subprocess.Popen([sys.executable, "-m", "app.worker", "--name", "prod-vm", "--pools", "prod"],
                            cwd=BACKEND, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        done = _wait_job_run(client, jr["id"])
        assert done["status"] == "success", _why(client, done)
        assert "Picked up by runner prod-vm" in client.get(f"/api/runs/{done['steps'][0]['id']}").json()["log"]
    finally:
        proc.terminate()
        proc.communicate(timeout=10)
