"""The labels of a model that live in code: its tags, its dbt group and its access level.

dbt reads them from three places: ``dbt_project.yml`` (for a folder), the properties YAML and the
``config()`` call in the SQL file. Tags add up; for group and access the SQL file wins over the YAML,
which wins over ``dbt_project.yml``. The Catalog edits the YAML, so this module also says what is set
elsewhere, and refuses a change that would have no effect or that dbt would refuse to parse.
"""
from __future__ import annotations

import ast
import re
from typing import Any

import yaml

from . import artifacts, files

KINDS = {"model": "models", "seed": "seeds", "snapshot": "snapshots"}
ACCESS = ("private", "protected", "public")
UNKNOWN = object()  # set in the SQL file by an expression only dbt can work out


class LabelError(ValueError):
    pass


def _list(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    return [str(v) for v in value] if isinstance(value, (list, tuple)) else [str(value)]


def sql_config(code: str) -> dict[str, Any]:
    """The keywords of the config() calls in a SQL or Python model, as far as they are plain values."""
    code = re.sub(r"\{#.*?#\}", "", code or "", flags=re.S)
    out: dict[str, Any] = {}
    for m in re.finditer(r"\bconfig\s*\(", code):
        depth, quote, end = 1, "", m.end()
        while end < len(code) and depth:
            ch = code[end]
            if quote:
                if ch == "\\":
                    end += 1
                elif ch == quote:
                    quote = ""
            elif ch in "'\"":
                quote = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            end += 1
        body = code[m.end():end - 1]
        try:
            call = ast.parse(f"f({body}\n)", mode="eval").body
        except (SyntaxError, ValueError):
            out.update({k: UNKNOWN for k in ("tags", "group", "access") if re.search(rf"\b{k}\s*=", body)})
            continue
        for kw in getattr(call, "keywords", []):
            if kw.arg:
                try:
                    value = ast.literal_eval(kw.value)
                except ValueError:
                    value = UNKNOWN
                if kw.arg == "tags" and value is not UNKNOWN and out.get("tags", UNKNOWN) is not UNKNOWN:
                    value = _list(out["tags"]) + _list(value)
                out[kw.arg] = value
    return out


def project_config(project: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    """Tags, group and access that dbt_project.yml gives this node through its folders."""
    try:
        doc = yaml.safe_load(files.read(project, "dbt_project.yml")) or {}
    except (files.FileError, yaml.YAMLError):
        return {"tags": []}
    level = doc.get(KINDS[node["resource_type"]]) if isinstance(doc, dict) else None
    out: dict[str, Any] = {"tags": []}
    for step in [None, *(node.get("fqn") or [])]:
        if step is not None:
            level = level.get(step)
        if not isinstance(level, dict):
            break
        for key in ("tags", "group", "access"):
            value = level.get(f"+{key}", level.get(key))
            if value is None or isinstance(value, dict) or "{{" in str(value):
                continue
            if key == "tags":
                out["tags"] += _list(value)
            else:
                out[key] = str(value)
    return out


def _entry_value(entry: dict[str, Any], key: str) -> Any:
    config = entry.get("config") if isinstance(entry.get("config"), dict) else {}
    return config.get(key, entry.get(key))


def _code(project: dict[str, Any], node: dict[str, Any]) -> str:
    if node["resource_type"] == "seed":
        return ""
    try:
        return files.read(project, node.get("original_file_path") or "")
    except files.FileError:
        return node.get("raw_code") or ""


def in_project(manifest: dict[str, Any], node: dict[str, Any]) -> bool:
    root = (manifest.get("metadata") or {}).get("project_name")
    return not root or node.get("package_name") in (None, root)


def groups(manifest: dict[str, Any]) -> list[str]:
    return sorted(g["name"] for g in (manifest.get("groups") or {}).values()
                  if g.get("name") and in_project(manifest, g))


def _pick(sql: dict[str, Any], own: Any, folder: dict[str, Any], key: str, live: Any) -> dict[str, Any]:
    """One setting: what it is, who sets it, and what it falls back to without the YAML."""
    fallback = folder.get(key)
    if key in sql:
        value = live if sql[key] is UNKNOWN else sql[key]
        return {"value": value, "from": "sql", "fallback": fallback}
    if own not in (None, ""):
        return {"value": str(own), "from": "yaml", "fallback": fallback}
    return {"value": fallback, "from": "project" if fallback else None, "fallback": fallback}


def read(project: dict[str, Any], uid: str) -> dict[str, Any]:
    """The labels as the files say now (dbt may not have read them yet), and where each comes from."""
    from . import governance

    m = artifacts.manifest(project) or {}
    node = artifacts.all_nodes(m).get(uid)
    if not node or node.get("resource_type") not in KINDS:
        raise LabelError("Tags can be edited on models, seeds and snapshots")
    rel = governance._patch_file(project, node)
    try:
        doc = governance._load_doc(files.read(project, rel))
    except files.FileError:
        doc = None
    entry = governance._find_entry(doc, KINDS[node["resource_type"]], node["name"]) if isinstance(doc, dict) else None
    entry = entry or {}
    sql, folder = sql_config(_code(project, node)), project_config(project, node)
    seen: dict[str, str] = {}
    for source, tags in (("project", folder["tags"]), ("sql", [] if sql.get("tags") is UNKNOWN else _list(sql.get("tags"))),
                         ("yaml", _list(_entry_value(entry, "tags")))):
        for t in tags:
            seen.setdefault(t, source)
    config = node.get("config") or {}
    known = {str(t) for n in artifacts.all_nodes(m).values() if n.get("resource_type") in KINDS and in_project(m, n)
             for t in n.get("tags") or []}
    out = {
        "editable": in_project(m, node), "file": rel, "sql_file": node.get("original_file_path"),
        "tags": [{"name": t, "from": s} for t, s in seen.items()],
        "tags_from_expression": sql.get("tags") is UNKNOWN,
        "known_tags": sorted(known | set(seen)), "groups": groups(m),
        "group": _pick(sql, _entry_value(entry, "group"), folder, "group", node.get("group") or config.get("group")),
        "access": None,
    }
    if node["resource_type"] == "model":
        out["access"] = _pick(sql, _entry_value(entry, "access"), folder, "access", node.get("access") or config.get("access"))
        out["access"]["value"] = out["access"]["value"] or "protected"
    return out


def _check_references(m: dict[str, Any], uid: str, group: str | None, access: str | None) -> None:
    """dbt refuses the whole project when a private model is read from outside its group: say so before writing."""
    nodes = {**artifacts.all_nodes(m), **(m.get("exposures") or {}), **(m.get("semantic_models") or {})}
    name = nodes[uid]["name"]
    if access == "private":
        outside = []
        for child in (m.get("child_map") or {}).get(uid, []):
            c = nodes.get(child)
            if not c or child.startswith(("unit_test.", "metric.", "saved_query.")):
                continue
            if c.get("test_metadata"):  # a generic test belongs to the group of the model it sits on
                c = nodes.get(c.get("attached_node") or uid) or c
                if c is nodes[uid]:
                    continue
            if not group or (c.get("group") or (c.get("config") or {}).get("group")) != group:
                outside.append(c.get("name") or child)
        if outside:
            where = f"outside the group {group}" if group else "and it would have no group"
            raise LabelError(f"{name} would be private, but it is read by {', '.join(sorted(set(outside))[:5])} {where}. "
                             "dbt only lets models of the same group read a private model")
    for parent in (m.get("parent_map") or {}).get(uid, []):
        p = nodes.get(parent) or {}
        if p.get("resource_type") != "model" or (p.get("access") or (p.get("config") or {}).get("access")) != "private":
            continue
        theirs = p.get("group") or (p.get("config") or {}).get("group")
        if theirs != group:
            raise LabelError(f"{name} reads {p['name']}, which is private to the group {theirs}, so {name} has to stay in that group")


def _set(entry: dict[str, Any], key: str, value: Any) -> None:
    """Write one setting under ``config:``. dbt refuses (or ignores) a key that is both there and at the top level."""
    old = _entry_value(entry, key)
    entry.pop(key, None)
    config = entry.get("config") if isinstance(entry.get("config"), dict) else None
    if value in (None, "", []):
        if config is not None:
            config.pop(key, None)
            if not config:
                entry.pop("config")
        return
    if config is None:
        config = entry["config"] = {}
    if key == "tags" and isinstance(old, list):  # change the list in place, so its style and comments stay
        for t in [t for t in old if str(t) not in value]:
            old.remove(t)
        have = {str(t) for t in old}
        old.extend(t for t in value if t not in have)
        value = old
    config[key] = value


def check(project: dict[str, Any], uid: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Validate a change to tags, group or access, and return what to write in the YAML (key -> value, None clears)."""
    now = read(project, uid)
    if not now["editable"]:
        raise LabelError("This comes from a dbt package, so its files are not yours to edit")
    m = artifacts.manifest(project) or {}
    write: dict[str, Any] = {}
    if fields.get("tags") is not None:
        mine = {t["name"] for t in now["tags"] if t["from"] == "yaml"}
        elsewhere = {t["name"] for t in now["tags"]} - mine
        wanted = list(dict.fromkeys(str(t).strip().lstrip("#") for t in fields["tags"]))
        for t in wanted:
            if t not in mine and not re.fullmatch(r"[\w.\-/:]{1,100}", t):
                raise LabelError(f"{t or 'An empty tag'!r} cannot be a tag: use letters, digits, - _ . : and /, without spaces or commas")
        wanted = [t for t in wanted if t not in elsewhere]
        if set(wanted) != mine:
            write["tags"] = wanted
    for key in ("group", "access"):
        if key not in fields or (key == "access" and now["access"] is None):
            continue
        value = str(fields[key] or "").strip() or None
        current = now[key]
        if value == (current["value"] if current["from"] == "yaml" else None):
            continue
        if current["from"] == "sql":
            raise LabelError(f"The {key} is set in {now['sql_file']}, which wins over the YAML. Change it there")
        if key == "group" and value and value not in now["groups"]:
            raise LabelError(f"There is no group called {value} in this project")
        if key == "access" and value and value not in ACCESS:
            raise LabelError("Access is private, protected or public")
        write[key] = value
    if "group" in write or "access" in write:
        group = (write["group"] or now["group"]["fallback"]) if "group" in write else now["group"]["value"]
        access = now["access"] and (((write["access"] or now["access"]["fallback"]) if "access" in write
                                     else now["access"]["value"]) or "protected")
        node = artifacts.all_nodes(m)[uid]
        if "access" in write and access == "public" and (node.get("config") or {}).get("materialized") == "ephemeral":
            raise LabelError("An ephemeral model cannot be public: it has no table for others to read")
        _check_references(m, uid, group, access)
    return write


def apply(entry: dict[str, Any], write: dict[str, Any]) -> None:
    for key, value in write.items():
        _set(entry, key, value)
