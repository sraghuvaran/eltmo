"""The IDE: compile and preview unsaved SQL, autocomplete data, file operations, search,
and the extra dbt commands (show, retry, run-operation, --empty, selectors)."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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
def project(client, tmp_path):
    dest = tmp_path / "sample_shop"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    pid = client.post("/api/projects", json={"path": str(dest)}).json()["id"]
    return pid, dest


def _run(client, pid, **body):
    res = client.post(f"/api/projects/{pid}/runs", json={"refresh_catalog": False, **body})
    assert res.status_code == 201, res.text
    run_id = res.json()["id"]
    deadline = time.time() + 180
    while time.time() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] != "running":
            return run
        time.sleep(0.5)
    raise AssertionError("run did not finish")


def test_compile_preview_and_completions(client, project):
    pid, _ = project
    base = f"/api/projects/{pid}"
    assert client.get(f"{base}/ide/completions").json()["ready"] is False
    assert _run(client, pid, command="build", refresh_catalog=True)["status"] == "success"

    comp = client.get(f"{base}/ide/completions").json()
    orders = next(m for m in comp["models"] if m["name"] == "orders")
    assert {"order_id", "amount"} <= {c["name"] for c in orders["columns"]}
    assert orders["path"] == "models/marts/orders.sql"
    assert any(m["type"] == "seed" for m in comp["models"])
    assert "ref" in comp["jinja"] and "materialized" in comp["config"]

    # unsaved SQL compiles with refs, vars and macros resolved
    res = client.post(f"{base}/ide/compile", json={"sql": "select * from {{ ref('orders') }} where {{ 1 + 1 }} = 2"})
    assert res.status_code == 200, res.text
    assert '"orders"' in res.json()["compiled"] and "where 2 = 2" in res.json()["compiled"]

    res = client.post(f"{base}/ide/preview", json={"sql": "select order_id, amount from {{ ref('orders') }} order by order_id",
                                                    "limit": 3})
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["columns"] == ["order_id", "amount"] and out["row_count"] == 3 and out["truncated"]
    assert out["rows"][0][0] == 1

    bad = client.post(f"{base}/ide/preview", json={"sql": "select * from {{ ref('no_such_model') }}"})
    assert bad.status_code == 400 and "no_such_model" in bad.json()["detail"]
    bad = client.post(f"{base}/ide/compile", json={"sql": "select {{ oops( }}"})
    assert bad.status_code == 400
    assert client.post(f"{base}/ide/preview", json={"sql": "  "}).status_code == 400

    node = client.get(f"{base}/ide/node", params={"path": "models/marts/orders.sql"}).json()
    assert node["name"] == "orders" and any("stg_orders" in p for p in node["parents"])


def test_file_operations_and_search(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    assert client.post(f"{base}/ide/folder", json={"path": "models/finance"}).status_code == 201
    assert {"path": "models/finance", "dir": True} in client.get(f"{base}/ide/tree").json()
    client.put(f"{base}/files/content", json={"path": "models/finance/rev.sql", "content": "select 42 as answer\n"})
    assert client.post(f"{base}/ide/rename", json={"src": "models/finance/rev.sql",
                                                   "dest": "models/finance/revenue.sql"}).status_code == 200
    assert (dest / "models/finance/revenue.sql").exists() and not (dest / "models/finance/rev.sql").exists()
    assert client.post(f"{base}/ide/rename", json={"src": "models/finance/revenue.sql",
                                                   "dest": "../outside.sql"}).status_code == 400
    assert client.delete(f"{base}/ide/folder", params={"path": "models/finance"}).status_code == 400  # not empty
    hits = client.get(f"{base}/ide/search", params={"q": "ANSWER"}).json()
    assert hits == [{"path": "models/finance/revenue.sql", "line": 1, "text": "select 42 as answer"}]
    client.delete(f"{base}/files/content", params={"path": "models/finance/revenue.sql"})
    assert client.delete(f"{base}/ide/folder", params={"path": "models/finance"}).status_code == 200


def test_more_dbt_commands(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    # --empty builds the shape of models without data
    assert _run(client, pid, command="seed")["status"] == "success"
    assert _run(client, pid, command="run", empty=True, threads=2)["status"] == "success"
    run = _run(client, pid, command="run", select="stg_orders", threads=2)
    assert "--threads 2" in run["command"]

    # selectors.yml
    (dest / "selectors.yml").write_text(
        "selectors:\n  - name: staging_only\n    definition:\n      method: path\n      value: models/staging\n")
    run = _run(client, pid, command="ls", selector="staging_only")
    assert run["status"] == "success" and "stg_orders" in run["log"] and "model.sample_shop.orders" not in run["log"]

    # run-operation with arguments
    client.put(f"{base}/files/content", json={"path": "macros/say_hi.sql",
                                              "content": "{% macro say_hi(name) %}{{ log('hi ' ~ name, info=True) }}{% endmacro %}\n"})
    run = _run(client, pid, command="run-operation", macro="say_hi", macro_args="{name: team}")
    assert run["status"] == "success" and "hi team" in run["log"]
    assert client.post(f"{base}/runs", json={"command": "run-operation", "macro": "x; rm -rf /"}).status_code == 400

    # retry re-runs only what failed last time
    sql = dest / "models/marts/customers.sql"
    good = sql.read_text()
    sql.write_text("select * from {{ ref('stg_customers') }} where no_such_column = 1\n")
    assert _run(client, pid, command="build", exclude="resource_type:seed")["status"] == "error"
    sql.write_text(good)
    run = _run(client, pid, command="retry")
    assert run["status"] == "success", run["log"][-1500:]
    assert {n["unique_id"].split(".")[-1] for n in run["nodes"] if n["resource_type"] == "model"} == {"customers"}

    # clone needs production artifacts
    assert client.post(f"{base}/runs", json={"command": "clone"}).status_code == 400
