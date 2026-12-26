"""Snowflake and Databricks adapters: forms, profiles.yml, SQL translation and mocked connections.

There is no Snowflake account or Databricks workspace in CI, so the official drivers are mocked:
the tests check the arguments we pass them and the SQL we send.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from app import connections, elementary, ingest, warehouses
from tests.test_warehouses import FakeConn, _put, _raw_profiles, client, pid  # noqa: F401

SF = {"account": "xy123.eu-west-1", "user": "dbt", "database": "analytics", "warehouse": "wh", "schema": "dbt_dev"}
DBX = {"host": "adb-1.2.azuredatabricks.net", "http_path": "/sql/1.0/warehouses/abc", "catalog": "main", "schema": "dbt_dev"}


def test_snowflake_password_key_and_oauth(client, pid):  # noqa: F811
    assert _put(client, pid, "sf", "snowflake", SF).status_code == 400  # no credentials
    res = _put(client, pid, "sf", "snowflake", {**SF, "password": "pw", "role": "TRANSFORMER"})
    assert res.status_code == 200, res.text
    out = _raw_profiles(client, pid)["sf"]
    assert out["type"] == "snowflake" and out["authenticator"] == "snowflake" and out["role"] == "TRANSFORMER"
    assert "pw" not in yaml.safe_dump(out)  # moved to the encrypted store
    assert _put(client, pid, "sf", "snowflake", {**SF, "private_key_path": "k.p8"}).status_code == 200
    assert _put(client, pid, "sf", "snowflake", {**SF, "authenticator": "oauth"}).status_code == 400
    assert _put(client, pid, "sf", "snowflake", {**SF, "authenticator": "oauth", "token": "t"}).status_code == 200
    spec = {f["name"]: f for f in client.get(f"/api/projects/{pid}/connections").json()["field_spec"]["snowflake"]}
    assert spec["password"]["secret"] and spec["token"]["show_when"] == {"authenticator": ["oauth"]}


def test_databricks_token_and_service_principal(client, pid):  # noqa: F811
    assert _put(client, pid, "dbx", "databricks", DBX).status_code == 400
    assert _put(client, pid, "dbx", "databricks", {**DBX, "client_id": "c"}).status_code == 400
    assert _put(client, pid, "dbx", "databricks", {**DBX, "token": "dapi1"}).status_code == 200
    assert "dapi1" not in yaml.safe_dump(_raw_profiles(client, pid)["dbx"])
    assert _put(client, pid, "sp", "databricks", {**DBX, "client_id": "c", "client_secret": "s"}).status_code == 200


def test_snowflake_connection_kwargs(tmp_path):
    sf = warehouses.get("snowflake")
    kw = sf.connection_kwargs({**SF, "authenticator": "snowflake", "password": "pw", "role": "R", "query_tag": "dk"}, tmp_path)
    assert kw["account"] == "xy123.eu-west-1" and kw["password"] == "pw" and kw["role"] == "R"
    assert kw["session_parameters"] == {"QUERY_TAG": "dk"} and "private_key" not in kw
    kw = sf.connection_kwargs({**SF, "authenticator": "oauth", "token": "t"}, tmp_path)
    assert kw["authenticator"] == "oauth" and kw["token"] == "t" and "password" not in kw


def test_snowflake_private_key_is_read_as_der(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.BestAvailableEncryption(b"pp"))
    (tmp_path / "k.p8").write_bytes(pem)
    kw = warehouses.get("snowflake").connection_kwargs(
        {**SF, "private_key_path": "k.p8", "private_key_passphrase": "pp"}, tmp_path)
    assert isinstance(kw["private_key"], bytes) and "password" not in kw
    with pytest.raises(warehouses.WarehouseError):
        warehouses.get("snowflake").connection_kwargs(
            {**SF, "private_key_path": "k.p8", "private_key_passphrase": "wrong"}, tmp_path)


def test_databricks_connection_kwargs():
    dbx = warehouses.get("databricks")
    kw = dbx.connection_kwargs({**DBX, "host": "https://adb-1.2.azuredatabricks.net/", "token": "dapi1"})
    assert kw["server_hostname"] == "adb-1.2.azuredatabricks.net" and kw["access_token"] == "dapi1"
    assert kw["catalog"] == "main" and kw["schema"] == "dbt_dev" and kw["http_path"].endswith("abc")


def _project(tmp_path, monkeypatch, output):
    from app import store

    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    store.init()
    (tmp_path / "dbt_project.yml").write_text("name: shop\nprofile: shop\n")
    (tmp_path / "profiles.yml").write_text(yaml.safe_dump({"shop": {"target": "dev", "outputs": {"dev": output}}}))
    return {"id": 1, "path": str(tmp_path)}


def test_snowflake_connect_and_lowercase_columns(tmp_path, monkeypatch):
    import snowflake.connector

    seen: dict[str, Any] = {}
    conn = FakeConn(lambda sql: (["TABLE_SCHEMA", "TABLE_NAME"], [("ANALYTICS", "ORDERS")]))
    monkeypatch.setattr(snowflake.connector, "connect", lambda **kw: seen.update(kw) or conn)
    project = _project(tmp_path, monkeypatch, {"type": "snowflake", **SF, "authenticator": "snowflake", "password": "pw"})
    res = connections.test_connection(project)
    assert res["ok"] and "Snowflake" in res["version"], res
    assert seen["warehouse"] == "wh" and seen["password"] == "pw"
    rows = connections.query(project, "select table_schema, table_name from information_schema.tables", portable=True)
    assert rows["columns"] == ["table_schema", "table_name"] and rows["rows"][0]["table_name"] == "ORDERS"


def test_snowflake_elementary_folds_names_to_capitals(tmp_path, monkeypatch):
    def responses(sql):
        if "information_schema.tables" in sql.lower():
            return ["table_catalog", "table_schema"], [("ANALYTICS", "DBT_DEV_ELEMENTARY")]
        if "row_number" in sql.lower():
            return ["test_unique_id", "status"], [("test.a", "fail")]
        return ["x"], []

    conn = FakeConn(responses)
    monkeypatch.setattr(warehouses.get("snowflake"), "connect", lambda out, path: conn)
    project = _project(tmp_path, monkeypatch, {"type": "snowflake", **SF, "password": "pw"})
    data = elementary.overview(project)
    assert data["installed"] and data["test_counts"]["fail"] == 1
    assert "ANALYTICS.information_schema.tables" in conn.log[0]
    assert any('"ANALYTICS"."DBT_DEV_ELEMENTARY"."ELEMENTARY_TEST_RESULTS"' in sql for sql in conn.log)


def test_databricks_connect_and_translation(tmp_path, monkeypatch):
    from databricks import sql

    seen: dict[str, Any] = {}
    conn = FakeConn(lambda s: (["u"], [("dbt@acme.com",)]))
    monkeypatch.setattr(sql, "connect", lambda **kw: seen.update(kw) or conn)
    project = _project(tmp_path, monkeypatch, {"type": "databricks", **DBX, "token": "dapi1"})
    res = connections.test_connection(project)
    assert res == {"ok": True, "type": "databricks", "version": "Databricks catalog main as dbt@acme.com"}, res
    assert seen["access_token"] == "dapi1" and "credentials_provider" not in seen
    connections.query(project, 'select * from "main"."information_schema"."tables" where table_name = %s', ("o'rders",),
                      portable=True)
    assert "`main`.`information_schema`.`tables`" in conn.log[-1] and "'o\\'rders'" in conn.log[-1]


def test_databricks_service_principal_uses_credentials_provider(tmp_path, monkeypatch):
    from databricks import sql

    seen: dict[str, Any] = {}
    monkeypatch.setattr(sql, "connect", lambda **kw: seen.update(kw) or FakeConn(lambda s: (["u"], [("sp",)])))
    project = _project(tmp_path, monkeypatch, {"type": "databricks", **DBX, "client_id": "c", "client_secret": "s"})
    assert connections.test_connection(project)["ok"]
    assert callable(seen["credentials_provider"]) and "access_token" not in seen


def test_profiling_relations():
    from app import profiling

    sf, dbx = warehouses.get("snowflake"), warehouses.get("databricks")
    assert profiling._relation(sf, ("analytics", "dbt_dev", "orders"))[0] == '"DBT_DEV"."ORDERS"'
    assert profiling._relation(dbx, ("main", "dbt_dev", "orders"))[0] == '"main"."dbt_dev"."orders"'
    assert profiling._relation(warehouses.get("postgres"), ("db", "s", "t"))[0] == '"s"."t"'
    assert profiling._sample_from(dbx, "t", 1000, 10)[0].startswith("from t where random()")


def test_dlt_destinations(tmp_path, monkeypatch):
    view = {"path": str(tmp_path), "id": 1}

    def env_for(out):
        monkeypatch.setattr(connections, "resolve", lambda v, t=None: {**out, "_target": "t"})
        return ingest.destination_env(view)

    env, summary = env_for({"type": "snowflake", **SF, "password": "pw", "role": "R"})
    assert env["DESTINATION_TYPE"] == "snowflake" and env["DESTINATION__SNOWFLAKE__CREDENTIALS__PASSWORD"] == "pw"
    assert env["DESTINATION__SNOWFLAKE__CREDENTIALS__HOST"] == "xy123.eu-west-1" and summary["where"].endswith("analytics")
    assert env["DESTINATION__SNOWFLAKE__CREDENTIALS__ROLE"] == "R"
    (tmp_path / "k.p8").write_text("PEM")
    env, _ = env_for({"type": "snowflake", **SF, "private_key_path": "k.p8"})
    assert env["DESTINATION__SNOWFLAKE__CREDENTIALS__PRIVATE_KEY"] == "PEM"
    env, _ = env_for({"type": "databricks", **DBX, "token": "t"})
    assert env["DESTINATION__DATABRICKS__CREDENTIALS__ACCESS_TOKEN"] == "t"
    assert env["DESTINATION__DATABRICKS__CREDENTIALS__CATALOG"] == "main"
    env, _ = env_for({"type": "databricks", **DBX, "client_id": "c", "client_secret": "s"})
    assert env["DESTINATION__DATABRICKS__CREDENTIALS__CLIENT_ID"] == "c"
    with pytest.raises(ingest.IngestError):
        env_for({"type": "snowflake", **SF, "authenticator": "externalbrowser"})
