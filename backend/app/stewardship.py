"""Data stewards, and governance fields that can be changed in Production without a pull request.

Contracts, data products and models are YAML files in the repository, so anything that changes what is
built or checked (schema, models, checks, contract terms) goes through a pull request. Governance is not
code: marking a product deprecated, certifying a model or changing who owns it should not need one.

Those fields live in an audited layer on top of the YAML (the ``metadata_overrides`` table). The YAML stays
the default; a field set here wins until someone clears it, which brings the YAML value back. Setting a
field to what the YAML already says removes the override, so later YAML changes keep flowing through.

Fields: a model's or source's owner, steward, team, domain, certification, deprecation date and replacement, a column's
sensitivity (the PII tag), and a data product's status, owner, steward, team and domain.

A *data steward* (a role between viewer and developer) may do this, run the glossary and approve contract
consumers, with no access to code. An admin can limit a steward to some domains or teams.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from . import access, artifacts, governance, store

NODE_FIELDS = ("owner", "steward", "team", "domain", "certification", "deprecation_date", "replaced_by")
PRODUCT_FIELDS = ("status", "owner", "steward", "team", "domain")
PRODUCT_STATUSES = ("draft", "active", "deprecated")
KINDS = ("node", "column", "product")


class StewardError(ValueError):
    pass


# ---- the layer over the YAML ------------------------------------------------------------------------------

_cache: dict[int, tuple[float, list[dict[str, Any]]]] = {}
_lock = threading.Lock()
TTL = 2.0


def rows(project_id: int | None) -> list[dict[str, Any]]:
    if project_id is None:
        return []
    now = time.monotonic()
    with _lock:
        hit = _cache.get(project_id)
        if hit and now - hit[0] < TTL:
            return hit[1]
    fresh = store.list_overrides(project_id)
    with _lock:
        _cache[project_id] = (now, fresh)
    return fresh


def _forget(project_id: int) -> None:
    with _lock:
        _cache.pop(project_id, None)


_SENSITIVE_TAGS = ("pii", "restricted", "confidential")


def _strip_sensitivity(col: dict[str, Any]) -> dict[str, Any]:
    """A copy of a column without its sensitivity (meta, pii flag and tags); the original is untouched."""
    def clean(holder: dict[str, Any]) -> dict[str, Any]:
        holder = dict(holder)
        if isinstance(holder.get("meta"), dict):
            holder["meta"] = {k: v for k, v in holder["meta"].items() if k not in ("sensitivity", "pii")}
        if isinstance(holder.get("tags"), list):
            holder["tags"] = [t for t in holder["tags"] if str(t).lower() not in _SENSITIVE_TAGS]
        return holder

    out = clean(col)
    if isinstance(col.get("config"), dict):
        out["config"] = clean(col["config"])
    return out


def overlay(project_id: int | None, m: dict[str, Any] | None) -> dict[str, Any] | None:
    """The manifest with the fields set in the app laid over it (a copy; the cached manifest is never changed)."""
    if not m:
        return m
    mine = [r for r in rows(project_id) if r["kind"] in ("node", "column")]
    if not mine:
        return m
    everything = {"nodes": dict(m.get("nodes") or {}), "sources": dict(m.get("sources") or {})}
    for r in mine:
        nodes = everything["sources" if r["key"].startswith("source.") else "nodes"]
        if r["kind"] == "node":
            uid, field = r["key"], r["field"]
            node = nodes.get(uid)
            if node is None:
                continue
            node = dict(node)
            if field == "deprecation_date":
                node["deprecation_date"] = r["value"] or None
            else:
                node["meta"] = {**(node.get("meta") or {}), field: r["value"]}
            nodes[uid] = node
        else:
            uid, _, name = r["key"].partition("::")
            node = nodes.get(uid)
            if node is None:
                continue
            node = dict(node)
            cols = dict(node.get("columns") or {})
            key = next((k for k in cols if k.lower() == name.lower()), None)
            if key is None:  # a column the warehouse has and nobody documented
                if not r["value"]:
                    continue
                key = name
                cols[key] = {"name": name}
            col = _strip_sensitivity(cols[key])
            if r["value"]:
                col["meta"] = {**(col.get("meta") or {}), "sensitivity": r["value"]}
            cols[key] = col
            node["columns"] = cols
            nodes[uid] = node
    return {**m, **everything}


def overlay_product(project_id: int, name: str, doc: dict[str, Any]) -> dict[str, Any]:
    mine = {r["field"]: r["value"] for r in rows(project_id) if r["kind"] == "product" and r["key"] == name}
    if not mine:
        return doc
    out = dict(doc)
    for field, value in mine.items():
        if value == "":
            out.pop(field, None)
        else:
            out[field] = value
    return out


# ---- who may do it ----------------------------------------------------------------------------------------

def _setting(project_id: int) -> str:
    return f"stewards:{project_id}"


def assignments(project_id: int) -> dict[str, dict[str, list[str]]]:
    raw = store.get_setting(_setting(project_id))
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def save_assignments(project_id: int, body: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    out: dict[str, dict[str, list[str]]] = {}
    for username, scope in (body or {}).items():
        if not isinstance(scope, dict):
            raise StewardError("Each steward has a list of domains and a list of teams")
        domains = sorted({str(d).strip() for d in scope.get("domains") or [] if str(d).strip()})
        teams = sorted({str(t).strip() for t in scope.get("teams") or [] if str(t).strip()})
        if not store.find_user(username=str(username)):
            raise StewardError(f"There is no user named {username}")
        out[str(username)] = {"domains": domains, "teams": teams}
    store.set_setting(_setting(project_id), json.dumps(out))
    return out


def check_role(user: dict[str, Any] | None, project_id: int, env_id: int | None) -> str:
    role = access.project_role(user, project_id, env_id)
    if not access.has(role, "steward"):
        raise StewardError("Only a data steward, developer or admin can change this")
    return role


def check_scope(user: dict[str, Any] | None, project_id: int, env_id: int | None, domain: str | None, team: str | None) -> None:
    """A steward limited to some domains or teams may only change what belongs to them."""
    role = check_role(user, project_id, env_id)
    if access.has(role, "developer"):
        return
    mine = assignments(project_id).get((user or {}).get("username") or "")
    if not mine or not (mine.get("domains") or mine.get("teams")):
        return
    domains = {d.lower() for d in mine.get("domains") or []}
    teams = {t.lower() for t in mine.get("teams") or []}
    if (domain or "").lower() in domains or (team or "").lower() in teams:
        return
    owns = ", ".join([*(f"domain {d}" for d in mine.get("domains") or []), *(f"team {t}" for t in mine.get("teams") or [])])
    raise StewardError(f"You steward {owns}. This one is in domain {domain or 'none'}, team {team or 'none'}.")


# ---- writing ----------------------------------------------------------------------------------------------

def _norm(field: str, value: Any) -> str:
    text = str(value).strip() if value is not None else ""
    if field == "deprecation_date":
        return text[:10]
    if field in ("certification", "status"):
        return text.lower()
    return text


def _apply(project_id: int, kind: str, key: str, field: str, new: str, baseline: str, effective: str,
           user: str | None) -> bool:
    """Set one field; True when something changed."""
    if new == baseline:
        return bool(store.clear_override(project_id, kind, key, field))
    if new == effective:
        return False
    store.set_override(project_id, kind, key, field, new, user)
    return True


def set_node(project: dict[str, Any], user: dict[str, Any] | None, uid: str, fields: dict[str, Any],
             columns: dict[str, Any] | None, env_id: int | None) -> dict[str, Any]:
    pid = project["id"]
    raw = artifacts.manifest_raw(project)
    m = artifacts.manifest(project)
    node = artifacts.all_nodes(m or {}).get(uid) if m else None
    if not node or node.get("resource_type") not in ("model", "seed", "snapshot", "source"):
        raise StewardError("That model is not in the project")
    if node["resource_type"] == "source" and set(fields) & {"certification", "deprecation_date", "replaced_by"}:
        raise StewardError("A source has no status. It is certified and deprecated through the models that read it")
    base_node = artifacts.all_nodes(raw or {}).get(uid) or node
    own = governance.ownership(node)
    check_scope(user, pid, env_id, own["domain"], own["team"])
    unknown = [f for f in fields if f not in NODE_FIELDS]
    if unknown:
        raise StewardError(f"Unknown field {unknown[0]}")
    cert = _norm("certification", fields.get("certification")) if "certification" in fields else None
    if cert and cert not in governance.CERTIFICATIONS:
        raise StewardError("Certification is certified, draft or deprecated")
    if cert == "certified":
        pending = str(fields["owner"]).strip() if "owner" in fields else None
        gaps = governance.readiness(node, governance._test_count(m).get(uid, 0), pending, m.get("groups"))
        if gaps:
            raise StewardError(f"{node['name']} cannot be certified yet: it " + " and ".join(gaps))
    if fields.get("deprecation_date") and not governance.is_date(fields["deprecation_date"]):
        raise StewardError("Give the deprecation date as YYYY-MM-DD")
    for level in (columns or {}).values():
        if level not in (None, "") and str(level).lower() not in governance.LEVELS:
            raise StewardError("Sensitivity is public, internal, confidential, restricted or pii")
    if columns:
        real_names = {c["name"].lower(): c["name"] for c in artifacts.node_columns(m, artifacts.catalog(project), uid)}
        for name in columns:
            if name.lower() not in real_names:
                raise StewardError(f"{node['name']} has no column {name!r}")

    name = (user or {}).get("username")
    changed: list[str] = []

    def current(n: dict[str, Any], field: str) -> str:
        if field == "deprecation_date":
            return _norm(field, n.get("deprecation_date"))
        if field == "certification":
            return _norm(field, governance._meta(n).get("certification"))
        return _norm(field, governance._meta(n).get(field))

    for field, value in fields.items():
        new = _norm(field, value)
        if _apply(pid, "node", uid, field, new, current(base_node, field), current(node, field), name):
            changed.append(field)
    for col_name, level in (columns or {}).items():
        real = next((k for k in node.get("columns") or {} if k.lower() == col_name.lower()), real_names[col_name.lower()])
        new = _norm("sensitivity", level)
        base_col = (base_node.get("columns") or {}).get(real) or {}
        baseline = governance.column_level(base_col) or ""
        effective = governance.column_level((node.get("columns") or {}).get(real) or {}) or ""
        if _apply(pid, "column", f"{uid}::{real}", "sensitivity", new, baseline, effective, name):
            changed.append(f"{real} sensitivity")
    _forget(pid)
    return {"changed": changed, "name": node["name"]}


def set_product(project: dict[str, Any], user: dict[str, Any] | None, name: str, fields: dict[str, Any],
                env_id: int | None) -> dict[str, Any]:
    from . import products

    pid = project["id"]
    item = next((p for p in products.read_all(project, raw=True) if p["name"] == name and p["doc"]), None)
    if not item:
        raise StewardError(f"No data product named {name}")
    doc = item["doc"]
    now = overlay_product(pid, name, doc)
    check_scope(user, pid, env_id, now.get("domain"), now.get("team"))
    unknown = [f for f in fields if f not in PRODUCT_FIELDS]
    if unknown:
        raise StewardError(f"Unknown field {unknown[0]}")
    if "status" in fields and _norm("status", fields["status"]) not in PRODUCT_STATUSES:
        raise StewardError("The status is draft, active or deprecated")
    changed = []
    for field, value in fields.items():
        new = _norm(field, value)
        baseline = _norm(field, doc.get(field) or ("draft" if field == "status" else ""))
        effective = _norm(field, now.get(field) or ("draft" if field == "status" else ""))
        if _apply(pid, "product", name, field, new, baseline, effective, (user or {}).get("username")):
            changed.append(field)
    _forget(pid)
    return {"changed": changed, "name": name}


def clear(project: dict[str, Any], user: dict[str, Any] | None, kind: str, key: str, field: str | None,
          env_id: int | None) -> int:
    if kind not in KINDS:
        raise StewardError("Unknown kind")
    check_role(user, project["id"], env_id)
    n = store.clear_override(project["id"], kind, key, field)
    _forget(project["id"])
    return n


def describe(project: dict[str, Any]) -> list[dict[str, Any]]:
    """Every field set in the app, with who set it and the YAML value it replaces."""
    raw = artifacts.manifest_raw(project)
    nodes = artifacts.all_nodes(raw or {}) if raw else {}
    out = []
    for r in store.list_overrides(project["id"]):
        uid, _, col = r["key"].partition("::") if r["kind"] != "product" else (r["key"], "", "")
        label = r["key"]
        yaml_value: Any = None
        if r["kind"] in ("node", "column") and uid in nodes:
            n = nodes[uid]
            label = n["name"] + (f".{col}" if col else "")
            if r["kind"] == "column":
                yaml_value = governance.column_level((n.get("columns") or {}).get(col) or {})
            elif r["field"] == "deprecation_date":
                yaml_value = n.get("deprecation_date")
            else:
                yaml_value = governance._meta(n).get(r["field"])
        out.append({"kind": r["kind"], "key": r["key"], "label": label, "field": r["field"], "value": r["value"],
                    "yaml_value": yaml_value, "updated_by": r["updated_by"], "updated_at": r["updated_at"]})
    return out
