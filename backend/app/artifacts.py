"""Read dbt artifacts (manifest.json, catalog.json, run_results.json) for a project.

The artifact formats are written by dbt Core, so everything here
reads those. Parsed files are cached until their modification time changes.
"""
from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path
from typing import Any

import yaml

_cache: dict[str, tuple[float, Any]] = {}
_load_locks: dict[str, threading.Lock] = {}

CATALOG_TYPES = ("model", "source", "seed", "snapshot", "test", "exposure", "metric", "semantic_model", "analysis")


_yaml_cache: dict[str, tuple[tuple[int, int, int], Any]] = {}
_YAML = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_yaml(path: Path) -> Any | None:
    """A small settings file, parsed again only after it changed: one page asks for the same few files dozens of
    times. The caller gets a copy of its own."""
    try:
        st = path.stat()
    except FileNotFoundError:
        _yaml_cache.pop(str(path), None)
        return None
    stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
    hit = _yaml_cache.get(str(path))
    if hit and hit[0] == stamp:
        return copy.deepcopy(hit[1])
    data = yaml.load(path.read_text(), Loader=_YAML)  # noqa: S506 - a safe loader, the C one when it is there
    if time.time_ns() - st.st_mtime_ns > 100_000_000:  # a file written this instant may be written again unnoticed
        if len(_yaml_cache) > 500:
            _yaml_cache.clear()
        _yaml_cache[str(path)] = (stamp, copy.deepcopy(data))
    return data


def project_file(project_path: str) -> dict[str, Any]:
    return read_yaml(Path(project_path) / "dbt_project.yml") or {}


def target_dir(project: dict[str, Any]) -> Path:
    cfg = project_file(project["path"])
    return Path(project["path"]) / cfg.get("target-path", "target")


def _load(path: Path) -> Any | None:
    if not path.exists():
        return None
    mtime = path.stat().st_mtime
    key = str(path)
    hit = _cache.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    # a manifest can be tens of MB, and a page asks for it from several requests at once: read it once
    with _load_locks.setdefault(key, threading.Lock()):
        hit = _cache.get(key)
        if hit and hit[0] == mtime:
            return hit[1]
        return _read_json(path, key, mtime, hit)


def _read_json(path: Path, key: str, mtime: float, hit: tuple[float, Any] | None) -> Any | None:
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        # dbt is rewriting the file right now: use the last good copy, or wait a moment and read again
        if hit:
            return hit[1]
        time.sleep(0.5)
        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return None
        mtime = path.stat().st_mtime
    _cache[key] = (mtime, data)
    return data


def manifest_raw(project: dict[str, Any]) -> dict[str, Any] | None:
    """The manifest as dbt wrote it, without what stewards set in the app."""
    return _load(target_dir(project) / "manifest.json")


def manifest(project: dict[str, Any]) -> dict[str, Any] | None:
    """The manifest with the governance fields stewards set in the app laid over the YAML."""
    from . import stewardship

    return stewardship.overlay(project.get("id"), manifest_raw(project))


def catalog(project: dict[str, Any]) -> dict[str, Any] | None:
    return _load(target_dir(project) / "catalog.json")


def run_results(project: dict[str, Any]) -> dict[str, Any] | None:
    return _load(target_dir(project) / "run_results.json")


def artifact_status(project: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for name in ("manifest.json", "catalog.json", "run_results.json"):
        p = target_dir(project) / name
        out[name] = {"exists": p.exists(), "modified": p.stat().st_mtime if p.exists() else None}
    m = manifest(project)
    if m:
        meta = m.get("metadata", {})
        out["dbt_version"] = meta.get("dbt_version")
        out["adapter_type"] = meta.get("adapter_type")
        out["generated_at"] = meta.get("generated_at")
    return out


def all_nodes(m: dict[str, Any]) -> dict[str, dict[str, Any]]:
    nodes: dict[str, dict[str, Any]] = {}
    for section in ("nodes", "sources", "exposures", "metrics", "semantic_models"):
        nodes.update(m.get(section) or {})
    return nodes


def resource_types(m: dict[str, Any] | None) -> dict[str, str]:
    if not m:
        return {}
    return {uid: n.get("resource_type", "") for uid, n in all_nodes(m).items()}


def _catalog_entry(cat: dict[str, Any] | None, uid: str) -> dict[str, Any]:
    if not cat:
        return {}
    return (cat.get("nodes") or {}).get(uid) or (cat.get("sources") or {}).get(uid) or {}


def _level(column: dict[str, Any]) -> str | None:
    from . import governance

    return governance.column_level(column) if column else None


def node_columns(m: dict[str, Any], cat: dict[str, Any] | None, uid: str) -> list[dict[str, Any]]:
    """Merge documented columns (manifest) with warehouse columns (catalog)."""
    node = all_nodes(m).get(uid, {})
    documented = {k.lower(): v for k, v in (node.get("columns") or {}).items()}
    warehouse = (_catalog_entry(cat, uid).get("columns") or {})
    tests = column_tests(m, uid)
    cols: list[dict[str, Any]] = []
    seen = set()
    for name, c in sorted(warehouse.items(), key=lambda kv: kv[1].get("index", 0)):
        doc = documented.get(name.lower(), {})
        cols.append({
            "name": c.get("name", name),
            "type": c.get("type"),
            "description": doc.get("description", ""),
            "tags": doc.get("tags", []),
            "meta": doc.get("meta", {}),
            "sensitivity": _level(doc),
            "tests": tests.get(name.lower(), []),
            "documented": bool(doc.get("description")),
        })
        seen.add(name.lower())
    for name, doc in documented.items():
        if name in seen:
            continue
        cols.append({
            "name": doc.get("name", name),
            "type": doc.get("data_type"),
            "description": doc.get("description", ""),
            "tags": doc.get("tags", []),
            "meta": doc.get("meta", {}),
            "sensitivity": _level(doc),
            "tests": tests.get(name, []),
            "documented": bool(doc.get("description")),
        })
    return cols


def column_tests(m: dict[str, Any], uid: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for node in (m.get("nodes") or {}).values():
        if node.get("resource_type") != "test" or uid not in (node.get("depends_on") or {}).get("nodes", []):
            continue
        col = node.get("column_name")
        meta = node.get("test_metadata") or {}
        if col:
            out.setdefault(col.lower(), []).append(meta.get("name") or node.get("name"))
    return out


def _governance(node: dict[str, Any]) -> dict[str, Any]:
    """Team, domain, certification and sensitive columns, kept in the model's meta (see governance.py)."""
    if node.get("resource_type") not in ("model", "seed", "snapshot", "source"):
        return {"team": None, "domain": None, "certification": None, "sensitive_columns": 0}
    from . import governance

    own = governance.ownership(node)
    return {"team": own["team"], "domain": own["domain"], "steward": own["steward"],
            "certification": governance.certification(node) if node["resource_type"] != "source" else None,
            "sensitive_columns": sum(1 for c in (node.get("columns") or {}).values() if governance.column_level(c))}


def _exposure_owner(node: dict[str, Any]) -> str | None:
    owner = node.get("owner")  # dbt has it on exposures only
    return (owner.get("name") or owner.get("email")) if isinstance(owner, dict) else None


def summarize(uid: str, node: dict[str, Any], cat: dict[str, Any] | None) -> dict[str, Any]:
    entry = _catalog_entry(cat, uid)
    stats = entry.get("stats") or {}
    row_count = None
    for key, s in stats.items():
        if key in ("num_rows", "row_count") and s.get("include"):
            row_count = s.get("value")
    config = node.get("config") or {}
    return {
        "unique_id": uid,
        "name": node.get("name"),
        "resource_type": node.get("resource_type"),
        "package_name": node.get("package_name"),
        "source_name": node.get("source_name"),
        "description": node.get("description", ""),
        "tags": node.get("tags") or config.get("tags") or [],
        "materialized": config.get("materialized"),
        "schema": node.get("schema"),
        "database": node.get("database"),
        "relation_name": node.get("relation_name"),
        "path": node.get("original_file_path"),
        "owner": (node.get("meta") or {}).get("owner") or (config.get("meta") or {}).get("owner") or _exposure_owner(node),
        **_governance(node),
        "column_count": len(entry.get("columns") or node.get("columns") or {}),
        "row_count": row_count,
        "table_type": (entry.get("metadata") or {}).get("type"),
        # dbt Mesh governance
        "access": node.get("access") or config.get("access"),
        "group": node.get("group") or config.get("group"),
        "contract_enforced": bool((node.get("contract") or config.get("contract") or {}).get("enforced")),
        "version": node.get("version"),
        "latest_version": node.get("latest_version"),
        "deprecation_date": node.get("deprecation_date"),
        # semantic layer
        "label": node.get("label"),
        "metric_type": node.get("type") if node.get("resource_type") == "metric" else None,
    }


def catalog_list(project: dict[str, Any]) -> list[dict[str, Any]]:
    m = manifest(project)
    if not m:
        return []
    cat = catalog(project)
    child_map = m.get("child_map") or {}
    unit_tested = {d for u in (m.get("unit_tests") or {}).values() for d in (u.get("depends_on") or {}).get("nodes", [])}
    out = []
    root = (m.get("metadata") or {}).get("project_name")
    for uid, node in all_nodes(m).items():
        if node.get("resource_type") in CATALOG_TYPES:
            item = summarize(uid, node, cat)
            item["from_package"] = bool(root and node.get("package_name") and node["package_name"] != root)
            item["test_count"] = sum(1 for c in child_map.get(uid, []) if c.startswith("test.")) + (uid in unit_tested)
            path = node.get("original_file_path") or ""
            item["folder"] = "/".join(path.split("/")[1:-1]) if "/" in path else ""
            out.append(item)
    out.sort(key=lambda n: (n["resource_type"] or "", n["name"] or ""))
    return out


def node_detail(project: dict[str, Any], uid: str) -> dict[str, Any] | None:
    m = manifest(project)
    if not m:
        return None
    nodes = all_nodes(m)
    node = nodes.get(uid)
    if not node:
        return None
    cat = catalog(project)
    detail = summarize(uid, node, cat)
    child_map = m.get("child_map") or {}
    parent_map = m.get("parent_map") or {}
    detail.update({
        "columns": node_columns(m, cat, uid),
        "raw_code": node.get("raw_code") or node.get("raw_sql"),
        "compiled_code": node.get("compiled_code") or node.get("compiled_sql"),
        "config": node.get("config") or {},
        "meta": node.get("meta") or {},
        "parents": parent_map.get(uid, (node.get("depends_on") or {}).get("nodes", [])),
        "children": child_map.get(uid, []),
        "tests": [
            {"unique_id": t, "name": nodes.get(t, {}).get("name"), "column": nodes.get(t, {}).get("column_name")}
            for t in child_map.get(uid, []) if t.startswith("test.")
        ],
        "loader": node.get("loader"),
        "freshness": node.get("freshness"),
        "stats": _catalog_entry(cat, uid).get("stats") or {},
        "constraints": node.get("constraints") or [],
    })
    if node.get("resource_type") == "metric":
        detail["type_params"] = node.get("type_params") or {}
        detail["filter"] = node.get("filter")
    if node.get("resource_type") == "semantic_model":
        detail["entities"] = node.get("entities") or []
        detail["dimensions"] = node.get("dimensions") or []
        detail["measures"] = node.get("measures") or []
        detail["model"] = node.get("model")
        detail["defaults"] = node.get("defaults")
    group = detail.get("group")
    if group:
        g = (m.get("groups") or {}).get(f"group.{node.get('package_name')}.{group}") or {}
        detail["group_owner"] = g.get("owner")
    return detail


def mesh_summary(project: dict[str, Any]) -> dict[str, Any]:
    """Governance overview: groups, access levels, contracts, versions, and cross-group refs."""
    m = manifest(project)
    if not m:
        return {"groups": [], "models": [], "violations": []}
    nodes = all_nodes(m)
    models = [summarize(uid, n, None) for uid, n in nodes.items() if n.get("resource_type") == "model"]
    groups = [
        {"name": g.get("name"), "owner": g.get("owner"), "description": g.get("description"),
         "models": [x["unique_id"] for x in models if x["group"] == g.get("name")]}
        for g in (m.get("groups") or {}).values()
    ]
    by_uid = {x["unique_id"]: x for x in models}
    cross = []
    for uid, parents in (m.get("parent_map") or {}).items():
        child = by_uid.get(uid)
        if not child:
            continue
        for p in parents:
            parent = by_uid.get(p)
            if parent and parent["group"] and parent["group"] != child["group"]:
                cross.append({"from": p, "to": uid, "from_group": parent["group"], "to_group": child["group"],
                              "access": parent["access"], "allowed": parent["access"] != "private"})
    return {"groups": groups, "models": models, "cross_group_refs": cross}


def health(project: dict[str, Any], latest: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Documentation and test coverage, layer sizes and current failures, for the project home page."""
    m = manifest(project)
    if not m:
        return {"built": False}
    nodes = m.get("nodes") or {}
    models = {uid: n for uid, n in nodes.items() if n.get("resource_type") == "model"}
    tested: set[str] = set()
    for n in nodes.values():
        if n.get("resource_type") in ("test", "unit_test"):
            tested.update((n.get("depends_on") or {}).get("nodes", []))
    for n in (m.get("unit_tests") or {}).values():
        tested.update((n.get("depends_on") or {}).get("nodes", []))
    layers: dict[str, int] = {}
    for n in models.values():
        parts = (n.get("original_file_path") or "").split("/")
        layer = parts[1] if len(parts) > 2 else "other"
        layers[layer] = layers.get(layer, 0) + 1
    documented = sum(1 for n in models.values() if n.get("description"))
    cols_total = sum(len(n.get("columns") or {}) for n in models.values())
    cols_doc = sum(1 for n in models.values() for c in (n.get("columns") or {}).values() if c.get("description"))
    failing = [
        {"unique_id": uid, **info} for uid, info in latest.items()
        if info["status"] in ("error", "fail", "runtime error") and (uid in nodes or uid in (m.get("unit_tests") or {}))
    ]
    warned = [{"unique_id": uid, **info} for uid, info in latest.items() if info["status"] == "warn" and uid in nodes]
    tests = [uid for uid, n in nodes.items() if n.get("resource_type") == "test"]
    test_results = [latest[t]["status"] for t in tests if t in latest]
    return {
        "built": True,
        "counts": {
            "models": len(models),
            "sources": len(m.get("sources") or {}),
            "seeds": sum(1 for n in nodes.values() if n.get("resource_type") == "seed"),
            "tests": len(tests) + len(m.get("unit_tests") or {}),
            "exposures": len(m.get("exposures") or {}),
            "metrics": len(m.get("metrics") or {}),
            "groups": len(m.get("groups") or {}),
        },
        "layers": layers,
        "coverage": {
            "models_documented_pct": round(100 * documented / len(models), 1) if models else 0,
            "columns_documented_pct": round(100 * cols_doc / cols_total, 1) if cols_total else 0,
            "models_tested_pct": round(100 * len(tested & set(models)) / len(models), 1) if models else 0,
            "contracts": sum(1 for n in models.values() if ((n.get("contract") or {}).get("enforced"))),
        },
        "tests": {
            "passing": sum(1 for s in test_results if s == "pass"),
            "failing": sum(1 for s in test_results if s in ("fail", "error")),
            "warning": sum(1 for s in test_results if s == "warn"),
            "not_run": len(tests) - len(test_results),
        },
        "failing": failing,
        "warnings": warned,
        "never_run": sum(1 for uid in models if uid not in latest),
    }
