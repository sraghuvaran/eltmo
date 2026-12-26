"""Data products, usage analytics and the deprecation workflow (DuckDB, no dbt)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import yaml
from test_contracts import MANIFEST, shop  # noqa: F401  (the fixture builds a small project)

from app import connections, usage, warehouses

ORDERS, CUSTOMERS, REPORT = "model.shop.orders", "model.shop.customers", "model.shop.report"


def _in(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%d")


def test_tables_are_read_out_of_sql_and_mapped_to_nodes():
    refs = usage.tables_in("with t as (select * from main.orders) select * from t join customers c on 1=1", "duckdb")
    assert refs == {("main", "orders"), ("", "customers")}
    assert usage.map_tables(MANIFEST, refs) == {ORDERS, CUSTOMERS}
    assert usage.tables_in("this is not sql ((", "duckdb") == set()


def test_sql_runs_are_counted_and_unused_models_are_found(shop):  # noqa: F811
    c, pid, _ = shop
    for _ in range(2):
        res = c.post(f"/api/projects/{pid}/sql/run", json={"sql": "select * from main.orders", "limit": 5})
        assert res.status_code == 200, res.text
    rep = c.get(f"/api/projects/{pid}/usage").json()
    by = {n["name"]: n for n in rep["nodes"]}
    assert by["orders"]["queries"] == 2 and by["orders"]["state"] == "active"
    assert by["report"]["state"] == "retirable" and by["report"]["queries"] == 0
    assert by["customers"]["state"] == "blocked" and any("Public" in b for b in by["customers"]["blockers"])
    assert rep["counts"]["retirable"] >= 1 and rep["enough_history"] is False
    one = c.get(f"/api/projects/{pid}/usage/node", params={"uid": ORDERS}).json()
    assert one["queries"] == 2 and len(one["series"]) == 30 and one["series"][-1]["queries"] == 2


def test_a_model_feeding_a_queried_model_is_not_retirable(shop):  # noqa: F811
    c, pid, _ = shop
    c.post(f"/api/projects/{pid}/sql/run", json={"sql": "select * from main.orders", "limit": 5})
    rep = c.get(f"/api/projects/{pid}/usage").json()
    by = {n["name"]: n for n in rep["nodes"]}
    assert by["orders"]["state"] == "active"
    # the source nobody queries directly feeds orders, which is queried: it must stay
    assert by["events"]["state"] == "blocked" and by["events"]["blockers"] == ["Feeds models that are still read"]


class _Log(warehouses.Adapter):
    type = "fake"
    dialect = "duckdb"

    def usage_log_sql(self, out, days):
        return "select 1"


def test_warehouse_query_log_is_read_once_and_skips_builders(shop, monkeypatch):  # noqa: F811
    c, pid, _ = shop
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    rows = [
        {"query_text": "select * from main.orders", "user_name": "BOB", "start_time": t0},
        {"query_text": "select * from main.orders o join main.customers c on 1=1", "user_name": "amy", "start_time": t0 + timedelta(minutes=1)},
        {"query_text": "select * from main.orders", "user_name": "svc_dbt", "start_time": t0 + timedelta(minutes=2)},
        {"query_text": '/* {"app": "dbt"} */ select * from main.customers', "user_name": "amy", "start_time": t0 + timedelta(minutes=3)},
    ]
    monkeypatch.setattr(connections, "adapter_for", lambda project, target=None: (_Log(), {"user": "svc_dbt"}))
    monkeypatch.setattr(connections, "query", lambda project, sql, params=(), limit=1000, **kw: {"columns": [], "rows": rows})
    res = c.post(f"/api/projects/{pid}/usage/sync").json()
    assert res["supported"] and not res["error"] and res["queries_read"] == 2
    by = {n["name"]: n for n in c.get(f"/api/projects/{pid}/usage").json()["nodes"]}
    assert by["orders"]["queries"] == 2 and sorted(by["orders"]["users"]) == ["amy", "bob"]
    assert by["customers"]["queries"] == 1 and by["orders"]["sources"] == {"warehouse": 2}
    again = c.post(f"/api/projects/{pid}/usage/sync").json()  # the same log again counts nothing new
    assert again["queries_read"] == 0
    assert {n["name"]: n for n in c.get(f"/api/projects/{pid}/usage").json()["nodes"]}["orders"]["queries"] == 2


def test_warehouses_without_a_log_say_so(shop):  # noqa: F811
    c, pid, _ = shop
    res = c.post(f"/api/projects/{pid}/usage/sync").json()
    assert res["supported"] is False
    assert c.get(f"/api/projects/{pid}/usage").json()["warehouse_log"]["supported"] is False


def test_usage_settings_are_saved(shop):  # noqa: F811
    c, pid, _ = shop
    res = c.put(f"/api/projects/{pid}/usage/settings", json={"unused_days": 90, "exclude_users": [" ETL ", "etl"]})
    assert res.status_code == 200 and res.json()["unused_days"] == 90 and res.json()["exclude_users"] == ["etl"]
    assert c.get(f"/api/projects/{pid}/usage", params={"days": 30}).json()["days"] == 30


# ---- data products ----------------------------------------------------------------------------

def test_data_product_files_describe_their_models(shop):  # noqa: F811
    c, pid, folder = shop
    body = {"name": "sales", "title": "Sales", "domain": "sales", "owner": "ana", "status": "active",
            "models": ["orders", CUSTOMERS, "ghost"], "contract": "orders", "targets": {"min_test_coverage": 0.8}}
    res = c.post(f"/api/projects/{pid}/products", json=body)
    assert res.status_code == 201, res.text
    assert any("ghost" in p for p in res.json()["problems"]) and any("no data contract" in p for p in res.json()["problems"])
    doc = yaml.safe_load((folder / "products" / "sales.yml").read_text())
    assert doc["kind"] == "DataProduct" and doc["models"] == ["orders", CUSTOMERS, "ghost"] and doc["targets"] == {"min_test_coverage": 0.8}

    got = c.get(f"/api/projects/{pid}/products/sales").json()
    assert {m["name"] for m in got["members"]} == {"orders", "customers"} and got["missing"] == ["ghost"]
    assert [r["name"] for r in got["readers"]] == ["report"] and got["targets"] == {"min_test_coverage": 0.8}
    checks = {k["key"]: k["ok"] for k in got["checklist"]}
    assert checks["owner"] and not checks["models"] and not checks["certified"] and got["ready"] is False
    assert "kind: DataProduct" in got["yaml"]

    over = c.get(f"/api/projects/{pid}/products").json()
    assert over["counts"]["products"] == 1 and over["domains"] == ["sales"]
    mine = c.get(f"/api/projects/{pid}/products/for-node", params={"uid": ORDERS}).json()
    assert [p["name"] for p in mine] == ["sales"]
    assert c.get(f"/api/projects/{pid}/products/for-node", params={"uid": REPORT}).json() == []


def test_data_product_names_and_edits(shop):  # noqa: F811
    c, pid, folder = shop
    assert c.post(f"/api/projects/{pid}/products", json={"name": "bad name", "models": ["orders"]}).status_code == 400
    assert c.post(f"/api/projects/{pid}/products", json={"name": "p1", "models": []}).status_code == 400
    assert c.post(f"/api/projects/{pid}/products", json={"name": "p1", "models": ["orders"]}).status_code == 201
    assert c.post(f"/api/projects/{pid}/products", json={"name": "p1", "models": ["orders"]}).status_code == 400
    res = c.put(f"/api/projects/{pid}/products/p1", json={"name": "p2", "models": ["orders"], "status": "active"})
    assert res.status_code == 200 and (folder / "products" / "p1.yml").exists()
    assert c.get(f"/api/projects/{pid}/products/p2").json()["status"] == "active"
    assert c.get(f"/api/projects/{pid}/products/nope").status_code == 404
    assert c.delete(f"/api/projects/{pid}/products/p2").status_code == 204
    assert c.get(f"/api/projects/{pid}/products").json()["products"] == []


# ---- deprecations -----------------------------------------------------------------------------

def test_deprecation_writes_yaml_names_who_is_affected_and_can_be_cancelled(shop):  # noqa: F811
    c, pid, folder = shop
    c.post(f"/api/projects/{pid}/sql/run", json={"sql": "select * from main.orders", "limit": 5})
    short = c.post(f"/api/projects/{pid}/deprecations", json={"uid": ORDERS, "remove_after": _in(3)})
    assert short.status_code == 400 and "at least 14 days" in short.json()["detail"]
    assert c.post(f"/api/projects/{pid}/deprecations", json={"uid": "model.shop.nope", "remove_after": _in(30)}).status_code == 400

    res = c.post(f"/api/projects/{pid}/deprecations", json={"uid": ORDERS, "remove_after": _in(30), "replaced_by": "orders_v2",
                                                            "reason": "Moving to v2"})
    assert res.status_code == 201, res.text
    dep = res.json()
    assert dep["impact"]["downstream"] == 1 and dep["status"] == "announced"
    who = {p["who"]: p["why"] for p in dep["notified"]}
    assert "ana" in who and "bo" in who  # the owner and the owner of report
    doc = yaml.safe_load((folder / "models" / "schema.yml").read_text())
    entry = next(m for m in doc["models"] if m["name"] == "orders")
    assert entry["deprecation_date"] == _in(30) and entry["meta"]["replaced_by"] == "orders_v2" \
        and entry["meta"]["certification"] == "deprecated"
    assert c.post(f"/api/projects/{pid}/deprecations", json={"uid": ORDERS, "remove_after": _in(40)}).status_code == 400  # already announced

    over = c.get(f"/api/projects/{pid}/deprecations").json()
    d = over["deprecations"][0]
    assert d["state"] == "announced" and d["days_left"] in (29, 30) and d["ready_to_remove"] is False
    assert any("still read" in b or "downstream" in b for b in d["blockers"]) and over["counts"]["announced"] == 1
    assert d["still_reading"] == [] or isinstance(d["still_reading"], list)
    ack = c.post(f"/api/projects/{pid}/deprecations/{d['id']}/acknowledge").json()
    assert len(ack["acks"]) == 1
    node = c.get(f"/api/projects/{pid}/deprecations/for-node", params={"uid": ORDERS}).json()
    assert node["announced"]["replaced_by"] == "orders_v2"
    reads = c.get(f"/api/projects/{pid}/deprecations/for-node", params={"uid": REPORT}).json()
    assert [w["name"] for w in reads["reads_deprecated"]] == ["orders"]

    done = c.post(f"/api/projects/{pid}/deprecations/{d['id']}/cancel").json()
    assert done["status"] == "cancelled"
    entry = next(m for m in yaml.safe_load((folder / "models" / "schema.yml").read_text())["models"] if m["name"] == "orders")
    assert "deprecation_date" not in entry and "replaced_by" not in (entry.get("meta") or {})
    assert c.post(f"/api/projects/{pid}/deprecations/{d['id']}/cancel").status_code == 400


def test_notice_period_is_a_setting_and_admins_can_force(shop):  # noqa: F811
    c, pid, _ = shop
    assert c.put(f"/api/projects/{pid}/deprecations/settings", json={"notice_days": 0}).json() == {"notice_days": 0}
    res = c.post(f"/api/projects/{pid}/deprecations", json={"uid": REPORT, "remove_after": _in(1)})
    assert res.status_code == 201, res.text
    assert c.post(f"/api/projects/{pid}/deprecations", json={"uid": CUSTOMERS, "remove_after": "tomorrow-ish"}).status_code == 400
    assert c.get(f"/api/projects/{pid}/deprecations").json()["deprecations"][0]["name"] == "report"


def test_a_deprecation_whose_date_passed_and_nobody_reads_is_ready_to_remove(shop):  # noqa: F811
    c, pid, _ = shop
    from app import store

    c.put(f"/api/projects/{pid}/deprecations/settings", json={"notice_days": 0})
    c.post(f"/api/projects/{pid}/deprecations", json={"uid": REPORT, "remove_after": _in(1)})
    dep = store.list_deprecations(pid)[0]
    store.update_deprecation(dep["id"], remove_after=_in(-1))
    d = c.get(f"/api/projects/{pid}/deprecations").json()["deprecations"][0]
    assert d["state"] == "due" and d["ready_to_remove"] is True and d["blockers"] == []
    usage.record_uids(store.get_project(pid), {REPORT}, "amy")
    d = c.get(f"/api/projects/{pid}/deprecations").json()["deprecations"][0]
    assert d["ready_to_remove"] is False and d["still_reading"] == ["amy"]
