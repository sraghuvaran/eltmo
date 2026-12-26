"""The run queue and separate runners, leader leases, lost-run clean-up, and app DB backups."""
from __future__ import annotations

import gzip
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_enterprise import H, _close_clients, _setup, _wait_job_run, _why, repo, sh  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    from app import auth, main

    auth._failures.clear()
    with TestClient(main.app) as c:
        yield c


def test_runs_for_a_pool_wait_for_a_separate_runner(client, repo, tmp_path):
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.put(f"{base}/connections/prod", headers=H, json={"type": "duckdb", "fields": {"path": "prod.duckdb"}})
    bad = client.post(f"{base}/environments", headers=H, json={"name": "P", "branch": "main", "runner_pool": "Prod!"})
    assert bad.status_code == 400
    prod = client.post(f"{base}/environments", headers=H, json={
        "name": "Production", "kind": "production", "branch": "main", "target": "prod", "runner_pool": "prod"}).json()
    assert prod["runner_pool"] == "prod"
    job = client.post(f"{base}/jobs", headers=H, json={"name": "Deploy", "environment_id": prod["id"],
                                                      "steps": [{"command": "seed"}, {"command": "build"}]}).json()

    # the web app's own runner serves "default" only: the run waits in the queue
    jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    deadline = time.time() + 30
    while time.time() < deadline:
        steps = client.get(f"/api/job-runs/{jr['id']}").json()["steps"]
        if steps:
            break
        time.sleep(0.3)
    run = client.get(f"/api/runs/{steps[0]['id']}").json()
    assert run["status"] == "queued" and "Queued for a runner in the 'prod' pool" in run["log"]
    info = client.get("/api/runners").json()
    pool = next(p for p in info["pools"] if p["pool"] == "prod")
    assert pool["queued"] == 1 and pool["runners_online"] == 0
    me = next(r for r in info["runners"] if r["name"] == info["this_instance"])
    assert me["kind"] == "embedded" and me["online"] and me["pools"] == ["default"]
    assert info["scheduler"] is None  # the scheduler is off in tests

    # a separate runner process picks it up: same database, data folder and secret key
    env = {**os.environ, "ELTMO_DATA_DIR": str(tmp_path / "data")}
    proc = subprocess.Popen([sys.executable, "-m", "app.worker", "--name", "prod-runner", "--pools", "prod"],
                            cwd=BACKEND, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        done = _wait_job_run(client, jr["id"])
        assert done["status"] == "success", _why(client, done)
        log = client.get(f"/api/runs/{done['steps'][0]['id']}").json()["log"]
        assert "Picked up by runner prod-runner" in log
        # the stream endpoint follows runs on other runners from the stored log
        assert "Picked up by runner prod-runner" in client.get(f"/api/runs/{done['steps'][1]['id']}/stream").text
        info = client.get("/api/runners").json()
        remote = next(r for r in info["runners"] if r["name"] == "prod-runner")
        assert remote["online"] and remote["kind"] == "remote" and remote["pools"] == ["prod"]
        # an online runner cannot be deleted, but can be disabled
        assert client.delete(f"/api/runners/{remote['id']}", headers=H).status_code == 400
        assert client.patch(f"/api/runners/{remote['id']}", headers=H, json={"disabled": True}).json()["disabled"]
        jr2 = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
        time.sleep(4)
        assert client.get(f"/api/job-runs/{jr2['id']}").json()["status"] == "running"  # waiting in the queue
        step = client.get(f"/api/job-runs/{jr2['id']}").json()["steps"][0]
        assert client.post(f"/api/job-runs/{jr2['id']}/cancel", headers=H).json()["cancelled"]
        assert _wait_job_run(client, jr2["id"])["status"] == "cancelled"
        assert client.get(f"/api/runs/{step['id']}").json()["status"] == "cancelled"
    finally:
        proc.terminate()
        proc.communicate(timeout=10)


def test_leases_and_lost_runs(client):
    from app import store, worker

    assert store.acquire_lease("scheduler", "a", 30) and store.acquire_lease("scheduler", "a", 30)
    assert not store.acquire_lease("scheduler", "b", 30)
    with store.connect() as conn:
        conn.execute("UPDATE leases SET expires_at = ? WHERE name = 'scheduler'", (store.ago(seconds=5),))
    assert store.acquire_lease("scheduler", "b", 30) and store.lease_holder("scheduler")["holder"] == "b"

    # a runner that stops sending heartbeats: its runs fail, its queued work stays queued
    _setup(client)
    pid = store.create_project(name="x", path="/tmp/x")["id"]
    gone = store.upsert_runner("gone-runner", kind="remote", pools=["prod"])
    with store.connect() as conn:
        conn.execute("UPDATE runners SET last_seen = ? WHERE id = ?", (store.ago(seconds=300), gone["id"]))
    lost = store.create_run(pid, "dbt build")
    waiting = store.create_run(pid, "dbt build")
    store.set_run_status(waiting, "queued")
    store.enqueue_run(lost, "prod", None, status="claimed", runner_id=gone["id"])
    store.enqueue_run(waiting, "prod", None)
    assert worker.sweep() == 1
    assert store.get_run(lost)["status"] == "error" and "stopped responding" in store.get_run(lost)["log"]
    assert store.get_run(waiting)["status"] == "queued"
    assert not client.get("/api/runners").json()["runners"][-1]["online"]


def test_backups_create_download_and_restore(client, tmp_path, monkeypatch):
    from app import backup, config, store

    _setup(client)
    assert client.get("/api/backups", headers=H).json() == []
    res = client.post("/api/backups", headers=H)
    assert res.status_code == 201, res.text
    b = res.json()
    assert b["status"] == "success" and b["file"].endswith(".sqlite3.gz") and b["started_by"] == "ada"
    listed = client.get("/api/backups").json()
    assert listed[0]["available"]
    data = client.get(f"/api/backups/{b['id']}/download").content
    assert gzip.decompress(data)[:15] == b"SQLite format 3"
    assert client.get("/api/backups/999/download").status_code == 404

    # retention keeps the newest N
    monkeypatch.setenv("ELTMO_BACKUP_KEEP", "2")
    for _ in range(3):
        backup.create("test")
    assert len([x for x in store.list_backups() if x["status"] == "success"]) == 2
    assert len(list(backup.backup_dir().glob("*.sqlite3.gz"))) == 2

    # restore into another database file: the users from the backup come back
    newest = store.list_backups()[0]
    target = tmp_path / "restored.db"
    target.write_text("old")
    monkeypatch.setattr(config, "db_path", lambda: target)
    backup.restore(newest["file"])
    users = sqlite3.connect(target).execute("SELECT username FROM users ORDER BY id").fetchall()
    assert [u[0] for u in users][:3] == ["ada", "dev", "val"]
    assert (tmp_path / "restored.db.before-restore").read_text() == "old"

    # schedule
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "0 3 * * *")
    assert backup.next_due().endswith("03:00:00+00:00")
    assert client.get("/api/runners").json()["backups"]["schedule"] == "0 3 * * *"
