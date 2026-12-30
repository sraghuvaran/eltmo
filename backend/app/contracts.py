"""Data contracts, on the open Data Contract Standard (ODCS v3).

A contract is an agreement between the team that produces a table and the teams that read it: the
columns and types, the quality rules, how fresh the data stays, who owns it and who to ask. It is a YAML
file in the repository (``contracts/<name>.yaml``) so it is reviewed and versioned like code. Eltmo
does not invent a format: the files are valid ODCS, so the ``datacontract`` CLI and other ODCS tools
read them. Two directions:

* inbound:  an agreement about data you receive (a dbt source or a dlt pipeline). It catches an upstream
            team's breaking change before it breaks your models, and says who to contact.
* outbound: a promise about a public or certified model that other teams and BI tools build on.

This module reads, validates, generates and compares contracts. ``contract_checks`` evaluates them
against the warehouse, profiles, dbt/Elementary test results and freshness.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

from . import artifacts, files, governance, store

FOLDER = "contracts"
API_VERSION = "v3.0.2"
STATUSES = ("proposed", "draft", "active", "deprecated", "retired")
DIRECTIONS = ("inbound", "outbound")
LOGICAL_TYPES = ("string", "date", "number", "integer", "object", "array", "boolean")
METRICS = ("nullValues", "missingValues", "invalidValues", "duplicateValues", "rowCount")
OPERATORS = ("mustBe", "mustNotBe", "mustBeGreaterThan", "mustBeGreaterOrEqualTo", "mustBeLessThan",
             "mustBeLessOrEqualTo", "mustBeBetween", "mustNotBeBetween")
OPERATOR_ALIASES = {"mustBeGreaterThanOrEqualTo": "mustBeGreaterOrEqualTo", "mustBeLessThanOrEqualTo": "mustBeLessOrEqualTo"}
SLA_PROPERTIES = ("freshness", "latency", "retention", "generalAvailability", "endOfSupport", "endOfLife",
                  "availability", "frequency", "timeOfAvailability")
EXPORT_FORMATS = ("jsonschema", "sql", "dbt", "dbt-sources", "dbt-staging-sql", "avro", "html", "markdown",
                  "great-expectations", "soda")
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")

DEFAULTS: dict[str, Any] = {
    "enabled": True,                 # check contracts on a schedule
    "every_minutes": 60,
    "environment_id": None,          # which environment to check on the schedule (None = every one)
    "channel_ids": [],               # alert channels paged when an active contract is breached
    "notify_consumers": True,        # name the registered consumers in the alert
    "block_ci": True,                # a pull request that breaks an active contract needs an admin
}


class ContractError(ValueError):
    pass


# ---- settings -------------------------------------------------------------------------------

def settings(project_id: int) -> dict[str, Any]:
    import json

    raw = store.get_setting(f"contracts:{project_id}")
    return {**DEFAULTS, **(json.loads(raw) if raw else {})}


def save_settings(project_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    import json

    out = settings(project_id)
    for key, default in DEFAULTS.items():
        if key not in fields:
            continue
        value = fields[key]
        if isinstance(default, bool):
            value = bool(value)
        elif key == "every_minutes":
            value = max(5, min(int(value or default), 7 * 24 * 60))
        elif key == "channel_ids":
            value = sorted({int(v) for v in (value or [])})
        elif key == "environment_id":
            value = int(value) if value not in (None, "") else None
        out[key] = value
    store.set_setting(f"contracts:{project_id}", json.dumps(out))
    return out


# ---- reading a contract -----------------------------------------------------------------------

def parse(text: str) -> dict[str, Any]:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ContractError(f"This is not valid YAML: {exc}") from exc
    if not isinstance(doc, dict):
        raise ContractError("A contract is a YAML mapping with apiVersion, kind, name, version and schema")
    return doc


def custom(doc: dict[str, Any], key: str) -> Any:
    for p in doc.get("customProperties") or []:
        if isinstance(p, dict) and p.get("property") == key:
            return p.get("value")
    return None


def own(doc: dict[str, Any], key: str) -> Any:
    """One of the app's own properties: eltmo.<key>, or datakiln.<key> in contracts from before the rename."""
    value = custom(doc, f"eltmo.{key}")
    return value if value is not None else custom(doc, f"datakiln.{key}")


def direction(doc: dict[str, Any]) -> str:
    value = str(own(doc, "direction") or "").lower()
    return value if value in DIRECTIONS else "outbound"


def target(doc: dict[str, Any]) -> str | None:
    value = own(doc, "target")
    return str(value) if value else None


def owner_of(doc: dict[str, Any]) -> str | None:
    team = doc.get("team")
    members = team.get("members") if isinstance(team, dict) else team
    if isinstance(members, list):
        names = [(m.get("username") or m.get("name"), str(m.get("role") or "").lower()) for m in members if isinstance(m, dict)]
        for name, role in names:
            if name and role == "owner":
                return str(name)
        for name, _ in names:
            if name:
                return str(name)
    if isinstance(team, dict) and team.get("name"):
        return str(team["name"])
    if isinstance(team, str):
        return team
    return None


def team_of(doc: dict[str, Any]) -> str | None:
    value = own(doc, "team")
    if value:
        return str(value)
    team = doc.get("team")
    return str(team["name"]) if isinstance(team, dict) and team.get("name") else None


def purpose(doc: dict[str, Any]) -> str | None:
    desc = doc.get("description")
    if isinstance(desc, dict):
        return desc.get("purpose") or desc.get("usage")
    return str(desc) if desc else None


def tables(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in (doc.get("schema") or []) if isinstance(s, dict)]


def properties(table: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in (table.get("properties") or []) if isinstance(p, dict) and p.get("name")]


def version_tuple(value: Any) -> tuple[int, int, int] | None:
    found = SEMVER.match(str(value or "").strip())
    return (int(found.group(1)), int(found.group(2)), int(found.group(3))) if found else None


def operator_of(rule: dict[str, Any]) -> tuple[str, Any] | None:
    for key, value in rule.items():
        op = OPERATOR_ALIASES.get(key, key)
        if op in OPERATORS:
            return op, value
    return None


def sla_minutes(sla: dict[str, Any]) -> float | None:
    """A freshness or latency promise in minutes: ``value: 24, unit: h`` or ``value: 30m``."""
    value, unit = sla.get("value"), str(sla.get("unit") or "").strip().lower()
    if isinstance(value, str):
        found = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*$", value)
        if not found:
            return None
        value, unit = float(found.group(1)), unit or found.group(2).lower()
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    factor = {"m": 1, "min": 1, "mins": 1, "minute": 1, "minutes": 1, "h": 60, "hr": 60, "hour": 60, "hours": 60,
              "d": 1440, "day": 1440, "days": 1440, "w": 10080, "week": 10080, "weeks": 10080,
              "s": 1 / 60, "sec": 1 / 60, "seconds": 1 / 60}.get(unit or "h")
    return float(value) * factor if factor else None


# ---- types ------------------------------------------------------------------------------------

def logical_of(dtype: Any) -> str | None:
    """The ODCS logical type of a warehouse type name, or None when it is not recognised."""
    t = re.sub(r"\(.*?\)", "", str(dtype or "")).strip().lower()
    if not t:
        return None
    if t.endswith("[]") or t.startswith(("array", "list", "_")):
        return "array"
    if t in ("bool", "boolean", "bit"):
        return "boolean"
    if t in ("int", "integer", "bigint", "smallint", "tinyint", "hugeint", "serial", "bigserial", "smallserial",
             "int2", "int4", "int8", "int16", "int32", "int64", "long", "short", "byteint", "uinteger", "ubigint"):
        return "integer"
    if t in ("numeric", "decimal", "number", "float", "double", "double precision", "real", "float4", "float8",
             "float32", "float64", "money", "bignumeric", "bigdecimal", "dec"):
        return "number"
    if t.startswith(("timestamp", "datetime", "time", "date", "interval")):
        return "date"
    if t in ("json", "jsonb", "struct", "record", "variant", "object", "map", "super", "row", "geography", "geometry"):
        return "object"
    if t.startswith(("char", "varchar", "nvarchar", "nchar", "text", "string", "uuid", "bpchar", "citext", "clob",
                     "enum", "name", "bytea", "blob", "binary", "varbinary", "bytes")):
        return "string"
    return None


def compatible(declared: str | None, actual: str | None) -> bool:
    if not declared or not actual or declared == actual:
        return True
    return declared == "number" and actual == "integer"


# Names that mean the same type: dbt files and warehouses each pick their own (numeric in the YAML, DECIMAL in DuckDB).
# "float" is left alone, because it is 4 bytes in some warehouses and 8 in others.
_SAME_TYPE = {name: names[0] for names in (
    ("numeric", "decimal", "dec", "number"),
    ("bignumeric", "bigdecimal"),
    ("varchar", "character varying", "char varying", "nvarchar", "text", "string"),
    ("char", "character", "bpchar", "nchar"),
    ("integer", "int", "int4", "int32"),
    ("bigint", "int8", "int64", "long"),
    ("smallint", "int2", "int16", "short"),
    ("boolean", "bool"),
    ("double", "double precision", "float8", "float64"),
    ("real", "float4", "float32"),
    ("timestamp", "timestamp without time zone", "timestamp_ntz"),
    ("timestamptz", "timestamp with time zone", "timestamp_tz"),
    ("time", "time without time zone"),
) for name in names}


def physical_base(value: Any) -> str:
    """A warehouse type without its length or precision, by one name when it has several."""
    name = " ".join(re.sub(r"\(.*?\)", " ", str(value or "")).lower().split())
    return _SAME_TYPE.get(name, name)


# ---- validating ---------------------------------------------------------------------------------

def validate(doc: dict[str, Any]) -> list[dict[str, str]]:
    """Problems with a contract as ``{level: error|warning, path, text}``. Errors stop a save."""
    out: list[dict[str, str]] = []

    def err(path: str, text: str) -> None:
        out.append({"level": "error", "path": path, "text": text})

    def warn(path: str, text: str) -> None:
        out.append({"level": "warning", "path": path, "text": text})

    if doc.get("kind") != "DataContract":
        err("kind", "kind must be DataContract")
    if not str(doc.get("apiVersion") or "").startswith("v3"):
        warn("apiVersion", f"Eltmo writes ODCS {API_VERSION}; other versions may not be read by every tool")
    name = doc.get("name")
    if not name or not NAME_OK.match(str(name)):
        err("name", "name is required and may use letters, digits, '_', '-' and '.'")
    if not doc.get("id"):
        warn("id", "A contract needs a stable id, for example urn:eltmo:shop:customers")
    if not version_tuple(doc.get("version")):
        err("version", "version must be a semantic version such as 1.0.0")
    if str(doc.get("status") or "") not in STATUSES:
        err("status", f"status must be one of {', '.join(STATUSES)}")
    if str(own(doc, "direction") or "outbound").lower() not in DIRECTIONS:
        err("customProperties", "eltmo.direction must be inbound or outbound")
    schema = doc.get("schema")
    if not isinstance(schema, list) or not tables(doc):
        err("schema", "schema must list at least one table with its properties")
        schema = []
    seen_tables: set[str] = set()
    for i, table in enumerate(tables(doc)):
        tp = f"schema[{i}]"
        if not table.get("name"):
            err(tp, "a table needs a name")
        elif str(table["name"]) in seen_tables:
            err(tp, f"table {table['name']} is listed twice")
        seen_tables.add(str(table.get("name")))
        if not properties(table):
            warn(tp, "this table lists no columns, so only its rules are checked")
        seen: set[str] = set()
        for j, prop in enumerate(properties(table)):
            pp = f"{tp}.properties[{j}]"
            if str(prop["name"]).lower() in seen:
                err(pp, f"column {prop['name']} is listed twice")
            seen.add(str(prop["name"]).lower())
            lt = prop.get("logicalType")
            if lt and lt not in LOGICAL_TYPES:
                err(pp, f"logicalType {lt} is not one of {', '.join(LOGICAL_TYPES)}")
            if not lt and not prop.get("physicalType"):
                warn(pp, f"column {prop['name']} has no type, so its type is not checked")
            for k, rule in enumerate(prop.get("quality") or []):
                _validate_rule(rule, f"{pp}.quality[{k}]", err)
        for k, rule in enumerate(table.get("quality") or []):
            _validate_rule(rule, f"{tp}.quality[{k}]", err)
    for i, sla in enumerate(doc.get("slaProperties") or []):
        sp = f"slaProperties[{i}]"
        if not isinstance(sla, dict) or not sla.get("property"):
            err(sp, "each SLA needs a property such as freshness")
            continue
        if sla["property"] in ("freshness", "latency") and sla_minutes(sla) is None:
            err(sp, f"{sla['property']} needs a numeric value and a unit (m, h or d)")
    if doc.get("status") in ("active", "deprecated") and not purpose(doc):
        warn("description", "Say what this data is for in description.purpose")
    if not owner_of(doc):
        warn("team", "Name an owner under team so consumers know who to ask")
    if not doc.get("support"):
        warn("support", "Add a support channel (Slack, email or a ticket queue) consumers can use")
    if doc.get("status") == "active" and not any(
            isinstance(s, dict) and s.get("property") == "freshness" for s in doc.get("slaProperties") or []):
        warn("slaProperties", "An active contract should promise how fresh the data is (freshness)")
    return out


def _validate_rule(rule: Any, path: str, err: Any) -> None:
    if not isinstance(rule, dict):
        err(path, "a quality rule is a mapping")
        return
    kind = rule.get("type") or ("library" if rule.get("metric") else "sql" if rule.get("query") else None)
    if kind == "library":
        if rule.get("metric") not in METRICS:
            err(path, f"metric must be one of {', '.join(METRICS)}")
        if not operator_of(rule):
            err(path, f"needs a comparison such as mustBe or mustBeLessThan")
    elif kind == "sql":
        if not rule.get("query"):
            err(path, "a sql rule needs a query")
        if not operator_of(rule):
            err(path, "needs a comparison such as mustBe or mustBeLessThan")
    elif kind not in ("text", "custom"):
        err(path, "type must be library, sql, text or custom")


# ---- the files ----------------------------------------------------------------------------------

def folder(project: dict[str, Any]) -> Path:
    return Path(project["path"]).resolve() / FOLDER


def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._") or "contract"


def read_folder(root: Path) -> list[dict[str, Any]]:
    """Every contract file under ``<root>/contracts``: ``{name, file, doc, text, error}``."""
    base = root / FOLDER
    out: list[dict[str, Any]] = []
    if not base.is_dir():
        return out
    for path in sorted([*base.rglob("*.yaml"), *base.rglob("*.yml")]):
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text()
        except OSError:
            continue
        try:
            doc = parse(text)
        except ContractError as exc:
            out.append({"name": path.stem, "file": rel, "doc": None, "text": text, "error": str(exc)})
            continue
        if doc.get("kind") != "DataContract" and not (doc.get("apiVersion") and doc.get("schema")):
            continue  # some other YAML that happens to live there
        out.append({"name": str(doc.get("name") or path.stem), "file": rel, "doc": doc, "text": text, "error": None})
    return out


def discover(project: dict[str, Any]) -> list[dict[str, Any]]:
    return read_folder(Path(project["path"]).resolve())


def find(project: dict[str, Any], name: str) -> dict[str, Any]:
    for c in discover(project):
        if c["name"] == name:
            return c
    raise ContractError(f"No contract named {name}")


def save(project: dict[str, Any], text: str, user: dict[str, Any] | None = None, replace: str | None = None,
         force: bool = False) -> dict[str, Any]:
    """Validate and write a contract. ``replace`` is the name being edited (a rename is allowed)."""
    doc = parse(text)
    problems = validate(doc)
    errors = [p for p in problems if p["level"] == "error"]
    if errors:
        raise ContractError("; ".join(f"{p['path']}: {p['text']}" for p in errors))
    name = str(doc["name"])
    existing = {c["name"]: c for c in discover(project)}
    old = existing.get(replace or name)
    if name != (replace or name) and name in existing:
        raise ContractError(f"A contract named {name} already exists")
    if not old and replace:
        raise ContractError(f"No contract named {replace}")
    if not old and name in existing:
        old = existing[name]
    changes = diff(old["doc"], doc) if old and old["doc"] else None
    if changes and changes["breaking"] and not changes["version_ok"] and old["doc"].get("status") == "active" and not force:
        raise ContractError(
            "This breaks the promise consumers rely on, so it needs a new major version "
            f"({old['doc'].get('version')} to {changes['needed_version']}): " + "; ".join(changes["breaking"][:4]))
    rel = old["file"] if old else f"{FOLDER}/{slug(name)}.yaml"
    files.write(project, rel, text if text.endswith("\n") else text + "\n")
    if old and name != old["name"]:
        store.delete_contract_data(project["id"], old["name"])
    last = store.list_contract_versions(project["id"], name, 1)
    if not last or last[0]["version"] != str(doc["version"]) or last[0]["content"].strip() != text.strip():
        summary = "; ".join((changes["breaking"] + changes["additive"] + changes["changes"])[:6]) if changes else "Created"
        store.add_contract_version(project["id"], name, str(doc["version"]), text, summary or None,
                                   (user or {}).get("username"))
    return {"name": name, "file": rel, "created": old is None, "diff": changes, "problems": problems}


def delete(project: dict[str, Any], name: str) -> None:
    c = find(project, name)
    files.delete(project, c["file"])
    store.delete_contract_data(project["id"], name)


def dump(doc: dict[str, Any]) -> str:
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, default_flow_style=False, width=100)


# ---- generating a contract from what the project already knows ----------------------------------

def _period_unit(period: str | None) -> str:
    return {"minute": "m", "hour": "h", "day": "d"}.get(str(period or "hour"), "h")


def _freshness_from_node(node: dict[str, Any]) -> tuple[Any, str] | None:
    f = node.get("freshness") or {}
    spec = f.get("error_after") or f.get("warn_after") or {}
    if spec.get("count") and spec.get("period"):
        return spec["count"], _period_unit(spec["period"])
    return None


def _sla_for(project: dict[str, Any], uid: str, node: dict[str, Any]) -> tuple[Any, str] | None:
    for s in store.list_slas(project["id"]):
        if s["kind"] in ("model_freshness", "source_freshness") and s.get("max_age_minutes") \
                and (s["target"] == uid or uid.endswith("." + s["target"]) or s["target"] == node.get("name")):
            mins = int(s["max_age_minutes"])
            return (mins // 1440, "d") if mins % 1440 == 0 else (mins // 60, "h") if mins % 60 == 0 else (mins, "m")
    return None


def outside_readers(project: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The dashboards and reports of a project with what they read, once, for asking ``readers`` about many nodes."""
    from . import bi, reportlineage

    try:
        dashboards = bi.resolved(project, project["id"]) if store.list_bi_dashboards(project["id"]) else []
    except Exception:  # noqa: BLE001 - dashboards are an addition; never break contracts
        dashboards = []
    try:
        reports = reportlineage.resolved(project)
    except Exception:  # noqa: BLE001 - and so are reports
        reports = []
    return dashboards, reports


def readers(m: dict[str, Any], uid: str, project: dict[str, Any] | None = None,
            outside: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
    """What reads this node in the dbt project: models, snapshots, exposures, metrics (not tests), and,
    when the project is given, dashboards synced from BI tools and reports."""
    all_nodes = artifacts.all_nodes(m)
    groups = m.get("groups") or {}
    out = []
    for child in (m.get("child_map") or {}).get(uid, []):
        if child.startswith(("test.", "unit_test.")):
            continue
        n = all_nodes.get(child) or (m.get("metrics") or {}).get(child) or (m.get("exposures") or {}).get(child) or {}
        own = governance.ownership(n, groups) if n else {"owner": None, "team": None}
        owner = own["owner"] or ((n.get("owner") or {}).get("name") if isinstance(n.get("owner"), dict) else None)
        out.append({"unique_id": child, "name": n.get("name") or child.split(".")[-1], "type": n.get("resource_type") or child.split(".")[0],
                    "owner": owner, "team": own.get("team")})
    if project is not None:
        from . import bi

        try:
            out += [r for r in bi.readers(project["id"], uid, project, outside[0] if outside else None) if r["name"] not in {o["name"] for o in out}]
        except Exception:  # noqa: BLE001 - dashboards are an addition; never break contracts
            pass
        try:
            from . import reportlineage

            out += reportlineage.readers(project, {uid}, outside[1] if outside else None)
        except Exception:  # noqa: BLE001 - and so are reports
            pass
    return out


def generate(project: dict[str, Any], target_id: str, dir_hint: str | None = None, view_for_dlt: dict[str, Any] | None = None) -> dict[str, Any]:
    """A contract drafted from a model, source, seed or dlt pipeline (``dlt:<pipeline>``)."""
    if target_id.startswith("dlt:"):
        return _generate_dlt(project, target_id[4:], view_for_dlt or project)
    m = artifacts.manifest(project)
    if not m:
        raise ContractError("Build or parse the project first so Eltmo can read its models and sources")
    cat = artifacts.catalog(project)
    node = artifacts.all_nodes(m).get(target_id)
    if not node or node.get("resource_type") not in ("model", "source", "seed", "snapshot"):
        raise ContractError("Pick a model, source, seed or snapshot of the project")
    rtype = node["resource_type"]
    is_source = rtype == "source"
    name = f"{node.get('source_name')}_{node['name']}" if is_source else str(node["name"])
    dirn = dir_hint if dir_hint in DIRECTIONS else ("inbound" if is_source else "outbound")
    own = governance.ownership(node, m.get("groups")) if not is_source else {"owner": None, "team": None, "domain": None}
    if is_source:
        meta = {**((node.get("config") or {}).get("meta") or {}), **(node.get("meta") or {})}
        own = {"owner": meta.get("owner"), "team": meta.get("team"), "domain": meta.get("domain")}
    cert = governance.certification(node) if not is_source else "draft"
    status = {"certified": "active", "deprecated": "deprecated"}.get(cert, "draft")
    profile = (store.latest_profiles(project["id"], (project.get("environment") or {}).get("name") or "Development")
               .get(target_id) or {})
    pcols = {c["name"].lower(): c for c in profile.get("columns") or []}
    props, table_quality = [], []
    for c in with_warehouse_types(project, node, artifacts.node_columns(m, cat, target_id)):
        p: dict[str, Any] = {"name": c["name"]}
        lt = logical_of(c.get("type"))
        if lt:
            p["logicalType"] = lt
        if c.get("type"):
            p["physicalType"] = str(c["type"])
        if c.get("description"):
            p["description"] = c["description"]
        tests = set(c.get("tests") or [])
        pc = pcols.get(c["name"].lower()) or {}
        if "not_null" in tests or (pc and pc.get("null_pct") == 0 and not profile.get("sampled")):
            p["required"] = True
        if "unique" in tests:
            p["unique"] = True
        if c.get("sensitivity"):
            p["classification"] = c["sensitivity"]
        if "accepted_values" in tests:
            values = _accepted_values(m, target_id, c["name"])
            if values:
                p["quality"] = [{"type": "library", "metric": "invalidValues", "mustBe": 0, "unit": "rows",
                                 "arguments": {"validValues": values}}]
        props.append(p)
    rel_name = node.get("alias") or node["name"] if not is_source else (node.get("identifier") or node["name"])
    schema: dict[str, Any] = {"name": rel_name, "physicalName": rel_name,
                              "physicalType": "view" if (node.get("config") or {}).get("materialized") == "view" else "table",
                              "properties": props}
    if node.get("description"):
        schema["description"] = node["description"]
    if (profile.get("row_count") or 0) > 0:
        table_quality.append({"type": "library", "metric": "rowCount", "mustBeGreaterThan": 0})
    if table_quality:
        schema["quality"] = table_quality
    sla = []
    fresh = _freshness_from_node(node) if is_source else None
    fresh = fresh or _sla_for(project, target_id, node)
    if fresh:
        entry: dict[str, Any] = {"property": "freshness", "value": fresh[0], "unit": fresh[1]}
        if is_source and node.get("loaded_at_field"):
            entry["element"] = f"{rel_name}.{node['loaded_at_field']}"
        sla.append(entry)
    version = node.get("version") or node.get("latest_version")
    ver = f"{int(version)}.0.0" if str(version or "").isdigit() else "1.0.0"
    pname = (m.get("metadata") or {}).get("project_name") or "project"
    purpose_text = node.get("description") or f"{'Data received from the upstream source' if is_source else 'The'} {name}"
    doc: dict[str, Any] = {
        "apiVersion": API_VERSION, "kind": "DataContract", "id": f"urn:eltmo:{pname}:{name}", "name": name,
        "version": ver, "status": status,
    }
    if own.get("domain"):
        doc["domain"] = own["domain"]
    doc["description"] = {"purpose": purpose_text}
    if own.get("owner"):
        doc["team"] = [{"username": own["owner"], "role": "owner"}]
    doc["schema"] = [schema]
    if sla:
        doc["slaProperties"] = sla
    doc["support"] = []
    server = {"server": (project.get("environment") or {}).get("name") or "Development",
              "type": (m.get("metadata") or {}).get("adapter_type") or "warehouse"}
    if node.get("database"):
        server["database"] = node["database"]
    if node.get("schema"):
        server["schema"] = node["schema"]
    doc["servers"] = [server]
    props_c = [{"property": "eltmo.direction", "value": dirn}, {"property": "eltmo.target", "value": target_id}]
    if own.get("team"):
        props_c.append({"property": "eltmo.team", "value": own["team"]})
    doc["customProperties"] = props_c
    if not doc["support"]:
        del doc["support"]
    return doc


def warehouse_columns(project: dict[str, Any], node: dict[str, Any]) -> list[dict[str, str]] | None:
    """The columns and types the warehouse has for a node right now; None when it cannot be read or the
    table does not exist there (catalog.json can be missing or older than the last build)."""
    from . import sqlquery

    schema = node.get("schema")
    name = (node.get("identifier") or node.get("name")) if node.get("resource_type") == "source" else (node.get("alias") or node.get("name"))
    if not schema or not name:
        return None
    try:
        cols = sqlquery.columns(project, str(schema), str(name))
    except Exception:  # noqa: BLE001 - no connection: fall back to what dbt documented
        return None
    return cols or None


def with_warehouse_types(project: dict[str, Any], node: dict[str, Any], cols: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fill in column types the catalog lacks from the warehouse, and add columns only the warehouse knows."""
    if all(c.get("type") for c in cols) and cols:
        return cols
    live = warehouse_columns(project, node)
    if not live:
        return cols
    types = {c["name"].lower(): c["type"] for c in live}
    out = [{**c, "type": c.get("type") or types.get(str(c["name"]).lower())} for c in cols]
    known = {str(c["name"]).lower() for c in cols}
    out += [{"name": c["name"], "type": c["type"], "tests": []} for c in live if c["name"].lower() not in known]
    return out


def _accepted_values(m: dict[str, Any], uid: str, column: str) -> list[Any]:
    for n in (m.get("nodes") or {}).values():
        meta = n.get("test_metadata") or {}
        if n.get("resource_type") == "test" and meta.get("name") == "accepted_values" \
                and str(n.get("column_name") or "").lower() == column.lower() and uid in (n.get("depends_on") or {}).get("nodes", []):
            values = (meta.get("kwargs") or {}).get("values")
            if isinstance(values, list):
                return values
    return []


_DLT_TYPES = {"text": "string", "bigint": "integer", "double": "number", "bool": "boolean", "timestamp": "date",
              "date": "date", "time": "date", "decimal": "number", "wei": "integer", "json": "object",
              "complex": "object", "binary": "string"}


def dlt_logical(dtype: Any) -> str | None:
    return _DLT_TYPES.get(str(dtype or "").lower())


def _generate_dlt(project: dict[str, Any], pipeline: str, view: dict[str, Any]) -> dict[str, Any]:
    from . import ingest

    try:
        ingest.get(view, pipeline)
    except Exception as exc:  # noqa: BLE001 - the ingest error says what is wrong
        raise ContractError(str(exc)) from exc
    loaded = ingest.loaded_schema_any(view, pipeline)
    if not loaded["tables"]:
        raise ContractError("Run the pipeline once so Eltmo can read the tables and columns it loads")
    schema = []
    for t in loaded["tables"]:
        props = []
        for c in t["columns"]:
            p: dict[str, Any] = {"name": c["name"]}
            lt = dlt_logical(c.get("type"))
            if lt:
                p["logicalType"] = lt
            if c.get("type"):
                p["physicalType"] = str(c["type"])
            props.append(p)
        entry: dict[str, Any] = {"name": t["name"], "physicalName": t["name"], "physicalType": "table", "properties": props}
        if t.get("description"):
            entry["description"] = t["description"]
        schema.append(entry)
    pname = (view.get("name") or "project")
    server: dict[str, Any] = {"server": "destination", "type": loaded.get("destination") or "warehouse"}
    if loaded.get("dataset"):
        server["schema"] = loaded["dataset"]
    return {
        "apiVersion": API_VERSION, "kind": "DataContract", "id": f"urn:eltmo:{pname}:dlt_{pipeline}",
        "name": f"dlt_{pipeline}", "version": "1.0.0", "status": "draft",
        "description": {"purpose": f"What the dlt pipeline {pipeline} loads into the warehouse"},
        "schema": schema,
        "slaProperties": [{"property": "freshness", "value": 24, "unit": "h"}],
        "servers": [server],
        "customProperties": [{"property": "eltmo.direction", "value": "inbound"},
                             {"property": "eltmo.target", "value": f"dlt:{pipeline}"}],
    }


# ---- comparing two versions of a contract -----------------------------------------------------------

def _rules(doc: dict[str, Any]) -> dict[tuple, tuple[str, Any]]:
    """Quality rules keyed by (table, column, what it measures) with their comparison."""
    out: dict[tuple, tuple[str, Any]] = {}
    for t in tables(doc):
        owners = [(None, t)] + [(p["name"], p) for p in properties(t)]
        for col, holder in owners:
            for rule in holder.get("quality") or []:
                if not isinstance(rule, dict):
                    continue
                op = operator_of(rule)
                if not op:
                    continue
                what = rule.get("metric") or rule.get("name") or (rule.get("query") or "")[:60]
                out[(t.get("name"), col, str(what), str(rule.get("unit") or "rows"))] = op
    return out


def _looser(old: tuple[str, Any], new: tuple[str, Any]) -> bool:
    (oo, ov), (no, nv) = old, new
    try:
        if oo == no and oo in ("mustBeGreaterThan", "mustBeGreaterOrEqualTo"):
            return float(nv) < float(ov)
        if oo == no and oo in ("mustBeLessThan", "mustBeLessOrEqualTo"):
            return float(nv) > float(ov)
    except (TypeError, ValueError):
        pass
    return old != new


def _needed(old: tuple[int, int, int] | None, level: str) -> str:
    if not old:
        return "1.0.0"
    major, minor, patch = old
    return {"major": f"{major + 1}.0.0", "minor": f"{major}.{minor + 1}.0", "patch": f"{major}.{minor}.{patch + 1}"}.get(level, f"{major}.{minor}.{patch}")


def diff(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """What changed between two versions of a contract, and whether the version number is honest.

    Breaking is judged from the consumer's side: a column removed or retyped, a promise loosened (a column
    that may now be null, a rule relaxed, a slower freshness), a dropped rule or SLA, or the contract
    deprecated. Anything else that adds a promise or a column is additive.
    """
    breaking: list[str] = []
    additive: list[str] = []
    other: list[str] = []
    old_t = {str(t.get("name")): t for t in tables(old)}
    new_t = {str(t.get("name")): t for t in tables(new)}
    for tname, ot in old_t.items():
        nt = new_t.get(tname)
        if nt is None:
            breaking.append(f"table {tname} was removed")
            continue
        op = {str(p["name"]).lower(): p for p in properties(ot)}
        np_ = {str(p["name"]).lower(): p for p in properties(nt)}
        for col, p in op.items():
            q = np_.get(col)
            if q is None:
                breaking.append(f"column {tname}.{p['name']} was removed")
                continue
            if p.get("logicalType") and q.get("logicalType") and p["logicalType"] != q["logicalType"] \
                    and not compatible(p["logicalType"], q["logicalType"]):
                breaking.append(f"column {tname}.{p['name']} changed type from {p['logicalType']} to {q['logicalType']}")
            elif p.get("logicalType") != q.get("logicalType"):
                other.append(f"column {tname}.{p['name']} type {p.get('logicalType')} to {q.get('logicalType')}")
            for flag in ("required", "unique", "primaryKey"):
                if p.get(flag) and not q.get(flag):
                    breaking.append(f"column {tname}.{p['name']} is no longer {flag.replace('primaryKey', 'a primary key')}")
                elif q.get(flag) and not p.get(flag):
                    additive.append(f"column {tname}.{p['name']} is now {flag.replace('primaryKey', 'a primary key')}")
            if p.get("classification") != q.get("classification"):
                other.append(f"column {tname}.{p['name']} classification {p.get('classification')} to {q.get('classification')}")
            if (p.get("description") or "") != (q.get("description") or ""):
                other.append(f"column {tname}.{p['name']} description changed")
        for col, q in np_.items():
            if col not in op:
                additive.append(f"column {tname}.{q['name']} was added")
    for tname in new_t:
        if tname not in old_t:
            additive.append(f"table {tname} was added")
    o_rules, n_rules = _rules(old), _rules(new)
    for key, rule in o_rules.items():
        label = f"rule {key[2]}" + (f" on {key[1]}" if key[1] else "")
        if key not in n_rules:
            breaking.append(f"{label} was removed")
        elif n_rules[key] != rule:
            (breaking if _looser(rule, n_rules[key]) else additive).append(f"{label} changed from {rule[0]} {rule[1]} to {n_rules[key][0]} {n_rules[key][1]}")
    for key in n_rules:
        if key not in o_rules:
            additive.append(f"rule {key[2]}" + (f" on {key[1]}" if key[1] else "") + " was added")
    o_sla = {s.get("property"): s for s in old.get("slaProperties") or [] if isinstance(s, dict)}
    n_sla = {s.get("property"): s for s in new.get("slaProperties") or [] if isinstance(s, dict)}
    for prop, s in o_sla.items():
        if prop not in n_sla:
            breaking.append(f"the {prop} SLA was removed")
            continue
        a, b = sla_minutes(s), sla_minutes(n_sla[prop])
        if a is not None and b is not None and a != b:
            (breaking if b > a else additive).append(f"{prop} SLA changed from {s.get('value')}{s.get('unit') or ''} to {n_sla[prop].get('value')}{n_sla[prop].get('unit') or ''}")
        elif a is None and s.get("value") != n_sla[prop].get("value"):
            other.append(f"{prop} changed")
    for prop in n_sla:
        if prop not in o_sla:
            additive.append(f"a {prop} SLA was added")
    if old.get("status") != new.get("status"):
        if new.get("status") in ("deprecated", "retired") and old.get("status") not in ("deprecated", "retired"):
            breaking.append(f"the contract is now {new.get('status')}")
        else:
            other.append(f"status {old.get('status')} to {new.get('status')}")
    if owner_of(old) != owner_of(new):
        other.append(f"owner {owner_of(old)} to {owner_of(new)}")
    if (purpose(old) or "") != (purpose(new) or ""):
        other.append("purpose changed")
    level = "major" if breaking else "minor" if additive else "patch" if other else "none"
    ov, nv = version_tuple(old.get("version")), version_tuple(new.get("version"))
    if level == "none":
        ok = True
    elif not ov or not nv:
        ok = bool(nv)
    elif level == "major":
        ok = nv[0] > ov[0]
    elif level == "minor":
        ok = nv[:2] > ov[:2]
    else:
        ok = nv > ov
    return {"breaking": breaking, "additive": additive, "changes": other, "required_bump": level, "version_ok": ok,
            "old_version": old.get("version"), "new_version": new.get("version"),
            "needed_version": _needed(ov, level)}


# ---- the datacontract CLI (optional) ---------------------------------------------------------------------

def cli_path() -> str | None:
    return shutil.which("datacontract")


def cli(project: dict[str, Any], name: str, args: list[str]) -> str:
    exe = cli_path()
    if not exe:
        raise ContractError("The datacontract CLI is not installed on this server. Install it with "
                            "'pip install datacontract-cli' to lint and export contracts.")
    c = find(project, name)
    path = Path(project["path"]).resolve() / c["file"]
    try:
        res = subprocess.run([exe, *args, str(path)], capture_output=True, text=True, timeout=90, cwd=str(path.parent))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ContractError(f"datacontract failed: {exc}") from exc
    if res.returncode != 0:
        raise ContractError((res.stderr or res.stdout or "datacontract failed").strip()[-1500:])
    return res.stdout


def lint(project: dict[str, Any], name: str) -> str:
    return cli(project, name, ["lint"])


def export(project: dict[str, Any], name: str, fmt: str) -> str:
    if fmt not in EXPORT_FORMATS:
        raise ContractError(f"Format is one of {', '.join(EXPORT_FORMATS)}")
    exe = cli_path()
    if not exe:
        raise ContractError("The datacontract CLI is not installed on this server. Install it with "
                            "'pip install datacontract-cli' to export contracts.")
    c = find(project, name)
    path = Path(project["path"]).resolve() / c["file"]
    try:
        res = subprocess.run([exe, "export", "--format", fmt, str(path)], capture_output=True, text=True, timeout=90,
                             cwd=str(path.parent))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ContractError(f"datacontract failed: {exc}") from exc
    if res.returncode != 0:
        raise ContractError((res.stderr or res.stdout or "datacontract failed").strip()[-1500:])
    return res.stdout
