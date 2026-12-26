"""Running several app replicas: shared counters, one scheduler, one run per job, readiness."""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    from app import limits, main

    limits.reset()
    with TestClient(main.app) as c:
        yield c


def test_ready_checks_database(client):
    r = client.get("/api/ready")
    assert r.status_code == 200 and r.json()["ok"]


def test_counters_are_shared_through_the_database(client):
    from app import store

    assert [store.bump_counter("k", 100) for _ in range(3)] == [1, 2, 3]
    assert store.counter_total("k", 99) == 3
    assert store.counter_total("k", 101) == 0


def test_lease_has_one_holder(client):
    from app import store

    assert store.acquire_lease("scheduler", "a", 30)
    assert not store.acquire_lease("scheduler", "b", 30)
    assert store.acquire_lease("scheduler", "a", 30)


def test_due_job_is_claimed_once(client):
    from app import store

    with store.connect() as conn:
        conn.execute("INSERT INTO projects (name, path, created_at) VALUES ('p', '/tmp/p', ?)", (store.now(),))
    pid = store.list_projects()[0]["id"]
    job = store.create_job(pid, "t", name="j", steps=[{"command": "build"}], schedule="* * * * *")
    store.update_job(job["id"], next_run_at="t1")
    results = []
    threads = [threading.Thread(target=lambda: results.append(store.claim_due_job(job["id"], "t1", "t2"))) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 1


def test_file_lock_is_reentrant_across_threads(tmp_path):
    from app import filelock

    hits = []

    def work():
        with filelock.locked(tmp_path / "co"):
            hits.append(1)

    ts = [threading.Thread(target=work) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(hits) == 5
