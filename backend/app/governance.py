"""Data governance: who owns a model, what is sensitive, what is promised, what is trusted.

Everything is stored in the dbt project's YAML (``meta:``) so it is reviewed and versioned in Git
like the rest of the code. Eltmo reads it back from the manifest and adds checks and edit helpers.

* Ownership:     ``meta: {owner, team, domain}`` on a model (a dbt ``group`` owner also counts as owner).
* Sensitivity:   ``meta: {sensitivity: pii}`` on a column (public, internal, confidential, restricted, pii),
                 or the tags ``pii`` / ``confidential`` / ``restricted``. It flows downstream through
                 column lineage and is masked on the SQL page and in previews for people without access.
* Contracts:     dbt's own ``contract: {enforced: true}``, ``access: public`` and ``versions:``. Eltmo
                 flags public models without a contract, and breaking changes to public or contracted
                 models, which a project admin must approve in CI.
* Certification: ``meta: {certification: certified | draft | deprecated}`` (``deprecation_date`` also
                 means deprecated). Certifying needs an admin and a model that meets the bar.
"""
from __future__ import annotations

from datetime import datetime, timezone

import json
import logging
import re
from pathlib import Path
from typing import Any

import yaml

from . import access, artifacts, files, lineage, store

log = logging.getLogger("eltmo.governance")

CERTIFICATIONS = ("certified", "draft", "deprecated")
LEVELS = ("public", "internal", "confidential", "restricted", "pii")
RANK = {lvl: i for i, lvl in enumerate(LEVELS)}
MASK = "•••• masked"

DEFAULTS: dict[str, Any] = {
    "mask": True,                                    # mask sensitive columns on the SQL page and in previews
    "masked_levels": ["pii", "restricted", "confidential"],
    "unmask_team_ids": [],                           # teams that may see sensitive values (admins always may)
    "unmask_user_ids": [],
    "require_owner": True,
    "require_team": True,
    "require_domain": True,
    "require_breaking_approval": True,               # CI waits for an admin on breaking changes
    "email_people": True,                            # email owners and consumers about deprecations and contracts
    "review_days": 180,                              # certified models, active products and approved terms are looked at again (0 = never)
    "access_review_days": 180,                       # and who has access to the project
    "remind_weekly": False,                          # email people their open items once a week
}


class GovernanceError(ValueError):
    pass


# ---- settings -------------------------------------------------------------------------------

def settings(project_id: int) -> dict[str, Any]:
    raw = store.get_setting(f"governance:{project_id}")
    return {**DEFAULTS, **(json.loads(raw) if raw else {})}


def save_settings(project: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    out = settings(project["id"])
    for key, default in DEFAULTS.items():
        if key not in fields:
            continue
        value = fields[key]
        if isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, int):
            value = max(0, min(int(value or 0), 1095))
        elif key == "masked_levels":
            value = [v for v in (value or []) if v in LEVELS and v != "public"]
        else:
            value = sorted({int(v) for v in (value or [])})
        out[key] = value
    store.set_setting(f"governance:{project['id']}", json.dumps(out))
    return out


# ---- reading metadata ---------------------------------------------------------------------

def _meta(node: dict[str, Any]) -> dict[str, Any]:
    return {**((node.get("config") or {}).get("meta") or {}), **(node.get("meta") or {})}


def _text(value: Any) -> str | None:
    if isinstance(value, list):
        value = ", ".join(str(v) for v in value)
    value = str(value).strip() if value not in (None, "") else ""
    return value or None


def certification(node: dict[str, Any]) -> str:
    """certified, draft (the default: nobody vouched for it yet) or deprecated."""
    value = str(_meta(node).get("certification") or "").strip().lower()
    if value in CERTIFICATIONS:
        return "deprecated" if node.get("deprecation_date") and value != "deprecated" and _past(node) else value
    return "deprecated" if node.get("deprecation_date") and _past(node) else "draft"


def is_date(value: Any) -> bool:
    from datetime import datetime

    try:
        datetime.strptime(str(value).strip()[:10], "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _past(node: dict[str, Any]) -> bool:
    from datetime import date, datetime

    raw = str(node.get("deprecation_date") or "")[:10]
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date() <= date.today()
    except ValueError:
        return False


def _group_owner(node: dict[str, Any], groups: dict[str, Any] | None) -> str | None:
    group = node.get("group") or (node.get("config") or {}).get("group")
    if not group or not groups:
        return None
    owner = (groups.get(f"group.{node.get('package_name')}.{group}") or {}).get("owner") or {}
    return _text(owner.get("name") or owner.get("email"))


def ownership(node: dict[str, Any], groups: dict[str, Any] | None = None) -> dict[str, str | None]:
    meta = _meta(node)
    owner = _text(meta.get("owner") or meta.get("owners")) or _group_owner(node, groups)
    return {"owner": owner, "team": _text(meta.get("team")), "domain": _text(meta.get("domain")),
            "steward": _text(meta.get("steward"))}


def owner_email(node: dict[str, Any], groups: dict[str, Any] | None = None) -> str | None:
    """The email address of the dbt group that owns a node, when its owner is that group."""
    meta = _meta(node)
    group = node.get("group") or (node.get("config") or {}).get("group")
    if _text(meta.get("owner") or meta.get("owners")) or not group or not groups:
        return None
    return _text(((groups.get(f"group.{node.get('package_name')}.{group}") or {}).get("owner") or {}).get("email"))


def column_level(column: dict[str, Any]) -> str | None:
    """The declared sensitivity of a column from its meta or tags, or None."""
    meta = {**(column.get("meta") or {}), **((column.get("config") or {}).get("meta") or {})}
    level = str(meta.get("sensitivity") or "").strip().lower()
    if level in LEVELS:
        return level
    if meta.get("pii") in (True, "true", "yes"):
        return "pii"
    tags = {str(t).lower() for t in (column.get("tags") or []) + ((column.get("config") or {}).get("tags") or [])}
    for tag in ("pii", "restricted", "confidential"):
        if tag in tags:
            return tag
    return None


def _models(m: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {uid: n for uid, n in (m.get("nodes") or {}).items()
            if n.get("resource_type") in ("model", "seed", "snapshot")}


def declared_levels(m: dict[str, Any]) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for uid, n in artifacts.all_nodes(m).items():
        if n.get("resource_type") not in ("model", "seed", "snapshot", "source"):
            continue
        for name, col in (n.get("columns") or {}).items():
            level = column_level(col)
            if level:
                out[(uid, (col.get("name") or name).lower())] = level
    return out


def effective_levels(project: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """Sensitivity of every column that is sensitive or fed by one, following column lineage.

    Each entry: level, declared (tagged here), inherited_from [(uid, column)], derived (reached
    only through a calculation, so it may no longer be sensitive).
    """
    m = artifacts.manifest(project)
    if not m:
        return {}
    out: dict[tuple[str, str], dict[str, Any]] = {
        k: {"level": lvl, "declared": True, "inherited_from": [], "derived": False}
        for k, lvl in declared_levels(m).items()}
    try:
        edges = lineage.column_graph(project)["edges"]
    except Exception:  # noqa: BLE001 - lineage is best effort
        edges = []
    by_source: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for e in edges:
        by_source.setdefault((e["source"], e["source_column"]), []).append(e)
    queue = list(out)
    while queue:
        src = queue.pop()
        cur = out[src]
        for e in by_source.get(src, []):
            key = (e["target"], e["target_column"])
            derived = cur["derived"] or e["transformation"] != "passthrough"
            have = out.get(key)
            if have and have["declared"]:
                if src not in have["inherited_from"]:
                    have["inherited_from"].append(src)
                continue
            if have and RANK[have["level"]] >= RANK[cur["level"]] and (not have["derived"] or derived):
                if src not in have["inherited_from"]:
                    have["inherited_from"].append(src)
                continue
            out[key] = {"level": cur["level"], "declared": False, "inherited_from": [src], "derived": derived}
            queue.append(key)
    return out


# ---- overview --------------------------------------------------------------------------------

def _readers(m: dict[str, Any]) -> dict[str, list[str]]:
    return {uid: [c for c in kids if not c.startswith(("test.", "unit_test."))]
            for uid, kids in (m.get("child_map") or {}).items()}


def _test_count(m: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for n in list((m.get("nodes") or {}).values()) + list((m.get("unit_tests") or {}).values()):
        if n.get("resource_type") in ("test", "unit_test") or "given" in n:
            for p in (n.get("depends_on") or {}).get("nodes", []):
                counts[p] = counts.get(p, 0) + 1
    return counts


def readiness(node: dict[str, Any], tests: int, owner: str | None = None, groups: dict[str, Any] | None = None) -> list[str]:
    """What stops a model from being certified. ``owner`` is one being saved in the same edit; without one of its own,
    the owner of the model's dbt group (``groups`` of the manifest) counts."""
    gaps = []
    if not (ownership(node, groups)["owner"] if owner is None else owner or _group_owner(node, groups)):
        gaps.append("has no owner")
    if not node.get("description"):
        gaps.append("has no description")
    if not tests:
        gaps.append("has no tests")
    access_level = node.get("access") or (node.get("config") or {}).get("access")
    if access_level == "public" and not (node.get("contract") or {}).get("enforced"):
        gaps.append("is public without an enforced contract")
    return gaps


def overview(project: dict[str, Any]) -> dict[str, Any]:
    m = artifacts.manifest(project)
    if not m:
        return {"built": False}
    root = (m.get("metadata") or {}).get("project_name")
    conf = settings(project["id"])
    groups = m.get("groups") or {}
    models = _models(m)
    parents = m.get("parent_map") or {}
    tests = _test_count(m)
    readers = _readers(m)
    from . import reviews

    reviewed = reviews.marks(project["id"], "node")
    levels = effective_levels(project)
    by_model: dict[str, list[dict[str, Any]]] = {}
    for (uid, col), info in levels.items():
        by_model.setdefault(uid, []).append({"column": col, **{k: v for k, v in info.items() if k != "inherited_from"},
                                             "inherited_from": [{"unique_id": u, "column": c} for u, c in info["inherited_from"]]})
    rows = []
    for uid, n in models.items():
        if n.get("resource_type") != "model" or (root and n.get("package_name") not in (None, root)):
            continue
        own = ownership(n, groups)
        cert = certification(n)
        sens = sorted(by_model.get(uid, []), key=lambda c: c["column"])
        issues = []
        for key, label in (("owner", "owner"), ("team", "team"), ("domain", "domain")):
            if conf[f"require_{key}"] and not own[key]:
                issues.append({"kind": "ownership", "text": f"No {label}"})
        public = (n.get("access") or (n.get("config") or {}).get("access")) == "public"
        if public and not (n.get("contract") or {}).get("enforced"):
            issues.append({"kind": "contract", "text": "Public model without an enforced contract"})
        undeclared = [c for c in sens if not c["declared"] and not c["derived"]]
        if undeclared:
            issues.append({"kind": "sensitivity", "text": "Carries sensitive data without a tag: "
                           + ", ".join(c["column"] for c in undeclared[:6])})
        gone = [p for p in parents.get(uid, []) if certification(artifacts.all_nodes(m).get(p) or {}) == "deprecated"
                and (artifacts.all_nodes(m).get(p) or {}).get("resource_type") in ("model", "seed", "snapshot")]
        if gone and cert != "deprecated":
            issues.append({"kind": "deprecated", "text": "Reads deprecated: " + ", ".join(g.split(".")[-1] for g in gone)})
        rows.append({
            "unique_id": uid, "name": n.get("name"), "path": n.get("original_file_path"), **own,
            "certification": cert, "access": n.get("access") or (n.get("config") or {}).get("access"),
            "contract_enforced": bool((n.get("contract") or {}).get("enforced")),
            "version": n.get("version"), "deprecation_date": n.get("deprecation_date"),
            "tests": tests.get(uid, 0), "readers": len(readers.get(uid, [])),
            "sensitive_columns": sens, "deprecated_parents": gone,
            "ready_to_certify": not (gaps := readiness(n, tests.get(uid, 0), groups=groups)), "gaps": gaps,
            "issues": issues,
            "review": reviews.describe(reviewed.get(uid), conf["review_days"]) if cert == "certified" else None,
        })
    rows.sort(key=lambda r: (-len(r["issues"]), r["name"] or ""))
    count = lambda f: sum(1 for r in rows if f(r))  # noqa: E731
    domains: dict[str, int] = {}
    for r in rows:
        domains[r["domain"] or "No domain"] = domains.get(r["domain"] or "No domain", 0) + 1
    return {
        "built": True, "settings": conf, "models": rows,
        "counts": {
            "models": len(rows),
            "unowned": count(lambda r: not r["owner"]),
            "no_team": count(lambda r: not r["team"]),
            "no_domain": count(lambda r: not r["domain"]),
            "certified": count(lambda r: r["certification"] == "certified"),
            "draft": count(lambda r: r["certification"] == "draft"),
            "deprecated": count(lambda r: r["certification"] == "deprecated"),
            "public": count(lambda r: r["access"] == "public"),
            "public_without_contract": count(lambda r: r["access"] == "public" and not r["contract_enforced"]),
            "contracts": count(lambda r: r["contract_enforced"]),
            "with_sensitive_data": count(lambda r: r["sensitive_columns"]),
            "untagged_sensitive": count(lambda r: any(i["kind"] == "sensitivity" for i in r["issues"])),
            "on_deprecated": count(lambda r: r["deprecated_parents"]),
            "sensitive_columns": sum(1 for v in levels.values() if v["declared"]),
        },
        "domains": sorted(({"domain": k, "models": v} for k, v in domains.items()), key=lambda d: d["domain"]),
    }


# ---- suggesting sensitive columns ----------------------------------------------------------------

_NAME_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("email", re.compile(r"(^|_)e?_?mail(_address)?($|_)"), "pii"),
    ("phone", re.compile(r"(^|_)(phone|mobile|cell|fax|tel)(_?(number|no))?($|_)"), "pii"),
    ("national id", re.compile(r"(^|_)(ssn|sin|nino|tax_?id|national_?id|passport|driver_?licen[cs]e|aadhaar|pan_?number)($|_)"), "restricted"),
    ("name", re.compile(r"(^|_)(first|last|full|middle|given|sur|family|maiden)_?name($|_)|^name$|(^|_)(customer|person|user|patient|employee)_name($|_)"), "pii"),
    ("birth date", re.compile(r"(^|_)(dob|birth_?(date|day)|date_of_birth|birthday)($|_)"), "pii"),
    ("address", re.compile(r"(^|_)(street|address|addr|zip|postal|postcode)(_?(line|code|1|2))?(?!_id$)($|_)"), "pii"),
    ("ip address", re.compile(r"(^|_)ip(_?addr(ess)?)?($|_)"), "pii"),
    ("payment", re.compile(r"(^|_)(card|credit_?card|cc|iban|account)_?(number|num|no)($|_)|(^|_)cvv($|_)"), "restricted"),
    ("credential", re.compile(r"(^|_)(password|passwd|secret|api_?key|token)($|_)"), "restricted"),
    ("health", re.compile(r"(^|_)(diagnosis|medical|health|prescription|icd10?)($|_)"), "restricted"),
    ("salary", re.compile(r"(^|_)(salary|wage|compensation|income)($|_)"), "confidential"),
    ("geo", re.compile(r"(^|_)(latitude|longitude|lat|lng|lon|geo_?location)($|_)"), "confidential"),
]
_VALUE_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("email", re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$"), "pii"),
    ("phone", re.compile(r"^\+?[\d\s().-]{9,18}$"), "pii"),
    ("national id", re.compile(r"^\d{3}-\d{2}-\d{4}$"), "restricted"),
    ("card number", re.compile(r"^(?:\d[ -]?){13,19}$"), "restricted"),
    ("ip address", re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$"), "pii"),
]


def classify_name(column: str) -> tuple[str, str] | None:
    name = re.sub(r"[^a-z0-9]+", "_", column.lower()).strip("_")
    for label, pattern, level in _NAME_RULES:
        if pattern.search(name):
            return label, level
    return None


def classify_values(values: list[Any]) -> tuple[str, str, float] | None:
    """The pattern most of the (non-empty) sample values follow, with the share that matched."""
    texts = [str(v).strip() for v in values if v not in (None, "") and not isinstance(v, (bool, int, float))]
    if len(texts) < 3:
        return None
    for label, pattern, level in _VALUE_RULES:
        share = sum(1 for t in texts if pattern.match(t)) / len(texts)
        if share >= 0.8:
            return label, level, round(share, 2)
    return None


def _add_yaml_levels(project: dict[str, Any], uid: str, node: dict[str, Any],
                     declared: dict[tuple[str, str], str], docs: dict[Path, Any]) -> None:
    """Add column tags saved to the YAML since the manifest was built, so a tagged column stops being suggested at once."""
    kind = {"model": "models", "seed": "seeds", "snapshot": "snapshots", "source": "sources"}.get(node.get("resource_type") or "")
    if not kind:
        return
    try:
        path = files.safe_path(project, _patch_file(project, node))
        # only read here, so the fast parser and its cache do: many models share a file, and keeping comments and
        # layout for writing makes the other one some fifty times slower
        if path not in docs:
            docs[path] = artifacts.read_yaml(path)
        entry = _find_entry(docs[path], kind, node.get("source_name") if kind == "sources" else node.get("name"))
        if kind == "sources":
            entry = _find_entry(entry, "tables", node.get("name"))
    except Exception:  # noqa: BLE001 - no file yet, unreadable: the manifest alone decides
        return
    for col in (entry or {}).get("columns") or []:
        if isinstance(col, dict) and col.get("name"):
            level = column_level(col)
            if level:
                declared[(uid, str(col["name"]).lower())] = level


def suggest(project: dict[str, Any], sample: bool = False, sample_rows: int = 50) -> dict[str, Any]:
    """Untagged columns that look sensitive, from their names and, with ``sample``, from a few values.

    Sampling reads up to ``sample_rows`` rows per model that has a name-suspect or free-text column,
    from the warehouse the project is connected to, and only reports the pattern, never the values.
    """
    m = artifacts.manifest(project)
    if not m:
        return {"built": False, "suggestions": []}
    cat = artifacts.catalog(project)
    declared = declared_levels(m)
    out, errors = [], []
    docs: dict[Path, Any] = {}
    root = (m.get("metadata") or {}).get("project_name")
    waved = {x["key"]: x for x in store.list_marks(project["id"], "not_sensitive")}
    dismissed = []
    for uid, n in {**(m.get("sources") or {}), **_models(m)}.items():
        if root and n.get("package_name") not in (None, root):  # a package's own tables are not yours to tag
            continue
        _add_yaml_levels(project, uid, n, declared, docs)
        cols = artifacts.node_columns(m, cat, uid)
        sampled: dict[str, list[Any]] = {}
        if sample and n.get("relation_name") and cols:
            try:
                from . import connections
                names = [c["name"] for c in cols if (uid, c["name"].lower()) not in declared][:60]
                if names:
                    sel = ", ".join(_quote(c) for c in names)
                    res = connections.query(project, f"select {sel} from {n['relation_name']} limit {int(sample_rows)}",
                                            limit=sample_rows)
                    for row in res["rows"]:
                        for k, v in (row.items() if isinstance(row, dict) else zip(res["columns"], row)):
                            sampled.setdefault(str(k).lower(), []).append(v)
            except Exception as exc:  # noqa: BLE001 - not built yet, no access, ...
                errors.append({"unique_id": uid, "error": str(exc)[:160]})
        for c in cols:
            key = (uid, c["name"].lower())
            if key in declared:
                continue
            hit = classify_name(c["name"])
            reason = f"the column name looks like {hit[0]}" if hit else None
            level = hit[1] if hit else None
            if sample:
                v = classify_values(sampled.get(c["name"].lower(), []))
                if v:
                    reason = f"{int(v[2] * 100)}% of sampled values look like {v[0]}" + (f"; also {reason}" if reason else "")
                    level = level if level and RANK[level] > RANK[v[1]] else v[1]
            if reason and level and (mark := waved.get(f"{uid}::{c['name'].lower()}")):
                dismissed.append({"unique_id": uid, "model": n.get("name"), "column": c["name"], "by": mark["by_user"], "at": mark["at"]})
            elif reason and level:
                out.append({"unique_id": uid, "model": n.get("name"), "type": n.get("resource_type"), "column": c["name"], "level": level,
                            "reason": reason, "source": "values" if sample and "sampled" in reason else "name"})
    order = {"restricted": 0, "pii": 1, "confidential": 2}
    out.sort(key=lambda s: (order.get(s["level"], 9), s["model"] or "", s["column"]))
    return {"built": True, "sampled": sample, "suggestions": out, "dismissed": dismissed, "errors": errors[:20]}


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# ---- masking -------------------------------------------------------------------------------------

def can_see_sensitive(user: dict[str, Any] | None, project: dict[str, Any]) -> bool:
    conf = settings(project["id"])
    if not conf["mask"]:
        return True
    if access.has(access.project_role(user, project), "admin"):
        return True
    if user and user.get("id"):
        if user["id"] in conf["unmask_user_ids"]:
            return True
        if set(store.user_team_ids(user["id"])) & set(conf["unmask_team_ids"]):
            return True
    return False


def masked_names(project: dict[str, Any], uids: set[str] | None = None) -> set[str]:
    """Lower-case names of columns whose values are masked: tagged at or above the masked levels,
    or fed by one of them unchanged.

    With ``uids``, only the names that are sensitive in those models and sources, so tagging ``customers.name``
    does not hide ``products.name``. A model also hides every name that is sensitive in anything it is built from,
    because column lineage cannot always follow a query; tagging its own column public or internal ends that.
    """
    m = artifacts.manifest(project)
    if not m:
        return _names_without_manifest(project)
    masked_levels = settings(project["id"])["masked_levels"]
    levels = effective_levels(project)
    by_uid: dict[str, set[str]] = {}
    for (uid, col), info in levels.items():
        if info["level"] in masked_levels and not info["derived"]:
            by_uid.setdefault(uid, set()).add(col)
    if uids is None:
        return set().union(*by_uid.values()) if by_uid else set()
    nodes, parents = artifacts.all_nodes(m), m.get("parent_map") or {}
    if any(uid not in nodes for uid in uids):  # not in this project (yet): nothing is known about where it comes from
        return set().union(*by_uid.values()) if by_uid else set()
    out: set[str] = set()
    for uid in uids:
        seen, queue, names = {uid}, [uid], set()
        while queue:
            cur = queue.pop()
            names |= by_uid.get(cur, set())
            up = [*parents.get(cur, []), *((nodes.get(cur) or {}).get("depends_on") or {}).get("nodes", [])]
            for p in up:
                if p not in seen:
                    seen.add(p)
                    queue.append(p)
        own = by_uid.get(uid, set())
        out |= {n for n in names if n in own or not (levels.get((uid, n)) or {}).get("declared")}
    return out


def _names_without_manifest(project: dict[str, Any]) -> set[str]:
    """Before dbt has read the project: the columns its YAML files and the app tag as sensitive."""
    masked_levels = settings(project["id"])["masked_levels"]
    names: set[str] = set()
    root = Path(project["path"])
    skip = {"target", "dbt_packages", "dbt_modules", "node_modules", ".git", ".venv", "venv"}

    def walk(value: Any) -> None:
        if isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, dict):
            for col in value.get("columns") or []:
                if isinstance(col, dict) and col.get("name") and column_level(col) in masked_levels:
                    names.add(str(col["name"]).lower())
            for v in value.values():
                walk(v)

    for path in [*root.rglob("*.yml"), *root.rglob("*.yaml")]:
        if skip & set(path.relative_to(root).parts):
            continue
        try:
            walk(yaml.safe_load(path.read_text(encoding="utf-8")))
        except (OSError, yaml.YAMLError, UnicodeDecodeError):
            continue
    for r in store.list_overrides(project["id"]):
        if r["kind"] == "column" and r["value"] in masked_levels:
            names.add(r["key"].partition("::")[2].lower())
    return names


def nodes_read(project: dict[str, Any], sql: str, dialect: str | None) -> set[str] | None:
    """The models and sources a query reads, or None when any part of it is not one of them (then every
    sensitive name counts)."""
    import sqlglot
    from sqlglot import exp

    from . import usage

    m = artifacts.manifest(project)
    if not m:
        return None
    exact, by_name = usage._relations(m)
    tree = sqlglot.parse_one(sql, read=dialect)
    ctes = {c.alias.lower() for c in tree.find_all(exp.CTE) if c.alias}
    found: set[str] = set()
    for t in tree.find_all(exp.Table):
        if _makes_rows(t):  # what it is given comes from the other tables, if any
            continue
        name, schema = (t.name or "").lower(), (t.db or "").lower()
        hit = [exact[(schema, name)]] if (schema, name) in exact else [] if schema else by_name.get(name, [])
        if not hit and not schema and name and name in ctes:
            continue
        if not hit:
            return None
        found.update(hit)
    return found or None


# Table functions that only make rows out of their own arguments. Any other one (query('select ...'), dblink,
# result_scan, summarize) can return data the SQL does not name.
_ROW_MAKERS = {"generate_series", "range", "generator", "sequence", "generate_date_array", "generate_timestamp_array",
               "flatten", "unnest", "json_each", "json_tree", "json_array_elements", "json_array_elements_text",
               "jsonb_array_elements", "jsonb_array_elements_text", "jsonb_each", "jsonb_each_text", "json_each_text",
               "regexp_split_to_table", "string_to_table", "split_to_table"}
# Functions that run SQL or read a whole table named in a text
_RUNS_TEXT = re.compile(r"^((query|table|schema|database|cursor)_to_xml\w*|dblink\w*|ts_stat|ts_rewrite|query_table|"
                        r"external_query|result_scan)$")
# Statistics and logs of the database that hold samples of values, or the text of other people's queries
_HOLDS_SAMPLES = {"pg_stats", "pg_statistic", "pg_stats_ext", "pg_stats_ext_exprs", "pg_statistic_ext_data",
                  "pg_stat_activity", "pg_stat_statements",
                  "elementary_test_results", "test_result_rows"}  # Elementary keeps some of the rows that failed a test


def _function_name(e: Any) -> str:
    from sqlglot import exp

    return (e.name if isinstance(e, exp.Anonymous) else e.sql_name() if isinstance(e, exp.Func) else "").lower()


def _makes_rows(table: Any) -> bool:
    from sqlglot import exp

    return isinstance(table.this, exp.GenerateSeries) or (isinstance(table.this, exp.Func) and _function_name(table.this) in _ROW_MAKERS)


def _untraceable(tree: Any) -> bool:
    """Whether a query reads data in a way its text does not show, so what is sensitive in the result is unknown."""
    from sqlglot import exp

    if tree.find(exp.Summarize):  # the smallest and largest value of every column
        return True
    if any(_RUNS_TEXT.match(_function_name(f)) for f in tree.find_all(exp.Func)):
        return True
    for t in tree.find_all(exp.Table):
        if isinstance(t.this, exp.Func) and not _makes_rows(t):
            return True
        if t.name.lower() in _HOLDS_SAMPLES:
            return True
    return False


def sensitive_outputs(sql: str, dialect: str | None, names: set[str], columns: list[str]) -> set[int]:
    """Positions of the result columns that carry a sensitive column's values, also after it was renamed in a
    subquery, a CTE, a UNION branch or a table alias, or selected as part of a whole row. When a query mixes
    names in a way that cannot be told apart, the column is hidden."""
    import sqlglot
    from sqlglot import exp

    tree = sqlglot.parse_one(sql, read=dialect)
    if _untraceable(tree):
        return set(range(len(columns)))
    tainted = set(names)
    for alias in tree.find_all(exp.TableAlias):  # customers as c(id, x): x may be any of its columns
        source = alias.parent
        made_up = isinstance(source, exp.Table) and isinstance(source.this, exp.Func) and not source.this.find(exp.Column)
        if alias.columns and isinstance(source, exp.Table) and not made_up:  # generate_series(1, 3) g(n) reads nothing
            tainted |= {c.name.lower() for c in alias.columns}
    # to_json(c), or c on its own, is the whole row of the table or subquery c
    rows = {t.alias_or_name.lower() for t in tree.find_all(exp.Table, exp.Subquery, exp.CTE)
            if t.alias_or_name and not isinstance(t.this, exp.Func)}

    def carries(e: exp.Expression) -> bool:
        # any expression built from a sensitive column can leak it (lower(email), email || '', md5(email) for
        # matching, substr...); only counts say nothing about the values
        inner = e.unalias()
        if isinstance(inner, (exp.Count, exp.Boolean)):
            return False
        if inner.find(exp.Columns) and (e is not inner or not isinstance(inner, exp.Columns)):  # COLUMNS('e.*') as x
            return True
        if any(isinstance(p, exp.PositionalColumn) or p.name.isdigit()  # #5 and $5: the fifth column, whatever it is
               for p in inner.find_all(exp.PositionalColumn, exp.Parameter)):
            return True
        for c in inner.find_all(exp.Column):
            if c.name.lower() in tainted or (not c.table and c.name.lower() in rows):
                return True
            if c.table and c.table.lower() in tainted - rows:  # r.x, with r a struct made from a sensitive column
                return True
        for d in inner.find_all(exp.Dot):  # email.upper(), t.email.upper(): not read as a column
            for i in d.find_all(exp.Identifier):
                qualifier = isinstance(i.parent, exp.Dot) and i.arg_key == "this" and isinstance(i.parent.expression, exp.Identifier)
                if i.name.lower() in tainted or (not qualifier and i.name.lower() in rows):
                    return True
        # some dialects read a function's t.* or a bare row reference as something other than a column
        return not isinstance(inner, exp.Star) and any(
            not isinstance(st.parent, (exp.Count, exp.Column, exp.Select)) for st in inner.find_all(exp.Star))

    def branches(q: exp.Expression) -> list[exp.Select]:
        q = q.unnest()
        if isinstance(q, exp.SetOperation):
            return branches(q.left) + branches(q.right)
        return [q] if isinstance(q, exp.Select) else []

    def positions(q: exp.Expression) -> tuple[set[int], bool]:
        """Sensitive output positions, and whether a * makes the positions unreliable."""
        found: set[int] = set()
        star = False
        for b in branches(q):
            star = star or b.is_star or any(e.find(exp.Columns) for e in b.selects)
            found |= {i for i, e in enumerate(b.selects) if not e.is_star and carries(e)}
        return found, star

    # follow renames until nothing new turns up
    while True:
        before = len(tainted)
        for q in tree.find_all(exp.Select, exp.SetOperation):
            found, star = positions(q)
            parts = branches(q)
            if parts and found:
                if star and len(parts) > 1:  # a UNION with a *: which output it lands in is unknown
                    tainted |= {e.alias_or_name.lower() for b in parts for e in b.selects if not e.is_star}
                    if q is tree.unnest():
                        return set(range(len(columns)))
                tainted |= {parts[0].selects[i].alias_or_name.lower() for i in found if i < len(parts[0].selects)}
                for e in [e for b in parts for e in b.selects if not e.is_star and carries(e)]:
                    tainted.add(e.alias_or_name.lower())
                    if e.find(exp.Unnest, exp.Explode):  # unnest({'a': email}) makes a column a
                        tainted |= {k.name.lower() for k in e.find_all(exp.PropertyEQ)}
        for alias in tree.find_all(exp.TableAlias):  # with t(a, b) as (...), (...) as t(a, b)
            parent = alias.parent
            if isinstance(parent, (exp.CTE, exp.Subquery)):
                found, star = positions(parent.this)
                tainted |= {c.name.lower() for i, c in enumerate(alias.columns) if star or i in found}
            elif not isinstance(parent, exp.Table) and carries(parent):  # unnest(array[email]) as u(x), lateral ...
                tainted |= {c.name.lower() for c in alias.columns} | {alias.name.lower()}
        for f in tree.find_all(exp.Table, exp.Lateral, exp.Unnest):  # jsonb_each_text(to_jsonb(c)) as e
            made = f.this if isinstance(f, exp.Table) else f
            if (f is made or isinstance(made, exp.Func)) and carries(made):
                tainted |= {"key", "value", "unnest", "this", "atom", f.alias_or_name.lower(), _function_name(made)}
        for st in tree.find_all(exp.Star):  # * rename (email as x), * replace (email as name)
            for e in [*(st.args.get("rename") or []), *(st.args.get("replace") or [])]:
                if carries(e):
                    tainted.add(e.alias_or_name.lower())
        tainted.discard("")
        tainted.discard("*")
        if len(tainted) == before:
            break
    for pivot in tree.find_all(exp.Pivot):  # turns columns into rows, under new names
        if any(i.name.lower() in tainted for i in pivot.find_all(exp.Identifier)):
            return set(range(len(columns)))
    hide = {i for i, c in enumerate(columns) if c in tainted}
    found, star = positions(tree)
    if star and found:  # select *, lower(email): the positions shifted, so go by name and hide what has none
        known = {e.alias_or_name.lower() for b in branches(tree) for e in b.selects if not e.is_star and not carries(e)}
        named = {e.alias_or_name.lower() for b in branches(tree) for e in b.selects if not e.is_star and carries(e)}
        if any(not n or n not in columns for n in named):
            hide |= {i for i, c in enumerate(columns) if c not in known}
        return hide
    if found and not star and len(columns) != max(len(b.selects) for b in branches(tree)):  # unnest(a struct) makes several
        return set(range(len(columns)))
    return hide | found


def apply_mask(project: dict[str, Any], user: dict[str, Any] | None, result: dict[str, Any],
               sql: str | None = None, dialect: str | None = None, uids: set[str] | None = None) -> dict[str, Any]:
    """Replace the values of sensitive columns in a query result, unless the caller may see them.

    A column is masked when its name is a sensitive column's name in the tables the query reads (``uids`` when
    there is no SQL), or when the SQL selects a sensitive column under another name (``email as e``). Result gets
    ``masked``: the columns hidden. When it cannot be told what is sensitive, everything is hidden.
    """
    result["masked"] = []
    columns = result.get("columns") or []
    try:
        if can_see_sensitive(user, project):
            return result
        if uids is None and sql:
            try:
                uids = nodes_read(project, sql, dialect)
            except Exception:  # noqa: BLE001 - a query that cannot be read is judged by every sensitive name
                uids = None
        names = masked_names(project, uids)
        if not artifacts.manifest(project):  # not built yet: tags may be missing, so go by the look of names as well
            names |= _guessed_names(sql, dialect, [str(c) for c in columns])
    except Exception:  # noqa: BLE001
        log.exception("could not work out what is sensitive in project %s; hiding every value", project.get("id"))
        return _hide(result, set(range(len(columns))))
    if not names:
        return result
    hide = {i for i, c in enumerate(columns) if str(c).lower() in names}
    if sql:
        try:
            hide |= sensitive_outputs(sql, dialect, names, [str(c).lower() for c in columns])
        except Exception:  # noqa: BLE001
            log.warning("could not trace sensitive columns in a query; hiding every value")
            hide = set(range(len(columns)))
    return _hide(result, hide)


def mask_load(project: dict[str, Any], user: dict[str, Any] | None, rows: dict[str, Any]) -> dict[str, Any]:
    """Mask the rows of a dlt test load (``table``, ``columns``, ``rows``): by the tags of the dbt source over that
    table, or by every sensitive name when no source describes it yet."""
    table = str(rows.get("table") or "").lower()
    sources = ((artifacts.manifest(project) or {}).get("sources") or {}).items()
    uids = {uid for uid, s in sources if str(s.get("identifier") or s.get("name")).lower() == table}
    return apply_mask(project, user, rows, uids=uids or None)


def _guessed_names(sql: str | None, dialect: str | None, columns: list[str]) -> set[str]:
    names = {c.lower() for c in columns}
    if sql:
        import sqlglot
        from sqlglot import exp

        try:
            names |= {c.name.lower() for c in sqlglot.parse_one(sql, read=dialect).find_all(exp.Column)}
        except Exception:  # noqa: BLE001 - sensitive_outputs hides everything in a query that cannot be read
            pass
    return {n for n in names if classify_name(n)}


def _hide(result: dict[str, Any], hide: set[int]) -> dict[str, Any]:
    if not hide:
        return result
    hidden = {result["columns"][i] for i in hide}

    def mask_row(r: Any) -> Any:
        if isinstance(r, dict):
            return {k: (MASK if k in hidden and v is not None else v) for k, v in r.items()}
        return [MASK if i in hide and v is not None else v for i, v in enumerate(r)]

    result["rows"] = [mask_row(r) for r in result["rows"]]
    result["masked"] = [result["columns"][i] for i in sorted(hide)]
    return result


# ---- writing to the project's YAML --------------------------------------------------------------

def _yaml():
    try:
        from ruamel.yaml import YAML
        y = YAML()
        y.preserve_quotes = True
        y.indent(mapping=2, sequence=4, offset=2)
        y.width = 4096
        y.brace_single_entry_mapping_in_flow_sequence = True  # [{a: b}] stays as it is written
        return y
    except ImportError:  # pragma: no cover - ruamel is a dependency
        return None


def _load_doc(text: str) -> Any:
    y = _yaml()
    if y:
        import io
        return y.load(io.StringIO(text)) if text.strip() else None
    return yaml.safe_load(text) if text.strip() else None


def _dump_doc(doc: Any) -> str:
    y = _yaml()
    if y:
        import io
        buf = io.StringIO()
        y.dump(doc, buf)
        return buf.getvalue()
    return yaml.safe_dump(doc, sort_keys=False)


def _patch_file(project: dict[str, Any], node: dict[str, Any]) -> str:
    """The yml file that describes a model, or the one to create next to its SQL. A source is described where it is declared."""
    if node.get("resource_type") == "source":
        return node.get("original_file_path") or ""
    patch = node.get("patch_path") or ""
    if "://" in patch:
        return patch.split("://", 1)[1]
    sql = node.get("original_file_path") or ""
    return str(Path(sql).with_suffix(".yml"))


def _find_entry(doc: Any, kind: str, name: str) -> Any | None:
    for item in (doc or {}).get(kind) or []:
        if isinstance(item, dict) and item.get("name") == name:
            return item
    return None


def update_model(project: dict[str, Any], uid: str, fields: dict[str, Any],
                 columns: dict[str, Any] | None = None, user: dict[str, Any] | None = None) -> dict[str, Any]:
    """Write owner/team/domain/certification and column sensitivities into the model's YAML.

    ``fields`` may hold owner, team, domain, certification, deprecation_date (None or "" clears).
    It may also hold tags (a list), group and access, which go under ``config`` (see nodelabels.py).
    ``columns`` maps a column to a sensitivity level, or to None/"" to clear it.
    Returns the file that changed; the person commits it from the Git page.
    """
    m = artifacts.manifest(project)
    node = artifacts.all_nodes(m or {}).get(uid) if m else None
    if not node or node.get("resource_type") not in ("model", "seed", "snapshot", "source"):
        raise GovernanceError("That model is not in the project")
    kind = {"model": "models", "seed": "seeds", "snapshot": "snapshots", "source": "sources"}[node["resource_type"]]
    if kind == "sources" and set(fields) & {"certification", "deprecation_date", "replaced_by", "tags", "group", "access"}:
        raise GovernanceError("Only the owner, team, domain and column sensitivity of a source can be changed here")
    cert = fields.get("certification")
    if cert not in (None, "") and str(cert).lower() not in CERTIFICATIONS:
        raise GovernanceError("Certification is certified, draft or deprecated")
    if cert and str(cert).lower() == "certified":
        if not access.has(access.project_role(user, project), "admin"):
            raise GovernanceError("Only a project admin can certify a model")
        pending = str(fields["owner"] or "").strip() if "owner" in fields else None
        gaps = readiness(node, _test_count(m).get(uid, 0), pending, m.get("groups"))
        if gaps:
            raise GovernanceError(f"{node['name']} cannot be certified yet: it " + " and ".join(gaps))
    if fields.get("deprecation_date") and not is_date(fields["deprecation_date"]):
        raise GovernanceError("Give the deprecation date as YYYY-MM-DD")
    for level in (columns or {}).values():
        if level not in (None, "") and str(level).lower() not in LEVELS:
            raise GovernanceError("Sensitivity is public, internal, confidential, restricted or pii")
    if columns:
        known = {c.lower() for c in (node.get("columns") or {})} | {
            c["name"].lower() for c in artifacts.node_columns(m, artifacts.catalog(project), uid)}
        for name in columns:
            if name.lower() not in known:
                raise GovernanceError(f"{node['name']} has no column {name!r}")
    labels: dict[str, Any] = {}
    if any(k in fields for k in ("tags", "group", "access")):
        from . import nodelabels
        try:
            labels = nodelabels.check(project, uid, fields)
        except nodelabels.LabelError as exc:
            raise GovernanceError(str(exc)) from exc
        if not labels and not columns and not set(fields) - {"tags", "group", "access"}:
            return {"file": _patch_file(project, node), "created": False}

    rel = _patch_file(project, node)
    try:
        text = files.read(project, rel)
    except files.FileError:
        text = ""
    doc = _load_doc(text) or {"version": 2}
    if not isinstance(doc, dict):
        raise GovernanceError(f"{rel} is not a dbt properties file")
    if kind == "sources":
        holder = _find_entry(doc, kind, node["source_name"])
        entry = _find_entry(holder, "tables", node["name"])
        if entry is None:
            raise GovernanceError(f"{rel} does not declare {node['source_name']}.{node['name']} (any more)")
    else:
        entries = doc.setdefault(kind, [])
        entry = _find_entry(doc, kind, node["name"])
    if entry is None:
        entry = {"name": node["name"]}
        entries.append(entry)
    meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else None
    if meta is None:
        meta = entry["meta"] = {}
    for key in ("owner", "steward", "team", "domain", "certification", "replaced_by"):
        if key in fields:
            value = fields[key]
            if value in (None, ""):
                meta.pop(key, None)
            else:
                meta[key] = str(value).strip().lower() if key == "certification" else str(value).strip()
    if "deprecation_date" in fields:
        if fields["deprecation_date"]:
            entry["deprecation_date"] = str(fields["deprecation_date"])[:10]
        else:
            entry.pop("deprecation_date", None)
    if not meta:
        entry.pop("meta", None)
    if labels:
        nodelabels.apply(entry, labels)
    if columns:
        cols = entry.setdefault("columns", [])
        for name, level in columns.items():
            col = next((c for c in cols if isinstance(c, dict) and str(c.get("name", "")).lower() == name.lower()), None)
            if col is None:
                if level in (None, ""):
                    continue
                col = {"name": name}
                cols.append(col)
            cmeta = col.get("meta") if isinstance(col.get("meta"), dict) else None
            if level in (None, ""):
                if cmeta:
                    cmeta.pop("sensitivity", None)
                    cmeta.pop("pii", None)
                    if not cmeta:
                        col.pop("meta", None)
                tags = col.get("tags")
                if isinstance(tags, list):
                    for t in list(tags):
                        if str(t).lower() in ("pii", "restricted", "confidential"):
                            tags.remove(t)
                    if not tags:
                        col.pop("tags", None)
            else:
                if cmeta is None:
                    cmeta = col["meta"] = {}
                cmeta["sensitivity"] = str(level).lower()
                cmeta.pop("pii", None)
    files.write(project, rel, _dump_doc(doc))
    return {"file": rel, "created": not text}


# ---- breaking changes (CI) -----------------------------------------------------------------------

def breaking_changes(base: dict[str, Any] | None, head: dict[str, Any]) -> list[dict[str, Any]]:
    """Changes that break the promise of a public or contracted model that others read.

    Looks at columns removed, column types changed, a contract switched off, access narrowed, a
    version dropped and a model removed. ``needs_approval`` is set when a public model or more than
    one reader is affected.
    """
    if not base:
        return []
    root = (head.get("metadata") or {}).get("project_name")
    b_nodes = {u: n for u, n in (base.get("nodes") or {}).items() if n.get("resource_type") == "model"}
    h_nodes = {u: n for u, n in (head.get("nodes") or {}).items() if n.get("resource_type") == "model"}
    readers = _readers(base)
    h_all = artifacts.all_nodes(head)
    found = []
    for uid, b in b_nodes.items():
        if b.get("package_name") != root:
            continue
        b_access = b.get("access") or (b.get("config") or {}).get("access")
        contracted = bool((b.get("contract") or {}).get("enforced"))
        users = [r for r in readers.get(uid, []) if r in h_all or r in h_nodes]
        if not (b_access == "public" or contracted) or not users:
            continue
        h = h_nodes.get(uid)
        reasons = []
        if h is None:
            due = str(b.get("deprecation_date") or "")[:10]
            reasons.append("the model was removed" + (
                " without being deprecated first, so its readers got no warning" if not due
                else f" before its deprecation date {due}" if due > datetime.now(timezone.utc).strftime("%Y-%m-%d") else ""))
        else:
            b_cols = {k.lower(): v for k, v in (b.get("columns") or {}).items()}
            h_cols = {k.lower(): v for k, v in (h.get("columns") or {}).items()}
            lost = sorted(set(b_cols) - set(h_cols))
            if lost:
                reasons.append("columns removed or renamed: " + ", ".join(lost))
            retyped = sorted(c for c in b_cols if c in h_cols and b_cols[c].get("data_type") and h_cols[c].get("data_type")
                             and str(b_cols[c]["data_type"]).lower() != str(h_cols[c]["data_type"]).lower())
            if retyped:
                reasons.append("column types changed: " + ", ".join(retyped))
            if contracted and not (h.get("contract") or {}).get("enforced"):
                reasons.append("the contract was switched off")
            h_access = h.get("access") or (h.get("config") or {}).get("access")
            if b_access == "public" and h_access != "public":
                reasons.append(f"access narrowed from public to {h_access or 'protected'}")
            if b.get("version") is not None and h.get("version") != b.get("version"):
                reasons.append("a published version was changed")
        if reasons:
            found.append({"unique_id": uid, "name": b.get("name"), "reasons": reasons, "access": b_access,
                          "contract_enforced": contracted, "version": b.get("version"),
                          "readers": [r.split(".")[-1] for r in users[:10]], "reader_count": len(users),
                          "needs_approval": b_access == "public" or len(users) > 1,
                          "advice": "Publish the change as a new model version (versions:) so readers can move over "
                                    "gradually, with a deprecation_date on the old one."})
    return found


def ci_check(project: dict[str, Any], base: dict[str, Any] | None, head: dict[str, Any]) -> dict[str, Any]:
    changes = breaking_changes(base, head)
    conf = settings(project["id"])
    blocking = [c for c in changes if c["needs_approval"]] if conf["require_breaking_approval"] else []
    return {"breaking": changes, "needs_approval": bool(blocking), "approved_by": None, "approved_at": None}
