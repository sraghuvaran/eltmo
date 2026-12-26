"""Compare a model in the developer's workspace with Production (each on its own DuckDB file)."""
from __future__ import annotations

import json

import duckdb
import pytest
from fastapi.testclient import TestClient

UID = "model.shop.orders"


def manifest(db: str) -> dict:
    return {"metadata": {"project_name": "shop"}, "sources": {}, "macros": {},
            "nodes": {UID: {"resource_type": "model", "package_name": "shop", "name": "orders", "database": db,
                            "schema": "main", "alias": "orders", "config": {"materialized": "table"},
                            "original_file_path": "models/orders.sql"},
                      "test.shop.unique_orders_id": {"resource_type": "test", "attached_node": UID,
                                                     "column_name": "id", "depends_on": {"nodes": [UID]},
                                                     "test_metadata": {"name": "unique", "kwargs": {}}}}}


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
        "shop:\n  target: dev\n  outputs:\n"
        "    dev:\n      type: duckdb\n      path: dev.duckdb\n      schema: main\n"
        "    prod:\n      type: duckdb\n      path: prod.duckdb\n      schema: main\n")
    prod = duckdb.connect(str(folder / "prod.duckdb"))
    prod.execute("create table orders as select i id, case when i % 2 = 0 then 'paid' else 'open' end status, "
                 "(i * 10)::double amount from range(1, 101) t(i)")
    prod.close()
    dev = duckdb.connect(str(folder / "dev.duckdb"))
    # dev: 90 rows (10 removed), 5 rows with a new amount, 3 new rows, one column added, one dropped
    dev.execute("create table orders as select i id, case when i % 2 = 0 then 'paid' else 'open' end status, "
                "(case when i <= 5 then i * 11 else i * 10 end)::double amount, 'x' as channel "
                "from range(1, 91) t(i)")
    dev.execute("insert into orders select 200 + i, 'void', 1.0, 'y' from range(1, 4) t(i)")
    dev.close()
    (folder / "target" / "manifest.json").write_text(json.dumps(manifest("dev")))
    from app import main

    with TestClient(main.app) as c:
        pid = c.post("/api/projects", json={"path": str(folder)}).json()["id"]
        c.post(f"/api/projects/{pid}/environments", json={"name": "Development", "kind": "development", "target": "dev"})
        prod_env = c.post(f"/api/projects/{pid}/environments", json={"name": "Production", "kind": "production",
                                                                      "target": "prod"}).json()
        from app import environments

        state = environments.state_dir(prod_env)
        state.mkdir(parents=True, exist_ok=True)
        (state / "manifest.json").write_text(json.dumps(manifest("prod")))
        yield c, pid


def test_compare_with_production_across_two_databases(shop):
    c, pid = shop
    listing = c.get(f"/api/projects/{pid}/ide/compare/models").json()
    assert listing["environment"] == "Production" and [m["name"] for m in listing["models"]] == ["orders"]
    out = c.post(f"/api/projects/{pid}/ide/compare", json={"name": "orders"})
    assert out.status_code == 200, out.text
    r = out.json()
    assert r["mode"] == "fetch" and r["rows"] == {"prod": 100, "dev": 93}
    status = {s["name"]: s["status"] for s in r["schema"]}
    assert status["channel"] == "added" and status["id"] == "same"
    v = r["values"]
    assert r["key"] == "id" and (v["added"], v["removed"], v["changed"]) == (3, 10, 5)
    assert v["changed_by_column"] == {"amount": 5} and not v["truncated"]
    assert v["samples"][0]["changes"][0]["column"] == "amount"
    amount = next(p for p in r["profile"] if p["name"] == "amount")
    assert "max" in amount["changed"] and amount["prod"]["max"] == 1000.0
    status_col = next(p for p in r["profile"] if p["name"] == "status")
    assert dict(status_col["prod_top"])["paid"] == 50 and status_col["top_changed"]


def test_values_are_matched_only_up_to_the_row_limit(shop):
    c, pid = shop
    r = c.post(f"/api/projects/{pid}/ide/compare", json={"name": "orders", "max_rows": 100}).json()
    assert r["values"]["truncated"] is False  # 100 rows fit exactly
    from app import compare

    assert compare.MAX_ROWS >= compare.DEFAULT_ROWS


def test_errors_are_plain(shop):
    c, pid = shop
    assert "not in your workspace" in c.post(f"/api/projects/{pid}/ide/compare", json={"name": "nope"}).json()["detail"]
    r = c.post(f"/api/projects/{pid}/ide/compare", json={"name": "orders", "key": "status"})
    assert r.status_code == 200 and r.json()["key"] == "status"


def test_a_model_that_is_new_has_nothing_to_compare(shop, tmp_path):
    c, pid = shop
    from app import environments, store

    prod = next(e for e in store.list_environments(pid) if e["kind"] == "production")
    (environments.state_dir(prod) / "manifest.json").write_text(json.dumps({"metadata": {}, "nodes": {}}))
    r = c.post(f"/api/projects/{pid}/ide/compare", json={"name": "orders"}).json()
    assert r["new_model"] is True
