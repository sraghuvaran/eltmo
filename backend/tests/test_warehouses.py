"""Warehouse adapters: BigQuery and Redshift forms, SQL translation and connections.

There is no BigQuery project or Redshift cluster in CI, so connections are mocked: the
tests check the arguments we pass to the official drivers and the SQL we send them.
"""
from __future__ import annotations

import json

import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from app import connections, elementary, warehouses

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"
KEY = {"type": "service_account", "project_id": "acme", "client_email": "dbt@acme.iam.gserviceaccount.com",
       "private_key": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n", "client_id": "1"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    from app import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def pid(client, tmp_path):
    dest = tmp_path / "sample_shop"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    (dest / "profiles.yml").unlink()
    res = client.post("/api/projects", json={"path": str(dest)})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _put(client, pid, target, wtype, fields):
    return client.put(f"/api/projects/{pid}/connections/{target}", json={"type": wtype, "fields": fields})


def _profiles(client, pid) -> dict[str, Any]:
    """The outputs as dbt sees them: profiles.yml with its env_var() secrets filled in."""
    from app import connections, store

    body = client.get(f"/api/projects/{pid}/connections").json()
    outputs = yaml.safe_load((Path(body["profiles_dir"]) / "profiles.yml").read_text())[body["profile"]]["outputs"]
    project = store.get_project(pid)
    return {name: {k: v for k, v in connections.resolve(project, name).items() if k != "_target"} for name in outputs}


def _raw_profiles(client, pid) -> dict[str, Any]:
    body = client.get(f"/api/projects/{pid}/connections").json()
    return yaml.safe_load((Path(body["profiles_dir"]) / "profiles.yml").read_text())[body["profile"]]["outputs"]


# ---- forms and profiles.yml ---------------------------------------------------

def test_types_and_field_spec(client, pid):
    body = client.get(f"/api/projects/{pid}/connections").json()
    assert {t["type"] for t in body["types"]} == {"postgres", "duckdb", "redshift", "bigquery", "snowflake", "databricks"}
    bq = {f["name"]: f for f in body["field_spec"]["bigquery"]}
    assert bq["keyfile_json"]["secret"] and bq["keyfile_json"]["show_when"] == {"method": ["service-account-json"]}
    assert "iam" in {f["name"]: f for f in body["field_spec"]["redshift"]}["method"]["options"]


def test_bigquery_service_account_json(client, pid):
    res = _put(client, pid, "bq", "bigquery", {
        "method": "service-account-json", "project": "acme", "dataset": "dbt_dev", "location": "EU",
        "keyfile_json": '{"type": "service_account"}', "threads": "8"})
    assert res.status_code == 400 and "client_email" in res.text
    assert _put(client, pid, "bq", "bigquery", {
        "method": "service-account-json", "project": "acme", "dataset": "dbt_dev", "keyfile_json": "{nope"}
    ).status_code == 400
    import json
    res = _put(client, pid, "bq", "bigquery", {
        "method": "service-account-json", "project": "acme", "dataset": "dbt_dev", "location": "EU",
        "keyfile_json": json.dumps(KEY), "threads": "8", "keyfile": "/ignored/for/this/method.json"})
    assert res.status_code == 200, res.text
    shown = next(c for c in res.json()["connections"] if c["name"] == "bq")
    assert shown["fields"]["keyfile_json"] == "********" and shown["supported"]
    out = _profiles(client, pid)["bq"]
    assert out["keyfile_json"] == KEY and out["threads"] == 8 and "keyfile" not in out  # a mapping, as dbt wants
    raw = _raw_profiles(client, pid)["bq"]["keyfile_json"]  # the private key itself is not in the file
    assert raw["client_email"] == KEY["client_email"] and KEY["private_key"] not in json.dumps(raw)
    # editing without re-pasting the key keeps it
    res = _put(client, pid, "bq", "bigquery", {
        "method": "service-account-json", "project": "acme", "dataset": "dbt_prod", "keyfile_json": ""})
    assert res.status_code == 200, res.text
    assert _profiles(client, pid)["bq"]["keyfile_json"] == KEY
    assert _profiles(client, pid)["bq"]["dataset"] == "dbt_prod"


def test_bigquery_requires_fields_per_method(client, pid):
    res = _put(client, pid, "bq", "bigquery", {"method": "service-account", "project": "acme", "dataset": "d"})
    assert res.status_code == 400 and "key file path" in res.text
    res = _put(client, pid, "bq", "bigquery", {"method": "oauth", "project": "acme", "dataset": "d"})
    assert res.status_code == 200, res.text
    assert _profiles(client, pid)["bq"] == {
        "type": "bigquery", "method": "oauth", "project": "acme", "dataset": "d", "location": "US",
        "threads": 4, "job_execution_timeout_seconds": 300, "priority": "interactive"}
    assert _put(client, pid, "bq", "bigquery", {"method": "magic", "project": "a", "dataset": "d"}).status_code == 400


def test_redshift_password_and_iam(client, pid):
    base = {"host": "c.abc.us-east-1.redshift.amazonaws.com", "user": "dbt", "dbname": "dev", "schema": "analytics"}
    res = _put(client, pid, "rs", "redshift", {**base, "method": "database"})
    assert res.status_code == 400 and "password" in res.text
    res = _put(client, pid, "rs", "redshift", {**base, "method": "database", "password": "pw",
                                               "cluster_id": "hidden-for-database", "ra3_node": "true"})
    assert res.status_code == 200, res.text
    out = _profiles(client, pid)["rs"]
    assert "pw" not in json.dumps(_raw_profiles(client, pid)["rs"])
    assert out["password"] == "pw" and out["port"] == 5439 and out["ra3_node"] is True and "cluster_id" not in out
    res = _put(client, pid, "rs", "redshift", {**base, "method": "iam", "access_key_id": "AKIA"})
    assert res.status_code == 400 and "secret access key" in res.text
    res = _put(client, pid, "rs", "redshift", {**base, "method": "iam", "cluster_id": "c", "region": "us-east-1",
                                               "iam_profile": "data", "password": "dropped"})
    assert res.status_code == 200, res.text
    out = _profiles(client, pid)["rs"]
    assert out["method"] == "iam" and out["iam_profile"] == "data" and "password" not in out


def test_profiles_file_is_private(client, pid):
    _put(client, pid, "rs", "redshift", {"method": "database", "host": "h", "user": "u", "password": "p",
                                         "dbname": "d", "schema": "s"})
    body = client.get(f"/api/projects/{pid}/connections").json()
    assert (Path(body["profiles_dir"]) / "profiles.yml").stat().st_mode & 0o077 == 0


# ---- SQL translation ----------------------------------------------------------

def test_bigquery_inlines_parameters_safely():
    bq = warehouses.get("bigquery")
    sql, params = bq.prepare(
        'select table_catalog from "p"."region-us"."INFORMATION_SCHEMA"."TABLES" '
        "where lower(table_name) = %s and x = %s", ("it's", 3), portable=True)
    assert params is None
    assert "`p`.`region-us`.`INFORMATION_SCHEMA`.`TABLES`" in sql
    assert "'it\\'s'" in sql and "x = 3" in sql
    # native SQL (dbt's relation names) passes through untouched
    native = "select * from `acme`.`dbt_dev`.`orders` limit 10"
    assert bq.prepare(native, (), portable=False) == (native, None)


def test_redshift_and_duckdb_parameters():
    sql, params = warehouses.get("redshift").prepare(
        'select cast(cast(d as date) as varchar) from "db"."s"."t" where a = %s', ("x",), portable=True)
    assert "%s" in sql and params == ("x",)
    sql, params = warehouses.get("duckdb").prepare("select 1 where a = %s", ("x",), portable=False)
    assert sql == "select 1 where a = ?" and params == ("x",)
    assert warehouses.get("postgres").prepare("select 1", (), portable=True) == ("select 1", None)


# ---- connections (mocked drivers) ---------------------------------------------

class FakeCursor:
    def __init__(self, log: list[str], responses):
        self.log, self.responses, self.description, self._rows = log, responses, None, []

    def execute(self, sql, params=None):
        self.log.append(sql)
        cols, rows = self.responses(sql)
        self.description = [(c,) for c in cols]
        self._rows = rows

    def fetchone(self):
        return self._rows[0]

    def fetchmany(self, n):
        return self._rows[:n]


class FakeConn:
    def __init__(self, responses):
        self.log: list[str] = []
        self.responses = responses

    def cursor(self):
        return FakeCursor(self.log, self.responses)

    def close(self):
        pass


@pytest.fixture()
def bq_project(tmp_path, monkeypatch):
    from app import store

    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    store.init()  # stored secrets are looked up for every connection
    (tmp_path / "dbt_project.yml").write_text("name: shop\nprofile: shop\n")
    (tmp_path / "profiles.yml").write_text(yaml.safe_dump({"shop": {"target": "dev", "outputs": {"dev": {
        "type": "bigquery", "method": "service-account-json", "project": "acme", "dataset": "dbt_dev",
        "location": "EU", "keyfile_json": KEY, "maximum_bytes_billed": 10**9, "execution_project": "billing"}}}}))
    return {"id": 1, "path": str(tmp_path)}


def test_bigquery_connect_passes_settings(bq_project, monkeypatch):
    from google.cloud import bigquery
    from google.cloud.bigquery import dbapi
    from google.oauth2 import service_account

    seen: dict[str, Any] = {}
    monkeypatch.setattr(service_account.Credentials, "from_service_account_info",
                        classmethod(lambda cls, info, scopes: seen.setdefault("key", info) and "creds"))
    monkeypatch.setattr(bigquery, "Client", lambda **kw: seen.setdefault("client", kw))
    monkeypatch.setattr(dbapi, "connect", lambda client: FakeConn(lambda sql: (["u"], [("dbt@acme",)])))
    result = connections.test_connection(bq_project)
    assert result == {"ok": True, "type": "bigquery", "version": "BigQuery project acme as dbt@acme"}, result
    assert seen["key"] == KEY
    kw = seen["client"]
    assert kw["project"] == "billing" and kw["location"] == "EU" and kw["credentials"] == "creds"
    assert kw["default_query_job_config"].maximum_bytes_billed == 10**9


def test_elementary_on_bigquery(bq_project, monkeypatch):
    def responses(sql):
        if "INFORMATION_SCHEMA" in sql:
            return ["table_catalog", "table_schema"], [("acme", "dbt_dev_elementary")]
        if "row_number" in sql.lower():
            return ["test_unique_id", "status"], [("test.a", "fail")]
        return ["x"], []

    conn = FakeConn(responses)
    monkeypatch.setattr(warehouses.get("bigquery"), "connect", lambda out, path: conn)
    data = elementary.overview(bq_project)
    assert data["installed"] and data["schema"] == "dbt_dev_elementary" and data["test_counts"]["fail"] == 1
    assert "`acme`.`region-eu`.`INFORMATION_SCHEMA`.`TABLES`" in conn.log[0] and "'elementary_test_results'" in conn.log[0]
    assert all('"' not in sql for sql in conn.log)  # every identifier uses BigQuery backticks
    assert any("`acme`.`dbt_dev_elementary`.`elementary_test_results`" in sql for sql in conn.log)
    assert any("AS STRING" in sql for sql in conn.log)  # cast(... as varchar) translated


def test_redshift_connection_kwargs():
    rs = warehouses.get("redshift")
    kw = rs.connection_kwargs({"method": "database", "host": "h", "port": 5439, "user": "u", "password": "p",
                               "dbname": "dev", "sslmode": "verify-full"})
    assert kw["user"] == "u" and kw["password"] == "p" and kw["database"] == "dev" and kw["sslmode"] == "verify-full"
    assert "iam" not in kw
    kw = rs.connection_kwargs({"method": "iam", "host": "h", "user": "dbt", "dbname": "dev", "cluster_id": "c1",
                               "region": "us-east-1", "iam_profile": "data"})
    assert kw["iam"] and kw["db_user"] == "dbt" and kw["cluster_identifier"] == "c1" and kw["profile"] == "data"
    assert "password" not in kw
    kw = rs.connection_kwargs({"method": "iam", "host": "wg.123.us-east-1.redshift-serverless.amazonaws.com",
                               "user": "dbt", "dbname": "dev"})
    assert kw["is_serverless"] is True and "cluster_identifier" not in kw


def test_redshift_connect_uses_driver(tmp_path, monkeypatch):
    import redshift_connector

    from app import store

    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    store.init()  # stored secrets are looked up for every connection
    seen: dict[str, Any] = {}

    class Conn(FakeConn):
        autocommit = False

    def fake_connect(**kw):
        seen.update(kw)
        return Conn(lambda sql: (["version"], [("PostgreSQL 8.0.2 on i686, Redshift 1.0.7",)]))

    monkeypatch.setattr(redshift_connector, "connect", fake_connect)
    (tmp_path / "dbt_project.yml").write_text("name: shop\nprofile: shop\n")
    (tmp_path / "profiles.yml").write_text(yaml.safe_dump({"shop": {"target": "dev", "outputs": {"dev": {
        "type": "redshift", "host": "h", "port": 5439, "user": "u", "password": "{{ env_var('RS_PW') }}",
        "dbname": "dev", "schema": "s"}}}}))
    monkeypatch.setenv("RS_PW", "from-env")
    result = connections.test_connection({"id": 1, "path": str(tmp_path)})
    assert result["ok"] and "Redshift" in result["version"], result
    assert seen["password"] == "from-env" and seen["database"] == "dev"


def test_missing_driver_message(monkeypatch):
    import builtins

    real = builtins.__import__

    def no_google(name, *a, **kw):
        if name.startswith("google"):
            raise ImportError("no google", name=name)
        return real(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", no_google)
    with pytest.raises(warehouses.WarehouseError, match="pip install dbt-bigquery"):
        warehouses.get("bigquery").connect({"method": "oauth", "project": "p"}, Path("."))


def test_elementary_configure_adds_own_schema(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: x\nmodels:\n  elementary:\n    +enabled: true\n")
    (tmp_path / "packages.yml").write_text("packages: []\n")
    assert "dbt_project.yml" in elementary.configure({"path": str(tmp_path)})
    assert "+schema: elementary" in (tmp_path / "dbt_project.yml").read_text()
    assert elementary.configure({"path": str(tmp_path)}) == []


def test_duckdb_queries_at_the_same_time(tmp_path):
    """Connections to one file share settings: the second query must not trip over the first one's lock, and stays locked."""
    from concurrent.futures import ThreadPoolExecutor

    import duckdb

    from app.warehouses.duck import DuckDBAdapter

    for name in ("shop", "other"):
        with duckdb.connect(str(tmp_path / f"{name}.duckdb")) as c:
            c.execute("create table t as select 1 a")
    adapter = DuckDBAdapter()
    out = {"path": "shop.duckdb", "attach": [{"path": "other.duckdb", "read_only": True}]}

    def ask(_):
        conn = adapter.connect(out, tmp_path)
        try:
            adapter.harden(conn, 5)
            rows = conn.execute("select t.a + o.a from t, other.t o").fetchall()
            with pytest.raises(duckdb.Error):
                conn.execute("select * from read_text('/etc/hostname')").fetchall()
            return rows
        finally:
            conn.close()

    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(ask, range(40))) == [[(2,)]] * 40
