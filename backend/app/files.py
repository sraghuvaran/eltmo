"""Browse and edit project files, and scaffold new models with their YAML and tests."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

from . import artifacts

EDITABLE_SUFFIXES = {".sql", ".yml", ".yaml", ".md", ".csv", ".py", ".txt", ".toml"}
SKIP_DIRS = {"target", "dbt_packages", "logs", ".git", "node_modules", ".venv", "venv", "__pycache__"}
NAME_OK = re.compile(r"^[a-z_][a-z0-9_]*$")

# Tests the model builder offers per column. "args" lists the arguments the UI asks for.
TEST_LIBRARY: list[dict[str, Any]] = [
    {"name": "unique", "package": "dbt", "args": []},
    {"name": "not_null", "package": "dbt", "args": []},
    {"name": "accepted_values", "package": "dbt", "args": ["values"]},
    {"name": "relationships", "package": "dbt", "args": ["to", "field"]},
    {"name": "dbt_expectations.expect_column_values_to_be_between", "package": "dbt_expectations",
     "args": ["min_value", "max_value"]},
    {"name": "dbt_expectations.expect_column_values_to_match_regex", "package": "dbt_expectations",
     "args": ["regex"]},
    {"name": "dbt_expectations.expect_column_values_to_be_in_type_list", "package": "dbt_expectations",
     "args": ["column_type_list"]},
    {"name": "dbt_expectations.expect_column_value_lengths_to_be_between", "package": "dbt_expectations",
     "args": ["min_value", "max_value"]},
    {"name": "elementary.column_anomalies", "package": "elementary", "args": ["column_anomalies"]},
]
MODEL_TESTS: list[dict[str, Any]] = [
    {"name": "elementary.volume_anomalies", "package": "elementary", "args": ["timestamp_column"]},
    {"name": "elementary.freshness_anomalies", "package": "elementary", "args": ["timestamp_column"]},
    {"name": "elementary.schema_changes", "package": "elementary", "args": []},
    {"name": "dbt_expectations.expect_table_row_count_to_be_between", "package": "dbt_expectations",
     "args": ["min_value", "max_value"]},
]


class FileError(ValueError):
    pass


def _root(project: dict[str, Any]) -> Path:
    return Path(project["path"]).resolve()


def safe_path(project: dict[str, Any], rel: str) -> Path:
    root = _root(project)
    target = (root / rel).resolve()
    if not target.is_relative_to(root) or any(part in SKIP_DIRS for part in target.relative_to(root).parts):
        raise FileError("Path is outside the editable project files")
    return target


def relative(project: dict[str, Any], rel: str) -> str:
    """The path as it is inside the project, whatever dots or links it was written with."""
    return safe_path(project, rel).relative_to(_root(project)).as_posix()


def hidden(rel: Path | tuple[str, ...]) -> bool:
    """Not in the file tree: what tools make or keep for themselves. `.agents` holds skills that the team writes (aiskills)."""
    return any(part in SKIP_DIRS or (part.startswith(".") and not (i == 0 and part == ".agents")) for i, part in enumerate(rel.parts if isinstance(rel, Path) else rel))


def walk(project: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """(editable files, folders) of the file tree. It does not go into hidden folders: installed packages and dbt's
    output hold many times more files than the project."""
    files: list[tuple[tuple[str, ...], dict[str, Any]]] = []
    folders: list[str] = []
    todo: list[tuple[str, tuple[str, ...]]] = [(str(_root(project)), ())]
    while todo:
        folder, parts = todo.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue  # removed since, or not readable
        for e in entries:
            rel = (*parts, e.name)
            if hidden(rel):
                continue
            if e.is_dir():
                folders.append("/".join(rel))
                if not e.is_symlink():
                    todo.append((e.path, rel))
            elif Path(e.name).suffix in EDITABLE_SUFFIXES and e.is_file():
                files.append((rel, {"path": "/".join(rel), "size": e.stat().st_size}))
    return [f for _, f in sorted(files, key=lambda x: x[0])], folders


def tree(project: dict[str, Any]) -> list[dict[str, Any]]:
    return walk(project)[0]


def read(project: dict[str, Any], rel: str) -> str:
    path = safe_path(project, rel)
    if not path.is_file():
        raise FileError("File not found")
    return path.read_text()


def write(project: dict[str, Any], rel: str, content: str) -> None:
    path = safe_path(project, rel)
    if path.suffix not in EDITABLE_SUFFIXES:
        raise FileError(f"Only {', '.join(sorted(EDITABLE_SUFFIXES))} files can be edited")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def delete(project: dict[str, Any], rel: str) -> None:
    path = safe_path(project, rel)
    if path.is_file():
        path.unlink()


def _test_entry(test: dict[str, Any]) -> Any:
    """Turn {'name': ..., 'args': {...}} into dbt YAML, using the 1.10+ `arguments` key."""
    args = {k: v for k, v in (test.get("args") or {}).items() if v not in (None, "", [])}
    if not args:
        return test["name"]
    return {test["name"]: {"arguments": args}}


def scaffold_model(project: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Create models/<folder>/<name>.sql and add the model to <folder>/schema.yml."""
    name = spec.get("name", "")
    if not NAME_OK.match(name):
        raise FileError("Model name must be lower_snake_case")
    m = artifacts.manifest(project)
    if m and any(n.get("name") == name and n.get("resource_type") == "model" for n in m.get("nodes", {}).values()):
        raise FileError(f"A model named {name} already exists")
    model_paths = artifacts.project_file(project["path"]).get("model-paths", ["models"])
    folder = (spec.get("folder") or "").strip("/")
    base = f"{model_paths[0]}/{folder}" if folder else model_paths[0]
    sql_rel = f"{base}/{name}.sql"
    if safe_path(project, sql_rel).exists():
        raise FileError(f"{sql_rel} already exists")

    sql = spec.get("sql") or ""
    if spec.get("materialized"):
        sql = "{{ config(materialized='" + spec["materialized"] + "') }}\n\n" + sql
    write(project, sql_rel, sql.rstrip() + "\n")

    model_yml: dict[str, Any] = {"name": name}
    if spec.get("description"):
        model_yml["description"] = spec["description"]
    if spec.get("tests"):
        model_yml["data_tests"] = [_test_entry(t) for t in spec["tests"]]
    cols = []
    for col in spec.get("columns") or []:
        if not col.get("name"):
            continue
        entry: dict[str, Any] = {"name": col["name"]}
        if col.get("description"):
            entry["description"] = col["description"]
        if col.get("tests"):
            entry["data_tests"] = [_test_entry(t) for t in col["tests"]]
        cols.append(entry)
    if cols:
        model_yml["columns"] = cols

    yml_rel = f"{base}/schema.yml"
    yml_path = safe_path(project, yml_rel)
    doc = yaml.safe_load(yml_path.read_text()) if yml_path.exists() else None
    doc = doc or {"version": 2}
    doc.setdefault("models", []).append(model_yml)
    write(project, yml_rel, yaml.safe_dump(doc, sort_keys=False))
    return {"sql_path": sql_rel, "yml_path": yml_rel}


def refs_for_autocomplete(project: dict[str, Any]) -> list[dict[str, str]]:
    m = artifacts.manifest(project)
    if not m:
        return []
    out = []
    for n in artifacts.all_nodes(m).values():
        rt = n.get("resource_type")
        if rt in ("model", "seed", "snapshot"):
            out.append({"label": n["name"], "insert": "{{ ref('" + n["name"] + "') }}", "type": rt})
        elif rt == "source":
            out.append({"label": f"{n['source_name']}.{n['name']}",
                        "insert": "{{ source('" + n["source_name"] + "', '" + n["name"] + "') }}", "type": rt})
    return sorted(out, key=lambda x: x["label"])
