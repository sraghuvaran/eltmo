"""Data products: a named group of models that a team publishes together.

A data product is a YAML file in the repository (``products/<name>.yml``), so it is reviewed and versioned
like code. It names the domain, the owner and team, the models that make it up, an optional data contract,
and quality targets. Eltmo reads everything else (who reads it, how much it is queried, whether its
models are certified and tested, whether the contract holds) from what it already knows.

```yaml
kind: DataProduct
name: customer_360
title: Customer 360
description: One row per customer with orders and lifetime value.   # markdown
audience: Marketing and customer success
questions:                # what it answers
  - Which customers buy most?
limits: Guest checkouts are not included.   # markdown: what to know before using it
domain: customer
owner: ana@example.com
team: growth-analytics
status: active            # draft | active | deprecated
models: [dim_customers, fct_orders]
contract: customer_360    # optional: the name of a data contract
targets: {}               # quality targets, kept as written; the quality targets feature fills this in
links:
  - {title: Runbook, url: https://example.com/runbook}
```
"""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import yaml

from . import artifacts, files, governance, store, stewardship, usage

FOLDER = "products"
STATUSES = ("draft", "active", "deprecated")
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
KINDS = ("model", "seed", "snapshot")


class ProductError(ValueError):
    pass


def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._") or "product"


def parse(text: str) -> dict[str, Any]:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProductError(f"That is not valid YAML: {exc}") from exc
    if not isinstance(doc, dict):
        raise ProductError("A data product is a YAML mapping with a name and models")
    return doc


def _names(value: Any) -> list[str]:
    return [str(v).strip() for v in (value if isinstance(value, list) else []) if str(v).strip()]


def clean(fields: dict[str, Any]) -> dict[str, Any]:
    """The fields of a product in a stable order, dropping what is empty."""
    doc: dict[str, Any] = {"kind": "DataProduct", "name": str(fields.get("name") or "").strip()}
    for key in ("title", "description", "audience", "limits", "domain", "owner", "team"):
        if str(fields.get(key) or "").strip():
            doc[key] = str(fields[key]).strip()
    if _names(fields.get("questions")):
        doc["questions"] = _names(fields["questions"])
    doc["status"] = str(fields.get("status") or "draft").strip().lower()
    doc["models"] = _names(fields.get("models"))
    if str(fields.get("contract") or "").strip():
        doc["contract"] = str(fields["contract"]).strip()
    if isinstance(fields.get("targets"), dict) and fields["targets"]:
        doc["targets"] = fields["targets"]
    links = [{"title": str(link.get("title") or link["url"]).strip(), "url": str(link["url"]).strip()}
             for link in (fields.get("links") or []) if isinstance(link, dict) and str(link.get("url") or "").strip()]
    if links:
        doc["links"] = links
    return doc


def validate(doc: dict[str, Any]) -> list[str]:
    errors = []
    name = str(doc.get("name") or "")
    if not NAME_OK.match(name):
        errors.append("The name is letters, digits, dots, dashes and underscores, up to 80 characters")
    if doc.get("status") not in STATUSES:
        errors.append("The status is draft, active or deprecated")
    if not doc.get("models"):
        errors.append("A data product needs at least one model")
    if any(not re.match(r"https?://", link["url"], re.I) for link in doc.get("links") or [] if isinstance(link, dict)):
        errors.append("A link starts with https:// or http://")
    return errors


def folder(project: dict[str, Any]) -> Path:
    return Path(project["path"]).resolve() / FOLDER


def read_all(project: dict[str, Any], raw: bool = False) -> list[dict[str, Any]]:
    """Every product file: ``{name, file, doc, error}``. Status and contacts set by a steward in the app are laid over
    the YAML unless ``raw``."""
    base = folder(project)
    out: list[dict[str, Any]] = []
    if not base.is_dir():
        return out
    root = Path(project["path"]).resolve()
    for path in sorted([*base.rglob("*.yml"), *base.rglob("*.yaml")]):
        rel = path.relative_to(root).as_posix()
        try:
            doc = parse(path.read_text())
        except (OSError, ProductError) as exc:
            out.append({"name": path.stem, "file": rel, "doc": None, "error": str(exc)})
            continue
        if doc.get("kind") != "DataProduct":
            continue
        name = str(doc.get("name") or path.stem)
        if not raw:
            doc = stewardship.overlay_product(project["id"], name, doc)
        out.append({"name": name, "file": rel, "doc": doc, "error": None})
    return out


def find(project: dict[str, Any], name: str) -> dict[str, Any]:
    for p in read_all(project):
        if p["name"] == name:
            return p
    raise ProductError(f"No data product named {name}")


def save(project: dict[str, Any], fields: dict[str, Any], replace: str | None = None) -> dict[str, Any]:
    doc = clean(fields)
    errors = validate(doc)
    if errors:
        raise ProductError("; ".join(errors))
    existing = {p["name"]: p for p in read_all(project)}
    old = existing.get(replace) if replace else None
    if replace and not old:
        raise ProductError(f"No data product named {replace}")
    if doc["name"] in existing and doc["name"] != replace:
        raise ProductError(f"A data product named {doc['name']} already exists")
    rel = old["file"] if old else f"{FOLDER}/{slug(doc['name'])}.yml"
    files.write(project, rel, yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=100))
    return {"name": doc["name"], "file": rel, "created": old is None, "problems": problems(project, doc)}


def delete(project: dict[str, Any], name: str) -> None:
    files.delete(project, find(project, name)["file"])


# ---- resolving and describing ------------------------------------------------------------------

def _catalog(m: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """name -> unique_id and unique_id -> unique_id for the project's own models, seeds and snapshots."""
    root = (m.get("metadata") or {}).get("project_name")
    by_name: dict[str, str] = {}
    for uid, n in (m.get("nodes") or {}).items():
        if n.get("resource_type") in KINDS and n.get("package_name") == root:
            by_name.setdefault(str(n["name"]), uid)
    return by_name, {u: u for u in by_name.values()}


def resolve(m: dict[str, Any], refs: list[str]) -> tuple[list[str], list[str]]:
    by_name, by_uid = _catalog(m)
    found, missing = [], []
    for r in refs:
        uid = by_uid.get(r) or by_name.get(r)
        (found if uid else missing).append(uid or r)
    return list(dict.fromkeys(found)), missing


def problems(project: dict[str, Any], doc: dict[str, Any]) -> list[str]:
    """Things worth fixing that do not stop the file being saved."""
    out = []
    m = artifacts.manifest(project)
    if m:
        _, missing = resolve(m, _names(doc.get("models")))
        out += [f"{r} is not a model, seed or snapshot in this project" for r in missing]
    cname = doc.get("contract")
    if cname:
        from . import contracts

        if cname not in {c["name"] for c in contracts.discover(project)}:
            out.append(f"There is no data contract named {cname}")
    return out


def overview(project: dict[str, Any]) -> dict[str, Any]:
    items = read_all(project)
    m = artifacts.manifest(project)
    ctx = _Context(project, m) if m else None
    rows = [describe(project, p, ctx) for p in items]
    owned = {uid for r in rows for uid in r["member_ids"]}
    return {"environment": usage._env(project), "products": rows, "has_manifest": bool(m),
            "counts": {"products": len(rows), "active": sum(1 for r in rows if r["status"] == "active"),
                       "models_in_products": len(owned)},
            "domains": sorted({r["domain"] for r in rows if r["domain"]})}


class _Context:
    """What describing several products shares: the manifest, usage, contract checks and test counts."""

    def __init__(self, project: dict[str, Any], m: dict[str, Any]) -> None:
        from . import contract_checks

        self.m = m
        self.use = usage.totals(project, 30)
        self.tests = governance._test_count(m)
        self.groups = m.get("groups") or {}
        self.contracts: dict[str, dict[str, Any]] = {}
        try:
            self.contracts = {c["name"]: c for c in contract_checks.overview(project)["contracts"]}
        except Exception:  # noqa: BLE001 - the contract page being unavailable must not hide products
            pass
        self.consumers: dict[str, list[str]] = {}
        for c in store.list_consumers(project["id"]):
            self.consumers.setdefault(c["contract"], []).append(c["consumer"])


def describe(project: dict[str, Any], item: dict[str, Any], ctx: "_Context | None") -> dict[str, Any]:
    doc = item["doc"] or {}
    head = {"name": item["name"], "file": item["file"], "error": item["error"], "title": doc.get("title") or item["name"],
            "description": doc.get("description"), "audience": doc.get("audience"), "limits": doc.get("limits"),
            "questions": _names(doc.get("questions")), "domain": doc.get("domain"), "owner": doc.get("owner"),
            "team": doc.get("team"), "steward": doc.get("steward"), "status": doc.get("status") or "draft", "contract_name": doc.get("contract"),
            "targets": doc.get("targets") or {}, "links": doc.get("links") or [], "model_refs": _names(doc.get("models"))}
    if not ctx or not doc:
        return {**head, "members": [], "member_ids": [], "missing": head["model_refs"], "contract": None, "readers": [],
                "usage": {"queries": 0, "users": []}, "checklist": [], "ready": False}
    ids, missing = resolve(ctx.m, head["model_refs"])
    nodes = artifacts.all_nodes(ctx.m)
    members = []
    for uid in ids:
        n = nodes[uid]
        cert = governance.certification(n)
        members.append({"unique_id": uid, "name": n["name"], "type": n["resource_type"], "certification": cert,
                        "description": n.get("description") or "",
                        "owner": governance.ownership(n, ctx.groups).get("owner"), "tests": ctx.tests.get(uid, 0),
                        "documented": bool((n.get("description") or "").strip()),
                        "access": n.get("access") or (n.get("config") or {}).get("access"),
                        "deprecated": cert == "deprecated"})
    inside = set(ids)
    readers: dict[str, dict[str, Any]] = {}
    for uid in ids:
        for c in (ctx.m.get("child_map") or {}).get(uid, []):
            if c in inside or c.startswith(("test.", "unit_test.", "semantic_model.")):  # checks and setup, not readers
                continue
            n = nodes.get(c) or {}
            readers[c] = {"unique_id": c, "name": n.get("name") or c.split(".")[-1],
                          "type": n.get("resource_type") or c.split(".")[0], "via": nodes[uid]["name"]}
    for r in _bi_readers(project, inside):
        readers.setdefault(r["unique_id"], r)
    try:
        from . import reportlineage

        for r in reportlineage.readers(project, inside):
            readers.setdefault(r["unique_id"], r)
    except Exception:  # noqa: BLE001 - reports are an addition
        pass
    cname = head["contract_name"]
    contract = None
    if cname:
        c = ctx.contracts.get(cname)
        contract = {"name": cname, "found": bool(c), "status": c["status"] if c else None,
                    "version": c["version"] if c else None, "health": ((c or {}).get("check") or {}).get("status"),
                    "consumers": ctx.consumers.get(cname, [])}
    queries = sum(ctx.use.get(u, {}).get("queries", 0) for u in ids)
    users = sorted({x for u in ids for x in ctx.use.get(u, {}).get("users", set())})
    checklist = [
        {"key": "owner", "label": "Has an owner", "ok": bool(head["owner"] or head["team"])},
        {"key": "description", "label": "Has a description", "ok": bool(head["description"])},
        {"key": "models", "label": "Every model exists", "ok": not missing},
        {"key": "documented", "label": "Every model is documented", "ok": bool(members) and all(x["documented"] for x in members)},
        {"key": "tested", "label": "Every model has a test", "ok": bool(members) and all(x["tests"] for x in members)},
        {"key": "certified", "label": "Every model is certified", "ok": bool(members) and all(x["certification"] == "certified" for x in members)},
        {"key": "contract", "label": "Has an active data contract", "ok": bool(contract and contract["status"] == "active")},
    ]
    return {**head, "members": members, "member_ids": ids, "missing": missing, "contract": contract,
            "readers": sorted(readers.values(), key=lambda r: r["name"]),
            "usage": {"queries": queries, "users": users, "days": 30},
            "checklist": checklist, "ready": all(c["ok"] for c in checklist)}


def _bi_readers(project: dict[str, Any], inside: set[str]) -> list[dict[str, Any]]:
    try:
        from . import bi

        out = {}
        for d in bi.resolved(project, project["id"]):
            hit = [u for u in d["upstream"] if u["unique_id"] in inside]
            if hit:
                out[bi.node_id(d)] = {"unique_id": bi.node_id(d), "name": d["name"], "type": "bi_dashboard",
                                      "via": hit[0].get("name"), "url": d.get("url")}
        return list(out.values())
    except Exception:  # noqa: BLE001
        return []


def detail(project: dict[str, Any], name: str, status: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """One product with everything its page shows. `status` is the latest build of each model, for how fresh they are."""
    from . import entity_health, glossary, productjoins

    item = find(project, name)
    m = artifacts.manifest(project)
    out = describe(project, item, _Context(project, m) if m else None)
    out["yaml"] = files.read(project, item["file"])
    out["metrics"] = metrics_of(m, set(out["member_ids"])) if m else []
    out["terms"] = glossary.for_nodes(project["id"], set(out["member_ids"]) | {x["unique_id"] for x in out["metrics"]})
    out["connections"] = productjoins.of(project, m, out["member_ids"]) if m else None
    health = entity_health.compute(project, status)["entities"] if m and status is not None else {}
    for x in out["members"]:
        found = health.get(x["unique_id"])
        built = (status or {}).get(x["unique_id"]) or {}
        x["built_at"] = built.get("started_at")
        x["health"] = {k: found.get(k) for k in ("status", "reason", "upstream_only")} if found else None
    return out


# ---- its numbers -------------------------------------------------------------------------------

def _behind(m: dict[str, Any], uid: str) -> set[str]:
    """The models that a metric or semantic model is worked out from, through the metrics in between."""
    out, seen, todo = set(), set(), [uid]
    while todo:
        at = todo.pop()
        if at in seen:
            continue
        seen.add(at)
        node = (m.get("metrics") or {}).get(at) or (m.get("semantic_models") or {}).get(at)
        if node:
            todo += (node.get("depends_on") or {}).get("nodes", [])
        else:
            out.add(at)
    return out


AGGREGATIONS = {"sum": "Sum of {}", "average": "Average of {}", "avg": "Average of {}", "min": "Lowest {}", "max": "Highest {}", "median": "Median of {}",
                "count": "Count of {}", "count_distinct": "Number of different {}", "sum_boolean": "Number of rows where {} is true"}


def _worked_out(m: dict[str, Any], metric: dict[str, Any]) -> str:
    """How a metric is calculated, in a few words, for those who wrote no description. Empty when it takes more to say."""
    params = metric.get("type_params") or {}
    named = {x["name"]: x.get("label") or x["name"].replace("_", " ") for x in (m.get("metrics") or {}).values()}
    ref = lambda key: (params.get(key) or {}).get("name") if isinstance(params.get(key), dict) else params.get(key)  # noqa: E731
    kind = str(getattr(metric.get("type"), "value", metric.get("type")))
    if kind == "ratio" and ref("numerator") and ref("denominator"):
        return f"{named.get(ref('numerator'), ref('numerator'))} divided by {named.get(ref('denominator'), ref('denominator'))}"
    if kind not in ("simple", "cumulative"):
        return ""
    for s in (m.get("semantic_models") or {}).values():
        for x in s.get("measures") or []:
            shape = AGGREGATIONS.get(str(getattr(x.get("agg"), "value", x.get("agg"))))
            if x.get("name") == ref("measure") and shape:
                only = ", with a filter" if metric.get("filter") else ""
                return shape.format(x.get("expr") or x["name"]) + (", added up over time" if kind == "cumulative" else "") + only
    return ""


def metrics_of(m: dict[str, Any], inside: set[str]) -> list[dict[str, str]]:
    """The dbt metrics that are worked out from the product's own models alone."""
    out = []
    for uid, metric in (m.get("metrics") or {}).items():
        behind = _behind(m, uid)
        if behind and behind <= inside and not (metric.get("type_params") or {}).get("is_private"):
            out.append({"unique_id": uid, "name": metric["name"], "label": metric.get("label") or metric["name"].replace("_", " ").capitalize(),
                        "description": metric.get("description") or "", "how": _worked_out(m, metric)})
    return sorted(out, key=lambda x: x["label"].lower())


def narrow(m: dict[str, Any], layer: Any, inside: set[str]) -> Any:
    """The project's metrics and fields with only those of these models left."""
    homes = {s["name"]: _behind(m, uid) for uid, s in (m.get("semantic_models") or {}).items()}
    dims = {name: d for name, d in layer.dimensions.items() if d["models"] and all(homes.get(h) and homes[h] <= inside for h in d["models"])}
    names = {x["name"].lower() for x in metrics_of(m, inside)}
    out = copy.copy(layer)
    out.dimensions = dims
    out.metrics = {name: {**x, "dimensions": [d for d in x["dimensions"] if d.lower() in dims]} for name, x in layer.metrics.items() if name in names}
    return out


def read_outside(m: dict[str, Any], sql: str, dialect: str | None, inside: set[str]) -> list[str]:
    """Models with metrics or fields that a query reads although they are not in the product: a metric can filter on, or
    be joined through, another model. The calendar that MetricFlow reads for dates does not count."""
    known = {u for uid in m.get("semantic_models") or {} for u in _behind(m, uid)}
    nodes = artifacts.all_nodes(m)
    return sorted(nodes[u]["name"] for u in usage.map_tables(m, usage.tables_in(sql, dialect)) & known - inside if u in nodes)


def for_node(project: dict[str, Any], uid: str) -> list[dict[str, Any]]:
    """The products a model belongs to, for the Catalog page."""
    m = artifacts.manifest(project)
    if not m:
        return []
    out = []
    for p in read_all(project):
        if p["doc"] and uid in resolve(m, _names(p["doc"].get("models")))[0]:
            out.append({"name": p["name"], "title": p["doc"].get("title") or p["name"],
                        "status": p["doc"].get("status") or "draft", "domain": p["doc"].get("domain")})
    return out
