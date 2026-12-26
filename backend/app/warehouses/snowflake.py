"""Snowflake (dbt-snowflake).

Sign-in, the same fields as dbt-snowflake:
- a ``password``,
- a key pair: ``private_key_path`` (an encrypted or plain PKCS#8 key on the server) with an optional
  ``private_key_passphrase``,
- ``authenticator: oauth`` with a ``token``.

``externalbrowser`` is offered for a developer running the app on their own machine; it opens a
browser window on the server, so it cannot work on a shared deployment.

Snowflake stores names dbt wrote without quotes in capitals, so the app folds model names to
capitals when it queries them, and reads result column names in lower case.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .base import Adapter, Field, WarehouseError, missing_driver, resolve_path

OAUTH = {"authenticator": ["oauth"]}
_SIMPLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


class SnowflakeAdapter(Adapter):
    def __init__(self) -> None:
        super().__init__(
            type="snowflake", label="Snowflake", dialect="snowflake", version_sql="select current_version()",
            driver_package="snowflake-connector-python", fold="upper", lowercase_columns=True,
            fields=[
                Field("account", required=True,
                      help="The account identifier, such as xy12345.eu-west-1 or myorg-myaccount (no .snowflakecomputing.com)."),
                Field("user", required=True),
                Field("authenticator", "select", default="snowflake", options=["snowflake", "oauth", "externalbrowser"],
                      help="snowflake: password or key pair. oauth: a token. externalbrowser: SSO in a browser on the server."),
                Field("password", "password", secret=True, show_when={"authenticator": ["snowflake"]},
                      help="Leave empty when you use a key pair (the key is used when both are set). Or use {{ env_var('SNOWFLAKE_PASSWORD') }}."),
                Field("private_key_path", show_when={"authenticator": ["snowflake"]}, label="private key file",
                      help="Path to a PKCS#8 private key on the server, for key pair sign-in."),
                Field("private_key_passphrase", "password", secret=True, show_when={"authenticator": ["snowflake"]},
                      label="private key passphrase"),
                Field("token", "password", secret=True, show_when=OAUTH, required=True, label="OAuth token"),
                Field("role", help="The role to use. Give a read-only role to a connection used for browsing data."),
                Field("database", required=True),
                Field("warehouse", required=True, help="The virtual warehouse that runs queries."),
                Field("schema", required=True, default="PUBLIC"),
                Field("threads", "number", default=4),
                Field("query_tag", help="Shown in Snowflake's query history, so Eltmo's queries can be told apart."),
                Field("client_session_keep_alive", "select", options=["", "true", "false"], default="",
                      label="keep session alive"),
            ],
        )

    def coerce(self, f: Field, value: Any) -> Any:
        if f.name == "client_session_keep_alive" and value in ("true", "false"):
            return value == "true"
        return super().coerce(f, value)

    def validate(self, out: dict[str, Any]) -> None:
        if (out.get("authenticator") or "snowflake") == "snowflake" and not (
                out.get("password") or out.get("private_key_path") or out.get("private_key")):
            raise WarehouseError("Snowflake needs a password or a private key file (or use the oauth authenticator)")

    def connection_kwargs(self, out: dict[str, Any], project_path: Path) -> dict[str, Any]:
        """Arguments for snowflake.connector.connect (kept separate so tests can check them)."""
        kwargs: dict[str, Any] = {
            "account": out.get("account"), "user": out.get("user"), "login_timeout": 15, "network_timeout": 60,
            "application": "Eltmo",
        }
        for key in ("role", "warehouse", "database", "schema"):
            if out.get(key):
                kwargs[key] = out[key]
        if out.get("client_session_keep_alive") is not None:
            kwargs["client_session_keep_alive"] = bool(out["client_session_keep_alive"])
        if out.get("query_tag"):
            kwargs["session_parameters"] = {"QUERY_TAG": out["query_tag"]}
        auth = out.get("authenticator") or "snowflake"
        if auth == "oauth":
            kwargs.update(authenticator="oauth", token=out.get("token"))
        elif auth == "externalbrowser":
            kwargs["authenticator"] = "externalbrowser"
        elif out.get("private_key_path"):
            kwargs["private_key"] = self._private_key(out, project_path)
        else:
            kwargs["password"] = out.get("password") or out.get("pass")
        return kwargs

    def _private_key(self, out: dict[str, Any], project_path: Path) -> bytes:
        try:
            from cryptography.hazmat.primitives import serialization
        except ImportError as exc:
            raise missing_driver(self, exc) from exc
        path = Path(resolve_path(str(out["private_key_path"]), project_path))
        try:
            pem = path.read_bytes()
        except OSError as exc:
            raise WarehouseError(f"Could not read the Snowflake private key file: {exc}") from exc
        passphrase = out.get("private_key_passphrase")
        try:
            key = serialization.load_pem_private_key(pem, password=passphrase.encode() if passphrase else None)
        except (ValueError, TypeError) as exc:
            raise WarehouseError(f"The Snowflake private key could not be read: {exc}") from exc
        return key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption())

    def connect(self, out: dict[str, Any], project_path: Path) -> Any:
        try:
            import snowflake.connector
        except ImportError as exc:
            raise missing_driver(self, exc) from exc
        conn = snowflake.connector.connect(**self.connection_kwargs(out, project_path))
        return conn

    def harden(self, conn: Any, timeout: int) -> None:
        cur = conn.cursor()
        cur.execute(f"alter session set statement_timeout_in_seconds = {int(timeout)}")

    def _database(self, out: dict[str, Any]) -> str:
        db = str(out.get("database") or "")
        return db.upper() if _SIMPLE.match(db) else '"' + db.replace('"', '') + '"'

    def columns_view(self, out: dict[str, Any], schema: str) -> str:
        return f"{self._database(out)}.information_schema.columns"

    def usage_log_sql(self, out: dict[str, Any], days: int) -> str | None:
        return ("select query_text, user_name, start_time from snowflake.account_usage.query_history "
                f"where start_time >= dateadd(day, -{int(days)}, current_timestamp()) and query_type = 'SELECT' "
                "and execution_status = 'SUCCESS' order by start_time limit 50000")

    def tables_view(self, out: dict[str, Any]) -> str:
        return f"{self._database(out)}.information_schema.tables"

    def describe_version(self, value: Any, out: dict[str, Any]) -> str:
        return f"Snowflake {value}, account {out.get('account')}"
