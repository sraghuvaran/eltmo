"""PostgreSQL (dbt-postgres)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Adapter, Field, missing_driver

SSL_MODES = ["", "disable", "allow", "prefer", "require", "verify-ca", "verify-full"]


def _postgres_fields(port: int, schema: str) -> list[Field]:
    return [
        Field("host", required=True, default="localhost"),
        Field("port", "number", required=True, default=port),
        Field("user", required=True),
        Field("password", "password", secret=True,
              help="Or use {{ env_var('PGPASSWORD') }} to keep secrets out of the file."),
        Field("dbname", required=True, label="database"),
        Field("schema", required=True, default=schema),
        Field("threads", "number", default=4),
        Field("sslmode", "select", options=SSL_MODES, default=""),
    ]


class PostgresAdapter(Adapter):
    def __init__(self) -> None:
        super().__init__(type="postgres", label="PostgreSQL", dialect="postgres",
                         fields=_postgres_fields(5432, "public"), driver_package="psycopg2-binary")

    def connect(self, out: dict[str, Any], project_path: Path) -> Any:
        try:
            import psycopg2
        except ImportError as exc:
            raise missing_driver(self, exc) from exc
        conn = psycopg2.connect(
            host=out.get("host"), port=out.get("port", 5432), user=out.get("user"),
            password=out.get("password") or out.get("pass"), dbname=out.get("dbname") or out.get("database"),
            sslmode=out.get("sslmode") or None, connect_timeout=10,
        )
        conn.set_session(readonly=not out.get("_writable"), autocommit=True)
        return conn

    def harden(self, conn: Any, timeout: int) -> None:
        with conn.cursor() as cur:
            cur.execute(f"set statement_timeout = {int(timeout) * 1000}")
