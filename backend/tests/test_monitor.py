"""The Monitor view: open issues across the project, with owner, age, impact and who has them."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from test_entity_health import MANIFEST, P, _run, project  # noqa: F401


def _issues(c, pid):
    data = c.get(f"/api/projects/{pid}/monitor").json()
    return {i["title"]: i for i in data["issues"]}


def test_failing_tests_group_by_model_with_impact(project):
    c, pid, _ = project
    _run(pid, [(P + "stg", "success"), (P + "mart", "success"), (P + "other", "success"),
               ("test.shop.nn_stg", "fail"), ("test.shop.anom_other", "warn")])
    data = c.get(f"/api/projects/{pid}/monitor").json()
    by = {i["title"]: i for i in data["issues"]}
    # stg fails on a test; mart and the dashboard only inherit it, so they are impact, not issues
    assert set(by) == {"stg", "other"}
    stg = by["stg"]
    assert stg["severity"] == "failing" and stg["state"] == "open"
    assert [s["category"] for s in stg["signals"]] == ["Tests"]
    assert stg["impact"]["total"] == 2 and stg["impact"]["exposures"] == 1
    assert {e["name"] for e in stg["impact"]["examples"]} == {"mart", "dash"}
    assert by["other"]["severity"] == "warning" and by["other"]["signals"][0]["category"] == "Monitors"
    assert data["issues"][0]["title"] == "stg"  # failing before warning
    assert data["counts"]["failing"] == 1 and data["counts"]["warning"] == 1 and data["counts"]["unassigned"] == 2


def test_owner_comes_from_governance_meta(project):
    c, pid, folder = project
    m = json.loads((folder / "target" / "manifest.json").read_text())
    m["nodes"][P + "stg"]["config"]["meta"] = {"owner": "ana", "team": "growth"}
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    from app import artifacts, entity_health

    artifacts._CACHE.clear() if hasattr(artifacts, "_CACHE") else None  # noqa: SLF001
    entity_health.invalidate()
    _run(pid, [(P + "stg", "success"), ("test.shop.nn_stg", "fail")])
    stg = _issues(c, pid)["stg"]
    assert stg["owner"] == "ana" and stg["team"] == "growth"


def test_failing_since_uses_the_start_of_the_failing_streak(project):
    c, pid, _ = project
    from app import store

    old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(timespec="seconds")
    for status, when in (("success", 60), ("error", 30), ("error", 6)):
        _run(pid, [(P + "mart", status)])
        with store.connect() as conn:
            conn.execute("UPDATE runs SET started_at = ? WHERE id = (SELECT MAX(id) FROM runs)",
                         ((datetime.now(timezone.utc) - timedelta(hours=when)).isoformat(timespec="seconds"),))
    mart = _issues(c, pid)["mart"]
    assert 29 < mart["hours"] < 31 and mart["run_id"]
    assert old[:10] <= mart["since"][:10]


def test_acknowledge_assign_and_resolve(project):
    c, pid, _ = project
    _run(pid, [(P + "stg", "success"), ("test.shop.nn_stg", "fail")])
    key = _issues(c, pid)["stg"]["key"]
    assert key == f"entity:{P}stg"
    r = c.post(f"/api/projects/{pid}/monitor/action", json={"key": key, "action": "acknowledge"})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "acknowledged" and r.json()["acknowledged_by"]
    assert c.get(f"/api/projects/{pid}/monitor").json()["counts"] == {
        "open": 0, "acknowledged": 1, "failing": 1, "warning": 0, "unassigned": 1, "unowned": 1,
        "sev1": 1, "mitigated": 0}
    # note and reopen
    r = c.post(f"/api/projects/{pid}/monitor/action", json={"key": key, "action": "note", "note": "bad load"})
    assert r.json()["note"] == "bad load"
    r = c.post(f"/api/projects/{pid}/monitor/action", json={"key": key, "action": "reopen"})
    assert r.json()["state"] == "open"
    # unknown people cannot be assigned
    assert c.post(f"/api/projects/{pid}/monitor/action",
                  json={"key": key, "action": "assign", "assignee": "nobody"}).status_code == 400
    assert c.post(f"/api/projects/{pid}/monitor/action", json={"key": key, "action": "dance"}).status_code == 400
    assert c.post(f"/api/projects/{pid}/monitor/action", json={"key": "entity:x", "action": "acknowledge"}).status_code == 404
    # it gets fixed: the issue goes and shows under recently resolved
    _run(pid, [("test.shop.nn_stg", "pass")])
    data = c.get(f"/api/projects/{pid}/monitor").json()
    assert data["issues"] == [] and [r["title"] for r in data["resolved"]] == ["stg"]
    # and when it breaks again it starts over, unacknowledged
    _run(pid, [("test.shop.nn_stg", "fail")])
    assert _issues(c, pid)["stg"]["state"] == "open"


def test_assign_to_a_person_with_access(project):
    c, pid, _ = project
    from app import store

    store.create_user(username="ana", name="Ana", role="developer")
    store.create_user(username="vic", name="Vic", role="viewer")
    people = {p["username"] for p in c.get(f"/api/projects/{pid}/monitor/people").json()}
    assert "ana" in people and "vic" not in people  # viewers cannot take work
    _run(pid, [("test.shop.nn_stg", "fail")])
    key = _issues(c, pid)["stg"]["key"]
    r = c.post(f"/api/projects/{pid}/monitor/action", json={"key": key, "action": "assign", "assignee": "ana"})
    assert r.status_code == 200, r.text
    assert r.json()["assignee"] == "ana" and r.json()["state"] == "acknowledged"
    r = c.post(f"/api/projects/{pid}/monitor/action", json={"key": key, "action": "assign", "assignee": ""})
    assert r.json()["assignee"] is None


def _job(pid, steps_status="error", error="boom"):
    from app import store

    job = store.create_job(pid, "t", name="nightly", steps=[{"command": "build", "select": ""}], enabled=True)
    jr = store.create_job_run(job, "manual", "t", status=steps_status)
    store.update_job_run(jr, status=steps_status, started_at=store.now(), finished_at=store.now(), error=error)
    return job, jr


def test_job_failure_without_a_model_is_its_own_issue(project):
    c, pid, _ = project
    job, jr = _job(pid, error="Step 'build' failed")
    jobs = [i for i in c.get(f"/api/projects/{pid}/monitor").json()["issues"] if i["kind"] == "job"]
    assert len(jobs) == 1 and jobs[0]["title"] == "nightly" and jobs[0]["job_run_id"] == jr
    assert jobs[0]["attempts"] == 1 and jobs[0]["severity"] == "failing"
    # a later good run clears it
    from app import store

    jr2 = store.create_job_run(job, "manual", "t", status="success")
    store.update_job_run(jr2, status="success", started_at=store.now(), finished_at=store.now())
    assert not [i for i in c.get(f"/api/projects/{pid}/monitor").json()["issues"] if i["kind"] == "job"]
