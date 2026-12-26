"""Amazon Redshift (dbt-redshift), provisioned clusters and Serverless.

Two ways to sign in, the same as dbt-redshift:
- ``database``: a database user and password.
- ``iam``: temporary credentials from AWS IAM, using an AWS CLI profile, access keys, or the
  default AWS credential chain (environment, instance role).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Adapter, Field, WarehouseError, missing_driver
from .postgres import SSL_MODES

IAM = {"method": ["iam"]}
PASSWORD = {"method": ["database"]}


class RedshiftAdapter(Adapter):
    def __init__(self) -> None:
        super().__init__(
            type="redshift", label="Amazon Redshift", dialect="redshift", driver_package="dbt-redshift",
            sample_style="random",
            fields=[
                Field("method", "select", required=True, default="database", options=["database", "iam"],
                      label="authentication",
                      help="database: user and password. iam: temporary credentials from AWS IAM."),
                Field("host", required=True, help="Cluster or Serverless workgroup endpoint, without the port."),
                Field("port", "number", required=True, default=5439),
                Field("user", required=True, help="The database user (for IAM, the db_user to sign in as)."),
                Field("password", "password", secret=True, show_when=PASSWORD, required=True,
                      help="Or use {{ env_var('REDSHIFT_PASSWORD') }} to keep secrets out of the file."),
                Field("cluster_id", show_when=IAM,
                      help="Provisioned clusters only. Leave empty for Redshift Serverless."),
                Field("region", show_when=IAM, help="For example us-east-1. Read from the host when empty."),
                Field("iam_profile", show_when=IAM, label="AWS profile",
                      help="A profile from ~/.aws/credentials. Leave empty to use access keys or the default chain."),
                Field("access_key_id", show_when=IAM, label="AWS access key ID"),
                Field("secret_access_key", "password", secret=True, show_when=IAM, label="AWS secret access key"),
                Field("dbname", required=True, label="database"),
                Field("schema", required=True, default="public"),
                Field("threads", "number", default=4),
                Field("sslmode", "select", options=SSL_MODES, default="prefer"),
                Field("ra3_node", "select", options=["", "true", "false"], default="",
                      help="Set to true on RA3 nodes to allow cross-database sources."),
            ],
        )

    def coerce(self, f: Field, value: Any) -> Any:
        if f.name == "ra3_node" and value in ("true", "false"):
            return value == "true"
        return super().coerce(f, value)

    def validate(self, out: dict[str, Any]) -> None:
        if out.get("method") == "iam":
            if bool(out.get("access_key_id")) != bool(out.get("secret_access_key")):
                raise WarehouseError("Give both the AWS access key ID and secret access key, or neither")
            if out.get("iam_profile") and out.get("access_key_id"):
                raise WarehouseError("Use either an AWS profile or access keys, not both")

    def connection_kwargs(self, out: dict[str, Any]) -> dict[str, Any]:
        """Arguments for redshift_connector.connect (kept separate so tests can check them)."""
        kwargs: dict[str, Any] = {
            "host": out.get("host"), "port": int(out.get("port") or 5439),
            "database": out.get("dbname") or out.get("database"), "timeout": 15,
        }
        sslmode = out.get("sslmode") or "prefer"
        if sslmode == "disable":
            kwargs["ssl"] = False
        elif sslmode in ("verify-ca", "verify-full"):
            kwargs["sslmode"] = sslmode
        if (out.get("method") or "database") == "iam":
            kwargs.update(iam=True, db_user=out.get("user"))
            if out.get("cluster_id"):
                kwargs["cluster_identifier"] = out["cluster_id"]
            else:
                kwargs["is_serverless"] = ".redshift-serverless." in str(out.get("host") or "")
            for key, arg in (("region", "region"), ("iam_profile", "profile"),
                             ("access_key_id", "access_key_id"), ("secret_access_key", "secret_access_key")):
                if out.get(key):
                    kwargs[arg] = out[key]
        else:
            kwargs.update(user=out.get("user"), password=out.get("password") or out.get("pass"))
        return kwargs

    def connect(self, out: dict[str, Any], project_path: Path) -> Any:
        try:
            import redshift_connector
        except ImportError as exc:
            raise missing_driver(self, exc) from exc
        conn = redshift_connector.connect(**self.connection_kwargs(out))
        conn.autocommit = True
        return conn

    def harden(self, conn: Any, timeout: int) -> None:
        cur = conn.cursor()
        cur.execute(f"set statement_timeout to {int(timeout) * 1000}")

    def usage_log_sql(self, out: dict[str, Any], days: int) -> str | None:
        return ("select h.query_text, u.usename as user_name, h.start_time from sys_query_history h "
                "join pg_user u on u.usesysid = h.user_id where h.query_type = 'SELECT' and h.status = 'success' "
                f"and h.start_time >= dateadd(day, -{int(days)}, getdate()) order by h.start_time limit 50000")
