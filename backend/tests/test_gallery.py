"""Source gallery (no-code dlt pipelines)."""
from __future__ import annotations

import ast
import shutil
import sqlite3
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("dlt")

from test_enterprise import repo  # noqa: E402,F401  (fixture)
from test_ingest import SAMPLE, _wait, client  # noqa: E402,F401

from app import gallery, ingest  # noqa: E402

SQL = {"host": "db.example.com", "user": "u", "password": "p@ss/w:rd", "database": "app"}


def test_every_source_generates_code_that_parses_without_a_destination():
    cases = {
        "postgres": {**SQL, "tables": "customers\norders:updated_at"},
        "mysql": {**SQL, "tables": ""},
        "sql_url": {"url": "mssql+pymssql://u:p@h:1433/db", "driver": "pymssql"},
        "postgres_cdc": {**SQL, "tables": "a\nb"},
        "stripe": {"api_key": "sk_test_1", "objects": ["customers"], "mode": "full"},
        "hubspot": {"token": "pat-1", "objects": ["contacts", "deals"]},
        "salesforce": {"instance_url": "https://x.my.salesforce.com", "client_id": "cid-9f3", "client_secret": "csec-7b2",
                       "objects": ["Account"], "extra_objects": "Thing__c"},
        "rest_api": {"base_url": "https://api.example.com/v1", "auth": "api_key", "token": "tok-k81", "endpoints": "users\nitems: /v2/items",
                     "paginator": "page_number"},
    }
    assert set(cases) == {s["id"] for s in gallery.CATALOG}
    for source, values in cases.items():
        out = gallery.generate(source, "demo", "", values)
        tree = ast.parse(out["code"])
        info = ingest.parse_source(out["code"])
        assert info and not info["hardcoded_destination"] and info["pipeline_name"] == "demo"
        assert out["dataset"] == "raw_demo"
        # secrets are read by name and the values never appear in the code
        for value in out["secrets"].values():
            assert value not in out["code"]
        assert "dlt.secrets[" in out["code"] or source == "rest_api" and values.get("auth", "none") == "none"
        assert tree


def test_postgres_password_is_encoded_into_the_credentials_secret():
    out = gallery.generate("postgres", "pg", "", SQL)
    url = out["secrets"]["credentials"]
    assert url.startswith("postgresql://u:p%40ss%2Fw%3Ard@db.example.com:5432/app?sslmode=require")
    assert "psycopg2-binary" in out["requirements"]


@pytest.mark.parametrize("source,values,msg", [
    ("postgres", {**SQL, "host": "bad host"}, "host"),
    ("postgres", {**SQL, "tables": "ok;drop table x"}, "Table"),
    ("postgres", {**SQL, "schema": "x'; import os"}, "Schema"),
    ("rest_api", {"base_url": "ftp://x", "endpoints": "a"}, "Base URL"),
    ("rest_api", {"base_url": "https://x/", "endpoints": "a b"}, "Endpoint name"),
    ("stripe", {"api_key": "k", "objects": ["nope"]}, "unknown"),
    ("stripe", {"objects": ["customers"]}, "required"),
    ("nope", {}, "Unknown source"),
])
def test_bad_answers_are_refused(source, values, msg):
    with pytest.raises(gallery.GalleryError, match=msg):
        gallery.generate(source, "demo", "", values)


def test_values_cannot_inject_code():
    out = gallery.generate("rest_api", "demo", "", {"base_url": "https://x.test/", "endpoints": "a",
                                                    "data_selector": "x'\"); import os; os.system('id') #"})
    ast.parse(out["code"])
    assert not any(isinstance(n, ast.Import) and n.names[0].name == "os" for n in ast.walk(ast.parse(out["code"])))


@pytest.fixture()
def project(client, tmp_path):
    dest = tmp_path / "sample_shop"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    pid = client.post("/api/projects", json={"path": str(dest)}).json()["id"]
    return pid, dest


def test_gallery_end_to_end_sql_source_saves_secrets_and_loads(client, project, tmp_path):
    pid, dest = project
    base = f"/api/projects/{pid}"
    src = tmp_path / "src.db"
    con = sqlite3.connect(src)
    con.executescript("create table customers(id integer primary key, name text);"
                      "insert into customers values (1,'a'),(2,'b');")
    con.commit()

    cat = client.get(f"{base}/ingest/gallery").json()
    assert {s["id"] for s in cat["sources"]} >= {"postgres", "postgres_cdc", "stripe", "rest_api"}
    assert [e["kind"] for e in cat["environments"]] == ["personal"]
    dev = client.post(f"{base}/environments", json={"name": "Development", "kind": "development", "target": "dev"}).json()
    envs = client.get(f"{base}/ingest/gallery").json()["environments"]
    assert [e["kind"] for e in envs] == ["personal", "development"]
    envs = envs[1:]

    spec = {"source": "sql_url", "name": "shopdb", "values": {"url": f"sqlite:///{src}", "tables": "customers"},
            "environments": [envs[0]["id"]]}
    preview = client.post(f"{base}/ingest/gallery", json={**spec, "preview": True}).json()
    assert "sql_database" in preview["code"] and preview["secrets"] == ["SOURCES__SHOPDB__CREDENTIALS"]
    assert not (dest / "ingest" / "shopdb.py").exists()

    res = client.post(f"{base}/ingest/gallery", json=spec)
    assert res.status_code == 201, res.text
    assert res.json()["saved_to"][0]["name"] == envs[0]["name"]
    assert (dest / "ingest" / "shopdb.py").exists() and (dest / "ingest" / "shopdb.requirements.txt").exists()
    # twice is refused, and the saved secret is encrypted and masked in the API
    assert client.post(f"{base}/ingest/gallery", json=spec).status_code == 400
    env = next(e for e in client.get(f"{base}/environments").json() if e["id"] == envs[0]["id"])
    var = next(v for v in env["env_vars"] if v["name"] == "SOURCES__SHOPDB__CREDENTIALS")
    assert var["secret"] and str(src) not in var["value"]

    p = next(p for p in client.get(f"{base}/ingest").json()["pipelines"] if p["name"] == "shopdb")
    assert p["secrets"] == [{"key": "sources.shopdb.credentials", "env": "SOURCES__SHOPDB__CREDENTIALS", "present": True}]

    # a developer cannot save secrets into an environment they do not manage
    assert client.post(f"{base}/ingest/gallery", json={**spec, "name": "other", "environments": [99999]}).status_code == 400

    run = _wait(client, client.post(f"{base}/ingest/shopdb/run").json()["id"])
    assert run["status"] == "success", run["log"]
    con2 = duckdb.connect(str(dest / "sample_shop.duckdb"), read_only=True)
    assert con2.execute("select count(*) from raw_shopdb.customers").fetchone()[0] == 2
    con2.close()


def test_cdc_vendors_the_replication_source(client, project):
    pid, dest = project
    res = client.post(f"/api/projects/{pid}/ingest/gallery", json={
        "source": "postgres_cdc", "name": "cdc", "values": {**SQL, "tables": "customers"}})
    assert res.status_code == 201, res.text
    assert (dest / "ingest" / "lib" / "pg_replication" / "helpers.py").exists()
    assert (dest / "ingest" / "lib" / "__init__.py").exists()
