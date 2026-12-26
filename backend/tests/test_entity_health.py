"""One data health status per entity, rolled up from runs, tests, freshness and contracts."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

P = "model.shop."
SRC = "source.shop.raw.orders"


def _model(name, parents, meta=None):
    return {"resource_type": "model", "name": name, "original_file_path": f"models/{name}.sql", "description": "",
            "columns": {}, "config": {"materialized": "table", "meta": meta or {}}, "depends_on": {"nodes": parents}}


def _test(name, model, kind="not_null"):
    return {"resource_type": "test", "name": name, "column_name": "id", "test_metadata": {"name": kind},
            "depends_on": {"nodes": [P + model]}, "config": {}}


MANIFEST = {
    "metadata": {"project_name": "shop"},
    "nodes": {
        SRC: {"resource_type": "source", "name": "orders", "source_name": "raw", "depends_on": {"nodes": []}},
        P + "stg": _model("stg", [SRC]),
        P + "mart": _model("mart", [P + "stg"]),
        P + "other": _model("other", []),
        P + "old": _model("old", [], {"freshness_hours": 12}),
        P + "never": _model("never", []),
        "test.shop.nn_stg": _test("nn_stg", "stg"),
        "test.shop.anom_other": _test("anom_other", "other", "volume_anomalies"),
    },
    "sources": {}, "unit_tests": {},
    "exposures": {"exposure.shop.dash": {"name": "dash", "depends_on": {"nodes": [P + "mart"]}}},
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
    (folder / "target" / "sources.json").write_text(json.dumps({"results": [
        {"unique_id": SRC, "status": "pass", "max_loaded_at_time_ago_in_s": 3600}]}))
    from app import entity_health, main

    with TestClient(main.app) as c:
        res = c.post("/api/projects", json={"path": str(folder)})
        assert res.status_code in (200, 201), res.text
        entity_health.invalidate()
        yield c, res.json()["id"], folder


def _run(pid, results):
    from app import entity_health, store

    run_id = store.create_run(pid, "build", workspace="main")
    at = datetime.now(timezone.utc).isoformat()
    store.attach_run_results(run_id, {"metadata": {}, "results": [
        {"unique_id": u, "status": s, "execution_time": 1,
         "timing": [{"name": "execute", "started_at": at, "completed_at": at}], "adapter_response": {}}
        for u, s in results]}, {})
    store.finish_run(run_id, "success", 0, 1)
    entity_health.invalidate()


def _by(c, pid):
    return {e["name"]: e for e in c.get(f"/api/projects/{pid}/entity-health").json()["entities"]}


def test_nothing_run_is_unknown(project):
    c, pid, _ = project
    data = c.get(f"/api/projects/{pid}/entity-health").json()
    assert data["built"] and data["total"] == 7
    assert data["counts"]["unknown"] == 7 - 1  # the source has a passing freshness result
    assert _by(c, pid)["orders"]["status"] == "healthy"


def test_failing_test_propagates_downstream(project):
    c, pid, _ = project
    _run(pid, [(P + "stg", "success"), (P + "mart", "success"), (P + "other", "success"),
               ("test.shop.nn_stg", "fail"), ("test.shop.anom_other", "warn")])
    by = _by(c, pid)
    assert by["stg"]["status"] == "failing" and "Tests" in by["stg"]["reason"]
    # mart built fine but reads a failing model; the dashboard reads mart
    assert by["mart"]["status"] == "warning" and by["mart"]["upstream_only"]
    assert by["mart"]["reason"] == "Upstream failing: stg"
    assert by["dash"]["status"] == "warning" and "Upstream failing" in by["dash"]["reason"]
    assert by["other"]["status"] == "warning"  # an anomaly monitor warns
    detail = c.get(f"/api/projects/{pid}/entity-health/entity", params={"uid": "exposure.shop.dash"}).json()
    assert [u["name"] for u in detail["upstream"]["failing"]] == ["stg"]
    stg = c.get(f"/api/projects/{pid}/entity-health/entity", params={"uid": P + "stg"}).json()
    assert {d["name"] for d in stg["downstream"]} == {"mart", "dash"} and stg["downstream_total"] == 2
    assert {s["key"] for s in stg["signals"]} == {"build", "freshness", "tests"}


def test_recovery_and_badges_on_catalog_and_lineage(project):
    c, pid, _ = project
    _run(pid, [(P + "stg", "success"), (P + "mart", "error"), ("test.shop.nn_stg", "pass")])
    by = _by(c, pid)
    assert by["stg"]["status"] == "healthy" and by["mart"]["status"] == "failing"
    assert by["dash"]["reason"] == "Upstream failing: mart"
    nodes = {n["name"]: n for n in c.get(f"/api/projects/{pid}/catalog").json()["nodes"]}
    assert nodes["mart"]["health"]["status"] == "failing" and nodes["stg"]["health"]["status"] == "healthy"
    graph = c.get(f"/api/projects/{pid}/lineage").json()
    assert {n["name"]: n["health"]["status"] for n in graph["nodes"] if n["name"] in ("stg", "mart")} == \
        {"stg": "healthy", "mart": "failing"}
    _run(pid, [(P + "mart", "success")])
    assert _by(c, pid)["dash"]["status"] == "healthy"


def test_source_freshness_and_model_age_limit(project):
    c, pid, folder = project
    (folder / "target" / "sources.json").write_text(json.dumps({"results": [{"unique_id": SRC, "status": "error"}]}))
    from app import entity_health

    entity_health.invalidate()
    by = _by(c, pid)
    assert by["orders"]["status"] == "failing"
    assert by["stg"]["status"] == "warning" and by["stg"]["own"] == "unknown"  # never built, and its source fails
    _run(pid, [(P + "stg", "success")])
    by = _by(c, pid)
    assert by["stg"]["status"] == "warning" and by["stg"]["reason"] == "Upstream failing: orders"


def test_history_snapshot(project):
    c, pid, _ = project
    from app import entity_health, store

    _run(pid, [(P + "stg", "success"), ("test.shop.nn_stg", "fail")])
    entity_health.snapshot(store.get_project(pid), store.latest_node_status(pid, "main"))
    detail = c.get(f"/api/projects/{pid}/entity-health/entity", params={"uid": P + "stg"}).json()
    assert [h["status"] for h in detail["history"]] == ["failing"]
    assert c.get(f"/api/projects/{pid}/entity-health").json()["history"][0]["failing"] == 1
    assert c.get(f"/api/projects/{pid}/entity-health/entity", params={"uid": "nope"}).status_code == 404


def test_node_history_follows_the_viewed_workspace(project):
    """A node's Runs tab shows the viewed environment's own runs, not another workspace's."""
    c, pid, _ = project
    from app import store

    def run(ws, status):
        rid = store.create_run(pid, f"build in {ws}", workspace=ws)
        at = datetime.now(timezone.utc).isoformat()
        store.attach_run_results(rid, {"metadata": {}, "results": [
            {"unique_id": P + "stg", "status": status, "execution_time": 1,
             "timing": [{"name": "execute", "started_at": at, "completed_at": at}], "adapter_response": {}}]}, {})
        store.finish_run(rid, "success", 0, 1)

    run("main", "success")
    run("env:Production", "error")
    run("dev:someone", "success")
    cmds = lambda scopes: sorted(h["command"] for h in store.node_history(pid, P + "stg", 30, scopes))
    assert cmds(["env:Production"]) == ["build in env:Production"]
    assert cmds(["main", "dev:someone"]) == ["build in dev:someone", "build in main"]
    assert len(cmds(None)) == 3


def test_quality_trend_is_kept_per_environment(project):
    c, pid, _ = project
    from app import store

    store.save_quality_snapshot(pid, "2026-12-13", 70, {})
    store.save_quality_snapshot(pid, "2026-12-13", 90, {}, "Production")
    store.save_quality_snapshot(pid, "2026-12-13", 80, {}, "Staging")
    got = lambda env: [(s["day"], s["score"]) for s in store.list_quality_snapshots(pid, 3650, env)]
    assert got(None) == got("Development") == [("2026-12-13", 70)]
    assert got("Production") == [("2026-12-13", 90)] and got("Staging") == [("2026-12-13", 80)]
    # the advisor and health pages read the viewed workspace's runs only
    assert store.node_results_since(pid, "2000-01-01", scopes=["env:Production"]) == []


def test_run_stats_follow_the_viewed_workspace(project):
    c, pid, _ = project
    from app import store

    for ws in ("main", "env:Production", "env:Production"):
        rid = store.create_run(pid, "build", workspace=ws)
        store.finish_run(rid, "success", 0, 1)
    assert store.project_stats(pid, 30)["totals"]["runs"] == 3
    assert store.project_stats(pid, 30, ["env:Production"])["totals"]["runs"] == 2
    assert store.project_stats(pid, 30, ["main"])["daily"][0]["runs"] == 1


def test_a_page_says_everything_that_is_wrong(project):
    from app import entity_health, store

    c, pid, folder = project
    (folder / "contracts").mkdir()
    (folder / "contracts" / "orders.yaml").write_text(
        "apiVersion: v3.0.2\nkind: DataContract\nname: stg_orders\nversion: 1.0.0\nstatus: draft\n"
        f"schema: [{{name: stg, properties: [{{name: id, logicalType: integer}}]}}]\ncustomProperties: [{{property: eltmo.target, value: {P}stg}}]\n")
    result = lambda **kw: {"id": kw["title"], "kind": "schema", "status": "warning", "severity": "warning", "column": None, **kw}  # noqa: E731
    store.save_contract_check(pid, "stg_orders", "1.0.0", "Development", "warning", {}, [
        result(title="amount", detail="DECIMAL", status="passed"),
        result(title="Contract hygiene", kind="lint", detail="Add a support channel"),
        result(title="id", detail="the unique test has not passed yet")], None)
    _run(pid, [(P + "stg", "success"), (P + "mart", "error"), (P + "other", "success"), ("test.shop.nn_stg", "pass"), ("test.shop.anom_other", "warn")])
    with store.connect() as conn:
        conn.execute("UPDATE run_nodes SET message = 'Database Error\n  no such column' WHERE unique_id = ?", (P + "mart",))
        conn.execute("UPDATE run_nodes SET message = 'Got 2 results' WHERE unique_id = 'test.shop.anom_other'")
    entity_health.invalidate()

    page = lambda uid: c.get(f"/api/projects/{pid}/catalog/node", params={"uid": uid}).json()["health"]  # noqa: E731
    stg = page(P + "stg")
    assert stg["reason"] == "Data contract: stg_orders: Add a support channel and 1 more"
    assert [p["text"] for p in stg["problems"]] == ["Add a support channel", "id: the unique test has not passed yet"]
    signals = c.get(f"/api/projects/{pid}/entity-health/entity", params={"uid": P + "stg"}).json()["signals"]
    assert [i["contract"] for s in signals if s["key"] == "contract" for i in s["items"]] == ["stg_orders", "stg_orders"]
    assert page(P + "mart")["problems"] == [{"label": "Latest build", "text": "Database Error no such column"}]
    assert page(P + "other")["problems"] == [{"label": "Anomaly monitors", "text": "anom_other: Got 2 results"}]
    # the dashboard has nothing of its own: it names what it reads
    assert [(p["label"], p["text"]) for p in page("exposure.shop.dash")["problems"]][0] == ("Upstream failing", "mart")
    # lists stay small
    assert all("problems" not in (n.get("health") or {}) for n in c.get(f"/api/projects/{pid}/catalog").json()["nodes"])
