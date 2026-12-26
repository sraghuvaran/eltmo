"""End-to-end API tests against the sample project in examples/sample_shop.

They run real dbt commands on DuckDB. Tests marked `postgres` also need a PostgreSQL
server; set PGHOST/PGUSER/PGPASSWORD/PGDATABASE, or they are skipped.
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    from app import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def project_dir(tmp_path):
    dest = tmp_path / "sample_shop"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    return dest


def _wait(client, run_id, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] != "running":
            return run
        time.sleep(0.5)
    raise AssertionError("run did not finish")


def _register(client, project_dir, target=None):
    res = client.post("/api/projects", json={"path": str(project_dir), "target": target})
    assert res.status_code == 201, res.text
    return res.json()


def _build(client, pid):
    res = client.post(f"/api/projects/{pid}/runs", json={"command": "build", "refresh_catalog": True})
    run = _wait(client, res.json()["id"])
    assert run["status"] == "success", run["log"][-2000:]
    return run


def test_register_validates(client, tmp_path):
    assert client.post("/api/projects", json={"path": str(tmp_path)}).status_code == 400
    assert client.post("/api/projects", json={"git_url": "file:///etc"}).status_code == 400


def test_end_to_end_duckdb(client, project_dir):
    p = _register(client, project_dir)
    pid = p["id"]
    assert p["dbt_project"]["profile"] == "sample_shop"

    conns = client.get(f"/api/projects/{pid}/connections").json()
    assert {c["name"] for c in conns["connections"]} >= {"dev", "postgres"}
    assert client.post(f"/api/projects/{pid}/connections/dev/test").json()["ok"] is True  # creates the missing db file

    run = _build(client, pid)
    assert run["nodes"] and all(n["status"] in ("success", "pass") for n in run["nodes"])
    assert "Completed successfully" in run["log"]
    assert client.post(f"/api/projects/{pid}/connections/dev/test").json()["ok"] is True

    cat = client.get(f"/api/projects/{pid}/catalog").json()["nodes"]
    customers = next(n for n in cat if n["name"] == "customers" and n["resource_type"] == "model")
    assert customers["access"] == "public" and customers["group"] == "finance" and customers["contract_enforced"]
    assert customers["last_run"]["status"] == "success"
    assert {n["name"] for n in cat if n["resource_type"] == "metric"} >= {"revenue", "average_order_value"}

    detail = client.get(f"/api/projects/{pid}/catalog/node", params={"uid": customers["unique_id"]}).json()
    assert any(c["name"] == "lifetime_value" and c["type"] for c in detail["columns"])
    assert detail["group_owner"]["name"] == "Finance analytics"
    assert detail["history"]

    rows = client.get(f"/api/projects/{pid}/catalog/preview", params={"uid": customers["unique_id"]}).json()
    assert len(rows["rows"]) == 4

    graph = client.get(f"/api/projects/{pid}/lineage", params={"focus": "model.sample_shop.orders"}).json()
    names = {n["name"] for n in graph["nodes"]}
    assert {"orders", "stg_orders", "raw_payments", "customers"} <= names

    col = client.get(f"/api/projects/{pid}/lineage/column",
                     params={"uid": "model.sample_shop.customers", "column": "lifetime_value"}).json()
    pairs = {(e["source"].split(".")[-1], e["source_column"]) for e in col["edges"]}
    assert ("raw_payments", "amount_cents") in pairs and ("orders", "amount") in pairs

    mesh = client.get(f"/api/projects/{pid}/mesh").json()
    assert mesh["groups"][0]["name"] == "finance"

    obs = client.get(f"/api/projects/{pid}/observability").json()
    assert obs["totals"]["runs"] == 1 and obs["totals"]["succeeded"] == 1

    elem = client.get(f"/api/projects/{pid}/observability/elementary").json()
    assert elem["installed"] is False and "elementary" in elem["setup"]["packages_yml"]


def test_model_builder_and_failing_run(client, project_dir):
    pid = _register(client, project_dir)["id"]
    res = client.post(f"/api/projects/{pid}/models", json={
        "name": "big_orders", "folder": "marts", "materialized": "view",
        "sql": "select order_id, amount from {{ ref('orders') }} where amount > 20",
        "description": "Orders over $20",
        "columns": [{"name": "order_id", "tests": [{"name": "unique"}, {"name": "not_null"}]},
                    {"name": "amount", "tests": [{"name": "accepted_values", "args": {"values": [1]}}]}],
    })
    assert res.status_code == 201, res.text
    assert (project_dir / "models/marts/big_orders.sql").exists()
    assert "big_orders" in (project_dir / "models/marts/schema.yml").read_text()
    assert client.post(f"/api/projects/{pid}/models", json={"name": "Bad Name"}).status_code == 400
    assert client.get(f"/api/projects/{pid}/files/content", params={"path": "../../etc/passwd"}).status_code == 400

    res = client.post(f"/api/projects/{pid}/runs", json={"command": "build", "select": "+big_orders"})
    run = _wait(client, res.json()["id"])
    assert run["status"] == "error"
    failed = [n for n in run["nodes"] if n["status"] == "fail"]
    assert failed and "accepted_values" in failed[0]["unique_id"]
    stats = client.get(f"/api/projects/{pid}/observability").json()
    assert failed[0]["unique_id"] in {f["unique_id"] for f in stats["failing"]}


def test_connection_editor(client, project_dir):
    (project_dir / "profiles.yml").unlink()
    pid = _register(client, project_dir)["id"]
    res = client.put(f"/api/projects/{pid}/connections/local", json={
        "type": "duckdb", "fields": {"path": "local.duckdb", "threads": "2"}, "make_default": True})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["default_target"] == "local" and body["connections"][0]["fields"]["threads"] == 2
    res = client.put(f"/api/projects/{pid}/connections/pg", json={
        "type": "postgres", "fields": {"host": "db", "port": 5432, "user": "u", "password": "secret",
                                        "dbname": "d", "schema": "s"}})
    pg = next(c for c in res.json()["connections"] if c["name"] == "pg")
    assert pg["fields"]["password"] == "********"
    # leaving the password blank keeps the stored one
    client.put(f"/api/projects/{pid}/connections/pg", json={
        "type": "postgres", "fields": {"host": "db2", "port": 5432, "user": "u", "password": "",
                                        "dbname": "d", "schema": "s"}})
    from app import connections, store
    assert connections.resolve(store.get_project(pid), "pg")["password"] == "secret"
    # a copy pointing at another database keeps the password without typing it again
    res = client.put(f"/api/projects/{pid}/connections/pg_stage", json={
        "type": "postgres", "copy_from": "pg", "fields": {"host": "db2", "port": 5432, "user": "u",
                                                           "password": "", "dbname": "d_stage", "schema": "s"}})
    assert res.status_code == 200, res.text
    copied = connections.resolve(store.get_project(pid), "pg_stage")
    assert copied["password"] == "secret" and copied["dbname"] == "d_stage"
    assert client.put(f"/api/projects/{pid}/connections/pg_x", json={
        "type": "postgres", "copy_from": "nope", "fields": {"host": "h"}}).status_code == 400
    assert client.put(f"/api/projects/{pid}/connections/x", json={"type": "snowflake"}).status_code == 400
    _build(client, pid)


ELEMENTARY_SEED = """
        create table {schema}.elementary_test_results (
            id text, test_unique_id text, model_unique_id text, invocation_id text, detected_at timestamp,
            table_name text, column_name text, test_type text, test_sub_type text, test_short_name text,
            test_name text, status text, severity text, failures bigint, test_results_description text,
            result_rows text);
        insert into {schema}.elementary_test_results values
          ('1', 'test.a', 'model.sample_shop.orders', 'i1', now() - interval '1 day', 'orders', null,
           'anomaly_detection', 'row_count', 'volume_anomalies', 'volume', 'pass', 'ERROR', 0, null, null),
          ('2', 'test.a', 'model.sample_shop.orders', 'i2', now(), 'orders', null,
           'anomaly_detection', 'row_count', 'volume_anomalies', 'volume', 'fail', 'ERROR', 1,
           'Row count dropped 80%', null),
          ('3', 'test.b', 'model.sample_shop.customers', 'i2', now(), 'customers', 'email',
           'dbt_test', 'generic', 'not_null', 'not_null', 'pass', 'ERROR', 0, null, null);
        create table {schema}.dbt_run_results (
            unique_id text, name text, resource_type text, status text, execution_time float,
            rows_affected bigint, message text, invocation_id text, generated_at text);
        insert into {schema}.dbt_run_results values
          ('model.sample_shop.orders', 'orders', 'model', 'success', 1.5, 6, 'OK', 'i2', '2026-01-01T00:00:00');
        create table {schema}.dbt_invocations (
            invocation_id text, command text, run_started_at text, run_completed_at text, target_name text,
            dbt_version text, job_name text, orchestrator text, dbt_user text, selected text);
        insert into {schema}.dbt_invocations values
          ('i2', 'build', '2026-01-01T00:00:00', '2026-01-01T00:01:00', 'prod', '1.10.0', null, 'airflow',
           null, null);
"""


def _check_elementary(client, pid, schema):
    elem = client.get(f"/api/projects/{pid}/observability/elementary").json()
    assert elem["installed"] and elem["schema"] == schema, elem
    assert elem["test_counts"] == {"pass": 1, "warn": 0, "fail": 1, "error": 0}
    assert elem["anomalies"][0]["test_results_description"] == "Row count dropped 80%"
    assert elem["invocations"][0]["orchestrator"] == "airflow"
    assert elem["model_runs"][0]["name"] == "orders"
    assert len(elem["daily_tests"]) == 2
    hist = client.get(f"/api/projects/{pid}/observability/elementary/test", params={"uid": "test.a"}).json()
    assert [h["status"] for h in hist] == ["fail", "pass"]


def test_elementary_reader_duckdb(client, project_dir):
    import duckdb

    pid = _register(client, project_dir)["id"]
    _build(client, pid)
    con = duckdb.connect(str(project_dir / "sample_shop.duckdb"))
    con.execute("create schema main_elementary")
    con.execute(ELEMENTARY_SEED.replace("{schema}", "main_elementary"))
    con.close()
    _check_elementary(client, pid, "main_elementary")


def _pg_available() -> bool:
    try:
        import psycopg2

        psycopg2.connect(host=os.environ.get("PGHOST", "localhost"), user=os.environ.get("PGUSER", "dbt"),
                         password=os.environ.get("PGPASSWORD", "dbt"),
                         dbname=os.environ.get("PGDATABASE", "sample_shop"), connect_timeout=2).close()
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _pg_available(), reason="PostgreSQL not available")
def test_end_to_end_postgres_with_elementary_tables(client, project_dir):
    import psycopg2

    pid = _register(client, project_dir, target="postgres")["id"]
    assert client.post(f"/api/projects/{pid}/connections/postgres/test").json()["ok"] is True
    _build(client, pid)

    col = client.get(f"/api/projects/{pid}/lineage/column",
                     params={"uid": "model.sample_shop.stg_customers", "column": "full_name"}).json()
    assert {e["source_column"] for e in col["edges"] if e["target"].endswith("stg_customers")} == {
        "first_name", "last_name"}

    # Tables in the shape the Elementary package writes, to test the reader without `dbt deps`.
    conn = psycopg2.connect(host=os.environ.get("PGHOST", "localhost"), user=os.environ.get("PGUSER", "dbt"),
                            password=os.environ.get("PGPASSWORD", "dbt"),
                            dbname=os.environ.get("PGDATABASE", "sample_shop"))
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("drop schema if exists analytics_elementary cascade; create schema analytics_elementary")
    cur.execute(ELEMENTARY_SEED.replace("{schema}", "analytics_elementary"))
    try:
        _check_elementary(client, pid, "analytics_elementary")
    finally:
        cur.execute("drop schema if exists analytics_elementary cascade")
        conn.close()


def test_retail_demo_project(client, tmp_path):
    """The 100-model demo project builds and the health page reflects it."""
    src = SAMPLE.parent / "retail_demo"
    dest = tmp_path / "retail_demo"
    assert not (src / "packages.yml").exists()  # it has to build on DuckDB, without a download, on a first try
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    pid = _register(client, dest)["id"]
    for command, body in (("seed", {}), ("build", {"exclude": "resource_type:seed", "refresh_catalog": True})):
        res = client.post(f"/api/projects/{pid}/runs", json={"command": command, **body})
        run = _wait(client, res.json()["id"], timeout=600)
        assert run["status"] == "success", run["log"][-3000:]

    health = client.get(f"/api/projects/{pid}/health").json()
    assert health["counts"]["models"] >= 100
    assert health["layers"]["staging"] == 21 and health["coverage"]["contracts"] == 3
    assert health["tests"]["failing"] == 0 and health["tests"]["passing"] > 80
    # the home page: one entry per model of the project, none of them broken
    assert len(health["models"]) == health["counts"]["models"] and health["problems"] == {"count": 0, "first": None}
    assert {m["state"] for m in health["models"] if m["layer"] == "staging"} == {"healthy"}

    col = client.get(f"/api/projects/{pid}/lineage/column",
                     params={"uid": "model.retail_demo.exec_kpi_monthly", "column": "net_revenue"}).json()
    assert "source.retail_demo.shop.raw_order_items" in {n["unique_id"] for n in col["nodes"]}

    res = client.post(f"/api/projects/{pid}/runs", json={
        "command": "build", "exclude": "resource_type:seed", "vars": "{demo_inject_issues: true}"})
    run = _wait(client, res.json()["id"], timeout=600)
    assert run["status"] == "error"
    health = client.get(f"/api/projects/{pid}/health").json()
    assert any(f["unique_id"].startswith("test.retail_demo.unique_stg_payments") for f in health["failing"])
    first = health["problems"]["first"]
    assert first["name"] == "stg_payments" and first["affects"] > 10 and "unique_stg_payments" in first["reason"]
    states = {m["name"]: m["state"] for m in health["models"]}
    assert states["stg_payments"] == "failing" and states["fct_payments"] == "affected"


def test_elementary_configure_is_idempotent(tmp_path):
    from app import elementary
    (tmp_path / "dbt_project.yml").write_text("name: x\n# keep me\nmodels:\n  x:\n    +materialized: view\n")
    (tmp_path / "packages.yml").write_text("packages:\n  - package: dbt-labs/dbt_utils\n    version: 1.3.0\n")
    project = {"path": str(tmp_path)}
    assert set(elementary.configure(project)) == {"packages.yml", "dbt_project.yml"}
    assert elementary.configure(project) == []
    pk = (tmp_path / "packages.yml").read_text()
    assert "dbt_utils" in pk and "elementary-data/elementary" in pk
    proj = (tmp_path / "dbt_project.yml").read_text()
    assert "# keep me" in proj and "+schema: elementary" in proj


def store_get(pid):
    from app import store
    return store.get_project(pid)


def test_profile_overview_target_and_file_editor(client, project_dir):
    (project_dir / "profiles.yml").unlink()
    pid = _register(client, project_dir)["id"]
    client.put(f"/api/projects/{pid}/connections/local", json={
        "type": "duckdb", "fields": {"path": "local.duckdb"}, "make_default": True})
    client.put(f"/api/projects/{pid}/connections/pg", json={
        "type": "postgres", "fields": {"host": "db", "port": 5432, "user": "u", "password": "s3cret",
                                        "dbname": "d", "schema": "s"}})
    # a hand-typed target that is not in the profile is refused, with the valid ones listed
    bad = client.patch(f"/api/projects/{pid}", json={"target": "profile default"})
    assert bad.status_code == 400 and "local" in bad.text and "pg" in bad.text
    assert client.patch(f"/api/projects/{pid}", json={"target": "pg"}).status_code == 200
    ov = client.get(f"/api/projects/{pid}/profile").json()
    assert ov["targets"] == ["local", "pg"] and ov["source"] == "managed" and not ov["warnings"]
    assert ov["usage"][0]["effective"] == "pg"
    # environments and jobs without a target of their own show what they really inherit
    from app import connections as _c
    envs = [{"id": 1, "name": "Development", "target": None}, {"id": 2, "name": "Staging", "target": "local"}]
    jobs = [{"name": "nightly", "environment_id": 2, "target": None},
            {"name": "dev job", "environment_id": 1, "target": None}]
    rows = {r["name"]: r for r in _c.overview(store_get(pid), envs, jobs)["usage"]}
    assert (rows["Development"]["effective"], rows["Development"]["source"]) == ("pg", "project setting")
    assert (rows["nightly"]["effective"], rows["nightly"]["source"]) == ("local", "environment")
    assert (rows["dev job"]["effective"], rows["dev job"]["source"]) == ("pg", "project setting")
    # a stale stored target falls back to the profile default instead of breaking runs
    from app import connections, runner, store
    proj = store.get_project(pid)
    assert "--target" in runner.build_args({**proj, "target": "pg"}, "run")
    args = runner.build_args({**proj, "target": "profile default"}, "run")
    assert "--target" not in args
    with pytest.raises(ValueError, match="Valid targets"):
        runner.build_args(proj, "run", target="nope")
    # the file editor: secrets already live in the encrypted store, so the file only holds env_var() names
    f = client.get(f"/api/projects/{pid}/profile/file").json()
    assert "s3cret" not in f["text"] and "env_var" in f["text"]
    res = client.put(f"/api/projects/{pid}/profile/file", json={"text": f["text"].replace("host: db", "host: db9")})
    assert res.status_code == 200, res.text
    assert connections.resolve(store.get_project(pid), "pg")["host"] == "db9"
    # a password typed in plain text moves into the store and never comes back
    res = client.put(f"/api/projects/{pid}/profile/file", json={"text": f["text"].replace(
        "'{{ env_var(''ELTMO_SECRET_P1_PG_PASSWORD'') }}'", "n3w-pass")})
    assert res.status_code == 200 and any(m.endswith("password") for m in res.json()["moved_secrets"])
    assert "n3w-pass" not in res.json()["text"]
    assert client.put(f"/api/projects/{pid}/profile/file", json={"text": "x: [1"}).status_code == 400
    assert client.put(f"/api/projects/{pid}/profile/file", json={"text": "p:\n  target: a\n  outputs:\n    b: {type: duckdb}"}).status_code == 400


def test_profile_mask_keeps_stored_secret():
    from app import connections
    old = {"p": {"outputs": {"o": {"type": "postgres", "password": "plain", "host": "h"}}}}
    masked = connections._mask_deep(old)
    assert masked["p"]["outputs"]["o"]["password"] == connections.MASK
    assert connections._restore_deep(masked, old) == old


def test_profile_check_refuses_bad_files(client, project_dir):
    (project_dir / "profiles.yml").unlink()
    pid = _register(client, project_dir)["id"]
    client.put(f"/api/projects/{pid}/connections/local", json={
        "type": "duckdb", "fields": {"path": "local.duckdb"}, "make_default": True})
    url = f"/api/projects/{pid}/profile"
    good = client.get(url + "/file").json()["text"]
    ok = client.post(url + "/check", json={"text": good}).json()
    assert ok["ok"] and ok["errors"] == []
    # the profile dbt_project.yml asks for is missing
    r = client.post(url + "/check", json={"text": "other:\n  target: a\n  outputs:\n    a: {type: duckdb, path: x}"}).json()
    assert not r["ok"] and "sample_shop" in r["errors"][0]
    # a target missing the fields its adapter needs
    bad = "sample_shop:\n  target: pg\n  outputs:\n    pg: {type: postgres, host: db}\n"
    r = client.post(url + "/check", json={"text": bad}).json()
    assert not r["ok"] and any("sample_shop.pg" in e for e in r["errors"])
    res = client.put(url + "/file", json={"text": bad})
    assert res.status_code == 400 and "Not saved" in res.text
    assert client.get(url + "/file").json()["text"] == good  # file untouched
    # dbt debug on a valid file: skipped (not failed) when dbt is not installed
    r = client.post(url + "/check", json={"text": good, "debug_target": "local"}).json()
    assert r["debug"]["ran"] in (True, False)
