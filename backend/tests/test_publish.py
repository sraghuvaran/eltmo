"""Safe publishing (write, audit, publish): a job builds a hidden copy and swaps it in only when its tests pass."""
from __future__ import annotations

import time

import duckdb
import pytest

from test_data_triggers import _project  # noqa: F401
from test_deploys import client  # noqa: F401
from test_enterprise import H, _wait_job_run, _why, repo, sh  # noqa: F401


def _tables(path, schema="main"):
    con = duckdb.connect(str(path), read_only=True)
    try:
        return {r[0] for r in con.execute(
            "select table_name from information_schema.tables where table_schema = ?", [schema]).fetchall()}
    finally:
        con.close()


def _schemas(path):
    con = duckdb.connect(str(path), read_only=True)
    try:
        return {r[0] for r in con.execute("select schema_name from information_schema.schemata").fetchall()}
    finally:
        con.close()


def _job(client, base, **extra):
    body = {"name": "Safe build", "steps": [{"command": "seed"}, {"command": "build"}], "publish_mode": "wap",
            "schedule": None, **extra}
    res = client.post(f"{base}/jobs", headers=H, json=body)
    assert res.status_code == 201, res.text
    return res.json()


def test_validation(client, repo):
    pid, base = _project(client, repo)
    bad = client.post(f"{base}/jobs", headers=H, json={"name": "x", "publish_mode": "maybe", "steps": [{"command": "build"}]})
    assert bad.status_code == 400
    bad = client.post(f"{base}/jobs", headers=H, json={"name": "x", "publish_mode": "wap", "steps": [{"command": "build", "select": "customers"}]})
    assert bad.status_code == 400 and "cannot select models" in bad.text
    bad = client.post(f"{base}/jobs", headers=H, json={"name": "x", "publish_mode": "wap", "steps": [{"command": "snapshot"}]})
    assert bad.status_code == 400 and "snapshot" in bad.text
    bad = client.post(f"{base}/jobs", headers=H, json={"name": "x", "publish_mode": "wap", "target": "postgres", "steps": [{"command": "build"}]})
    assert bad.status_code == 400 and "target override" in bad.text
    ok = client.post(f"{base}/jobs", headers=H, json={"name": "x", "publish_mode": "wap", "steps": [{"command": "build"}, {"command": "test", "select": "customers"}]})
    assert ok.status_code == 201 and ok.json()["publish_mode"] == "wap"


def test_passing_build_is_swapped_in_and_failing_one_is_not(client, repo):
    pid, base = _project(client, repo)
    db = repo / "analytics" / "sample_shop.duckdb"
    job = _job(client, base)

    # first run: everything builds under main__wap, tests pass, the copy is swapped into main
    jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    done = _wait_job_run(client, jr["id"])
    assert done["status"] == "success", _why(client, done)
    assert "Published" in done["publish_note"] and "main" in done["publish_note"]
    assert {"customers", "orders", "stg_orders"} <= _tables(db, "main") | {  # views count as tables in information_schema
        "stg_orders"}
    assert "main__wap" not in _schemas(db)
    assert [s["command"].split()[1] for s in done["steps"]] == ["parse", "seed", "build", "docs"]
    first_orders = duckdb.connect(str(db), read_only=True).execute("select count(*) from main.orders").fetchone()[0]
    assert first_orders > 0

    # the catalog describes the live schema, not the hidden one
    manifest = client.get(f"{base}/catalog").json()
    assert manifest  # catalog still loads
    import json
    from pathlib import Path
    text = (Path(repo / "analytics" / "target" / "manifest.json")).read_text()
    assert "main__wap" not in text

    # a change that breaks a test: nothing is published, the live tables stay exactly as they were
    orders = repo / "analytics" / "models" / "marts" / "orders.sql"
    orders.write_text(orders.read_text() + "\n-- rebuilt\n")
    (repo / "analytics" / "tests").mkdir(exist_ok=True)
    (repo / "analytics" / "tests" / "always_fails.sql").write_text("select 1 as problem")
    jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    done = _wait_job_run(client, jr["id"])
    assert done["status"] == "error" and "failed" in done["error"]
    assert done["publish_note"].startswith("Not published") and "main__wap" in done["publish_note"]
    assert "main__wap" in _schemas(db)  # kept for a look
    assert duckdb.connect(str(db), read_only=True).execute("select count(*) from main.orders").fetchone()[0] == first_orders
    rows = duckdb.connect(str(db), read_only=True).execute("select count(*) from main__wap.orders").fetchone()[0]
    assert rows == first_orders

    # fix it: the next run clears the old hidden copy and publishes
    (repo / "analytics" / "tests" / "always_fails.sql").unlink()
    jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    done = _wait_job_run(client, jr["id"])
    assert done["status"] == "success", _why(client, done)
    assert "main__wap" not in _schemas(db) and done["publish_note"].startswith("Published")


def test_postgres_swap_moves_objects_in_one_transaction():
    """Needs a PostgreSQL server: set ELTMO_TEST_PG_DSN (e.g. "dbname=sample_shop user=dbt host=localhost")."""
    import os

    dsn = os.environ.get("ELTMO_TEST_PG_DSN")
    if not dsn:
        pytest.skip("no PostgreSQL to test against")
    import psycopg2

    from app import publish

    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    cur = conn.cursor()
    for s in ("wp", "wp__wap", "wp__wap_marts", "wp_marts"):
        cur.execute(f'DROP SCHEMA IF EXISTS "{s}" CASCADE')
    cur.execute('CREATE SCHEMA wp; CREATE TABLE wp.orders AS SELECT 1 AS id; CREATE VIEW wp.v_orders AS SELECT id FROM wp.orders;'
                ' CREATE TABLE wp.keepme AS SELECT 9 AS id')
    cur.execute('CREATE SCHEMA wp__wap; CREATE TABLE wp__wap.orders AS SELECT 2 AS id UNION ALL SELECT 3;'
                ' CREATE VIEW wp__wap.v_orders AS SELECT id FROM wp__wap.orders;'
                ' CREATE SCHEMA wp__wap_marts; CREATE TABLE wp__wap_marts.customers AS SELECT 7 AS id;'
                ' CREATE MATERIALIZED VIEW wp__wap_marts.mv AS SELECT id FROM wp__wap_marts.customers')
    pairs = publish.swap_pairs("wp", "wp__wap", ["wp", "wp__wap", "wp__wap_marts", "public"])
    assert pairs == [("wp__wap", "wp"), ("wp__wap_marts", "wp_marts")]
    assert publish._pg_swap(conn, pairs) == 4  # noqa: SLF001
    cur.execute("SELECT count(*) FROM wp.orders"); assert cur.fetchone()[0] == 2
    cur.execute("SELECT count(*) FROM wp.v_orders"); assert cur.fetchone()[0] == 2  # the view reads the new table
    cur.execute("SELECT count(*) FROM wp.keepme"); assert cur.fetchone()[0] == 1  # not built this time: left alone
    cur.execute("SELECT count(*) FROM wp_marts.customers"); assert cur.fetchone()[0] == 1
    cur.execute("SELECT count(*) FROM wp_marts.mv"); assert cur.fetchone()[0] == 1
    cur.execute("SELECT count(*) FROM information_schema.schemata WHERE schema_name LIKE 'wp__wap%'"); assert cur.fetchone()[0] == 0
    # a failure rolls everything back
    cur.execute('CREATE SCHEMA wp__wap; CREATE TABLE wp__wap.orders AS SELECT 5 AS id; CREATE TABLE wp__wap.t2 AS SELECT 1 AS id')
    cur.execute('CREATE VIEW wp.blocks AS SELECT 1 AS x')
    with pytest.raises(Exception):
        publish._pg_swap(conn, [("wp__wap", "wp"), ("wp__wap", "bad\x00name")])  # noqa: SLF001
    cur.execute("SELECT count(*) FROM wp.orders"); assert cur.fetchone()[0] == 2
    cur.execute("SELECT count(*) FROM information_schema.schemata WHERE schema_name = 'wp__wap'"); assert cur.fetchone()[0] == 1
    for s in ("wp", "wp__wap", "wp_marts"):
        cur.execute(f'DROP SCHEMA IF EXISTS "{s}" CASCADE')
