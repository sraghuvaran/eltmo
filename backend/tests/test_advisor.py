"""Model health scorecards, the performance and cost advisor, and cost tracking."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

P = "model.shop."


def _model(name, mat, desc="", cols=None, group=None, meta=None, contract=False):
    return {"resource_type": "model", "name": name, "original_file_path": f"models/marts/{name}.sql",
            "description": desc, "columns": cols or {}, "group": group,
            "config": {"materialized": mat, "meta": meta or {}}, "contract": {"enforced": contract},
            "depends_on": {"nodes": []}}


def _test(name, model, column, kind):
    return {"resource_type": "test", "name": name, "column_name": column, "test_metadata": {"name": kind},
            "depends_on": {"nodes": [P + model]}, "config": {}}


MANIFEST = {
    "metadata": {"project_name": "shop"},
    "nodes": {
        P + "big_table": _model("big_table", "table", "All orders", {"id": {"description": "Order id"}}, group="finance",
                              meta={"team": "orders", "domain": "sales"}),
        P + "heavy_view": _model("heavy_view", "view", "Joined orders", meta={"owner": "ana"}),
        P + "mart_a": _model("mart_a", "table"),
        P + "mart_b": _model("mart_b", "table", contract=True),
        P + "mart_c": _model("mart_c", "table", cols={"x": {}, "y": {"description": "why"}}),
        "test.shop.unique_big_table_id": _test("unique_big_table_id", "big_table", "id", "unique"),
        "test.shop.not_null_big_table_id": _test("not_null_big_table_id", "big_table", "id", "not_null"),
        "test.shop.slow_check": _test("slow_check", "mart_a", None, "expression_is_true"),
    },
    "sources": {}, "unit_tests": {},
    "exposures": {"exposure.shop.dash": {"depends_on": {"nodes": [P + "mart_a"]}}},
    "semantic_models": {"semantic_model.shop.b": {"depends_on": {"nodes": [P + "mart_b"]}}},
    "child_map": {
        P + "big_table": [P + "heavy_view", "test.shop.unique_big_table_id", "test.shop.not_null_big_table_id"],
        P + "heavy_view": [P + "mart_a", P + "mart_b", P + "mart_c"],
        P + "mart_a": ["test.shop.slow_check", "exposure.shop.dash"], P + "mart_b": ["semantic_model.shop.b"],
        P + "mart_c": [],
    },
}


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    folder = tmp_path / "shop"
    (folder / "target").mkdir(parents=True)
    (folder / "dbt_project.yml").write_text("name: shop\nversion: '1.0'\nprofile: shop\n")
    (folder / "target" / "manifest.json").write_text(json.dumps(MANIFEST))
    from app import main

    with TestClient(main.app) as c:
        res = c.post("/api/projects", json={"path": str(folder)})
        assert res.status_code in (200, 201), res.text
        yield c, res.json()["id"]


def _run(pid, results, days_ago=0, workspace="main", job_run_id=None):
    """Record one dbt run with these node results (unique_id, status, seconds[, bytes_billed])."""
    from app import store

    at = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    run_id = store.create_run(pid, "build", workspace=workspace, job_run_id=job_run_id)
    rr = {"metadata": {}, "results": [
        {"unique_id": r[0], "status": r[1], "execution_time": r[2],
         "timing": [{"name": "execute", "started_at": at, "completed_at": at}],
         "adapter_response": {"bytes_billed": r[3]} if len(r) > 3 else {}} for r in results]}
    store.attach_run_results(run_id, rr, {})
    store.finish_run(run_id, "success", 0, sum(r[2] for r in results))


def _history(pid):
    for days_ago in (10, 9):
        _run(pid, [(P + "big_table", "success", 90), (P + "heavy_view", "success", 1), (P + "mart_a", "success", 12),
                   (P + "mart_b", "success", 15), (P + "mart_c", "success", 20), ("test.shop.slow_check", "pass", 40),
                   ("test.shop.unique_big_table_id", "pass", 1), ("test.shop.not_null_big_table_id", "fail", 1)],
             days_ago)
    for days_ago in (2, 0):
        _run(pid, [(P + "big_table", "success", 95), (P + "heavy_view", "success", 1), (P + "mart_a", "success", 30),
                   (P + "mart_b", "success", 15), (P + "mart_c", "success", 20), ("test.shop.slow_check", "pass", 40),
                   ("test.shop.unique_big_table_id", "pass", 1), ("test.shop.not_null_big_table_id", "pass", 1)],
             days_ago, workspace="env:Production", job_run_id=None)


def test_scorecards(project):
    c, pid = project
    _history(pid)
    data = c.get(f"/api/projects/{pid}/scorecards").json()
    assert data["built"] and data["days"] == 30
    cards = {m["name"]: m for m in data["models"]}
    big = cards["big_table"]
    # 20 docs + 20 tests (no contract) + 25 * 10/12 reliability (4 builds, 8 test runs, 2 failed) + 15 fresh + 15 owner
    assert big["parts"] == {"documentation": 20, "tests": 20, "reliability": 21, "freshness": 15, "ownership": 15}
    assert big["score"] == 91 and big["grade"] == "A" and big["owner"] == "finance" and big["success_rate"] == 83.3
    assert any("2 failed builds or tests" in i["text"] for i in big["issues"])
    assert cards["heavy_view"]["owner"] == "ana"
    mart_c = cards["mart_c"]
    assert mart_c["parts"]["documentation"] == 5 and mart_c["parts"]["tests"] == 0
    assert {i["area"] for i in mart_c["issues"]} == {"documentation", "tests", "ownership"}
    assert cards["mart_b"]["parts"]["tests"] == 5  # an enforced contract, but no tests
    assert data["models"][0]["score"] <= data["models"][-1]["score"]  # worst first
    assert sum(data["grades"].values()) == 5 and data["issues_by_area"]["ownership"] == 11  # no owner, team or domain
    assert data["owners"][0]["owner"] == "No owner"
    # a model never built scores no reliability or freshness
    c2 = c.get(f"/api/projects/{pid}/scorecards?days=1").json()
    assert {m["name"]: m for m in c2["models"]}["big_table"]["parts"]["reliability"] == 25


def test_advisor_recommendations(project):
    c, pid = project
    _history(pid)
    c.put(f"/api/projects/{pid}/cost/settings", json={"per_hour": 3.6})
    data = c.get(f"/api/projects/{pid}/advisor").json()
    recs = {(r["kind"], r["name"]): r for r in data["recommendations"]}
    assert ("incremental", "big_table") in recs
    assert recs[("incremental", "big_table")]["monthly_saving"] > 0
    assert ("materialize", "heavy_view") in recs and "read by 3 models" in recs[("materialize", "heavy_view")]["detail"]
    assert ("regression", "mart_a") in recs and "up from 12 s" in recs[("regression", "mart_a")]["detail"]
    assert ("slow_test", "slow_check") in recs
    assert ("unused", "mart_c") in recs
    assert ("unused", "mart_a") not in recs and ("unused", "mart_b") not in recs  # an exposure / a metric reads them
    assert data["slowest"][0]["name"] == "big_table"
    savings = [r["monthly_saving"] or 0 for r in data["recommendations"]]
    assert savings == sorted(savings, reverse=True)


def test_cost_tracking(project):
    from app import advisor

    c, pid = project
    _history(pid)
    _run(pid, [(P + "mart_b", "success", 5, 2 * advisor.TIB)])  # a BigQuery-style result, priced by bytes
    unpriced = c.get(f"/api/projects/{pid}/cost").json()
    assert unpriced["priced"] is True and unpriced["total"] == 12.5  # 2 TiB at $6.25
    assert c.put(f"/api/projects/{pid}/cost/settings", json={"per_hour": -1}).status_code == 400
    assert c.put(f"/api/projects/{pid}/cost/settings", json={"currency": "dollars"}).status_code == 400
    s = c.put(f"/api/projects/{pid}/cost/settings", json={"per_hour": 3.6, "currency": "eur"}).json()
    assert s == {"per_hour": 3.6, "per_tib": 6.25, "currency": "EUR"}
    data = c.get(f"/api/projects/{pid}/cost").json()
    run_seconds = 2 * (90 + 1 + 12 + 15 + 20 + 40 + 1 + 1) + 2 * (95 + 1 + 30 + 15 + 20 + 40 + 1 + 1)
    assert data["warehouse_hours"] == round((run_seconds + 5) / 3600, 2)
    assert data["total"] == round(run_seconds / 1000 + 12.5, 2)  # $3.60 an hour = $0.001 a second
    assert data["by_source"]["jobs"] == round((95 + 1 + 30 + 15 + 20 + 40 + 1 + 1) * 2 / 1000, 2)
    assert len(data["daily"]) == 30 and data["daily"][-1]["cost"] > 0
    assert data["top"][0]["name"] == "mart_b"  # the 2 TiB query costs most
    assert data["span_days"] == 11 and abs(data["monthly_estimate"] - data["total"] / 11 * 30) < 0.02
    week = c.get(f"/api/projects/{pid}/cost?days=7").json()
    assert len(week["daily"]) == 7 and week["total"] < data["total"]
