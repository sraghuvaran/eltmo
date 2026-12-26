"""Compliance reports and data retention. Nothing here needs dbt; the table rules run on an in-memory DuckDB."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import duckdb
import pytest
from fastapi.testclient import TestClient

from test_enterprise import H, _close_clients, _login, _setup, repo, sh  # noqa: F401


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    from app import auth, limits, main

    auth._failures.clear()
    limits.reset()
    with TestClient(main.app) as c:
        yield c


def _old(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def test_reports_are_admin_only_and_export(client):
    _setup(client)
    from app import main

    viewer = _login(main.app, "val", "password-123")
    assert viewer.get("/api/compliance/reports").status_code == 403
    assert viewer.get("/api/retention").status_code == 403

    reports = client.get("/api/compliance/reports").json()
    assert {r["id"] for r in reports} >= {"access_review", "changes", "prod_changes", "pii_inventory"}

    review = client.get("/api/compliance/reports/access_review").json()
    names = {r["username"]: r for r in review["rows"]}
    assert {"ada", "dev", "val"} <= set(names)
    assert names["val"]["role"] == "viewer" and names["dev"]["review"] == "never signed in"
    assert names["ada"]["review"] == ""

    # exports are audited, and CSV cells cannot start a spreadsheet formula
    from app import store
    store.audit({"username": "=cmd|' /C calc'!A0"}, "POST", "/api/users", 200, "created user x")
    csv_res = client.get("/api/compliance/reports/permission_changes?format=csv")
    assert csv_res.status_code == 200 and "attachment" in csv_res.headers["content-disposition"]
    assert "'=cmd" in csv_res.text and "created user x" in csv_res.text
    pdf = client.get("/api/compliance/reports/changes?format=pdf")
    assert pdf.content.startswith(b"%PDF-1.4") and pdf.content.rstrip().endswith(b"%%EOF")
    log = client.get("/api/audit?limit=20").json()
    assert any("exported the Change history report as PDF" in (a["detail"] or "") for a in log)

    assert client.get("/api/compliance/reports/nope").status_code == 400
    assert client.get("/api/compliance/reports/changes?since=garbage").status_code == 400
    assert client.get("/api/compliance/reports/changes?since=2030-01-02&until=2030-01-01").status_code == 400


def test_period_filters_changes(client):
    _setup(client)
    from app import store
    with store.connect() as conn:
        conn.execute("INSERT INTO audit_log (at, username, method, path, status, detail) VALUES (?, 'old', 'POST', '/api/x', 200, 'ancient change')",
                     (_old(200),))
    rows = client.get("/api/compliance/reports/changes").json()["rows"]
    assert not any(r["what"] == "ancient change" for r in rows)
    since = _old(300)[:10]
    rows = client.get(f"/api/compliance/reports/changes?since={since}").json()["rows"]
    assert any(r["what"] == "ancient change" for r in rows)


def test_sign_ins_report_counts_failures(client):
    _setup(client)
    client.post("/api/auth/login", json={"username": "ada", "password": "wrong"})
    out = client.get("/api/compliance/reports/sign_ins").json()
    assert any(r["result"] == "failed" for r in out["rows"])
    assert {s["label"] for s in out["summary"]} >= {"Sign-ins", "Failed"}


def test_retention_settings_rules_and_purge(client):
    _setup(client)
    from app import store

    assert client.put("/api/retention", headers=H, json={"audit_days": 7}).status_code == 400
    assert client.put("/api/retention", headers=H, json={"hold": True}).status_code == 400
    res = client.put("/api/retention", headers=H, json={"audit_days": 90, "runs_days": 30, "run_log_days": 7})
    assert res.status_code == 200 and res.json()["settings"]["audit_days"] == 90

    with store.connect() as conn:
        conn.execute("INSERT INTO audit_log (at, username, method, path, status) VALUES (?, 'a', 'POST', '/api/old', 200)", (_old(120),))
        conn.execute("INSERT INTO audit_log (at, username, method, path, status) VALUES (?, 'a', 'POST', '/api/new', 200)", (_old(5),))
    prev = client.post("/api/retention/preview", headers=H).json()
    assert next(k for k in prev["kinds"] if k["key"] == "audit_days")["would_delete"] == 1

    # a legal hold stops the purge
    assert client.put("/api/retention", headers=H, json={"hold": True, "hold_reason": "case 12"}).status_code == 200
    assert "Legal hold" in client.post("/api/retention/run", headers=H).json()["skipped"]
    assert client.put("/api/retention", headers=H, json={"hold": False}).status_code == 200

    out = client.post("/api/retention/run", headers=H).json()
    assert out["deleted"]["audit_days"] == 1
    paths = {a["path"] for a in client.get("/api/audit?limit=200").json()}
    assert "/api/old" not in paths and "/api/new" in paths
    assert client.get("/api/retention").json()["history"][0]["deleted"]["audit_days"] == 1


def test_run_log_retention_keeps_the_run(client, tmp_path):
    _setup(client)
    from app import retention, store

    with store.connect() as conn:
        conn.execute("INSERT INTO projects (name, path, created_at) VALUES ('p', ?, ?)", (str(tmp_path), store.now()))
        pid = conn.execute("SELECT id FROM projects").fetchone()["id"]
        conn.execute("INSERT INTO runs (project_id, command, status, started_at, finished_at, log) VALUES (?, 'build', 'success', ?, ?, 'lots of log')",
                     (pid, _old(40), _old(40)))
    retention.save({"run_log_days": 7})
    retention.purge_app_data("tester")
    with store.connect() as conn:
        row = conn.execute("SELECT log, status FROM runs").fetchone()
    assert row["log"] == "" and row["status"] == "success"


def test_rule_validation(client):
    _setup(client)
    from app import store
    with store.connect() as conn:
        conn.execute("INSERT INTO projects (name, path, created_at) VALUES ('p', '/tmp', ?)", (store.now(),))
        pid = conn.execute("SELECT id FROM projects").fetchone()["id"]
    good = {"project_id": pid, "schema": "raw", "table": "events", "column": "created_at", "keep_days": 90}
    assert client.post("/api/retention/rules", headers=H, json=good).status_code == 201
    for bad in ({"table": 'events"; drop table x; --'}, {"keep_days": 0}, {"max_delete_pct": 0}, {"column": "a b"}):
        assert client.post("/api/retention/rules", headers=H, json={**good, **bad}).status_code == 400, bad
    rules = client.get("/api/retention").json()["rules"]
    assert len(rules) == 1 and rules[0]["project"] == "p"
    rid = rules[0]["id"]
    assert client.put(f"/api/retention/rules/{rid}", headers=H, json={**good, "keep_days": 30}).json()["keep_days"] == 30
    assert client.delete(f"/api/retention/rules/{rid}", headers=H).status_code == 200
    assert client.get("/api/retention").json()["rules"] == []


def test_table_rule_runs_with_safety_limit(client, monkeypatch):
    _setup(client)
    from app import connections, retention, store

    db = duckdb.connect(":memory:")
    db.execute("CREATE SCHEMA raw")
    db.execute("CREATE TABLE raw.events (id INTEGER, created_at TIMESTAMP)")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = [(i, now - timedelta(days=200)) for i in range(2)] + [(i + 2, now - timedelta(days=i)) for i in range(8)]
    db.executemany("INSERT INTO raw.events VALUES (?, ?)", rows)

    def fake_query(view, sql, params=(), limit=1000, portable=False, write=False):
        cur = db.execute(sql)
        cols = [d[0] for d in cur.description or []]
        return {"columns": cols, "rows": [dict(zip(cols, r)) for r in cur.fetchall()] if cols else []}

    monkeypatch.setattr(connections, "query", fake_query)
    monkeypatch.setattr(retention, "_view", lambda rule: {})
    with store.connect() as conn:
        conn.execute("INSERT INTO projects (name, path, created_at) VALUES ('p', '/tmp', ?)", (store.now(),))
        pid = conn.execute("SELECT id FROM projects").fetchone()["id"]
    rule = retention.add_rule({"project_id": pid, "schema": "raw", "table": "events", "column": "created_at",
                               "keep_days": 90, "max_delete_pct": 10})
    info = retention.preview_rule(rule)
    assert info == {"total_rows": 10, "would_delete": 2, "percent": 20.0, "over_limit": True}

    # an automatic run refuses to delete 20% when the limit is 10%; a forced run does it
    skipped = retention.run_rule(rule, "scheduler")
    assert skipped["deleted"] == 0 and "safety limit" in skipped["error"]
    assert db.execute("SELECT COUNT(*) FROM raw.events").fetchone()[0] == 10
    done = retention.run_rule(retention.get_rule(rule["id"]), "ada", force=True)
    assert done["deleted"] == 2 and db.execute("SELECT COUNT(*) FROM raw.events").fetchone()[0] == 8
    assert retention.get_rule(rule["id"])["last_run"]["deleted"] == 2

    retention.save({"hold": True, "hold_reason": "case 7"})
    with pytest.raises(retention.RetentionError):
        retention.run_rule(rule, "ada", force=True)
