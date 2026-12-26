"""Templates and scaffolding (the generated files must parse and build in dbt), and the business glossary."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"
DBT = str(Path(sys.executable).parent / "dbt")


def dbt(folder: Path, *args: str) -> subprocess.CompletedProcess:
    res = subprocess.run([DBT, *args, "--profiles-dir", str(folder)], cwd=folder, capture_output=True, text=True,
                         timeout=600)
    assert res.returncode == 0, res.stdout[-3000:] + res.stderr[-2000:]
    return res


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    folder = tmp_path / "sample_shop"
    shutil.copytree(SAMPLE, folder, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    dbt(folder, "seed")
    dbt(folder, "parse")
    from app import main

    with TestClient(main.app) as c:
        pid = c.post("/api/projects", json={"path": str(folder)}).json()["id"]
        yield c, pid, folder


def _make(c, pid, template, spec):
    res = c.post(f"/api/projects/{pid}/scaffold", json={"template": template, "spec": spec})
    assert res.status_code == 201, res.text
    return res.json()


def test_templates_generate_files_that_build(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}"
    ids = [t["id"] for t in c.get(f"{base}/templates").json()]
    assert ids == ["sources", "staging", "incremental", "snapshot", "dimension", "fact", "staging_all", "unit_test"]

    # sources: read the warehouse schema
    out = _make(c, pid, "sources", {"source_name": "shop", "schema": "main"})
    assert out[0]["path"] == "models/staging/shop/_shop__sources.yml"
    doc = yaml.safe_load((folder / out[0]["path"]).read_text())
    tables = {t["name"]: t for t in doc["sources"][0]["tables"]}
    assert {"raw_orders", "raw_customers", "raw_payments"} <= set(tables)
    assert [col["name"] for col in tables["raw_orders"]["columns"]] == ["id", "customer_id", "order_date", "status"]
    assert c.post(f"{base}/scaffold", json={"template": "sources", "spec": {"source_name": "shop", "schema": "main"}}
                  ).status_code == 400  # never overwrites
    dbt(folder, "parse")

    # staging: preview first, nothing written yet
    prev = c.post(f"{base}/scaffold/preview", json={"template": "staging", "spec": {"source": "shop.raw_orders"}}).json()
    assert [f["path"] for f in prev] == ["models/staging/shop/stg_shop__raw_orders.sql",
                                         "models/staging/shop/_stg_shop__raw_orders.yml"]
    assert not (folder / prev[0]["path"]).exists() and not prev[0]["exists"]
    assert "id as raw_order_id" in prev[0]["content"] and "{{ source('shop', 'raw_orders') }}" in prev[0]["content"]
    yml = yaml.safe_load(prev[1]["content"])["models"][0]
    key = next(col for col in yml["columns"] if col["name"] == "raw_order_id")
    assert key["data_tests"] == ["unique", "not_null"]
    _make(c, pid, "staging", {"source": "shop.raw_orders"})

    _make(c, pid, "incremental", {"name": "orders_incremental", "from": "orders", "key": "order_id",
                                  "updated_at": "order_date"})
    inc = (folder / "models/marts/orders_incremental.sql").read_text()
    assert "materialized='incremental'" in inc and "unique_key='order_id'" in inc and "is_incremental()" in inc
    _make(c, pid, "snapshot", {"name": "orders_history", "from": "shop.raw_orders", "key": "id", "check_cols": "status"})
    snap = yaml.safe_load((folder / "snapshots/orders_history.yml").read_text())["snapshots"][0]
    assert snap["relation"] == "source('shop', 'raw_orders')" and snap["config"]["strategy"] == "check"
    _make(c, pid, "dimension", {"name": "customer", "from": "customers", "key": "customer_id"})
    assert (folder / "models/marts/dim_customer.sql").exists()
    dbt(folder, "parse")  # new models are known to templates once the project is parsed again
    _make(c, pid, "fact", {"name": "order_lines", "from": "orders", "key": "order_id",
                           "joins": [{"model": "dim_customer", "on": "customer_id"}]})
    fct_yml = yaml.safe_load((folder / "models/marts/_fct_order_lines.yml").read_text())["models"][0]
    cust = next(col for col in fct_yml["columns"] if col["name"] == "customer_id")
    assert cust["data_tests"][0]["relationships"]["arguments"]["field"] == "customer_id"

    bad = c.post(f"{base}/scaffold", json={"template": "dimension", "spec": {"name": "x", "from": "nope", "key": "id"}})
    assert bad.status_code == 400 and "No model" in bad.json()["detail"]
    assert c.post(f"{base}/scaffold", json={"template": "incremental", "spec": {
        "name": "Bad Name", "from": "orders", "key": "order_id", "updated_at": "order_date"}}).status_code == 400

    # a team template
    assert c.post(f"{base}/templates", json={"label": "Int", "sql": "select ${bogus}"}).status_code == 400
    tpl = c.post(f"{base}/templates", json={
        "label": "Intermediate model", "prefix": "int_", "folder": "intermediate", "materialized": "ephemeral",
        "sql": "-- ${name}: one row per ${key}\nselect * from ${from}\n"}).json()
    files = _make(c, pid, f"custom:{tpl['id']}", {"name": "orders_enriched", "from": "orders", "key": "order_id"})
    sql = (folder / files[0]["path"]).read_text()
    assert files[0]["path"] == "models/intermediate/int_orders_enriched.sql"
    assert "materialized='ephemeral'" in sql and "{{ ref('orders') }}" in sql and "one row per order_id" in sql
    assert any(t["label"] == "Intermediate model" for t in c.get(f"{base}/templates").json())

    # everything generated parses and builds in dbt
    dbt(folder, "build", "--select", "stg_shop__raw_orders", "+orders_incremental", "+dim_customer+",
        "fct_order_lines", "orders_history")


def test_glossary(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}"
    assert c.post(f"{base}/glossary", json={"name": "Revenue"}).status_code == 400  # needs a definition
    term = c.post(f"{base}/glossary", json={
        "name": "Customer", "definition": "A person with at least one account.", "synonyms": ["client", " "],
        "owner": "sales", "links": [{"unique_id": "model.sample_shop.customers"}]}).json()
    assert term["status"] == "draft" and term["synonyms"] == ["client"]
    assert term["links"][0]["name"] == "customers"
    assert c.post(f"{base}/glossary", json={"name": "customer", "definition": "dup"}).status_code == 400
    bad = c.post(f"{base}/glossary", json={"name": "Order", "definition": "x",
                                          "links": [{"unique_id": "model.sample_shop.orders", "column": "nope"}]})
    assert bad.status_code == 400 and "no column" in bad.json()["detail"]

    sugg = c.get(f"/api/glossary/{term['id']}/suggestions").json()
    assert any(s["unique_id"] == "model.sample_shop.customers" and s["column"] is None for s in sugg) is False  # linked
    order = c.post(f"{base}/glossary", json={"name": "Order id", "definition": "The order's key."}).json()
    sugg = c.get(f"/api/glossary/{order['id']}/suggestions").json()
    assert {"unique_id": "model.sample_shop.orders", "column": "order_id"} in [{k: s[k] for k in ("unique_id", "column")} for s in sugg]

    assert c.post(f"/api/glossary/{term['id']}/status", json={"status": "approved"}).json()["status"] == "approved"
    node = c.get(f"{base}/catalog/node", params={"uid": "model.sample_shop.customers"}).json()
    assert node["glossary"] == [{"id": term["id"], "name": "Customer", "definition": "A person with at least one account.",
                                 "status": "approved", "columns": []}]

    text = c.get(f"{base}/glossary/export").text
    doc = yaml.safe_load(text)
    assert [t["name"] for t in doc["glossary"]] == ["Customer", "Order id"]
    doc["glossary"].append({"name": "Net revenue", "definition": "Revenue after refunds.", "status": "approved"})
    res = c.post(f"{base}/glossary/import", json={"yaml": yaml.safe_dump(doc)}).json()
    assert res == {"created": 1, "updated": 2}
    assert c.post(f"{base}/glossary/import", json={"yaml": "nope: 1"}).status_code == 400
    c.delete(f"/api/glossary/{order['id']}")
    assert [t["name"] for t in c.get(f"{base}/glossary").json()["terms"]] == ["Customer", "Net revenue"]


def test_glossary_approval_needs_a_project_admin(tmp_path, monkeypatch):
    from test_enterprise import H, _setup

    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    folder = tmp_path / "shop"
    shutil.copytree(SAMPLE, folder, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    from app import auth, main

    auth._failures.clear()
    with TestClient(main.app) as c:
        _setup(c)
        pid = c.post("/api/projects", headers=H, json={"path": str(folder)}).json()["id"]
        c.post("/api/auth/logout", headers=H)
        c.post("/api/auth/login", json={"username": "dev", "password": "password-123"})
        term = c.post(f"/api/projects/{pid}/glossary", headers=H, json={"name": "Churn", "definition": "Left."}).json()
        assert c.post(f"/api/glossary/{term['id']}/status", headers=H, json={"status": "approved"}).status_code == 403
        assert c.delete(f"/api/glossary/{term['id']}", headers=H).status_code == 403
        assert c.post(f"/api/projects/{pid}/templates", headers=H, json={
            "label": "x", "sql": "select * from ${from}"}).status_code == 403
        c.post("/api/auth/logout", headers=H)
        c.post("/api/auth/login", json={"username": "ada", "password": "correct horse 1"})
        assert c.post(f"/api/glossary/{term['id']}/status", headers=H, json={"status": "approved"}).status_code == 200
        c.post("/api/auth/logout", headers=H)
        c.post("/api/auth/login", json={"username": "dev", "password": "password-123"})
        edited = c.put(f"/api/glossary/{term['id']}", headers=H, json={"name": "Churn", "definition": "Cancelled."}).json()
        assert edited["status"] == "draft"  # a new meaning needs approving again
        c.post("/api/auth/logout", headers=H)
        c.post("/api/auth/login", json={"username": "val", "password": "password-123"})
        assert c.get(f"/api/projects/{pid}/glossary").status_code == 200
        assert c.post(f"/api/projects/{pid}/glossary", headers=H, json={"name": "X", "definition": "y"}).status_code == 403


def test_staging_for_a_whole_schema_and_dlt_tables(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}"
    assert "main" in c.get(f"{base}/scaffold/schemas").json()
    ov = c.get(f"{base}/scaffold/schema-tables", params={"schema": "main"}).json()
    assert {"raw_orders", "raw_customers"} <= {t["name"] for t in ov["tables"]} and ov["dlt"] is False

    out = _make(c, pid, "staging_all", {"source_name": "shop", "schema": "main", "tables": ["raw_orders", "raw_customers"]})
    paths = [f["path"] for f in out]
    assert "models/staging/shop/_shop__sources.yml" in paths and "models/staging/shop/stg_shop__raw_orders.sql" in paths
    assert "models/staging/shop/stg_shop__raw_payments.sql" not in paths  # only the ticked tables
    # a second run only adds what is new
    again = _make(c, pid, "staging_all", {"source_name": "shop", "schema": "main", "tables": ["raw_orders", "raw_payments"]})
    assert [f["path"] for f in again] == ["models/staging/shop/_shop__sources.yml", "models/staging/shop/stg_shop__raw_payments.sql",
                                          "models/staging/shop/_stg_shop__raw_payments.yml"]
    merged = yaml.safe_load((folder / again[0]["path"]).read_text())["sources"][0]["tables"]
    assert {"raw_orders", "raw_customers", "raw_payments"} <= {t["name"] for t in merged}  # new table added to the same file
    assert c.post(f"{base}/scaffold", json={"template": "staging_all", "spec": {
        "source_name": "shop", "schema": "main", "tables": ["raw_orders"]}}).status_code == 400  # nothing new
    dbt(folder, "build", "--select", "stg_shop__raw_orders", "stg_shop__raw_payments")


def test_staging_skips_dlt_bookkeeping(shop):
    c, pid, folder = shop
    import duckdb

    con = duckdb.connect(str(next(folder.glob("*.duckdb"))) if list(folder.glob("*.duckdb")) else str(folder / "dev.duckdb"))
    con.execute("create schema raw_gh")
    con.execute("create table raw_gh.issues (id bigint, title varchar, _dlt_load_id varchar, _dlt_id varchar)")
    con.execute("create table raw_gh.issues__labels (name varchar, _dlt_parent_id varchar, _dlt_list_idx bigint, _dlt_id varchar)")
    con.execute("create table raw_gh._dlt_loads (load_id varchar)")
    con.close()
    base = f"/api/projects/{pid}"
    ov = c.get(f"{base}/scaffold/schema-tables", params={"schema": "raw_gh"}).json()
    assert ov["dlt"] is True and {t["name"]: t["skipped"] for t in ov["tables"]}["_dlt_loads"] is True
    out = _make(c, pid, "staging_all", {"source_name": "gh", "schema": "raw_gh"})
    paths = [f["path"] for f in out]
    assert not any("_dlt_loads" in p for p in paths)
    issues = next(f for f in out if f["path"].endswith("stg_gh__issues.sql"))["content"]
    assert "_dlt_load_id" not in issues and "_dlt_id" not in issues and "id as issue_id" in issues
    child = yaml.safe_load(next(f for f in out if f["path"].endswith("_stg_gh__issues__labels.yml"))["content"])["models"][0]
    assert next(col for col in child["columns"] if col["name"] == "_dlt_id")["data_tests"] == ["unique", "not_null"]


def test_unit_test_builder(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}"
    info = c.get(f"{base}/scaffold/unit-test-inputs", params={"model": "orders"}).json()
    assert info["inputs"] and info["incremental"] is False
    inp = info["inputs"][0]["input"]
    assert c.get(f"{base}/scaffold/unit-test-inputs", params={"model": "nope"}).status_code == 400
    spec = {"model": "orders", "tests": [{"name": "keeps_one_row", "given": [{"input": inp, "rows": [{"order_id": "1"}]}],
                                          "expect": {"rows": [{"order_id": "1"}]}}]}
    prev = c.post(f"{base}/scaffold/preview", json={"template": "unit_test", "spec": spec}).json()
    doc = yaml.safe_load(prev[0]["content"])["unit_tests"][0]
    assert doc["model"] == "orders" and doc["expect"]["rows"] == [{"order_id": 1}]
    bad = {"model": "orders", "tests": [{"name": "x", "given": [{"input": "ref('zzz')", "rows": []}], "expect": {"rows": [{"a": 1}]}}]}
    assert c.post(f"{base}/scaffold", json={"template": "unit_test", "spec": bad}).status_code == 400
    empty = {"model": "orders", "tests": [{"name": "x", "given": [], "expect": {"rows": []}}]}
    assert "expected row" in c.post(f"{base}/scaffold", json={"template": "unit_test", "spec": empty}).json()["detail"]


def test_incremental_and_snapshot_options(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}"
    dbt(folder, "run", "--select", "+orders")  # built tables tell the wizard their columns
    d = c.get(f"{base}/scaffold/describe", params={"name": "orders"}).json()
    assert d["key"] == "order_id" and d["updated_at"] == "order_date" and any(col["name"] == "status" for col in d["columns"])
    out = _make(c, pid, "incremental", {"name": "orders_inc", "from": "orders", "key": "order_id", "updated_at": "order_date",
                                        "strategy": "delete+insert", "lookback_days": "3", "on_schema_change": "sync_all_columns"})
    sql = out[0]["content"]
    assert "incremental_strategy='delete+insert'" in sql and "dbt.dateadd('day', -3" in sql and "sync_all_columns" in sql
    snap = _make(c, pid, "snapshot", {"name": "orders_snap", "from": "orders", "key": "order_id", "check_cols": "all",
                                      "hard_deletes": "new_record", "target_schema": "snaps"})
    cfg = yaml.safe_load(snap[0]["content"])["snapshots"][0]["config"]
    assert cfg["check_cols"] == "all" and cfg["hard_deletes"] == "new_record" and cfg["schema"] == "snaps"
    assert c.post(f"{base}/scaffold", json={"template": "snapshot", "spec": {
        "name": "s2", "from": "orders", "key": "order_id", "check_cols": "all", "hard_deletes": "bogus"}}).status_code == 400
    dbt(folder, "build", "--select", "orders_inc", "orders_snap")


def test_unit_test_runs_in_dbt(shop):
    c, pid, folder = shop
    base = f"/api/projects/{pid}"
    info = c.get(f"{base}/scaffold/unit-test-inputs", params={"model": "stg_customers"}).json()
    assert info["inputs"][0]["input"] == "ref('raw_customers')"
    assert {"id", "first_name", "email"} <= set(info["inputs"][0]["columns"])  # seeds are read from the warehouse
    spec = {"model": "stg_customers", "tests": [{"name": "builds_full_name", "given": [{"input": "ref('raw_customers')", "rows": [
        {"id": "1", "first_name": "Ada", "last_name": "Lovelace", "email": "ADA@Example.com"}]}],
        "expect": {"rows": [{"customer_id": "1", "full_name": "Ada Lovelace", "email": "ada@example.com"}]}}]}
    out = _make(c, pid, "unit_test", spec)
    assert out[0]["path"] == "models/staging/_stg_customers__unit_tests.yml"
    dbt(folder, "build", "--select", "stg_customers,test_type:unit")
