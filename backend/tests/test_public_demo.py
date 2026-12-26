"""The public demo (ELTMO_PUBLIC_DEMO): strangers may look and query, and nothing else."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import auth, config, main, publicdemo, sqlquery

H = {"X-Requested-With": "eltmo"}
ROUTES = [(m, r.path) for r in main.app.routes for m in (getattr(r, "methods", None) or ()) if r.path.startswith("/api")]


@pytest.fixture()
def environ():
    """prepare() deletes variables of the process; give them back."""
    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture()
def demo(tmp_path, monkeypatch, environ):
    """A demo server whose snapshot is a small project that was built by hand."""
    import duckdb

    from app import store

    live, snapshot = tmp_path / "live", tmp_path / "snapshot"
    project = live / "project"
    (project / "target").mkdir(parents=True)
    (project / "dbt_project.yml").write_text("name: shop\nversion: '1.0'\nprofile: shop\nmodel-paths: [models]\n")
    (project / "profiles.yml").write_text("shop: {target: dev, outputs: {dev: {type: duckdb, path: shop.duckdb, schema: main}}}\n")
    conn = duckdb.connect(str(project / "shop.duckdb"))
    conn.execute("create table orders as select i as id, 'x' as note from range(5000) t(i)")
    conn.close()
    node = {"name": "orders", "resource_type": "model", "relation_name": '"shop"."main"."orders"', "columns": {},
            "database": "shop", "schema": "main", "alias": "orders", "config": {"materialized": "table"}, "tags": [],
            "unique_id": "model.shop.orders", "depends_on": {"nodes": []}, "original_file_path": "models/orders.sql",
            "path": "orders.sql", "fqn": ["shop", "orders"], "package_name": "shop", "meta": {}, "description": ""}
    (project / "target" / "manifest.json").write_text(json.dumps({"metadata": {"project_name": "shop"}, "nodes": {
        "model.shop.orders": node}, "sources": {}, "exposures": {}, "metrics": {}, "macros": {}, "groups": {},
        "parent_map": {}, "child_map": {}}))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_DATA_DIR", str(live))
    monkeypatch.setenv("ELTMO_AUTH", "none")
    store.init()
    store.create_project(name="Shop", path=str(project), target="dev")
    now = datetime.now(timezone.utc)
    (live / publicdemo.MARKER).write_text(json.dumps({
        "live_dir": str(live), "from": (now - timedelta(days=9)).isoformat(), "until": (now - timedelta(days=3)).isoformat()}))
    live.rename(snapshot)

    monkeypatch.setenv("ELTMO_PUBLIC_DEMO", "on")
    monkeypatch.setenv("ELTMO_PUBLIC_DEMO_DIR", str(live))
    monkeypatch.setenv("ELTMO_PUBLIC_DEMO_SNAPSHOT", str(snapshot))
    monkeypatch.setenv("ELTMO_DATABASE_URL", "postgresql://nobody@nowhere/none")  # must not be used
    monkeypatch.setenv("ELTMO_ADMIN_USER", "root")
    monkeypatch.setenv("ELTMO_ADMIN_PASSWORD", "a-password-of-the-server")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "a-secret-of-the-server")
    monkeypatch.setattr(publicdemo, "_counts", {})
    monkeypatch.setattr(publicdemo, "_places", None)
    with TestClient(main.app) as c:
        c.headers.update(H)
        yield c


@pytest.fixture()
def visitor(demo):
    assert demo.post("/api/auth/demo").json()["user"]["role"] == "viewer"
    return demo


def sql(client, text):
    return client.post("/api/projects/1/sql/run", json={"sql": text, "limit": 100})


# ---- the list of what is open --------------------------------------------------------------------------

# Refused because only an admin or a signed-in person of a real install needs them
ELSEWHERE = ("/api/auth/oauth", "/api/me", "/api/tokens", "/api/users", "/api/sso", "/api/limits", "/api/compliance",
             "/api/retention", "/api/usage", "/api/ai-settings", "/api/audit", "/api/runners", "/api/metrics", "/api/backups",
             "/api/teams", "/api/assignments", "/api/server-settings", "/api/github-access", "/api/github-app",
             "/api/versions", "/api/ci/runs", "/api/packages/search")
P = "/api/projects/{project_id}"
# What a visitor may read inside a project. A new route that is not here fails the test below on purpose: decide
# whether strangers may call it. It must not start a program, contact a server, write, or show a person or a secret.
OPEN = tuple(P + "/" + name for name in (
    "ai", "health", "scorecards", "advisor", "cost", "templates", "glossary", "git", "connections", "pick-lists", "catalog",
    "env-build", "entity-health", "monitor", "quality-targets", "mesh", "governance", "page-access", "metadata", "stewards",
    "products", "deprecations", "contracts", "lineage", "files", "refs", "ide", "sql", "bi", "runs", "observability",
    "profiling", "dataquality", "workspace", "jobs", "job-runs", "deployments", "environments", "packages", "metrics",
    "sl", "alerts"))


def test_every_readable_route_was_decided_on():
    undecided = [path for method, path in ROUTES if method == "GET" and path != P
                 and not publicdemo._under(path, publicdemo.REFUSED + ELSEWHERE)
                 and not publicdemo._under(path, OPEN + tuple(r for r in publicdemo.READS if r != "/api/projects"))
                 and path != "/api/projects"]
    assert undecided == [], "say in publicdemo.py (REFUSED) or here (OPEN, ELSEWHERE) whether a public demo shows these"
    assert not [p for m, p in ROUTES if m == "GET" and publicdemo._under(p, ELSEWHERE) and publicdemo.may(m, p)]


def test_nothing_but_the_listed_writes_is_open():
    known = set(ROUTES)
    assert publicdemo.WRITES <= known and publicdemo.QUERIES <= known  # no names of routes that are gone
    assert {(m, p) for m, p in ROUTES if m not in ("GET", "HEAD", "OPTIONS") and publicdemo.may(m, p)} == publicdemo.WRITES


# ---- the server ----------------------------------------------------------------------------------------

def test_settings_and_secrets_of_the_server_are_ignored(demo, tmp_path):
    me = demo.get("/api/auth/me").json()
    assert me["public_demo"] and me["user"] is None and not me["needs_setup"] and not me["password_login"]
    assert config.env("ELTMO_ADMIN_PASSWORD") is None and config.env("ELTMO_DATABASE_URL") is None
    assert config.data_dir() == tmp_path / "live"
    assert "AWS_SECRET_ACCESS_KEY" not in os.environ and "ELTMO_ADMIN_PASSWORD" not in os.environ
    assert demo.post("/api/auth/login", json={"username": "root", "password": "a-password-of-the-server"}).status_code == 403
    assert demo.post("/api/auth/setup", json={"username": "me", "password": "long-enough-password"}).status_code == 403


def test_a_visitor_looks_but_does_not_touch(demo):
    assert demo.get("/api/projects").status_code == 401  # nothing before "Look around"
    demo.post("/api/auth/demo")
    assert [p["name"] for p in demo.get("/api/projects").json()] == ["Shop"]
    assert demo.get("/api/projects/1/catalog").status_code == 200
    for method, path, body in [
        ("POST", "/api/projects", {"path": "/tmp"}), ("DELETE", "/api/projects/1", None),
        ("POST", "/api/projects/1/runs", {"command": "build"}), ("PUT", "/api/projects/1/files/content", {"path": "x", "content": ""}),
        ("POST", "/api/projects/1/sql/saved", {"name": "a", "sql": "select 1"}), ("POST", "/api/me/tokens", {"name": "x"}),
        ("GET", "/api/users", None), ("GET", "/api/audit", None), ("GET", "/api/projects/1/profile", None),
        ("POST", "/api/projects/1/metrics/query", {"metrics": ["x"]}),
    ]:
        res = demo.request(method, path, json=body)
        assert res.status_code in (403, 405), (method, path, res.status_code)
    assert demo.post("/api/projects/1/sql/run", content=b"x" * (publicdemo.MAX_BODY + 1)).status_code == 413


def test_queries_and_their_limits(visitor, monkeypatch):
    assert sql(visitor, "select count(*) n from {{ ref('orders') }}").json()["rows"] == [[5000]]
    assert sql(visitor, "select id from orders").json()["truncated"] is True
    for bad in ("select * from read_text('/etc/hostname')", "select * from {{ env_var('HOME') }}", "{% set x = 1 %}select 1",
                "select * from {{ ref('nope') }}", "drop table orders", "select * from missing",
                "select repeat('x', 100000000)", "select list(i) from range(400000000) t(i)"):
        assert sql(visitor, bad).status_code == 400, bad
    monkeypatch.setitem(publicdemo.SETTINGS, "ELTMO_SQL_TIMEOUT", "1")
    began = time.monotonic()
    res = sql(visitor, "select count(*) from range(100000000000) a, range(1000000) b")
    assert res.status_code == 400 and "stops a query" in res.json()["detail"] and time.monotonic() - began < 8
    monkeypatch.setattr(publicdemo, "QUERIES_PER_MIN", 1)
    assert 429 in [sql(visitor, "select 1").status_code for _ in range(3)]


def test_the_query_process_has_no_environment(visitor):
    assert sql(visitor, "select getenv('PATH')").status_code == 400


def test_visitors_are_separate_limited_and_forgotten(demo, monkeypatch):
    from app import store

    first = demo.post("/api/auth/demo").json()["user"]
    assert demo.post("/api/auth/demo").json()["user"]["id"] != first["id"]
    with store.connect() as conn:
        conn.execute("UPDATE users SET created_at = '2020-01-01T00:00:00+00:00' WHERE id = ?", (first["id"],))
    publicdemo.forget_visitors()
    assert store.get_user(first["id"]) is None
    monkeypatch.setattr(publicdemo, "VISITORS_PER_HOUR", 3)
    assert demo.post("/api/auth/demo").status_code == 200
    assert demo.post("/api/auth/demo").status_code == 429


# ---- starting --------------------------------------------------------------------------------------------

def test_a_folder_that_is_not_a_demo_is_never_wiped(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_PUBLIC_DEMO_DIR", str(tmp_path))
    (tmp_path / "studio.db").write_text("someone's data")
    with pytest.raises(publicdemo.DemoError):
        publicdemo._empty_live()
    assert (tmp_path / "studio.db").read_text() == "someone's data"


def test_history_moves_to_now(tmp_path):
    conn = sqlite3.connect(tmp_path / "studio.db")
    conn.execute("CREATE TABLE runs (id INTEGER, started_at TEXT, note TEXT)")
    conn.execute("INSERT INTO runs VALUES (1, '2026-01-02T03:04:05+00:00', 'order of 2020-01-01 00:00:00')")
    conn.commit()
    conn.close()
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "run_results.json").write_text('{"generated_at": "2026-01-02T03:04:05.123456Z"}')
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    publicdemo.move_times(tmp_path, since, since + timedelta(days=5), timedelta(days=10))
    conn = sqlite3.connect(tmp_path / "studio.db")
    assert conn.execute("SELECT * FROM runs").fetchone() == (1, "2026-01-12T03:04:05+00:00", "order of 2020-01-01 00:00:00")
    conn.close()
    assert "2026-01-12T03:04:05.123456Z" in (tmp_path / "target" / "run_results.json").read_text()


def test_an_ordinary_server_has_none_of_this(tmp_path, monkeypatch):
    monkeypatch.delenv("ELTMO_PUBLIC_DEMO", raising=False)
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    with TestClient(main.app) as c:
        assert c.post("/api/auth/demo", headers=H).status_code == 404
        assert c.get("/api/auth/me").json()["public_demo"] is False
        assert auth.SESSION_COOKIE not in c.cookies


# ---- the time limit of every install ------------------------------------------------------------------------

def test_a_duckdb_query_stops_at_the_time_limit(tmp_path, monkeypatch):
    import duckdb

    from app import store

    monkeypatch.delenv("ELTMO_PUBLIC_DEMO", raising=False)
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ELTMO_SQL_TIMEOUT", "1")
    store.init()
    duckdb.connect(str(tmp_path / "a.duckdb")).close()
    (tmp_path / "profiles.yml").write_text("shop: {target: dev, outputs: {dev: {type: duckdb, path: a.duckdb, schema: main}}}\n")
    (tmp_path / "dbt_project.yml").write_text("name: shop\nprofile: shop\n")
    began = time.monotonic()
    with pytest.raises(sqlquery.QueryError, match="stopped after 1 second"):
        sqlquery.execute({"id": 1, "path": str(tmp_path), "target": "dev", "profiles_dir": str(tmp_path)},
                         "select count(*) from range(100000000000) a, range(1000000) b", 10)
    assert time.monotonic() - began < 10
