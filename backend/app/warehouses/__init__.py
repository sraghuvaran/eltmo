"""Warehouse adapters, keyed by the dbt adapter type used in profiles.yml."""
from __future__ import annotations

from .base import MASK, Adapter, Field, WarehouseError
from .bigquery import BigQueryAdapter
from .databricks import DatabricksAdapter
from .duck import DuckDBAdapter
from .postgres import PostgresAdapter
from .redshift import RedshiftAdapter
from .snowflake import SnowflakeAdapter

ADAPTERS: dict[str, Adapter] = {a.type: a for a in (
    PostgresAdapter(), DuckDBAdapter(), RedshiftAdapter(), BigQueryAdapter(),
    SnowflakeAdapter(), DatabricksAdapter(),
)}


def get(wtype: str | None) -> Adapter:
    adapter = ADAPTERS.get(wtype or "")
    if not adapter:
        raise WarehouseError(f"Unsupported warehouse type {wtype!r}; use one of {', '.join(ADAPTERS)}")
    return adapter


__all__ = ["ADAPTERS", "MASK", "Adapter", "Field", "WarehouseError", "get"]
