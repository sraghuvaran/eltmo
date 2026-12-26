"""The shape every warehouse adapter fills in.

An adapter describes one dbt adapter type (``type:`` in profiles.yml): the fields its
connection form offers, which of them are secrets, how to open a read-only DB-API
connection for previews and Elementary queries, and which SQL dialect it speaks.

To add a warehouse (Snowflake, Databricks, ...): subclass ``Adapter`` in a new module,
fill in ``type``, ``label``, ``dialect``, ``fields`` and ``connect``, and register it in
``warehouses/__init__.py``. The form, validation, connection test, data preview and the
Elementary reader then work without further changes.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

MASK = "********"


class WarehouseError(ValueError):
    """A problem with a connection's settings, shown to the user as is."""


@dataclass
class Field:
    name: str
    kind: str = "text"  # text | number | password | select | json
    required: bool = False
    default: Any = ""
    label: str | None = None
    help: str | None = None
    options: list[str] | None = None
    # Show (and validate) the field only when another field has one of these values,
    # e.g. {"method": ["service-account"]}.
    show_when: dict[str, list[str]] | None = None
    secret: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["label"] = self.label or self.name
        return data

    def visible(self, values: dict[str, Any]) -> bool:
        if not self.show_when:
            return True
        return all(str(values.get(k) or "") in allowed for k, allowed in self.show_when.items())


@dataclass
class Adapter:
    type: str = ""
    label: str = ""
    dialect: str = "postgres"  # sqlglot dialect
    fields: list[Field] = field(default_factory=list)
    # How the DB-API driver takes parameters: "format" (%s), "qmark" (?), or "inline"
    # (the adapter writes values into the SQL as safely quoted literals).
    param_style: str = "format"
    version_sql: str = "select version()"
    # Python package to install when the driver is missing.
    driver_package: str = ""
    # How profiling samples a big table: "tablesample" (TABLESAMPLE SYSTEM) or "random" (where random() < p,
    # for warehouses without TABLESAMPLE such as Redshift).
    sample_style: str = "tablesample"
    # Names dbt wrote without quotes are stored in this case ("upper" on Snowflake), so the app
    # folds model names to it before quoting them.
    fold: str = ""
    # Result column names come back in capitals (Snowflake); the app reads them in lower case.
    lowercase_columns: bool = False
    # Relations are written catalog.schema.name (BigQuery projects, Databricks catalogs).
    three_part: bool = False

    # ---- form and profiles.yml ----------------------------------------------

    @property
    def secret_fields(self) -> set[str]:
        return {f.name for f in self.fields if f.secret}

    def normalize(self, spec: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
        """Turn submitted form values into the profiles.yml output for this target."""
        values = {f.name: spec.get(f.name, f.default) for f in self.fields}
        out: dict[str, Any] = {"type": self.type}
        for f in self.fields:
            if not f.visible(values):
                continue
            value = spec.get(f.name, None if f.secret else f.default)  # absent: use the default
            if f.secret and value in (None, "", MASK):
                value = existing.get(f.name)  # keep the stored secret when the form leaves it blank
            if f.kind == "select" and value in (None, ""):
                value = f.default
            if value in (None, "") or (isinstance(value, str) and not value.strip()):
                if f.required:
                    raise WarehouseError(f"{f.label or f.name} is required for {self.label}")
                continue
            out[f.name] = self.coerce(f, value)
        self.validate(out)
        return out

    def coerce(self, f: Field, value: Any) -> Any:
        templated = isinstance(value, str) and "{{" in value
        if f.kind == "number" and not templated:
            try:
                return int(value)
            except (TypeError, ValueError) as exc:
                raise WarehouseError(f"{f.label or f.name} must be a whole number") from exc
        if f.kind == "select" and f.options and value not in f.options:
            raise WarehouseError(f"{f.label or f.name} must be one of {', '.join(f.options)}")
        if f.kind == "json" and isinstance(value, str) and not templated:
            try:
                value = json.loads(value)
            except json.JSONDecodeError as exc:
                raise WarehouseError(f"{f.label or f.name} is not valid JSON: {exc.msg}") from exc
            if not isinstance(value, dict):
                raise WarehouseError(f"{f.label or f.name} must be a JSON object")
        return value

    def validate(self, out: dict[str, Any]) -> None:
        """Checks across fields, after each field has been read."""

    # ---- connecting and querying --------------------------------------------

    def connect(self, out: dict[str, Any], project_path: Path) -> Any:
        """Open a DB-API connection from a rendered profiles.yml output."""
        raise NotImplementedError

    def harden(self, conn: Any, timeout: int) -> None:
        """Ask the server to stop statements that run longer than ``timeout`` seconds."""

    def columns_view(self, out: dict[str, Any], schema: str) -> str:
        """information_schema.columns for one schema, written in PostgreSQL syntax."""
        return "information_schema.columns"

    def describe_version(self, value: Any, out: dict[str, Any]) -> str:
        return str(value)

    def tables_view(self, out: dict[str, Any]) -> str:
        """information_schema.tables for the whole warehouse, written in PostgreSQL syntax."""
        return "information_schema.tables"

    def usage_log_sql(self, out: dict[str, Any], days: int) -> str | None:
        """Native SQL that lists recent read queries: columns ``query_text``, ``user_name``, ``start_time``.

        None when the warehouse keeps no usable query log (DuckDB, PostgreSQL), so only queries made
        through Eltmo are counted there.
        """
        return None

    def prepare(self, sql: str, params: tuple | list | None, portable: bool) -> tuple[str, Any]:
        """Make SQL ready for this warehouse's driver.

        ``portable`` SQL is written in PostgreSQL syntax with %s parameters and is
        translated to this warehouse's dialect. Other SQL is already native (it uses
        relation names dbt wrote) and only has its parameters adjusted.
        """
        params = tuple(params or ())
        if portable and self.dialect != "postgres":
            inline = self.param_style == "inline" and params
            tree = sqlglot.parse_one(_named(sql) if inline else sql, read="postgres")
            if inline:
                tree, params = _inline(tree, params), ()
            sql = tree.sql(dialect=self.dialect)
        elif params and self.param_style == "qmark":
            sql = sql.replace("%s", "?")
        elif params and self.param_style == "inline":
            tree = _inline(sqlglot.parse_one(_named(sql), read=self.dialect), params)
            sql, params = tree.sql(dialect=self.dialect), ()
        return sql, (params or None)

    def relation_name(self, name: str) -> str:
        """A model, seed or source name as it is stored in this warehouse."""
        return name.upper() if self.fold == "upper" else name

    def describe(self) -> dict[str, Any]:
        return {"type": self.type, "label": self.label, "dialect": self.dialect}


def resolve_path(value: str, project_path: Path) -> str:
    path = Path(value).expanduser()
    return str(path if path.is_absolute() else project_path / path)


def missing_driver(adapter: Adapter, exc: ImportError) -> WarehouseError:
    return WarehouseError(
        f"The {adapter.label} driver is not installed ({exc.name}). "
        f"Install it with: pip install {adapter.driver_package}"
    )


def _literal(value: Any) -> exp.Expression:
    if value is None:
        return exp.null()
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(value)
    return exp.Literal.string(str(value))


def _named(sql: str) -> str:
    """Number each %s placeholder (:p0, :p1, ...) so values can be matched by name."""
    counter = iter(range(10_000))
    return re.sub(r"%s", lambda _m: f":p{next(counter)}", sql)


def _inline(tree: exp.Expression, params: tuple) -> exp.Expression:
    """Replace numbered placeholders with quoted literals (for drivers without %s)."""
    def swap(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Placeholder):
            name = str(node.this or "")
            if not name.startswith("p") or not name[1:].isdigit() or int(name[1:]) >= len(params):
                raise WarehouseError(f"Unexpected query parameter {node.sql()!r}")
            return _literal(params[int(name[1:])])
        return node
    return tree.transform(swap)
