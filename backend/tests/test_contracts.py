"""Data contracts: ODCS files, generation, checks, versions, consumers and the pull request gate (DuckDB, no dbt)."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone

import duckdb
import pytest
import yaml
from fastapi.testclient import TestClient

from app import contract_checks, contracts

M = "model.shop."


def _col(dtype, **meta):
    return {"data_type": dtype, "description": "", "meta": meta, "tags": []}


def _test(name, model, column, kind, kwargs=None):
    return {"resource_type": "test", "name": name, "column_name": column, "package_name": "shop",
            "original_file_path": "models/schema.yml", "config": {},
            "test_metadata": {"name": kind, "kwargs": kwargs or {}}, "attached_node": M + model,
            "depends_on": {"nodes": [M + model]}}


MANIFEST = {
    "metadata": {"project_name": "shop", "dbt_version": "1.9.1", "adapter_type": "duckdb"},
    "nodes": {
        M + "orders": {"resource_type": "model", "package_name": "shop", "name": "orders", "database": "dev",
                       "schema": "main", "alias": "orders", "access": "public", "description": "One row per order",
                       "config": {"materialized": "table"}, "meta": {"owner": "ana", "team": "sales", "certification": "certified"},
                       "original_file_path": "models/orders.sql", "patch_path": "shop://models/schema.yml",
                       "columns": {"id": _col("integer"), "customer_id": _col("integer"),
                                   "status": _col("varchar"), "amount": _col("double"),
                                   "email": _col("varchar", sensitivity="pii")}},
        M + "customers": {"resource_type": "model", "package_name": "shop", "name": "customers", "database": "dev",
                          "schema": "main", "alias": "customers", "access": "public", "config": {"materialized": "table"},
                          "original_file_path": "models/customers.sql", "columns": {"id": _col("integer")}},
        M + "report": {"resource_type": "model", "package_name": "shop", "name": "report", "schema": "main",
                       "config": {}, "original_file_path": "models/report.sql", "meta": {"owner": "bo", "team": "finance"},
                       "columns": {}},
        "test.shop.unique_id": _test("unique_id", "orders", "id", "unique"),
        "test.shop.nn_id": _test("nn_id", "orders", "id", "not_null"),
        "test.shop.status_ok": _test("status_ok", "orders", "status", "accepted_values", {"values": ["paid", "open"]}),
    },
    "sources": {"source.shop.raw.events": {"resource_type": "source", "package_name": "shop", "name": "events",
                                           "source_name": "raw", "database": "dev", "schema": "main",
                                           "identifier": "events", "loaded_at_field": "loaded_at",
                                           "freshness": {"error_after": {"count": 6, "period": "hour"}},
                                           "columns": {"id": _col("integer"), "loaded_at": _col("timestamp")}}},
    "macros": {}, "groups": {}, "exposures": {}, "metrics": {}, "semantic_models": {},
    "parent_map": {}, "child_map": {M + "orders": [M + "report", "test.shop.unique_id"],
                                    "source.shop.raw.events": [M + "orders"]},
}

CONTRACT = """apiVersion: v3.0.2
kind: DataContract
id: urn:eltmo:shop:orders
name: orders
version: 1.0.0
status: active
description:
  purpose: One row per order
team:
  - username: ana
    role: owner
support:
  - channel: "#sales-data"
    url: https://example.com/slack
schema:
  - name: orders
    physicalType: table
    properties:
      - name: id
        logicalType: integer
        required: true
        unique: true
      - name: customer_id
        logicalType: integer
        required: true
      - name: status
        logicalType: string
        quality:
          - type: library
            metric: invalidValues
            mustBe: 0
            arguments:
              validValues: [paid, open]
      - name: amount
        logicalType: number
    quality:
      - type: library
        metric: rowCount
        mustBeGreaterThan: 100
      - type: sql
        name: no negative amounts
        query: select count(*) from {table} where amount < 0
        mustBe: 0
slaProperties:
  - property: freshness
    value: 24
    unit: h
customProperties:
  - property: eltmo.direction
    value: outbound
  - property: eltmo.target
    value: model.shop.orders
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
    (folder / "models" / "schema.yml").write_text("version: 2\nmodels:\n  - name: orders\n")
    con = duckdb.connect(str(folder / "dev.duckdb"))
    con.execute("""create table orders as select i id, 1 + i % 20 customer_id,
        case i % 2 when 0 then 'paid' else 'open' end status, (i * 1.5)::double amount,
        'a@b.co' email from range(1, 301) t(i)""")
    con.execute("insert into orders select 9000, null, 'void', -3, null")  # a null, a bad status, a negative amount
    con.execute("create table customers as select i id from range(1, 5) t(i)")
    con.close()
    (folder / "target" / "manifest.json").write_text(json.dumps(MANIFEST))
    from app import main

    with TestClient(main.app) as c:
        res = c.post("/api/projects", json={"path": str(folder)})
        assert res.status_code in (200, 201), res.text
        yield c, res.json()["id"], folder


def _put_manifest(folder, manifest):
    (folder / "target" / "manifest.json").write_text(json.dumps(manifest))


def _check(c, pid, name="orders"):
    res = c.post(f"/api/projects/{pid}/contracts/{name}/check")
    assert res.status_code == 200, res.text
    return {r["id"]: r for r in res.json()["results"]}, res.json()


# ---- pure rules --------------------------------------------------------------------------------

def test_types_and_durations():
    assert contracts.logical_of("VARCHAR(20)") == "string"
    assert contracts.logical_of("bigint") == "integer"
    assert contracts.logical_of("numeric(10,2)") == "number"
    assert contracts.logical_of("timestamp with time zone") == "date"
    assert contracts.logical_of("integer[]") == "array"
    assert contracts.logical_of("weirdtype") is None
    assert contracts.compatible("number", "integer") and not contracts.compatible("integer", "number")
    assert contracts.sla_minutes({"value": 24, "unit": "h"}) == 1440
    assert contracts.sla_minutes({"value": "30m"}) == 30
    assert contracts.sla_minutes({"value": 2, "unit": "d"}) == 2880
    assert contracts.sla_minutes({"value": "soon"}) is None


def test_validation_flags_what_a_consumer_needs():
    assert contracts.validate(contracts.parse(CONTRACT)) == []
    bad = contracts.parse("kind: DataContract\nname: x y\nversion: 1\nstatus: live\nschema: []\n")
    paths = {p["path"] for p in contracts.validate(bad) if p["level"] == "error"}
    assert {"name", "version", "status", "schema"} <= paths
    doc = contracts.parse(CONTRACT)
    doc["schema"][0]["properties"][0]["logicalType"] = "money"
    doc["schema"][0]["quality"] = [{"type": "library", "metric": "nope", "mustBe": 1}]
    doc["slaProperties"] = [{"property": "freshness", "value": "soon"}]
    del doc["support"]
    found = {(p["level"], p["path"]) for p in contracts.validate(doc)}
    assert ("error", "schema[0].properties[0]") in found and ("error", "schema[0].quality[0]") in found
    assert ("error", "slaProperties[0]") in found and ("warning", "support") in found
    with pytest.raises(contracts.ContractError):
        contracts.parse("- just\n- a list")


def test_diff_judges_changes_from_the_consumers_side():
    old = contracts.parse(CONTRACT)
    same = contracts.diff(old, copy.deepcopy(old))
    assert same["required_bump"] == "none" and same["version_ok"]

    added = copy.deepcopy(old)
    added["schema"][0]["properties"].append({"name": "tax", "logicalType": "number"})
    added["version"] = "1.1.0"
    d = contracts.diff(old, added)
    assert d["required_bump"] == "minor" and d["version_ok"] and not d["breaking"]

    broken = copy.deepcopy(old)
    broken["schema"][0]["properties"] = [p for p in broken["schema"][0]["properties"] if p["name"] != "amount"]
    broken["schema"][0]["properties"][0]["required"] = False
    broken["slaProperties"][0]["value"] = 48
    broken["schema"][0]["quality"][0]["mustBeGreaterThan"] = 10
    broken["version"] = "1.1.0"
    d = contracts.diff(old, broken)
    text = " | ".join(d["breaking"])
    assert d["required_bump"] == "major" and not d["version_ok"] and d["needed_version"] == "2.0.0"
    assert "amount was removed" in text and "no longer required" in text
    assert "freshness SLA changed from 24h to 48h" in text and "rowCount" in text
    broken["version"] = "2.0.0"
    assert contracts.diff(old, broken)["version_ok"]

    retyped = copy.deepcopy(old)
    retyped["schema"][0]["properties"][0]["logicalType"] = "string"
    assert any("changed type" in b for b in contracts.diff(old, retyped)["breaking"])
    deprecated = copy.deepcopy(old)
    deprecated["status"] = "deprecated"
    assert any("deprecated" in b for b in contracts.diff(old, deprecated)["breaking"])


# ---- generating and saving ----------------------------------------------------------------------

def test_generate_from_a_model_and_a_source(shop):
    c, pid, folder = shop
    res = c.post(f"/api/projects/{pid}/contracts/generate", json={"target": M + "orders"})
    assert res.status_code == 200, res.text
    doc = yaml.safe_load(res.json()["yaml"])
    assert doc["kind"] == "DataContract" and doc["name"] == "orders" and doc["status"] == "active"  # certified
    assert doc["team"] == [{"username": "ana", "role": "owner"}]
    props = {p["name"]: p for p in doc["schema"][0]["properties"]}
    assert props["id"]["required"] and props["id"]["unique"] and props["id"]["logicalType"] == "integer"
    assert props["email"]["classification"] == "pii"
    assert props["status"]["quality"][0]["arguments"]["validValues"] == ["paid", "open"]
    assert {"property": "eltmo.direction", "value": "outbound"} in doc["customProperties"]
    assert contracts.validate(doc) and not [p for p in contracts.validate(doc) if p["level"] == "error"]

    src = c.post(f"/api/projects/{pid}/contracts/generate", json={"target": "source.shop.raw.events"}).json()
    sdoc = yaml.safe_load(src["yaml"])
    assert sdoc["name"] == "raw_events" and {"property": "eltmo.direction", "value": "inbound"} in sdoc["customProperties"]
    assert sdoc["slaProperties"] == [{"property": "freshness", "value": 6, "unit": "h", "element": "events.loaded_at"}]
    assert c.post(f"/api/projects/{pid}/contracts/generate", json={"target": "model.shop.nope"}).status_code == 400
    assert c.post(f"/api/projects/{pid}/contracts/generate", json={"target": "dlt:nothing"}).status_code == 400


def test_save_overview_and_coverage(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}/contracts"
    assert c.get(base).json()["counts"]["contracts"] == 0
    cov = c.get(base).json()["coverage"]
    assert {m["name"] for m in cov["models"]} == {"orders", "customers"}  # both are public
    bad = c.post(base, json={"yaml": "kind: DataContract\nname: x\n"})
    assert bad.status_code == 400 and "version" in bad.text
    res = c.post(base, json={"yaml": CONTRACT})
    assert res.status_code == 201, res.text
    assert (folder / "contracts" / "orders.yaml").read_text().startswith("apiVersion")
    data = c.get(base).json()
    item = data["contracts"][0]
    assert item["name"] == "orders" and item["direction"] == "outbound" and item["freshness"] == "24h" and item["owner"] == "ana"
    assert item["check"] is None and data["counts"]["unknown"] == 1
    assert {m["name"] for m in data["coverage"]["models"]} == {"customers"}  # orders now covered
    assert c.post(base, json={"yaml": CONTRACT}).status_code == 201  # saving again updates in place
    node = c.get(f"{base}/for-node", params={"uid": M + "orders"}).json()
    assert node[0]["name"] == "orders"


def test_coverage_reads_dashboards_and_reports_once(shop, monkeypatch):
    # asking per table took seconds on To do, Contracts and Products in a project with a hundred models
    from app import reportlineage, store

    c, pid, _ = shop
    asked = []
    dashboards, reports = store.list_bi_dashboards, reportlineage.resolved
    monkeypatch.setattr(store, "list_bi_dashboards", lambda *a, **k: asked.append("dashboards") or dashboards(*a, **k))
    monkeypatch.setattr(reportlineage, "resolved", lambda *a, **k: asked.append("reports") or reports(*a, **k))
    cov = c.get(f"/api/projects/{pid}/contracts").json()["coverage"]
    assert len(cov["models"]) + len(cov["sources"]) > 1
    assert asked.count("dashboards") <= 1 and asked.count("reports") <= 1


# ---- checking -----------------------------------------------------------------------------------------

def test_check_reads_profiles_tests_sql_and_freshness(shop, monkeypatch):
    from app import alerts, store

    c, pid, folder = shop
    sent = []
    monkeypatch.setattr(alerts, "deliver", lambda project_id, ids, alert, **ref: sent.append((ids, alert)))
    ch = c.post(f"/api/projects/{pid}/alert-channels", json={"name": "ops", "kind": "webhook", "config": {"url": "https://example.com/h"}})
    assert ch.status_code in (200, 201), ch.text
    c.put(f"/api/projects/{pid}/contracts/settings", json={"channel_ids": [ch.json()["id"]]})
    c.post(f"/api/projects/{pid}/contracts", json={"yaml": CONTRACT})
    c.post(f"/api/projects/{pid}/profiling/run", json={"uids": [M + "orders"]})
    run = store.create_run(pid, "build", workspace="main")
    store.attach_run_results(run, {"metadata": {}, "results": [
        {"unique_id": "test.shop.unique_id", "status": "pass", "execution_time": 1, "timing": []},
        {"unique_id": "test.shop.nn_id", "status": "pass", "execution_time": 1, "timing": []},
        {"unique_id": "test.shop.status_ok", "status": "fail", "execution_time": 1, "timing": []},
        {"unique_id": M + "orders", "status": "success", "execution_time": 1, "timing": []}]}, {})
    store.finish_run(run, "success", 0, 1)

    results, saved = _check(c, pid)
    assert saved["status"] == "breached"
    assert results["schema:id"]["status"] == "passed" and "required (tested)" in results["schema:id"]["detail"]
    assert results["schema:customer_id"]["status"] == "failed" and "null" in results["schema:customer_id"]["detail"]
    assert results["schema:status"]["status"] == "passed"
    assert results["schema:undeclared"]["status"] == "info" and "email" in results["schema:undeclared"]["detail"]
    rules = {r["title"]: r for r in results.values() if r["kind"] == "quality"}
    assert rules["table: rowCount"]["status"] == "passed"
    assert rules["status: invalidValues"]["status"] == "failed"  # the accepted_values test fails
    assert rules["table: no negative amounts"]["status"] == "failed" and rules["table: no negative amounts"]["detail"].startswith("1")
    assert results["tests"]["status"] == "failed" and "status_ok" in results["tests"]["detail"]
    assert results["sla:freshness"]["status"] == "passed"  # the model built a moment ago
    assert results["lint"]["status"] == "passed"
    # the first breach pages the channel once; the same breach on the next check does not page again
    assert [a["action"] for _, a in sent] == ["trigger"] and "orders" in sent[0][1]["summary"]
    _check(c, pid)
    assert len(sent) == 1
    detail = c.get(f"/api/projects/{pid}/contracts/orders").json()
    assert detail["check"]["status"] == "breached" and len(detail["history"]) == 2
    assert c.get(f"/api/projects/{pid}/contracts").json()["counts"]["breached"] == 1


def test_a_removed_column_and_a_stale_source_breach(shop):
    c, pid, folder = shop
    c.post(f"/api/projects/{pid}/contracts", json={"yaml": CONTRACT})
    manifest = copy.deepcopy(MANIFEST)
    del manifest["nodes"][M + "orders"]["columns"]["amount"]
    manifest["nodes"][M + "orders"]["columns"]["id"] = _col("varchar")
    _put_manifest(folder, manifest)
    # the live check reads the warehouse (the catalog can be older than the last build), so change it there too
    con = duckdb.connect(str(folder / "dev.duckdb"))
    con.execute("create or replace table orders as select cast(id as varchar) id, customer_id, status from orders")
    con.close()
    results, saved = _check(c, pid)
    assert results["schema:amount"]["status"] == "failed" and "missing" in results["schema:amount"]["detail"]
    assert results["schema:id"]["status"] == "failed" and "type is varchar" in results["schema:id"]["detail"].lower()
    assert saved["status"] == "breached"

    src = yaml.safe_load(c.post(f"/api/projects/{pid}/contracts/generate", json={"target": "source.shop.raw.events"}).json()["yaml"])
    c.post(f"/api/projects/{pid}/contracts", json={"yaml": yaml.safe_dump(src, sort_keys=False)})
    old = (datetime.now(timezone.utc) - timedelta(hours=9)).isoformat()
    (folder / "target" / "sources.json").write_text(json.dumps(
        {"results": [{"unique_id": "source.shop.raw.events", "max_loaded_at": old, "status": "error"}]}))
    results, _ = _check(c, pid, "raw_events")
    assert results["sla:freshness"]["status"] == "failed" and "9" in results["sla:freshness"]["detail"]
    fresh = datetime.now(timezone.utc).isoformat()
    (folder / "target" / "sources.json").write_text(json.dumps(
        {"results": [{"unique_id": "source.shop.raw.events", "max_loaded_at": fresh, "status": "pass"}]}))
    results, _ = _check(c, pid, "raw_events")
    assert results["sla:freshness"]["status"] == "passed"


def test_a_contract_with_no_target_is_flagged(shop):
    c, pid, _ = shop
    text = CONTRACT.replace("name: orders\nversion", "name: gone\nversion").replace("model.shop.orders", "model.shop.gone") \
        .replace("  - name: orders\n    physicalType", "  - name: gone\n    physicalType")
    assert c.post(f"/api/projects/{pid}/contracts", json={"yaml": text}).status_code == 201
    results, saved = _check(c, pid, "gone")
    assert results["target"]["status"] == "failed" and saved["status"] == "breached"


# ---- versions and consumers ------------------------------------------------------------------------------------

def test_breaking_edits_need_a_major_version_and_consumers_acknowledge(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}/contracts"
    c.post(base, json={"yaml": CONTRACT})
    broken = contracts.parse(CONTRACT)
    broken["schema"][0]["properties"] = [p for p in broken["schema"][0]["properties"] if p["name"] != "amount"]
    text = contracts.dump(broken)
    refused = c.put(f"{base}/orders", json={"yaml": text})
    assert refused.status_code == 400 and "major version" in refused.text and "2.0.0" in refused.text
    assert "amount" in (folder / "contracts" / "orders.yaml").read_text()  # not written

    sign = c.post(f"{base}/orders/consumers", json={"consumer": "finance-bi", "contact": "bi@example.com", "kind": "dashboard", "uses": ["id", "amount"]})
    assert sign.status_code == 201 and not sign.json()["needs_ack"] and sign.json()["acknowledged_version"] == "1.0.0"
    assert c.post(f"{base}/orders/consumers", json={"consumer": ""}).status_code == 400
    assert c.post(f"{base}/orders/consumers", json={"consumer": "x", "kind": "robot"}).status_code == 400

    broken["version"] = "2.0.0"
    ok = c.put(f"{base}/orders", json={"yaml": contracts.dump(broken)})
    assert ok.status_code == 200, ok.text
    assert ok.json()["diff"]["required_bump"] == "major" and ok.json()["diff"]["version_ok"]
    detail = c.get(f"{base}/orders").json()
    assert detail["version"] == "2.0.0" and [v["version"] for v in detail["versions"]] == ["2.0.0", "1.0.0"]
    consumer = detail["consumers"][0]
    assert consumer["needs_ack"] and consumer["acknowledged_version"] == "1.0.0"
    assert {d["name"] for d in detail["detected_consumers"]} == {"report"}  # a model that reads orders, not yet registered
    assert c.get(base).json()["counts"]["awaiting_ack"] == 1
    acked = c.post(f"/api/projects/{pid}/contract-consumers/{consumer['id']}/acknowledge").json()
    assert not acked["needs_ack"] and acked["acknowledged_version"] == "2.0.0"
    assert c.delete(f"/api/projects/{pid}/contract-consumers/{consumer['id']}").status_code == 204
    assert c.get(f"{base}/orders").json()["consumers"] == []
    assert c.delete(f"{base}/orders").status_code == 204
    assert c.get(f"{base}/orders").status_code == 404


def test_change_notice_skips_pagers_and_names_consumers(shop, monkeypatch):
    from app import alerts

    c, pid, _ = shop
    sent = []
    monkeypatch.setattr(alerts, "deliver", lambda project_id, ids, alert, **ref: sent.append((ids, alert)))
    hook = c.post(f"/api/projects/{pid}/alert-channels", json={"name": "hook", "kind": "webhook", "config": {"url": "https://example.com/h"}}).json()
    pager = c.post(f"/api/projects/{pid}/alert-channels", json={"name": "pager", "kind": "pagerduty", "config": {"routing_key": "k"}}).json()
    c.put(f"/api/projects/{pid}/contracts/settings", json={"channel_ids": [hook["id"], pager["id"]]})
    base = f"/api/projects/{pid}/contracts"
    c.post(base, json={"yaml": CONTRACT})
    c.post(f"{base}/orders/consumers", json={"consumer": "finance-bi", "contact": "bi@example.com"})
    doc = contracts.parse(CONTRACT)
    doc["version"] = "1.1.0"
    doc["schema"][0]["properties"].append({"name": "tax", "logicalType": "number"})
    res = c.put(f"{base}/orders", json={"yaml": contracts.dump(doc)})
    assert res.json()["notified"] == 1
    assert sent[0][0] == [hook["id"]] and "finance-bi (bi@example.com)" in sent[0][1]["details"]["consumers"]


# ---- the pull request gate ----------------------------------------------------------------------------------------

def test_ci_blocks_a_pr_that_breaks_an_active_contract(shop):
    c, pid, folder = shop
    from app import store

    c.post(f"/api/projects/{pid}/contracts", json={"yaml": CONTRACT})
    c.post(f"/api/projects/{pid}/contracts/orders/consumers", json={"consumer": "finance-bi"})
    project = store.get_project(pid)
    head = copy.deepcopy(MANIFEST)
    gov = {"breaking": [], "needs_approval": False, "approved_by": None, "approved_at": None}
    ok = contract_checks.ci_merge(project, folder, None, head, gov)
    assert not ok["needs_approval"] and ok["contracts"] == {"checked": 1, "violations": 0, "changes": []}

    del head["nodes"][M + "orders"]["columns"]["amount"]
    res = contract_checks.ci_merge(project, folder, None, head, gov)
    assert res["needs_approval"] and res["contracts"]["violations"] == 1
    entry = res["breaking"][0]
    assert entry["name"] == "contract orders" and any("amount" in r for r in entry["reasons"]) and entry["readers"] == ["finance-bi"]

    # a draft contract is advisory only
    draft = CONTRACT.replace("status: active", "status: draft")
    (folder / "contracts" / "orders.yaml").write_text(draft)
    assert not contract_checks.ci_merge(project, folder, None, head, gov)["needs_approval"]
    # unless the project turns the gate off
    (folder / "contracts" / "orders.yaml").write_text(CONTRACT)
    c.put(f"/api/projects/{pid}/contracts/settings", json={"block_ci": False})
    assert not contract_checks.ci_merge(project, folder, None, head, gov)["needs_approval"]


def test_ci_compares_with_the_base_branch(shop, tmp_path, monkeypatch):
    from app import store

    c, pid, folder = shop
    project = store.get_project(pid)
    old = contracts.parse(CONTRACT)
    monkeypatch.setattr(contract_checks, "_base_contracts", lambda folder, ref: {"orders": old, "dropped": {**old, "name": "dropped"}})
    c.post(f"/api/projects/{pid}/contracts", json={"yaml": contracts.dump({**old, "version": "1.0.1", "description": {"purpose": "x"}})})
    gov = {"breaking": [], "needs_approval": False}
    res = contract_checks.ci_merge(project, folder, "main", MANIFEST, gov)
    reasons = " ".join(r for b in res["breaking"] for r in b["reasons"])
    assert "contract file was removed" in reasons  # 'dropped' no longer exists
    assert res["contracts"]["changes"][0]["to"] == "1.0.1" and not res["contracts"]["changes"][0]["breaking"]
    # a breaking edit that skips the major version is itself a violation
    broken = copy.deepcopy(old)
    broken["schema"][0]["properties"].pop()
    broken["version"] = "1.1.0"
    (folder / "contracts" / "orders.yaml").write_text(contracts.dump(broken))
    res = contract_checks.ci_merge(project, folder, "main", MANIFEST, gov)
    assert any("without a new major version" in r for b in res["breaking"] for r in b["reasons"])
    broken["version"] = "2.0.0"
    (folder / "contracts" / "orders.yaml").write_text(contracts.dump(broken))
    res = contract_checks.ci_merge(project, folder, "main", MANIFEST, gov)
    assert not any("major version" in r for b in res["breaking"] for r in b["reasons"])
    assert res["contracts"]["changes"][0]["breaking"]


def test_scheduled_checks_run_when_due(shop, monkeypatch):
    from app import store

    c, pid, _ = shop
    c.post(f"/api/projects/{pid}/contracts", json={"yaml": CONTRACT})
    calls = []
    monkeypatch.setattr(contract_checks, "run", lambda view, names, trigger, **kw: calls.append(trigger) or [])
    contract_checks.maybe_scheduled()  # the first pass only starts the clock
    assert calls == []
    store.set_setting(f"contracts_last:{pid}", (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds"))
    contract_checks.maybe_scheduled()
    for _ in range(50):
        if calls:
            break
        import time
        time.sleep(0.1)
    assert calls == ["schedule"]


def test_viewers_can_sign_up_but_not_edit():
    from app import auth

    assert auth.required_role("POST", "/api/projects/{project_id}/contracts/{name}/consumers") == "viewer"
    assert auth.required_role("POST", "/api/projects/{project_id}/contract-consumers/{consumer_id}/acknowledge") == "viewer"
    assert auth.required_role("POST", "/api/projects/{project_id}/contracts") == "developer"
    assert auth.required_role("PUT", "/api/projects/{project_id}/contracts/settings") == "admin"


def test_edits_and_deletes_are_audited_and_consumers_can_be_edited(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}/contracts"
    assert c.post(base, json={"yaml": CONTRACT}).status_code == 201
    edited = contracts.parse(CONTRACT)
    edited["description"] = {"purpose": "changed"}
    assert c.put(f"{base}/orders", json={"yaml": contracts.dump(edited)}).status_code == 200
    sign = c.post(f"{base}/orders/consumers", json={"consumer": "bi", "kind": "team"}).json()
    upd = c.put(f"/api/projects/{pid}/contract-consumers/{sign['id']}",
                json={"consumer": "bi", "kind": "dashboard", "contact": "#bi", "uses": ["id"]})
    assert upd.status_code == 200 and upd.json()["kind"] == "dashboard" and upd.json()["contact"] == "#bi"
    assert c.delete(f"{base}/orders").status_code == 204
    details = [a["detail"] for a in c.get("/api/audit").json()]
    assert "created contract orders" in details and "edited contract orders" in details
    assert "deleted contract orders" in details
    assert any(d and d.startswith("updated contract consumers") for d in details)


def test_live_types_come_from_the_warehouse_when_the_catalog_lacks_them(shop):
    c, pid, folder = shop
    (folder / "target" / "catalog.json").unlink(missing_ok=True)
    doc = yaml.safe_load(c.post(f"/api/projects/{pid}/contracts/generate", json={"target": M + "orders"}).json()["yaml"])
    props = {p["name"]: p for p in doc["schema"][0]["properties"]}
    assert props["amount"]["physicalType"].lower() == "double" and props["amount"]["logicalType"] == "number"
    assert props["email"]["logicalType"] == "string"


def test_freshness_reads_the_newest_value_of_a_dlt_load_id(shop):
    from app import contract_checks

    assert contract_checks._as_time("1765000000.123").year == 2025
    assert contract_checks._as_time("2024-01-01T00:00:00").tzinfo is not None
    assert contract_checks._as_time(None) is None
    c, pid, folder = shop
    con = duckdb.connect(str(folder / "dev.duckdb"))
    old = (datetime.now(timezone.utc) - timedelta(hours=30)).timestamp()
    con.execute(f"alter table orders add column _dlt_load_id varchar default '{old}'")
    con.close()
    doc = yaml.safe_load(CONTRACT)
    doc["slaProperties"] = [{"property": "freshness", "value": 1, "unit": "d", "element": "orders._dlt_load_id"}]
    c.post(f"/api/projects/{pid}/contracts", json={"yaml": yaml.safe_dump(doc, sort_keys=False)})
    results, _ = _check(c, pid)
    assert results["sla:freshness"]["status"] == "failed" and "newest _dlt_load_id" in results["sla:freshness"]["detail"]


@pytest.mark.parametrize(("promised", "actual", "same"), [
    ("numeric(18,2)", "DECIMAL(18,2)", True), ("text", "VARCHAR", True), ("character varying(50)", "varchar", True),
    ("int", "INTEGER", True), ("int64", "BIGINT", True), ("double precision", "DOUBLE", True),
    ("timestamp(6) without time zone", "TIMESTAMP", True), ("timestamp with time zone", "TIMESTAMPTZ", True),
    ("integer", "BIGINT", False), ("numeric", "DOUBLE", False), ("timestamp", "TIMESTAMPTZ", False), ("float", "DOUBLE", False),
])
def test_one_type_with_two_names_is_no_difference(promised, actual, same):
    assert (contracts.physical_base(promised) == contracts.physical_base(actual)) is same


def test_a_skipped_test_does_not_count_as_passed():
    manifest = {"metadata": {"project_name": "shop"}, "nodes": {
        "model.shop.orders": {"resource_type": "model", "name": "orders", "unique_id": "model.shop.orders", "package_name": "shop"},
        **{f"test.shop.{n}": {"resource_type": "test", "name": n, "unique_id": f"test.shop.{n}", "attached_node": "model.shop.orders",
                              "column_name": "id", "test_metadata": {"name": n}, "depends_on": {"nodes": ["model.shop.orders"]}, "config": {"severity": "ERROR"}}
           for n in ("unique", "not_null")}}, "sources": {}}

    def check(**status):
        ctx = object.__new__(contract_checks.Ctx)
        ctx.static, ctx.m, ctx._tests = False, manifest, None
        ctx.status = {f"test.shop.{n}": {"status": s} for n, s in status.items()}
        [out] = contract_checks._test_check(ctx, {"kind": "dbt", "uid": "model.shop.orders"})
        return out["status"], out["detail"]

    assert check(unique="pass", not_null="pass") == ("passed", "2 of 2 tests ran and pass")
    assert check(unique="pass", not_null="skipped") == ("passed", "1 of 2 tests ran and pass")
    assert check(unique="skipped", not_null="skipped") == ("skipped", "2 tests are defined; none has run yet")
