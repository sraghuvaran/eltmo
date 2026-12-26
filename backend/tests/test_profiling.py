"""Data profiling, test suggestions, Elementary monitors, failing rows and quality scores (DuckDB, no dbt needed)."""
from __future__ import annotations

import json

import duckdb
import pytest
from fastapi.testclient import TestClient

M = "model.shop."


def _test(name, model, column, kind, kwargs=None, namespace=None, sql=None):
    return {"resource_type": "test", "name": name, "column_name": column, "package_name": "shop",
            "original_file_path": "models/schema.yml", "config": {}, "compiled_code": sql,
            "test_metadata": {"name": kind, "namespace": namespace, "kwargs": kwargs or {}},
            "attached_node": M + model, "depends_on": {"nodes": [M + model]}}


MANIFEST = {
    "metadata": {"project_name": "shop", "dbt_version": "1.9.1"},
    "nodes": {
        M + "orders": {"resource_type": "model", "package_name": "shop", "name": "orders", "database": "dev",
                       "schema": "main", "alias": "orders", "config": {"materialized": "table"},
                       "original_file_path": "models/marts/orders.sql", "patch_path": "shop://models/schema.yml",
                       "columns": {"id": {}, "customer_id": {}, "status": {}, "amount": {}, "created_at": {}}},
        M + "customers": {"resource_type": "model", "package_name": "shop", "name": "customers", "database": "dev",
                          "schema": "main", "alias": "customers", "config": {"materialized": "table"},
                          "original_file_path": "models/marts/customers.sql", "columns": {"id": {}, "name": {}}},
        M + "ephemeral_thing": {"resource_type": "model", "package_name": "shop", "name": "ephemeral_thing",
                                "config": {"materialized": "ephemeral"}, "original_file_path": "models/e.sql"},
        "test.shop.unique_orders_id": _test("unique_orders_id", "orders", "id", "unique", sql=(
            "select id as unique_field, count(*) as n from main.orders where id is not null group by id having count(*) > 1")),
        "test.shop.status_ok": _test("status_ok", "orders", "status", "accepted_values", {"values": ["a"]}, sql=(
            "select * from main.orders where status not in ('paid', 'open', 'refunded')")),
        "test.shop.vol": _test("vol", "orders", None, "volume_anomalies", {}, "elementary"),
    },
    "sources": {}, "macros": {"macro.dbt_utils.accepted_range": {}, "macro.elementary.x": {}},
}
SCHEMA = """# orders is the core table
models:
  - name: orders   # keep this comment
    columns:
      - name: id
        data_tests:
          - unique
"""


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    folder = tmp_path / "shop"
    (folder / "target").mkdir(parents=True)
    (folder / "models").mkdir()
    (folder / "dbt_project.yml").write_text("name: shop\nversion: '1.0'\nprofile: shop\n")
    (folder / "profiles.yml").write_text(
        "shop:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: dev.duckdb\n      schema: main\n")
    (folder / "models" / "schema.yml").write_text(SCHEMA)
    con = duckdb.connect(str(folder / "dev.duckdb"))
    con.execute("""create table orders as select i id, 1 + i % 20 customer_id,
        case i % 3 when 0 then 'paid' when 1 then 'open' else 'refunded' end status,
        (i * 1.5)::double amount, timestamp '2024-01-01 00:00:00' + to_hours(i) created_at from range(1, 1001) t(i)""")
    con.execute("insert into orders select 5000, null, 'void', -3, null")  # a failing status and a null
    con.execute("create table customers as select i id, 'n' || i name from range(1, 21) t(i)")
    con.close()
    (folder / "target" / "manifest.json").write_text(json.dumps(MANIFEST))
    from app import main

    with TestClient(main.app) as c:
        res = c.post("/api/projects", json={"path": str(folder)})
        assert res.status_code in (200, 201), res.text
        yield c, res.json()["id"], folder


def test_profile_a_model_and_its_history(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}/profiling"
    ov = c.get(base).json()
    assert {n["name"] for n in ov["nodes"]} == {"orders", "customers"}  # ephemeral models have no table
    res = c.post(f"{base}/run", json={"uids": [M + "orders"]}).json()["profile"]
    assert res["row_count"] == 1001 and not res["sampled"] and res["environment"] == "Development"
    cols = {x["name"]: x for x in res["columns"]}
    assert cols["id"]["flags"] == ["unique"] and cols["id"]["distinct"] == 1001
    assert cols["customer_id"]["null_pct"] == 0.1 and cols["customer_id"]["min"] == 1 and cols["customer_id"]["max"] == 20
    assert cols["status"]["distinct"] == 4 and {t["value"] for t in cols["status"]["top"]} == {"paid", "open", "refunded", "void"}
    assert cols["amount"]["negatives"] == 1 and len(cols["amount"]["hist"]) == 10
    assert sum(b["count"] for b in cols["amount"]["hist"]) == 1001
    assert cols["created_at"]["kind"] == "time" and cols["created_at"]["min"].startswith("2024-01-01")
    # a second profile after the table changed shows what moved
    con = duckdb.connect(str(folder / "dev.duckdb"))
    con.execute("delete from orders where id > 400")
    con.close()
    c.post(f"{base}/run", json={"uids": [M + "orders"]})
    hist = c.get(f"{base}/node", params={"uid": M + "orders"}).json()
    assert [t["rows"] for t in hist["trend"]] == [1001, 400]
    assert any("Row count fell" in ch["text"] for ch in hist["changes"])
    assert c.get(base).json()["nodes"][-1]["profile"] is not None


def test_sampling_reads_a_sample_of_big_tables(shop):
    c, pid, folder = shop
    con = duckdb.connect(str(folder / "dev.duckdb"))
    con.execute("create or replace table customers as select i id, 'n' || i name from range(1, 300001) t(i)")
    con.close()
    res = c.post(f"/api/projects/{pid}/profiling/run",
                 json={"uids": [M + "customers"], "sample_rows": 20000}).json()["profile"]
    assert res["row_count"] == 300000 and res["sampled"] and 0 < res["sample_rows"] < 100000
    assert res["columns"][0]["non_null"] == res["sample_rows"]


def test_batch_run_and_settings(shop):
    import time

    c, pid, _ = shop
    base = f"/api/projects/{pid}/profiling"
    assert c.put(f"{base}/settings", json={"schedule": "nope"}).status_code == 400
    assert c.put(f"{base}/settings", json={"sample_rows": 5}).status_code == 400
    s = c.put(f"{base}/settings", json={"enabled": True, "schedule": "0 3 * * *", "sample_rows": 50000}).json()
    assert s["enabled"] and s["sample_rows"] == 50000
    assert c.post(f"{base}/run", json={"all": True}).json()["batch"]["state"] == "running"
    for _ in range(100):
        batch = c.get(base).json()["batch"]
        if batch["state"] != "running":
            break
        time.sleep(0.1)
    assert batch["state"] == "done" and batch["done"] == 2 and not batch["failed"]


def test_suggestions_and_writing_them_into_yaml(shop):
    c, pid, folder = shop
    c.post(f"/api/projects/{pid}/profiling/run", json={"uids": [M + "orders"]})
    sug = c.get(f"/api/projects/{pid}/dataquality/suggestions", params={"uid": M + "orders"}).json()
    found = {(s["column"], s["test"]): s for s in sug["suggestions"]}
    assert ("id", "not_null") in found and ("id", "unique") not in found  # unique is already tested
    assert ("customer_id", "not_null") not in found  # it has a null
    assert found[("customer_id", "relationships")]["args"] == {"to": "ref('customers')", "field": "id"}
    assert ("status", "accepted_values") not in found  # the model already has one
    assert {t["test"] for t in sug["existing"]} == {"unique", "accepted_values", "volume_anomalies"}
    assert ("amount", "accepted_range") not in found  # amount has a negative
    items = [{"test": "not_null", "column": "id"},
             {"test": "accepted_values", "column": "status", "args": {"values": ["paid", "open"]}},
             {"test": "unique", "column": "id"}]
    out = c.post(f"/api/projects/{pid}/dataquality/tests", json={"uid": M + "orders", "items": items}).json()
    assert [a["test"] for a in out["added"]] == ["not_null", "accepted_values"] and out["skipped"][0]["test"] == "unique"
    text = (folder / "models" / "schema.yml").read_text()
    assert "# keep this comment" in text and "# orders is the core table" in text
    assert "arguments:" not in text and "- not_null" in text  # dbt 1.9 takes flat arguments
    from app import dataquality

    assert dataquality._test_item("accepted_values", None, {"values": ["a"]}, "arguments") == \
        {"accepted_values": {"arguments": {"values": ["a"]}}}  # dbt 1.10+
    again = c.post(f"/api/projects/{pid}/dataquality/tests", json={"uid": M + "orders", "items": items[:1]}).json()
    assert again["added"] == []


def test_monitors_are_written_for_elementary(shop):
    c, pid, folder = shop
    c.post(f"/api/projects/{pid}/profiling/run", json={"uids": [M + "orders"]})
    mon = c.get(f"/api/projects/{pid}/dataquality/monitors", params={"uid": M + "orders"}).json()
    assert mon["installed"] and mon["timestamp_column"] == "created_at"
    assert {m["test"] for m in mon["existing"]} == {"volume_anomalies"}
    avail = {(m["test"], m["column"]) for m in mon["available"]}
    assert ("freshness_anomalies", None) in avail and ("schema_changes", None) in avail
    assert ("volume_anomalies", None) not in avail and ("column_anomalies", "amount") in avail
    item = next(m for m in mon["available"] if m["test"] == "freshness_anomalies")
    assert item["args"] == {"anomaly_sensitivity": 3, "timestamp_column": "created_at"}
    out = c.post(f"/api/projects/{pid}/dataquality/tests", json={"uid": M + "orders", "items": [
        {"test": "freshness_anomalies", "args": item["args"]}, {"test": "schema_changes"}]}).json()
    assert len(out["added"]) == 2
    text = (folder / "models" / "schema.yml").read_text()
    assert "elementary.freshness_anomalies" in text and "- elementary.schema_changes" in text


def test_failing_rows(shop):
    c, pid, _ = shop
    base = f"/api/projects/{pid}/dataquality"
    res = c.post(f"{base}/failing-rows", json={"test_uid": "test.shop.status_ok"}).json()
    assert res["total"] == 1 and res["rows"][0][res["columns"].index("status")] == "void"
    assert c.post(f"{base}/failing-rows", json={"test_uid": "test.shop.unique_orders_id"}).json()["total"] == 0
    assert c.post(f"{base}/failing-rows", json={"test_uid": M + "orders"}).status_code == 400
    assert c.post(f"{base}/failing-rows", json={"test_uid": "test.shop.vol"}).status_code == 400  # no SQL compiled yet


def test_scores_by_model_and_domain(shop):
    from app import store

    c, pid, _ = shop
    run = store.create_run(pid, "build", workspace="main")
    store.attach_run_results(run, {"metadata": {}, "results": [
        {"unique_id": "test.shop.unique_orders_id", "status": "pass", "execution_time": 1, "timing": []},
        {"unique_id": "test.shop.status_ok", "status": "fail", "execution_time": 1, "timing": []}]}, {})
    store.finish_run(run, "success", 0, 1)
    c.post(f"/api/projects/{pid}/profiling/run", json={"all": True})
    import time
    time.sleep(1)
    data = c.get(f"/api/projects/{pid}/dataquality/scores").json()
    cards = {m["name"]: m for m in data["models"]}
    assert cards["orders"]["failing"] == 1 and cards["orders"]["tests"] == 3
    assert cards["orders"]["score"] > cards["customers"]["score"] or cards["customers"]["parts"]["profile"] > 0
    assert "1 of 2 tests failing" in cards["orders"]["issues"]
    assert cards["customers"]["issues"][0] == "No tests"
    assert {d["domain"] for d in data["domains"]} == {"unassigned"} or data["domains"]
    assert data["history"] and data["history"][-1]["score"] == data["score"]
    listing = c.get(f"/api/projects/{pid}/dataquality/tests").json()["tests"]
    assert listing[0]["name"] == "status_ok" and listing[0]["status"] == "fail"


def test_sensitive_values_are_masked_for_people_without_access(shop, monkeypatch):
    from app import governance

    c, pid, _ = shop
    base = f"/api/projects/{pid}"
    c.post(f"{base}/profiling/run", json={"uids": [M + "orders"]})
    monkeypatch.setattr(governance, "can_see_sensitive", lambda user, project: False)
    monkeypatch.setattr(governance, "masked_names", lambda project, uids=None: {"status", "amount"})
    cols = {x["name"]: x for x in c.get(f"{base}/profiling/node", params={"uid": M + "orders"}).json()["latest"]["columns"]}
    assert cols["status"]["masked"] and "top" not in cols["status"] and "min" not in cols["amount"]
    assert cols["customer_id"]["min"] == 1 and "masked" not in cols["customer_id"]
    sug = c.get(f"{base}/dataquality/suggestions", params={"uid": M + "orders"}).json()
    assert not any(s["test"] == "accepted_values" and s["column"] == "status" for s in sug["suggestions"])
    res = c.post(f"{base}/dataquality/failing-rows", json={"test_uid": "test.shop.status_ok"}).json()
    assert "status" in res["masked"] and res["rows"][0][res["columns"].index("status")] == governance.MASK


# ---- incremental profiling --------------------------------------------------------------------------

def _with_source(folder, **extra):
    """Add a dlt-loaded source (raw.events) and an incremental model to the manifest."""
    m = json.loads(json.dumps(MANIFEST))
    m["sources"] = {"source.shop.raw.events": {"resource_type": "source", "package_name": "shop", "source_name": "raw",
                                               "name": "events", "schema": "main", "identifier": "events", **extra}}
    m["nodes"][M + "inc"] = {"resource_type": "model", "package_name": "shop", "name": "inc", "schema": "main",
                             "alias": "inc", "config": {"materialized": "incremental"}, "original_file_path": "models/inc.sql",
                             "raw_code": "select * from x {% if is_incremental() %} where loaded_at > "
                                         "(select max(loaded_at) from {{ this }}) {% endif %}"}
    (folder / "target" / "manifest.json").write_text(json.dumps(m))


def _load(folder, sql):
    con = duckdb.connect(str(folder / "dev.duckdb"))
    con.execute(sql)
    con.close()


def test_incremental_profile_reads_only_new_rows_and_matches_a_full_one(shop):
    c, pid, folder = shop
    _with_source(folder)
    _load(folder, """create table events as select i id, ['a','b','c'][1 + i % 3] kind, (i % 7)::double amount,
        case when i % 10 = 0 then null else 'x' || i end note, '1700000000.1' _dlt_load_id from range(1, 501) t(i)""")
    base = f"/api/projects/{pid}/profiling"
    first = c.post(f"{base}/run", json={"uids": ["source.shop.raw.events"]}).json()["profile"]
    assert first["mode"] == "full" and first["details"]["watermark"] == "_dlt_load_id"
    assert first["details"]["why_full"] == "First profile"
    _load(folder, """insert into events select i, ['a','b','d'][1 + i % 3], (i % 11)::double, 'y' || i,
        '1700000100.2' from range(501, 801) t(i)""")
    inc = c.post(f"{base}/run", json={"uids": ["source.shop.raw.events"]}).json()["profile"]
    assert inc["mode"] == "incremental" and inc["details"]["new_rows"] == 300 and inc["row_count"] == 800
    full = c.post(f"{base}/run", json={"uids": ["source.shop.raw.events"], "full": True}).json()["profile"]
    assert full["mode"] == "full" and full["details"]["why_full"] == "Asked for a full profile"
    a, b = {x["name"]: x for x in inc["columns"]}, {x["name"]: x for x in full["columns"]}
    for name in ("id", "kind", "amount", "note"):
        for key in ("non_null", "null_pct", "distinct", "min", "max", "min_len", "max_len", "zeros", "flags"):
            assert a[name].get(key) == b[name].get(key), (name, key)
        for key in ("mean", "stddev", "avg_len"):
            if b[name].get(key) is not None:
                assert abs(a[name][key] - b[name][key]) < 1e-3, (name, key)
    assert a["kind"]["top"] == b["kind"]["top"] and a["id"]["flags"] == ["unique"]
    assert sum(x["count"] for x in a["amount"]["hist"]) == 800
    # nothing new: no rows read, the same statistics
    same = c.post(f"{base}/run", json={"uids": ["source.shop.raw.events"]}).json()["profile"]
    assert same["mode"] == "unchanged" and same["row_count"] == 800
    # a duplicate key among the new rows is found although only new rows are read
    _load(folder, "insert into events select 5, 'a', 1, 'z', '1700000200.3'")
    dup = c.post(f"{base}/run", json={"uids": ["source.shop.raw.events"]}).json()["profile"]
    assert dup["mode"] == "incremental" and "unique" not in {x["name"]: x for x in dup["columns"]}["id"]["flags"]
    hist = c.get(f"{base}/node", params={"uid": "source.shop.raw.events"}).json()
    assert any("used to be unique" in ch["text"] for ch in hist["changes"])
    assert hist["latest"]["mode"] == "incremental" and "sum" not in hist["latest"]["columns"][0]


def test_updates_deletes_and_new_columns_fall_back_to_a_full_profile(shop):
    c, pid, folder = shop
    _with_source(folder)
    _load(folder, "create table events as select i id, '1700000000.1' _dlt_load_id from range(1, 101) t(i)")
    run = lambda **kw: c.post(f"/api/projects/{pid}/profiling/run",  # noqa: E731
                              json={"uids": ["source.shop.raw.events"], **kw}).json()["profile"]
    run()
    _load(folder, "update events set _dlt_load_id = '1700000500.1' where id < 5")  # a dlt merge rewrites rows
    res = run()
    assert res["mode"] == "full" and "changed or deleted" in res["details"]["why_full"]
    _load(folder, "alter table events add column extra int")
    res = run()
    assert res["mode"] == "full" and "Columns were added" in res["details"]["why_full"]


def test_watermark_choice_and_per_environment_settings(shop):
    c, pid, folder = shop
    _with_source(folder, loaded_at_field="loaded_at")
    _load(folder, "create table events as select i id, timestamp '2024-01-01' + to_hours(i) loaded_at from range(1, 50) t(i)")
    _load(folder, "create table inc as select i id, timestamp '2024-01-01' + to_hours(i) loaded_at from range(1, 50) t(i)")
    base = f"/api/projects/{pid}/profiling"
    w = c.get(f"{base}/watermark", params={"uid": "source.shop.raw.events"}).json()
    assert w["column"] == "loaded_at" and "loaded_at_field" in w["why"]
    assert c.get(f"{base}/watermark", params={"uid": M + "inc"}).json()["column"] == "loaded_at"
    w = c.get(f"{base}/watermark", params={"uid": M + "orders"}).json()  # a table model is rebuilt each run
    assert w["column"] is None and "Pick a column" in w["why"]
    c.put(f"{base}/settings", json={"watermarks": {M + "orders": "created_at", "source.shop.raw.events": ""}})
    assert c.get(f"{base}/watermark", params={"uid": M + "orders"}).json()["column"] == "created_at"
    assert c.get(f"{base}/watermark", params={"uid": "source.shop.raw.events"}).json()["column"] is None
    run = lambda: c.post(f"{base}/run", json={"uids": [M + "orders"]}).json()["profile"]  # noqa: E731
    run()
    _load(folder, "insert into orders select 6000, 3, 'paid', 2.5, timestamp '2030-01-01'")
    assert run()["mode"] == "incremental"
    c.put(f"{base}/settings", json={"watermarks": {M + "orders": None}})  # back to automatic
    assert c.get(f"{base}/watermark", params={"uid": M + "orders"}).json()["choice"] is None
    s = c.put(f"{base}/settings", json={"enabled": True, "full_every_days": 3}).json()
    assert s["enabled"] and s["full_every_days"] == 3 and c.get(base).json()["next_run"]


def test_legacy_project_wide_settings_carry_over_to_their_environment(shop):
    from app import profiling, store

    _c, pid, _ = shop
    store.set_setting(f"profiling:{pid}", json.dumps({"enabled": True, "schedule": "0 2 * * *"}))
    assert profiling.settings(pid, None)["schedule"] == "0 2 * * *"


def test_incremental_column_is_read_from_the_model_sql():
    from app import profiling

    sql = "select * from s {% if is_incremental() %} where updated_at >= (select coalesce(max(updated_at), '1900-01-01') from {{ this }}) {% endif %}"
    assert profiling._incremental_column(sql) == "updated_at"
    assert profiling._incremental_column("select 1") is None


def test_incremental_profile_of_a_sampled_table_samples_the_new_rows_alike(shop):
    c, pid, folder = shop
    _with_source(folder)
    _load(folder, "create table events as select i id, '1700000000.1' _dlt_load_id from range(1, 200001) t(i)")
    run = lambda: c.post(f"/api/projects/{pid}/profiling/run",  # noqa: E731
                         json={"uids": ["source.shop.raw.events"], "sample_rows": 20000}).json()["profile"]
    first = run()
    assert first["sampled"] and first["mode"] == "full"
    _load(folder, "insert into events select i, '1700000900.1' from range(200001, 260001) t(i)")
    inc = run()
    assert inc["mode"] == "incremental" and inc["sampled"] and inc["row_count"] == 260000
    assert first["sample_rows"] < inc["sample_rows"] < 60000


def test_per_table_schedules_profile_only_picked_tables_each_on_its_own_time(shop):
    from datetime import datetime, timedelta, timezone

    from app import profiling, store

    c, pid, folder = shop
    base = f"/api/projects/{pid}/profiling"
    ov = c.get(base).json()
    assert ov["scheduled_count"] == 0 and not any(n["table"]["scheduled"] for n in ov["nodes"])  # nothing by default
    s = c.put(f"{base}/settings", json={"enabled": True, "schedule": "0 6 * * *", "tables": {
        M + "orders": {"scheduled": True, "schedule": "*/5 * * * *", "sample_rows": 5000},
        M + "customers": {"scheduled": True}}}).json()
    assert s["tables"][M + "orders"]["sample_rows"] == 5000 and s["since"]
    assert c.put(f"{base}/settings", json={"tables": {M + "orders": {"schedule": "nope"}}}).status_code == 400
    assert c.put(f"{base}/settings", json={"tables": {M + "orders": {"sample_rows": 3}}}).status_code == 400
    ov = c.get(base).json()
    rows = {n["name"]: n["table"] for n in ov["nodes"]}
    assert rows["orders"]["scheduled"] and rows["orders"]["schedule"] == "*/5 * * * *" and rows["orders"]["next_run"]
    assert ov["scheduled_count"] == 2
    project = store.get_project(pid)
    view = profiling.view_for(project, None)
    env_id = profiling.env_of(view)["id"]
    cfg = profiling.settings(pid, env_id)
    soon = datetime.now(timezone.utc) + timedelta(minutes=6)
    assert profiling.due_tables(view, cfg, soon) == [M + "orders"]  # its own 5-minute schedule; customers waits for 6:00
    later = datetime.now(timezone.utc) + timedelta(days=1, minutes=6)
    assert set(profiling.due_tables(view, cfg, later)) == {M + "orders", M + "customers"}
    # profiled since the schedule fired: not due again; the table's own sample size is used
    res = c.post(f"{base}/run", json={"uids": [M + "orders"]}).json()["profile"]
    assert M + "orders" not in profiling.due_tables(view, profiling.settings(pid, env_id), datetime.now(timezone.utc))
    # taken off: off, even when every table is on the schedule
    c.put(f"{base}/settings", json={"all_tables": True, "tables": {M + "orders": {"scheduled": False}}})
    cfg = profiling.settings(pid, env_id)
    assert profiling.due_tables(view, cfg, later) == [M + "customers"]
    assert M + "orders" not in profiling.candidates(view, cfg)
    c.put(f"{base}/settings", json={"tables": {M + "orders": None}})
    assert M + "orders" not in profiling.settings(pid, env_id)["tables"]
    assert res["row_count"] == 1001


def test_a_legacy_schedule_that_was_on_keeps_profiling_every_table(shop):
    from app import profiling, store

    _c, pid, _ = shop
    store.set_setting(f"profiling:{pid}", json.dumps({"enabled": True}))
    assert profiling.settings(pid, None)["all_tables"]


def test_profiling_settings_follow_the_environment_picker():
    from app import auth

    assert not auth.follows_project_not_env("PUT", auth._P + "/profiling/settings")
    assert auth.follows_project_not_env("PUT", auth._P + "/contracts/settings")


def test_development_schedule_profiles_the_workspace_of_whoever_set_it(shop, monkeypatch):
    from app import environments, profiling, store

    c, pid, folder = shop
    project = store.get_project(pid)
    env_id = profiling.env_of(profiling.view_for(project, None))["id"]
    cfg = profiling.save_settings(pid, {"tables": {M + "orders": {"scheduled": True}}}, env_id, user_id=7)
    assert cfg["workspace_user"] == 7 and profiling.settings(pid, env_id)["workspace_user"] == 7
    seen = {}
    monkeypatch.setattr(store, "get_user", lambda uid: {"id": uid, "username": "dev7"})
    # the To do list also opens workspaces in the background, for nobody in particular: only a person counts
    monkeypatch.setattr(environments, "dev_view", lambda p, user, create=True: (seen.setdefault("user", user) if user else None) or p)
    profiling.view_for(project, None, profiling.settings(pid, env_id))
    assert seen["user"]["username"] == "dev7"  # a table picked on their branch is in their workspace, not main
