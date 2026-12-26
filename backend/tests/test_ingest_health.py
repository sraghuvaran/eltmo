"""Sync health for dlt pipelines: freshness, rows per load, schema changes and their alerts."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from test_enterprise import repo  # noqa: F401
from test_ingest import _wait, client, project  # noqa: F401

from app import ingest_health as ih

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def line(rows, schema):
    return ih.MARKS[0] + json.dumps({"rows": rows, "schema": schema})


def test_parse_log_adds_rows_and_keeps_the_last_schema():
    log = "hello\n" + line({"a": 2}, {"a": {"id": "bigint"}}) + "\n" + line({"a": 3, "b": 1}, {"a": {"id": "bigint", "x": "text"}}) + "\nbye"
    out = ih.parse_log(log)
    assert out["rows"] == {"a": 5, "b": 1}
    assert out["schema"] == {"a": {"id": "bigint", "x": "text"}}
    assert ih.parse_log("no marker") is None
    assert ih.parse_log(ih.MARKS[0] + "{broken") is None


def test_schema_diff():
    old = {"a": {"id": "bigint", "n": "text"}, "gone": {"id": "bigint"}}
    new = {"a": {"id": "double", "n": "text", "added": "text"}, "fresh": {"id": "bigint"}}
    kinds = {(c["kind"], c["table"]) for c in ih.schema_diff(old, new)}
    assert kinds == {("type_changed", "a"), ("column_added", "a"), ("table_added", "fresh"), ("table_removed", "gone")}
    assert ih.schema_diff(new, new) == []


@pytest.fixture()
def view(tmp_path):
    (tmp_path / "ingest").mkdir()
    (tmp_path / "ingest" / "pipelines.yml").write_text("shop:\n  freshness_minutes: 60\n")
    return {"id": 1, "path": str(tmp_path), "workspace": "main"}


def run(i, status, minutes_ago, rows=None, schema=None):
    ts = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    ih._cache[i] = {"rows": rows, "schema": schema} if rows is not None else None
    return {"id": i, "status": status, "started_at": ts, "finished_at": ts, "elapsed": 1.0, "source": "app"}


def test_status_tables_and_schema_changes(view):
    s1 = {"orders": {"id": "bigint"}}
    s2 = {"orders": {"id": "bigint", "coupon": "text"}}
    runs = [run(3, "success", 10, {"orders": 4}, s2), run(2, "success", 100, {"orders": 6}, s1)]
    h = ih.pipeline_health(view, "shop", runs, NOW)
    assert h["status"] == "healthy" and h["stale_after_minutes"] == 60
    assert h["last_rows"] == 4
    t = h["tables"][0]
    assert (t["table"], t["rows_total"], t["last_rows"], t["loads"]) == ("orders", 10, 4, 2)
    assert [c["kind"] for c in h["schema_changes"]] == ["column_added"] and h["schema_changes"][0]["run_id"] == 3

    stale = ih.pipeline_health(view, "shop", [run(5, "success", 200, {"orders": 1}, s1)], NOW)
    assert stale["status"] == "stale" and stale["tables"][0]["stale"] is True
    failing = ih.pipeline_health(view, "shop", [run(7, "error", 1), run(6, "success", 5, {"orders": 1}, s1)], NOW)
    assert failing["status"] == "failing" and failing["last_success_at"]
    assert ih.pipeline_health(view, "shop", [], NOW)["status"] == "never"
    # default limit without a setting
    assert ih.stale_minutes(view, "other") == ih.DEFAULT_STALE_MINUTES


def test_alerts_once_per_condition(view, monkeypatch, tmp_path):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    sent = []
    monkeypatch.setattr(ih.alerts, "notify", lambda pid, event, alert, *a, **k: sent.append((event, alert["action"])))
    monkeypatch.setattr(ih.ingest, "discover", lambda v, with_runs=False: [{"name": "shop"}])
    s1 = {"orders": {"id": "bigint"}}
    s2 = {"orders": {"id": "bigint", "coupon": "text"}}
    state = {"runs": [run(2, "success", 500, {"orders": 1}, s1)]}
    monkeypatch.setattr(ih, "_runs_by_pipeline", lambda v: {"shop": state["runs"]})
    project = {"id": 1}
    ih.check_alerts(project, view, NOW)          # stale
    ih.check_alerts(project, view, NOW)          # nothing new
    assert sent == [("sync_stale", "trigger")]
    state["runs"] = [run(3, "success", 1, {"orders": 2}, s2), *state["runs"]]
    ih.check_alerts(project, view, NOW)          # recovered + a schema change
    assert ("sync_stale", "resolve") in sent and ("sync_schema_changed", "trigger") in sent
    n = len(sent)
    ih.check_alerts(project, view, NOW)
    assert len(sent) == n


def test_a_real_load_reports_rows_and_the_api_serves_them(client, project):
    pid, _ = project
    base = f"/api/projects/{pid}"
    first = client.get(f"{base}/ingest/health").json()
    assert first["pipelines"][0]["status"] == "never"
    res = client.post(f"{base}/ingest/support/run")
    assert res.status_code == 201, res.text
    assert _wait(client, res.json()["id"])["status"] == "success"
    h = client.get(f"{base}/ingest/health").json()
    p = h["pipelines"][0]
    assert p["status"] == "healthy" and p["last_rows"] == 3
    assert {t["table"]: t["last_rows"] for t in p["tables"]} == {"tickets": 2, "agents": 1}
    assert h["counts"]["healthy"] == 1
    loads = client.get(f"{base}/health").json()["loads"]  # the home page adds up the last day
    assert loads["rows"] == 3 and [x["status"] for x in loads["pipelines"]] == ["healthy"]


def test_each_environment_has_its_own_sync_health(view, monkeypatch, tmp_path):
    """A developer's view counts Development's job runs too; a staging view only its own loads,
    and its alerts are keyed and worded per environment."""
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    ih.store.init()
    seen = []
    monkeypatch.setattr(ih.store, "list_runs", lambda pid, n, workspace=None: seen.append(workspace) or
                        [{"id": 9 if workspace == "main" else 4, "command": "dlt run shop", "status": "success"}])
    dev = {**view, "workspace": "Admin"}
    assert [r["id"] for r in ih._runs_by_pipeline(dev)["shop"]] == [9, 4] and seen == ["Admin", "main"]
    seen.clear()
    stage = {**view, "workspace": "env:Staging", "environment": {"id": 2, "name": "Staging"}}
    assert [r["id"] for r in ih._runs_by_pipeline(stage)["shop"]] == [4] and seen == ["env:Staging"]

    sent = []
    monkeypatch.setattr(ih.alerts, "notify", lambda pid, event, alert, *a, **k: sent.append(alert))
    monkeypatch.setattr(ih.ingest, "discover", lambda v, with_runs=False: [{"name": "shop"}])
    monkeypatch.setattr(ih, "_runs_by_pipeline", lambda v: {"shop": [run(2, "success", 500, {"orders": 1}, {})]})
    ih.check_alerts({"id": 1}, view, NOW)
    ih.check_alerts({"id": 1}, stage, NOW)
    assert [a["key"] for a in sent] == ["eltmo-sync-1-shop-sync_stale", "eltmo-sync-1-shop-env2-sync_stale"]
    assert "in Staging" in sent[1]["summary"] and "in Staging" not in sent[0]["summary"]
