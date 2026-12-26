"""Incidents on the Issues page (severity, status, on-call paging and escalation, timeline),
schema-change issues, and quality targets."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from test_entity_health import MANIFEST, P, _run, project  # noqa: F401

sent: list[dict] = []


@pytest.fixture(autouse=True)
def _no_background_upkeep(monkeypatch):
    # the test server's own upkeep checks incidents and targets too, and could send the same alert next to the test
    from app import worker

    monkeypatch.setattr(worker, "maintenance", lambda name: None)


@pytest.fixture(autouse=True)
def _clean_limits():
    from app import limits

    limits.reset()  # a rate limit left by another test must not leak in
    yield


def _capture(monkeypatch):
    import importlib

    alerts = importlib.import_module("app.alerts")  # the module the app is using now, even if other tests reloaded it
    sent.clear()
    monkeypatch.setattr(alerts, "send", lambda ch, alert: sent.append({"channel": ch["name"], **alert}))


def _channel(pid, name, events):
    from app import store

    return store.save_channel(pid, None, name, "webhook", {"url": "https://example.test/h", "events": events})["id"]


def _issues(c, pid):
    return {i["title"]: i for i in c.get(f"/api/projects/{pid}/monitor").json()["issues"]}


def _user(name, role="developer"):
    from app import store

    store.create_user(username=name, name=name.title(), role=role)


def _schedule(c, pid, members, **extra):
    body = {"name": "data-eng", "members": members, "rotation_days": 7, "start_date": "2026-01-01", "escalate_minutes": 30, **extra}
    r = c.post(f"/api/projects/{pid}/monitor/oncall", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_severity_follows_what_is_downstream_and_can_be_overridden(project):
    c, pid, _ = project
    _run(pid, [(P + "stg", "success"), ("test.shop.nn_stg", "fail"), (P + "other", "success"), ("test.shop.anom_other", "warn")])
    by = _issues(c, pid)
    assert by["stg"]["level"] == "sev1"  # the exposure sits downstream
    assert by["other"]["level"] == "sev3"  # a warning
    r = c.post(f"/api/projects/{pid}/monitor/action", json={"key": by["stg"]["key"], "action": "severity", "level": "sev2"})
    assert r.json()["level"] == "sev2" and r.json()["level_overridden"]
    assert c.post(f"/api/projects/{pid}/monitor/action", json={"key": by["stg"]["key"], "action": "severity", "level": "sev9"}).status_code == 400
    r = c.post(f"/api/projects/{pid}/monitor/action", json={"key": by["stg"]["key"], "action": "severity", "level": "auto"})
    assert r.json()["level"] == "sev1" and not r.json()["level_overridden"]


def test_status_and_timeline(project):
    c, pid, _ = project
    _user("ana")
    _run(pid, [(P + "stg", "success"), ("test.shop.nn_stg", "fail")])
    key = _issues(c, pid)["stg"]["key"]
    post = lambda **b: c.post(f"/api/projects/{pid}/monitor/action", json={"key": key, **b}).json()
    assert post(action="acknowledge")["status"] == "investigating"
    got = post(action="mitigate")
    assert got["status"] == "mitigated" and got["state"] == "acknowledged"
    post(action="assign", assignee="ana")
    got = post(action="note", note="rolled back the load")
    assert [e["kind"] for e in got["timeline"]] == ["paged", "acknowledged", "status", "assigned", "note"]
    assert post(action="reopen")["status"] == "open"
    assert c.get(f"/api/projects/{pid}/monitor").json()["counts"]["mitigated"] == 0


def test_oncall_pages_assigns_escalates_and_resolves(project, monkeypatch):
    c, pid, _ = project
    _capture(monkeypatch)
    for u in ("ana", "ben"):
        _user(u)
    ch = _channel(pid, "pager", ["incident_opened", "incident_escalated", "incident_resolved"])
    # members must be able to work on the project, and on-call needs sensible numbers
    bad = c.post(f"/api/projects/{pid}/monitor/oncall", json={"name": "x", "members": ["nobody"]})
    assert bad.status_code == 400
    sched = _schedule(c, pid, ["ana", "ben"], channel_ids=[ch])
    listed = c.get(f"/api/projects/{pid}/monitor/oncall").json()
    assert listed[0]["on_call"] in ("ana", "ben") and listed[0]["next"] != listed[0]["on_call"]
    oncall = listed[0]["on_call"]

    # a failing issue opens: paged once and handed to whoever is on call
    from app import entity_health

    entity_health.invalidate()
    c.get(f"/api/projects/{pid}/monitor")  # nothing broken yet; records start empty
    _run(pid, [(P + "stg", "success"), ("test.shop.nn_stg", "fail")])
    stg = _issues(c, pid)["stg"]
    assert stg["assignee"] == oncall and stg["status"] == "open" and stg["paged_at"]  # assigned, not yet acknowledged
    opened = [a for a in sent if a["event"] == "incident_opened"]
    assert len(opened) == 1 and opened[0]["severity"] == "critical" and "SEV1" in opened[0]["summary"]
    _issues(c, pid)
    assert len([a for a in sent if a["event"] == "incident_opened"]) == 1  # never twice

    # nobody acknowledged it: after the wait it is escalated to the next person
    from app import incidents, monitor, store

    other = listed[0]["next"]
    project_row = store.get_project(pid)
    env = "Development"
    iss = list(monitor.build(project_row, store.latest_node_status(pid, "main"))["issues"])
    recs = store.monitor_records(pid, env)
    later = datetime.now(timezone.utc) + timedelta(minutes=45)
    assert incidents.lifecycle(project_row, env, iss, recs, [], now=later)
    esc = [a for a in sent if a["event"] == "incident_escalated"]
    assert len(esc) == 1 and store.monitor_records(pid, env)[stg["key"]]["assignee"] == other
    assert not incidents.lifecycle(project_row, env, iss, store.monitor_records(pid, env), [], now=later)  # only once

    # the signal passes: resolved notice goes to the same channel
    _run(pid, [("test.shop.nn_stg", "pass")])
    data = c.get(f"/api/projects/{pid}/monitor").json()
    assert data["issues"] == []
    assert [a["action"] for a in sent if a["event"] == "incident_resolved"] == ["resolve"]
    assert data["stats"]["resolved"] == 1
    kinds = [e["kind"] for e in store.monitor_events(pid, env, store.ago(days=1))[stg["key"]]]
    assert kinds[:2] == ["paged", "escalated"] and kinds[-1] == "resolved"
    assert c.delete(f"/api/projects/{pid}/monitor/oncall/{sched['id']}").status_code == 204


def test_rotation_and_matching():
    from datetime import date

    from app import incidents

    s = {"members": ["a", "b", "c"], "rotation_days": 7, "start_date": "2026-01-01"}
    assert incidents.on_call(s, date(2026, 1, 1)) == "a"
    assert incidents.on_call(s, date(2026, 1, 8)) == "b"
    assert incidents.on_call(s, date(2026, 1, 22)) == "a"
    assert incidents.on_call({"members": []}) is None
    default = {"id": 1, "match": {}}
    fin = {"id": 2, "match": {"teams": ["Finance"]}}
    assert incidents.schedule_for([default, fin], {"team": "finance", "domain": None}) is fin
    assert incidents.schedule_for([default, fin], {"team": "growth", "domain": None}) is default
    assert incidents.schedule_for([fin], {"team": "growth", "domain": None}) is None


def test_old_issues_are_not_paged_after_upgrade(project, monkeypatch):
    c, pid, _ = project
    _capture(monkeypatch)
    _channel(pid, "pager", ["incident_opened"])
    _run(pid, [(P + "stg", "success"), ("test.shop.nn_stg", "fail")])
    key = _issues(c, pid)["stg"]["key"]
    sent.clear()
    from app import store

    with store.connect() as conn:  # a record from before incidents existed
        conn.execute("UPDATE monitor_issues SET opened_at = NULL, notified_at = NULL WHERE key = ?", (key,))
    _issues(c, pid)
    assert sent == []


# ---- schema changes ---------------------------------------------------------------------------

def test_schema_diff_marks_breaking_changes():
    from app import ingest_health as ih

    changes = ih.schema_diff({"a": {"id": "bigint", "n": "text"}}, {"a": {"id": "double", "x": "text"}})
    by = {(c["kind"], c.get("column")): c["breaking"] for c in changes}
    assert by == {("type_changed", "id"): True, ("column_added", "x"): False, ("column_removed", "n"): True}


def test_affected_models_walks_downstream_from_the_source(project):
    c, pid, folder = project
    from app import ingest_health as ih, store

    m = json.loads((folder / "target" / "manifest.json").read_text())
    m["sources"] = {"source.shop.raw.orders": {"resource_type": "source", "name": "orders", "identifier": "orders_raw",
                                               "source_name": "raw", "depends_on": {"nodes": []}}}
    m["nodes"].pop("source.shop.raw.orders", None)
    m["nodes"][P + "stg"]["depends_on"]["nodes"] = ["source.shop.raw.orders"]
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    from app import artifacts

    artifacts._CACHE.clear() if hasattr(artifacts, "_CACHE") else None  # noqa: SLF001
    hit = ih.affected_models(store.get_project(pid), {"orders_raw", "nothing"})
    assert hit == {"orders_raw": ["mart", "stg"]}


def test_schema_policy_and_issue_window(tmp_path):
    from app import ingest_health as ih

    (tmp_path / "ingest").mkdir()
    view = {"path": str(tmp_path), "id": 1}
    (tmp_path / "ingest" / "pipelines.yml").write_text("a:\n  schema_alerts: breaking\nb:\n  schema_alerts: off\nc: {}\n")
    assert [ih.schema_policy(view, n) for n in "abcz"] == ["breaking", "off", "all", "all"]


# ---- quality targets --------------------------------------------------------------------------

def _targets(c, pid, items):
    r = c.put(f"/api/projects/{pid}/quality-targets", json={"targets": items})
    assert r.status_code == 200, r.text


def test_targets_validate(project):
    c, pid, _ = project
    for bad in ([{"name": "Bad Name", "select": {"models": ["stg"]}, "objectives": {"max_failing_tests": 0}}],
                [{"name": "t", "select": {}, "objectives": {"max_failing_tests": 0}}],
                [{"name": "t", "select": {"nope": 1}, "objectives": {"max_failing_tests": 0}}],
                [{"name": "t", "select": {"models": ["stg"]}, "objectives": {"nope": 1}}],
                [{"name": "t", "select": {"models": ["stg"]}, "objectives": {"min_test_pass_pct": 120}}],
                [{"name": "t", "select": {"models": ["stg"]}, "objectives": {}}]):
        assert c.put(f"/api/projects/{pid}/quality-targets", json={"targets": bad}).status_code == 400


def test_targets_scorecard_and_missed_issue(project):
    c, pid, folder = project
    _targets(c, pid, [
        {"name": "core", "title": "Core models", "select": {"models": ["stg", "mart"]}, "owner": "ana", "critical": True,
         "objectives": {"max_failing_tests": 0, "min_test_pass_pct": 100, "min_test_coverage_pct": 100, "max_age_hours": 24}},
        {"name": "other", "select": {"models": ["other"]}, "objectives": {"min_build_success_pct": 90}}])
    assert (folder / ".eltmo" / "quality-targets.yml").exists()
    _run(pid, [(P + "stg", "success"), (P + "mart", "success"), ("test.shop.nn_stg", "fail"), (P + "other", "success")])
    data = c.get(f"/api/projects/{pid}/quality-targets").json()
    core = next(t for t in data["targets"] if t["name"] == "core")
    by = {o["key"]: o for o in core["objectives"]}
    assert core["status"] == "missed" and core["models"] == 2
    assert by["max_failing_tests"]["actual"] == 1 and by["max_failing_tests"]["met"] is False
    assert by["min_test_pass_pct"]["actual"] == 0.0
    assert by["min_test_coverage_pct"]["actual"] == 50.0  # mart has no test
    assert by["max_age_hours"]["met"] is True
    assert next(t for t in data["targets"] if t["name"] == "other")["status"] == "met"
    assert data["counts"] == {"met": 1, "missed": 1, "unknown": 0}
    # a missed critical target is a failing issue that names what is off; a warning when not critical
    issue = _issues(c, pid)["Target missed: Core models"]
    assert issue["severity"] == "failing" and issue["kind"] == "target" and issue["owner"] == "ana"
    assert "Failing tests" in issue["reason"]
    # fixed: the issue clears
    _run(pid, [("test.shop.nn_stg", "pass")])
    assert "Target missed: Core models" in _issues(c, pid)  # still: coverage target not met
    _targets(c, pid, [{"name": "core", "select": {"models": ["stg"]}, "objectives": {"max_failing_tests": 0}}])
    assert "Target missed: core" not in _issues(c, pid)


def test_target_snapshots_and_compliance(project, monkeypatch):
    c, pid, _ = project
    _capture(monkeypatch)
    _channel(pid, "chat", ["target_missed"])
    _targets(c, pid, [{"name": "core", "select": {"models": ["stg"]}, "objectives": {"max_failing_tests": 0}}])
    _run(pid, [(P + "stg", "success"), ("test.shop.nn_stg", "pass")])
    from app import store, targets

    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
    store.save_target_day(pid, "Development", "core", yesterday, "met", 1, 1)
    _run(pid, [("test.shop.nn_stg", "fail")])
    targets.snapshot_all()
    days = store.list_target_days(pid, "Development", 5)
    assert [d["status"] for d in days] == ["met", "missed"]
    assert [a["event"] for a in sent] == ["target_missed"]
    t = c.get(f"/api/projects/{pid}/quality-targets").json()["targets"][0]
    assert t["compliance_pct"] == 50 and len(t["history"]) == 2


def test_target_selectors_and_no_model(project):
    c, pid, _ = project
    _targets(c, pid, [{"name": "none", "select": {"domain": "zzz"}, "objectives": {"max_failing_tests": 0}}])
    t = c.get(f"/api/projects/{pid}/quality-targets").json()["targets"][0]
    assert t["models"] == 0 and t["status"] == "unknown"


def test_breaking_schema_change_is_an_issue_for_a_few_days(project, monkeypatch):
    c, pid, _ = project
    from app import ingest_health as ih

    now = datetime.now(timezone.utc)
    change = lambda at: {"kind": "column_removed", "table": "orders", "column": "n", "detail": "column n is gone",
                         "breaking": True, "run_id": 5, "at": at.isoformat()}
    health = {"pipelines": [{"name": "shop_load", "schema_changes": [change(now - timedelta(hours=2)),
                                                                     {**change(now), "kind": "column_added", "breaking": False}]}]}
    monkeypatch.setattr(ih, "health", lambda view, now=None: health)
    monkeypatch.setattr(ih, "schema_policy", lambda view, name: "all")
    issue = _issues(c, pid)["shop_load: schema changed"]
    assert issue["kind"] == "schema" and issue["severity"] == "warning" and issue["level"] == "sev3"
    assert issue["signals"][0]["category"] == "Schema" and "column n is gone" in issue["reason"]
    assert len(issue["changes"]) == 1  # additions are not an issue
    health["pipelines"][0]["schema_changes"][0]["at"] = (now - timedelta(days=5)).isoformat()
    assert "shop_load: schema changed" not in _issues(c, pid)  # old news


def test_targets_in_product_files_and_select_by_product(project):
    c, pid, folder = project
    m = json.loads((folder / "target" / "manifest.json").read_text())
    for n in m["nodes"].values():
        n["package_name"] = "shop"  # products only count the project's own nodes
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    (folder / "products").mkdir()
    (folder / "products" / "shop.yml").write_text(
        "kind: DataProduct\nname: shop_core\ntitle: Shop core\nowner: ana\nstatus: active\nmodels: [stg, mart]\n"
        "targets:\n  critical: true\n  max_failing_tests: 0\n  min_test_coverage_pct: 100\n")
    (folder / "products" / "bad.yml").write_text(
        "kind: DataProduct\nname: bad\nstatus: active\nmodels: [other]\ntargets:\n  min_nothing: 1\n")
    _targets(c, pid, [{"name": "byname", "select": {"product": "shop_core"}, "objectives": {"max_failing_tests": 0}}])
    _run(pid, [(P + "stg", "success"), (P + "mart", "success"), ("test.shop.nn_stg", "fail")])
    data = c.get(f"/api/projects/{pid}/quality-targets").json()
    by = {t["name"]: t for t in data["targets"]}
    prod = by["product-shop_core"]
    assert prod["product"] == "shop_core" and prod["models"] == 2 and prod["critical"] and prod["owner"] == "ana"
    assert prod["status"] == "missed"
    assert by["byname"]["models"] == 2  # select by product name reads the product's models
    assert any("bad.yml" in m for m in data["product_problems"])
    assert [t["name"] for t in data["raw"]] == ["byname"]  # the editor only touches the file's own targets
    assert _issues(c, pid)["Target missed: Shop core (data product)"]["severity"] == "failing"
