"""Databricks (dbt-databricks), SQL warehouses and clusters through Unity Catalog.

Sign-in, the same fields as dbt-databricks:
- ``token``: a personal access token,
- ``client_id`` and ``client_secret``: OAuth for a service principal (machine to machine).

The catalog plays the part of the database: relations are written catalog.schema.name.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Adapter, Field, WarehouseError, missing_driver


class DatabricksAdapter(Adapter):
    def __init__(self) -> None:
        super().__init__(
            type="databricks", label="Databricks", dialect="databricks", param_style="inline",
            version_sql="select current_user()", driver_package="databricks-sql-connector databricks-sdk",
            three_part=True, sample_style="random",
            fields=[
                Field("host", required=True, help="The workspace host, such as adb-123.4.azuredatabricks.net or dbc-ab12.cloud.databricks.com."),
                Field("http_path", required=True, label="HTTP path",
                      help="From the SQL warehouse or cluster's connection details, such as /sql/1.0/warehouses/abc123."),
                Field("token", "password", secret=True, label="personal access token",
                      help="Leave empty when you sign in as a service principal. Or use {{ env_var('DATABRICKS_TOKEN') }}."),
                Field("client_id", label="service principal client ID", help="For OAuth machine-to-machine sign-in."),
                Field("client_secret", "password", secret=True, label="service principal secret"),
                Field("catalog", required=True, help="The Unity Catalog catalog dbt builds in."),
                Field("schema", required=True, default="default"),
                Field("threads", "number", default=4),
            ],
        )

    def validate(self, out: dict[str, Any]) -> None:
        if not out.get("token") and not (out.get("client_id") and out.get("client_secret")):
            raise WarehouseError("Databricks needs a personal access token, or a service principal's client ID and secret")

    def connection_kwargs(self, out: dict[str, Any]) -> dict[str, Any]:
        """Arguments for databricks.sql.connect, without the credentials provider (so tests can check them)."""
        kwargs: dict[str, Any] = {
            "server_hostname": str(out.get("host") or "").replace("https://", "").rstrip("/"),
            "http_path": out.get("http_path"), "_socket_timeout": 60,
        }
        if out.get("catalog"):
            kwargs["catalog"] = out["catalog"]
        if out.get("schema"):
            kwargs["schema"] = out["schema"]
        if out.get("token"):
            kwargs["access_token"] = out["token"]
        return kwargs

    def connect(self, out: dict[str, Any], project_path: Path) -> Any:
        try:
            from databricks import sql
        except ImportError as exc:
            raise missing_driver(self, exc) from exc
        kwargs = self.connection_kwargs(out)
        if not out.get("token"):
            try:
                from databricks.sdk.core import Config, oauth_service_principal
            except ImportError as exc:
                raise missing_driver(self, exc) from exc
            host = kwargs["server_hostname"]

            def provider() -> Any:
                return oauth_service_principal(Config(
                    host=f"https://{host}", client_id=out.get("client_id"), client_secret=out.get("client_secret")))
            kwargs["credentials_provider"] = provider
        return sql.connect(**kwargs)

    def harden(self, conn: Any, timeout: int) -> None:
        cur = conn.cursor()
        try:
            cur.execute(f"set statement_timeout = {int(timeout)}")
        except Exception:  # noqa: BLE001 - all-purpose clusters do not have this setting
            pass

    def _catalog(self, out: dict[str, Any]) -> str:
        return str(out.get("catalog") or "system").replace('"', "")

    def columns_view(self, out: dict[str, Any], schema: str) -> str:
        return f'"{self._catalog(out)}"."information_schema"."columns"'

    def usage_log_sql(self, out: dict[str, Any], days: int) -> str | None:
        return ("select statement_text as query_text, executed_by as user_name, start_time from system.query.history "
                f"where statement_type = 'SELECT' and execution_status = 'FINISHED' "
                f"and start_time >= date_sub(current_timestamp(), {int(days)}) order by start_time limit 50000")

    def tables_view(self, out: dict[str, Any]) -> str:
        return f'"{self._catalog(out)}"."information_schema"."tables"'

    def describe_version(self, value: Any, out: dict[str, Any]) -> str:
        return f"Databricks catalog {out.get('catalog')} as {value}"
