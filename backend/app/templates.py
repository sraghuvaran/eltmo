"""Templates and scaffolding: new models, snapshots and sources that follow the team's conventions.

Built-in templates:
  sources      a sources .yml for every table in a warehouse schema, with their columns
  staging      stg_<source>__<table>: one view per source table, columns listed, key tested
  incremental  an incremental model with a unique key and an is_incremental() filter
  snapshot     a YAML snapshot (dbt 1.9+) with the timestamp or check strategy
  dimension    dim_<entity>: one row per key, key tested unique and not null
  fact         fct_<name>: a base model joined to dimensions on their keys
  staging_all  sources plus a staging model for every table of a schema (dlt loads included), in one go
  unit_test    dbt unit tests (dbt 1.8+): mock input rows and the rows the model should return

Teams can add their own templates (SQL with ${name}, ${from}, ${key} placeholders, a folder, a
materialization and whether to test the key). Every template has a preview that shows the
files before anything is written, and never overwrites an existing file.
"""
from __future__ import annotations

import re
import string
from typing import Any

import yaml

from . import artifacts, connections, files, store

NAME_OK = files.NAME_OK
BUILT_IN = [
    {"id": "sources", "label": "Sources from a warehouse schema",
     "description": "Declares every table in a schema as a dbt source, with its columns, in one .yml file.",
     "fields": ["source_name", "schema", "database"]},
    {"id": "staging", "label": "Staging model for a source",
     "description": "stg_<source>__<table>: a view that selects and lists every column of one source table, with its key tested.",
     "fields": ["source", "key"]},
    {"id": "incremental", "label": "Incremental model",
     "description": "Adds only new or changed rows each run, matched on a unique key.",
     "fields": ["name", "from", "key", "updated_at", "strategy", "lookback_days", "on_schema_change", "folder"]},
    {"id": "snapshot", "label": "Snapshot (type 2 history)",
     "description": "Keeps every version of each row, using an updated-at column or a list of columns to compare.",
     "fields": ["name", "from", "key", "updated_at", "check_cols", "hard_deletes", "target_schema"]},
    {"id": "dimension", "label": "Dimension",
     "description": "dim_<entity>: one row per key from a model, with the key tested unique and not null.",
     "fields": ["name", "from", "key", "folder"]},
    {"id": "fact", "label": "Fact",
     "description": "fct_<name>: a base model joined to dimensions on their keys.",
     "fields": ["name", "from", "key", "joins", "folder"]},
    {"id": "staging_all", "label": "Staging for a whole schema or dlt load",
     "description": "Sources plus one staging model and YAML per table, in one click. dlt bookkeeping tables and columns are left out.",
     "fields": ["source_name", "schema", "database", "tables"], "wizard": True},
    {"id": "unit_test", "label": "Unit tests (mock rows)",
     "description": "Fill in a grid of input rows and the rows a model should return. Writes a dbt unit test (dbt 1.8+).",
     "fields": ["model", "tests"], "wizard": True},
]
IDS = {t["id"] for t in BUILT_IN}


class TemplateError(ValueError):
    pass


# ---- the project's models and sources -----------------------------------------------------------

def _manifest(project: dict[str, Any]) -> dict[str, Any]:
    m = artifacts.manifest(project)
    if not m:
        raise TemplateError("Parse the project first (Develop → parse) so templates know its models and sources")
    return m


def _node_by_name(m: dict[str, Any], name: str) -> tuple[str, dict[str, Any]] | None:
    """A model, seed or snapshot by name, or a source as source_name.table."""
    for uid, n in (m.get("nodes") or {}).items():
        if n.get("resource_type") in ("model", "seed", "snapshot") and n.get("name") == name:
            return uid, n
    for uid, n in (m.get("sources") or {}).items():
        if f"{n.get('source_name')}.{n.get('name')}" == name:
            return uid, n
    return None


def _from(m: dict[str, Any], name: str) -> tuple[str, str, list[str]]:
    """(unique_id, the ref() or source() call, its column names) for a model or source name."""
    found = _node_by_name(m, name)
    if not found:
        raise TemplateError(f"No model, seed, snapshot or source named {name!r}")
    uid, n = found
    if n.get("resource_type") == "source":
        call = "{{ source('" + n["source_name"] + "', '" + n["name"] + "') }}"
    else:
        call = "{{ ref('" + n["name"] + "') }}"
    return uid, call, [c["name"] for c in artifacts.node_columns(m, None, uid)]


def _columns(project: dict[str, Any], m: dict[str, Any], uid: str) -> list[dict[str, Any]]:
    return artifacts.node_columns(m, artifacts.catalog(project), uid)


def _model_dir(project: dict[str, Any]) -> str:
    return (artifacts.project_file(project["path"]).get("model-paths") or ["models"])[0]


def _snapshot_dir(project: dict[str, Any]) -> str:
    return (artifacts.project_file(project["path"]).get("snapshot-paths") or ["snapshots"])[0]


def _yml_model(name: str, description: str, columns: list[dict[str, Any]], key: str | None) -> dict[str, Any]:
    cols = []
    for c in columns:
        entry: dict[str, Any] = {"name": c["name"]}
        if c.get("description"):
            entry["description"] = c["description"]
        if key and c["name"].lower() == key.lower():
            entry["data_tests"] = ["unique", "not_null"]
        cols.append(entry)
    if key and not any(c["name"].lower() == key.lower() for c in columns):
        cols.insert(0, {"name": key, "data_tests": ["unique", "not_null"]})
    out: dict[str, Any] = {"name": name, "description": description}
    if cols:
        out["columns"] = cols
    return out


def _dump(doc: dict[str, Any]) -> str:
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120)


def _name(value: Any, what: str = "Name") -> str:
    name = str(value or "").strip()
    if not NAME_OK.match(name):
        raise TemplateError(f"{what} must be lower_snake_case")
    return name


def _ident(value: Any, what: str) -> str:
    v = str(value or "").strip()
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_$]*$", v):
        raise TemplateError(f"{what} must be a plain column or schema name")
    return v


def _cols_sql(cols: list[str], indent: str = "        ") -> str:
    return (",\n" + indent).join(cols) if cols else "*"



def _schema_tables(project: dict[str, Any], schema: str, database: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Every table in a warehouse schema with its columns, read from the information schema."""
    adapter, out = connections.adapter_for(project)
    if adapter.type == "bigquery":
        dataset = f"`{database or out.get('project')}`.`{schema}`"
        sql = (f"select table_name, column_name, data_type from {dataset}.INFORMATION_SCHEMA.COLUMNS"
               " order by table_name, ordinal_position")
        rows = connections.query(project, sql, limit=20000)["rows"]
    else:
        sql = ("select table_name, column_name, data_type from information_schema.columns"
               " where lower(table_schema) = lower(%s) order by table_name, ordinal_position")
        rows = connections.query(project, sql, (schema,), limit=20000, portable=True)["rows"]
    rows = [{k.lower(): v for k, v in r.items()} for r in rows]
    if not rows:
        raise TemplateError(f"Schema {schema!r} has no tables this connection can see")
    tables: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        tables.setdefault(str(r["table_name"]), []).append({"name": str(r["column_name"]).lower(),
                                                            "data_type": str(r["data_type"]).lower()})
    return tables


def list_schemas(project: dict[str, Any]) -> list[str]:
    """Schemas the connection can see (system schemas left out), for the schema picker."""
    adapter, out = connections.adapter_for(project)
    if adapter.type == "bigquery":
        res = connections.query(project, f"select schema_name from `{out.get('project')}`.INFORMATION_SCHEMA.SCHEMATA", limit=2000)
    else:
        res = connections.query(project, "select schema_name from information_schema.schemata order by 1", limit=2000, portable=True)
    names = [str(next(iter({k.lower(): v for k, v in r.items()}.values()))) for r in res["rows"]]
    skip = ("information_schema", "pg_", "main_", "temp")
    return [n for n in names if not n.lower().startswith(skip) and n.lower() not in ("sys", "pg_catalog")]


def schema_overview(project: dict[str, Any], schema: str, database: str | None = None) -> dict[str, Any]:
    """What the staging wizard shows: each table, its columns, and whether the schema is a dlt load."""
    schema = _ident(schema, "Schema")
    tables = _schema_tables(project, schema, database or None)
    dlt = "_dlt_loads" in tables or any(c["name"] == "_dlt_load_id" for cols in tables.values() for c in cols)
    return {"dlt": dlt, "tables": [{"name": t, "columns": len(cols), "skipped": _skip_table(t, dlt)}
                                   for t, cols in tables.items()]}


def _skip_table(name: str, dlt: bool) -> bool:
    return dlt and name.startswith("_dlt_")


def _snake(value: str) -> str:
    out = re.sub(r"[^a-z0-9_]+", "_", value.lower()).strip("_")
    return out if re.match(r"^[a-z]", out) else f"t_{out}"


# ---- built-in templates ---------------------------------------------------------------------------

def _sources(project: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, str]]:
    source_name = _name(spec.get("source_name"), "Source name")
    schema = _ident(spec.get("schema"), "Schema")
    database = str(spec.get("database") or "").strip() or None
    tables = _schema_tables(project, schema, database)
    src: dict[str, Any] = {"name": source_name, "schema": schema}
    if database:
        src["database"] = database
    src["tables"] = [{"name": t, "columns": cols} for t, cols in tables.items()]
    path = f"{_model_dir(project)}/staging/{source_name}/_{source_name}__sources.yml"
    return [{"path": path, "content": _dump({"version": 2, "sources": [src]})}]


def _staging(project: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, str]]:
    m = _manifest(project)
    full = str(spec.get("source") or "")
    found = _node_by_name(m, full)
    if not found or found[1].get("resource_type") != "source":
        raise TemplateError("Pick a source table, written as source_name.table_name")
    uid, n = found
    name = f"stg_{n['source_name']}__{n['name']}".lower()
    cols = _columns(project, m, uid)
    names = [c["name"].lower() for c in cols]
    key = str(spec.get("key") or "").strip() or next((c for c in names if c in ("id", f"{n['name']}_id")), None)
    renamed = [f"{c} as {n['name'].rstrip('s')}_id" if c == "id" else c for c in names]
    sql = ("with source as (\n\n    select * from {{ source('" + n["source_name"] + "', '" + n["name"] + "') }}\n\n),\n\n"
           "renamed as (\n\n    select\n        " + _cols_sql(renamed) + "\n    from source\n\n)\n\nselect * from renamed\n")
    out_cols = [{"name": r.split(" as ")[-1], "description": c.get("description", "")} for r, c in zip(renamed, cols)]
    if key == "id":
        key = f"{n['name'].rstrip('s')}_id"
    folder = f"{_model_dir(project)}/staging/{n['source_name']}"
    yml = {"version": 2, "models": [_yml_model(name, f"Staged {n['source_name']}.{n['name']}: one row per source row.",
                                               out_cols, key)]}
    return [{"path": f"{folder}/{name}.sql", "content": sql},
            {"path": f"{folder}/_{name}.yml", "content": _dump(yml)}]


def _keys(value: Any, what: str) -> list[str]:
    keys = [_ident(k.strip(), what) for k in str(value or "").split(",") if k.strip()]
    if not keys:
        raise TemplateError(f"{what} is needed")
    return keys


def _incremental(project: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, str]]:
    m = _manifest(project)
    name = _name(spec.get("name"))
    _, call, cols = _from(m, str(spec.get("from") or ""))
    keys = _keys(spec.get("key"), "Unique key")
    updated = _ident(spec.get("updated_at"), "Updated-at column")
    strategy = str(spec.get("strategy") or "").strip()
    if strategy not in ("", "merge", "delete+insert", "append", "insert_overwrite"):
        raise TemplateError("Strategy is merge, delete+insert, append or insert_overwrite")
    on_change = str(spec.get("on_schema_change") or "append_new_columns").strip()
    if on_change not in ("ignore", "fail", "append_new_columns", "sync_all_columns"):
        raise TemplateError("On schema change is ignore, fail, append_new_columns or sync_all_columns")
    try:
        lookback = int(spec.get("lookback_days") or 0)
    except (TypeError, ValueError) as exc:
        raise TemplateError("Look-back must be a whole number of days") from exc
    if lookback < 0 or lookback > 3650:
        raise TemplateError("Look-back must be between 0 and 3650 days")
    folder = f"{_model_dir(project)}/{(spec.get('folder') or 'marts').strip('/')}"
    unique = "'" + keys[0] + "'" if len(keys) == 1 else "[" + ", ".join(f"'{k}'" for k in keys) + "]"
    config = ["        materialized='incremental'"]
    if strategy != "append":
        config.append("        unique_key=" + unique)
    if strategy:
        config.append(f"        incremental_strategy='{strategy}'")
    config.append(f"        on_schema_change='{on_change}'")
    if lookback:  # re-read the last few days too, so rows that arrive late are picked up
        cond = ("where " + updated + " >= (select {{ dbt.dateadd('day', -" + str(lookback) + ", 'max(" + updated + ")') }} from {{ this }})")
    else:
        cond = "where " + updated + " > (select coalesce(max(" + updated + "), '1900-01-01') from {{ this }})"
    sql = ("{{\n    config(\n" + ",\n".join(config) + "\n    )\n}}\n\n"
           "select\n    " + _cols_sql([c.lower() for c in cols], "    ") + "\nfrom " + call + "\n\n"
           "{% if is_incremental() %}\n"
           "-- only rows changed since the last run" + (f" (plus the last {lookback} days, for late rows)" if lookback else "") + "\n"
           + cond + "\n"
           "{% endif %}\n")
    model = _yml_model(name, str(spec.get("description") or ""), [{"name": c.lower()} for c in cols], keys[0] if len(keys) == 1 else None)
    return [{"path": f"{folder}/{name}.sql", "content": sql}, {"path": f"{folder}/_{name}.yml", "content": _dump({"version": 2, "models": [model]})}]


def _snapshot(project: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, str]]:
    m = _manifest(project)
    name = _name(spec.get("name"))
    found = _node_by_name(m, str(spec.get("from") or ""))
    if not found:
        raise TemplateError(f"No model or source named {spec.get('from')!r}")
    _, n = found
    relation = ("source('" + n["source_name"] + "', '" + n["name"] + "')") if n.get("resource_type") == "source" \
        else ("ref('" + n["name"] + "')")
    keys = _keys(spec.get("key"), "Unique key")
    target = _ident(spec.get("target_schema") or "snapshots", "Target schema")
    config: dict[str, Any] = {"schema": target, "unique_key": keys[0] if len(keys) == 1 else keys}
    hard = str(spec.get("hard_deletes") or "").strip()
    if hard:
        if hard not in ("ignore", "invalidate", "new_record"):
            raise TemplateError("Deleted rows: ignore, invalidate or new_record")
        config["hard_deletes"] = hard
    check = [c.strip() for c in str(spec.get("check_cols") or "").split(",") if c.strip()]
    if spec.get("updated_at"):
        config.update(strategy="timestamp", updated_at=_ident(spec["updated_at"], "Updated-at column"))
    elif check:
        config.update(strategy="check", check_cols="all" if check == ["all"] else [_ident(c, "Check column") for c in check])
    else:
        raise TemplateError("Give an updated-at column (timestamp strategy) or columns to compare (check strategy)")
    doc = {"snapshots": [{"name": name, "relation": relation, "config": config}]}
    return [{"path": f"{_snapshot_dir(project)}/{name}.yml", "content": _dump(doc)}]


def _dimension(project: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, str]]:
    m = _manifest(project)
    entity = _name(spec.get("name"), "Entity name")
    name = entity if entity.startswith("dim_") else f"dim_{entity}"
    _, call, cols = _from(m, str(spec.get("from") or ""))
    key = _ident(spec.get("key"), "Key column")
    folder = f"{_model_dir(project)}/{(spec.get('folder') or 'marts').strip('/')}"
    others = [c.lower() for c in cols if c.lower() != key.lower()]
    sql = ("{{ config(materialized='table') }}\n\nwith source as (\n\n    select * from " + call + "\n\n)\n\n"
           "select\n    " + _cols_sql([key, *others], "    ") + "\nfrom source\n")
    yml = {"version": 2, "models": [_yml_model(name, str(spec.get("description") or f"One row per {entity.removeprefix('dim_')}."),
                                               [{"name": key}, *({"name": c} for c in others)], key)]}
    return [{"path": f"{folder}/{name}.sql", "content": sql}, {"path": f"{folder}/_{name}.yml", "content": _dump(yml)}]


def _fact(project: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, str]]:
    m = _manifest(project)
    base = _name(spec.get("name"))
    name = base if base.startswith("fct_") else f"fct_{base}"
    _, call, cols = _from(m, str(spec.get("from") or ""))
    key = _ident(spec.get("key"), "Key column")
    folder = f"{_model_dir(project)}/{(spec.get('folder') or 'marts').strip('/')}"
    ctes = ["base as (\n\n    select * from " + call + "\n\n)"]
    joins, extra, rels = [], [], []
    for i, j in enumerate(spec.get("joins") or []):
        dim_name = str(j.get("model") or "").strip()
        on = _ident(j.get("on"), "Join column")
        dim_uid, dim_call, dim_cols = _from(m, dim_name)
        alias = f"d{i + 1}"
        ctes.append(f"{alias} as (\n\n    select * from {dim_call}\n\n)")
        joins.append(f"left join {alias} on base.{on} = {alias}.{on}")
        extra += [f"{alias}.{c.lower()}" for c in dim_cols if c.lower() != on.lower() and c.lower() not in [x.lower() for x in cols]][:10]
        rels.append({"name": on, "data_tests": [{"relationships": {"arguments": {"to": "ref('" + dim_name + "')", "field": on}}}]})
    select = ["base." + c.lower() for c in cols] or ["base.*"]
    sql = ("{{ config(materialized='table') }}\n\nwith " + ",\n\n".join(ctes) + "\n\nselect\n    " +
           _cols_sql([*select, *extra], "    ") + "\nfrom base\n" + "\n".join(joins) + ("\n" if joins else ""))
    model = _yml_model(name, str(spec.get("description") or ""), [{"name": c.lower()} for c in cols], key)
    for r in rels:  # foreign keys get a relationships test
        col = next((c for c in model.get("columns", []) if c["name"] == r["name"].lower()), None)
        if col is not None:
            col.setdefault("data_tests", []).extend(r["data_tests"])
        else:
            model.setdefault("columns", []).append(r)
    return [{"path": f"{folder}/{name}.sql", "content": sql}, {"path": f"{folder}/_{name}.yml", "content": _dump({"version": 2, "models": [model]})}]



# ---- staging for a whole schema or dlt load ----------------------------------------------------------

def _staging_all(project: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, Any]]:
    source_name = _name(spec.get("source_name"), "Source name")
    schema = _ident(spec.get("schema"), "Schema")
    database = str(spec.get("database") or "").strip() or None
    tables = _schema_tables(project, schema, database)
    dlt = "_dlt_loads" in tables or any(c["name"] == "_dlt_load_id" for cols in tables.values() for c in cols)
    chosen = [str(t) for t in (spec.get("tables") or []) if str(t) in tables] or list(tables)
    chosen = [t for t in chosen if not _skip_table(t, dlt)]
    if not chosen:
        raise TemplateError("No tables to stage in that schema")
    adapter, _ = connections.adapter_for(project)
    quote = "`" if adapter.type == "bigquery" else '"'
    folder = f"{_model_dir(project)}/staging/{source_name}"
    src: dict[str, Any] = {"name": source_name, "schema": schema}
    if database:
        src["database"] = database
    src["tables"] = [{"name": t, "columns": tables[t]} for t in chosen]
    sources_path = f"{folder}/_{source_name}__sources.yml"
    out: list[dict[str, Any]] = [{"path": sources_path, "content": _dump({"version": 2, "sources": [src]}), "skip_existing": True}]
    existing = files.safe_path(project, sources_path)
    if existing.exists():  # a re-run (a table was added to the schema): add the new tables to the same file
        try:
            doc = yaml.safe_load(existing.read_text()) or {}
            mine = next(x for x in doc.get("sources", []) if x.get("name") == source_name)
            known = {t.get("name") for t in mine.get("tables") or []}
            added = [t for t in src["tables"] if t["name"] not in known]
            if added:
                mine["tables"] = [*(mine.get("tables") or []), *added]
                out[0] = {"path": sources_path, "content": _dump(doc), "merge": True}
        except (StopIteration, AttributeError, yaml.YAMLError):
            pass
    for t in chosen:
        child = dlt and "__" in t  # dlt child tables are linked to their parent by _dlt_parent_id
        base = _snake(t)
        single = base[:-1] if base.endswith("s") and len(base) > 3 else base
        selected, names = [], []
        for c in tables[t]:
            col = c["name"]
            if dlt and col == "_dlt_load_id":
                continue  # which load wrote the row: not business data
            if dlt and col == "_dlt_id" and not child:
                continue
            plain = re.match(r"^[a-z_][a-z0-9_]*$", col) is not None
            new = f"{single}_id" if col == "id" else (col if plain else _snake(col))
            ref = col if plain else f"{quote}{col}{quote}"
            selected.append(ref if ref == new else f"{ref} as {new}")
            names.append(new)
        name = f"stg_{source_name}__{base}"
        key = next((n for n in (f"{single}_id", f"{base}_id", "id") if n in names), None)
        if child and "_dlt_id" in names:
            key = "_dlt_id"
        sql = ("with source as (\n\n    select * from {{ source('" + source_name + "', '" + t + "') }}\n\n),\n\n"
               "renamed as (\n\n    select\n        " + _cols_sql(selected) + "\n    from source\n\n)\n\nselect * from renamed\n")
        yml = {"version": 2, "models": [_yml_model(name, f"Staged {source_name}.{t}: one row per source row.",
                                                   [{"name": n} for n in names], key)]}
        out += [{"path": f"{folder}/{name}.sql", "content": sql, "skip_existing": True},
                {"path": f"{folder}/_{name}.yml", "content": _dump(yml), "skip_existing": True}]
    return out


# ---- unit tests -------------------------------------------------------------------------------------

_INPUT = re.compile(r"^(this|ref\('[A-Za-z0-9_]+'\)|source\('[A-Za-z0-9_]+', ?'[A-Za-z0-9_]+'\))$")


def _cell(value: Any) -> Any:
    """A grid cell is text; numbers, booleans and null become what YAML would make of them."""
    if not isinstance(value, str):
        return value
    v = value.strip()
    if v.lower() in ("null", "none"):
        return None
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    try:
        return int(v)
    except ValueError:
        pass
    try:
        f = float(v)
        return f if f == f and f not in (float("inf"), float("-inf")) else v
    except ValueError:
        return v


def _rows(rows: Any) -> list[dict[str, Any]]:
    out = []
    for r in rows or []:
        row = {str(k): _cell(v) for k, v in (r or {}).items() if str(k).strip() and v is not None and str(v) != ""}
        if row:
            out.append(row)
    return out


def _model_node(m: dict[str, Any], name: str) -> dict[str, Any]:
    for n in (m.get("nodes") or {}).values():
        if n.get("resource_type") == "model" and n.get("name") == name:
            return n
    raise TemplateError(f"No model named {name!r}: unit tests are written for models")



def _node_columns(project: dict[str, Any], m: dict[str, Any], cat: dict[str, Any] | None, uid: str) -> list[dict[str, Any]]:
    """Columns of a node: documented or in the catalog, else read from the warehouse if the table is built there."""
    cols = artifacts.node_columns(m, cat, uid)
    if cat and any(c.get("type") for c in cols):
        return cols  # the catalog already lists every column the warehouse has
    node = artifacts.all_nodes(m).get(uid) or {}
    schema, table = node.get("schema"), node.get("alias") or node.get("identifier") or node.get("name")
    if not schema or not table:
        return cols
    try:
        adapter, _ = connections.adapter_for(project)
        if adapter.type == "bigquery":
            return cols
        rows = connections.query(project, "select column_name, data_type from information_schema.columns where lower(table_schema) = lower(%s)"
                                 " and lower(table_name) = lower(%s) order by ordinal_position", (schema, table), limit=2000, portable=True)["rows"]
    except Exception:  # the table is not built yet, or the warehouse is not reachable: the grid is filled by hand
        return cols
    rows = [{k.lower(): v for k, v in r.items()} for r in rows]
    built = [{"name": str(r["column_name"]).lower(), "type": str(r["data_type"]).lower()} for r in rows]
    known = {c["name"].lower() for c in built}
    return built + [c for c in cols if c["name"].lower() not in known]  # plus columns only the YAML documents


def parents(project: dict[str, Any], model: str) -> dict[str, Any]:
    """A model's inputs (what to mock) and columns, so the grid starts with the right headers."""
    m = _manifest(project)
    node = _model_node(m, model)
    cat = artifacts.catalog(project)
    nodes = {**(m.get("nodes") or {}), **(m.get("sources") or {})}
    inputs = []
    for uid in node.get("depends_on", {}).get("nodes", []):
        p = nodes.get(uid)
        if not p or p.get("resource_type") not in ("model", "seed", "snapshot", "source"):
            continue
        src = p["resource_type"] == "source"
        call = f"source('{p['source_name']}', '{p['name']}')" if src else f"ref('{p['name']}')"
        label = f"{p['source_name']}.{p['name']}" if src else p["name"]
        inputs.append({"input": call, "label": label, "columns": [c["name"] for c in _node_columns(project, m, cat, uid)]})
    own = node.get("unique_id")
    return {"model": model, "incremental": (node.get("config") or {}).get("materialized") == "incremental",
            "columns": [c["name"] for c in _node_columns(project, m, cat, own)] if own else [], "inputs": inputs,
            "path": node.get("original_file_path")}


_STAMPS = ("updated_at", "modified_at", "last_modified", "_loaded_at", "loaded_at", "_synced_at", "updated", "created_at",
           "ordered_at", "event_time")


def describe(project: dict[str, Any], name: str) -> dict[str, Any]:
    """Columns of a model or source with a guess at its key and its updated-at column, for the wizards."""
    m = _manifest(project)
    uid, _call, _cols = _from(m, name)
    full = _node_columns(project, m, artifacts.catalog(project), uid)
    names = [c["name"].lower() for c in full]
    short = name.split(".")[-1].lower()
    key = next((c for c in names if c in (f"{short}_id", f"{short.rstrip('s')}_id", "id")), None) \
        or next((c for c in names if c.endswith("_id")), None)
    stamp = next((c for c in _STAMPS if c in names), None) or next((c for c in names if c.endswith(("_at", "_date"))), None)
    return {"name": name, "columns": [{"name": c["name"].lower(), "type": c.get("type")} for c in full],
            "key": key, "updated_at": stamp}


def _unit_test(project: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, Any]]:
    m = _manifest(project)
    model = str(spec.get("model") or "").strip()
    node = _model_node(m, model)
    allowed = {i["input"] for i in parents(project, model)["inputs"]}
    tests = spec.get("tests") or []
    if not tests:
        raise TemplateError("Add at least one test")
    docs, seen = [], set()
    for t in tests:
        tname = _name(t.get("name"), "Test name")
        if tname in seen:
            raise TemplateError(f"Two tests are called {tname}")
        seen.add(tname)
        given = []
        for g in t.get("given") or []:
            inp = str(g.get("input") or "").strip()
            if not _INPUT.match(inp):
                raise TemplateError(f"{inp!r} is not an input of {model}")
            if inp != "this" and inp not in allowed:
                raise TemplateError(f"{model} does not read {inp}")
            rows = _rows(g.get("rows"))
            if rows or inp == "this":
                given.append({"input": inp, "rows": rows})
        expect = _rows((t.get("expect") or {}).get("rows"))
        if not expect:
            raise TemplateError(f"Test {tname}: fill in at least one expected row")
        doc: dict[str, Any] = {"name": tname, "model": model}
        if t.get("description"):
            doc["description"] = str(t["description"])
        if t.get("is_incremental"):
            doc["overrides"] = {"macros": {"is_incremental": True}}
        doc.update({"given": given, "expect": {"rows": expect}})
        docs.append(doc)
    folder = str(node.get("original_file_path") or f"{_model_dir(project)}/{model}.sql").rsplit("/", 1)[0]
    return [{"path": f"{folder}/_{model}__unit_tests.yml", "content": _dump({"version": 2, "unit_tests": docs})}]


_BUILDERS = {"sources": _sources, "staging": _staging, "incremental": _incremental, "snapshot": _snapshot,
             "dimension": _dimension, "fact": _fact, "staging_all": _staging_all, "unit_test": _unit_test}


# ---- the team's own templates ---------------------------------------------------------------------

def validate_custom(fields: dict[str, Any]) -> dict[str, Any]:
    label = str(fields.get("label") or "").strip()
    if not label:
        raise TemplateError("Give the template a name")
    sql = str(fields.get("sql") or "")
    if "${from}" not in sql and "${name}" not in sql:
        raise TemplateError("Use ${from} (the model or source it reads) in the SQL")
    try:
        string.Template(sql).substitute(name="x", **{"from": "x"}, key="x")
    except (KeyError, ValueError) as exc:
        raise TemplateError(f"Only ${{name}}, ${{from}} and ${{key}} can be used in the SQL ({exc})") from exc
    folder = str(fields.get("folder") or "").strip("/ ")
    if folder and not re.match(r"^[a-z0-9_/]+$", folder):
        raise TemplateError("Folder must be lower-case names separated by /")
    prefix = str(fields.get("prefix") or "").strip()
    if prefix and not NAME_OK.match(prefix):
        raise TemplateError("Name prefix must be lower_snake_case, e.g. int_")
    mat = fields.get("materialized") or "view"
    if mat not in ("view", "table", "incremental", "ephemeral"):
        raise TemplateError("Materialization is view, table, incremental or ephemeral")
    return {"label": label, "description": str(fields.get("description") or ""), "sql": sql, "folder": folder,
            "prefix": prefix, "materialized": mat, "test_key": bool(fields.get("test_key", True))}


def _custom(project: dict[str, Any], tpl: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, str]]:
    m = _manifest(project)
    name = _name(spec.get("name"))
    if tpl["prefix"] and not name.startswith(tpl["prefix"]):
        name = tpl["prefix"] + name
    _, call, cols = _from(m, str(spec.get("from") or ""))
    key = str(spec.get("key") or "").strip()
    if key:
        key = _ident(key, "Key column")
    body = string.Template(tpl["sql"]).substitute(name=name, key=key or "id", **{"from": call})
    sql = ("{{ config(materialized='" + tpl["materialized"] + "') }}\n\n" if tpl["materialized"] != "view" else "") + body.rstrip() + "\n"
    folder = f"{_model_dir(project)}/{tpl['folder'] or 'marts'}"
    model = _yml_model(name, str(spec.get("description") or ""), [], key if tpl["test_key"] else None)
    return [{"path": f"{folder}/{name}.sql", "content": sql}, {"path": f"{folder}/_{name}.yml", "content": _dump({"version": 2, "models": [model]})}]


def list_templates(project_id: int) -> list[dict[str, Any]]:
    custom = [{**t, "id": f"custom:{t['id']}", "custom_id": t["id"], "custom": True,
               "fields": ["name", "from", "key", "description"]} for t in store.list_templates(project_id)]
    return [*BUILT_IN, *custom]


# ---- preview and create ----------------------------------------------------------------------------

def render(project: dict[str, Any], template_id: str, spec: dict[str, Any]) -> list[dict[str, str]]:
    if template_id.startswith("custom:"):
        tpl = store.get_template(int(template_id.split(":", 1)[1]) if template_id.split(":", 1)[1].isdigit() else 0)
        if not tpl or tpl["project_id"] != project["id"]:
            raise TemplateError("That template does not exist")
        out = _custom(project, tpl, spec)
    elif template_id in _BUILDERS:
        out = _BUILDERS[template_id](project, spec)
    else:
        raise TemplateError(f"Unknown template {template_id!r}")
    for f in out:
        f["exists"] = files.safe_path(project, f["path"]).exists()  # type: ignore[assignment]
    return out


def create(project: dict[str, Any], template_id: str, spec: dict[str, Any]) -> list[dict[str, str]]:
    out = render(project, template_id, spec)
    out = [f for f in out if not (f.get("skip_existing") and f["exists"])]  # a re-run only adds what is new
    if not out:
        raise TemplateError("Everything this would write already exists")
    taken = [f["path"] for f in out if f["exists"] and not f.get("merge")]
    if taken:
        raise TemplateError(f"{', '.join(taken)} already exists; pick another name")
    for f in out:
        files.write(project, f["path"], f["content"])
    return out
