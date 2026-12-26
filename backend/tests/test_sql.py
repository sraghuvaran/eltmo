"""The SQL page: read-only guard, row cap, ref() compilation, saved queries and the audit trail."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import sqlquery

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    from app import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def built(client, tmp_path):
    dest = tmp_path / "sample_shop"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    pid = client.post("/api/projects", json={"path": str(dest)}).json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs", json={"command": "build", "refresh_catalog": True}).json()["id"]
    deadline = time.time() + 180
    while time.time() < deadline:
        if client.get(f"/api/runs/{run_id}").json()["status"] != "running":
            break
        time.sleep(0.5)
    return pid


@pytest.mark.parametrize("sql", [
    "delete from orders", "drop table orders", "insert into orders values (1)", "update orders set amount = 0",
    "select 1; select 2", "create table x as select 1", "select * into newt from orders",
    "with d as (delete from orders returning *) select * from d", "copy orders to '/tmp/x.csv'",
    "set search_path = x", "pragma database_list",
])
def test_writes_are_refused(sql):
    for dialect in ("postgres", "duckdb"):
        with pytest.raises(sqlquery.QueryError):
            sqlquery.parse_read_only(sql, dialect)


@pytest.mark.parametrize("sql", ["select 1", "with a as (select 1 x) select * from a", "select 1 union all select 2",
                                 "describe select 1" , "select * from t order by 1 limit 5"])
def test_reads_pass(sql):
    sqlquery.parse_read_only(sql, "duckdb")


def test_row_cap_keeps_smaller_limits():
    tree = sqlquery.parse_read_only("select * from t limit 5", "postgres")
    assert "LIMIT 5" in sqlquery.cap_rows(tree, "postgres", 100)
    tree = sqlquery.parse_read_only("select * from t limit 5000", "postgres")
    assert "LIMIT 101" in sqlquery.cap_rows(tree, "postgres", 100)
    tree = sqlquery.parse_read_only("select * from t", "postgres")
    assert "LIMIT 101" in sqlquery.cap_rows(tree, "postgres", 100)


def test_run_compile_cap_and_audit(client, built):
    base = f"/api/projects/{built}/sql"
    res = client.post(f"{base}/run", json={"sql": "select order_id, amount from {{ ref('orders') }} order by order_id"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["columns"] == ["order_id", "amount"] and body["row_count"] > 1 and body["compiled"]
    capped = client.post(f"{base}/run", json={"sql": "select * from {{ ref('orders') }}", "limit": 1}).json()
    assert capped["row_count"] == 1 and capped["truncated"] is True

    refused = client.post(f"{base}/run", json={"sql": "delete from main.orders"})
    assert refused.status_code == 400 and "read-only" in refused.json()["detail"]

    audit = client.get("/api/audit").json()
    runs = [a for a in audit if a["path"] == f"{base}/run"]
    assert len(runs) == 3 and any("refused or failed" in a["detail"] for a in runs)
    assert any("ref('orders')" in a["detail"] and "rows=" in a["detail"] for a in runs)
    assert len(client.get(f"{base}/history").json()) == 3


def test_schema_browser(client, built):
    base = f"/api/projects/{built}/sql"
    schema = client.get(f"{base}/schema").json()
    orders = next(r for r in schema["relations"] if r["name"] == "orders")
    assert orders["dbt"]["type"] == "model"
    cols = client.get(f"{base}/columns", params={"schema": orders["schema"], "table": "orders"}).json()
    assert {"order_id", "amount"} <= {c["name"] for c in cols}


def test_saved_queries(client, built):
    base = f"/api/projects/{built}/sql/saved"
    q = client.post(base, json={"name": "Big orders", "sql": "select 1", "shared": True}).json()
    assert [x["name"] for x in client.get(base).json()] == ["Big orders"]
    updated = client.put(f"/api/sql/saved/{q['id']}", json={"name": "Big", "sql": "select 2", "shared": False}).json()
    assert updated["sql"] == "select 2" and updated["shared"] is False
    assert client.delete(f"/api/sql/saved/{q['id']}").status_code == 204
    assert client.get(base).json() == []
    assert client.post(base, json={"name": " ", "sql": "x"}).status_code == 400
