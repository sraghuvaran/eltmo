"""Business glossary: what the business means by each term, and where it lives in the project.

A term has a definition, synonyms, an owner, a domain and a status (draft, approved, deprecated).
It links to models, columns (model + column), sources and metrics, and to other terms (part of, calculated from,
replaced by, related). Developers write and edit
draft terms; a project admin approves them. Editing an approved term's definition sends it back
to draft. Linked terms show on the catalog page of each model.

The glossary can be exported to and imported from YAML (glossary.yml), to keep it in git.
"""
from __future__ import annotations

import re
from typing import Any

import yaml

from . import artifacts, store

STATUSES = ("draft", "approved", "deprecated")
LINK_TYPES = ("model", "column", "source", "metric", "seed", "snapshot", "semantic_model")


# how one term belongs to another, and how that reads from the other side
RELATIONS = {"part_of": "includes", "calculated_from": "used to calculate", "replaced_by": "replaces", "related": "related"}


class GlossaryError(ValueError):
    pass


def _snake(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _links(project: dict[str, Any] | None, raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    m = artifacts.manifest(project) if project else None
    known = artifacts.all_nodes(m) if m else {}
    out, seen = [], set()
    for link in raw or []:
        uid = str(link.get("unique_id") or "").strip()
        column = str(link.get("column") or "").strip().lower() or None
        if not uid:
            continue
        if known and uid not in known:
            raise GlossaryError(f"{uid} is not in the project")
        if column and known:
            cols = {c["name"].lower() for c in artifacts.node_columns(m, None, uid)}  # type: ignore[arg-type]
            if cols and column not in cols:
                raise GlossaryError(f"{uid.split('.')[-1]} has no column {column!r}")
        key = (uid, column)
        if key not in seen:
            seen.add(key)
            out.append({"unique_id": uid, "column": column})
    return out


def _related(pid: int | None, raw: list[dict[str, Any]], own_id: int | None) -> list[dict[str, Any]]:
    """Relations to other terms of the project, by id (or by name, as in the YAML file)."""
    if not raw:
        return []
    terms = store.list_terms(pid) if pid else []
    by_id, by_name = {t["id"]: t for t in terms}, {t["name"].lower(): t for t in terms}
    out, seen = [], set()
    for r in raw:
        if r.get("mine") is False:  # stored with the other term, and only shown with this one
            continue
        kind = str(r.get("kind") or "related")
        if kind not in RELATIONS:
            raise GlossaryError(f"A relation is one of {', '.join(RELATIONS)}")
        other = by_id.get(r["id"]) if r.get("id") else by_name.get(str(r.get("term") or "").strip().lower())
        if not other:
            if r.get("id"):
                continue  # deleted while this form was open
            raise GlossaryError(f"The glossary has no term {r.get('term')!r}")
        if other["id"] == own_id:
            raise GlossaryError("A term cannot be related to itself")
        if other["id"] in seen:
            raise GlossaryError(f"{other['name']} is listed twice")
        seen.add(other["id"])
        if kind != "related" and own_id:
            todo, been = [other["id"]], set()
            while todo:
                at = todo.pop()
                if at == own_id:
                    raise GlossaryError(f"{other['name']} already leads back to this term, so this would go in a circle")
                if at not in been:
                    been.add(at)
                    todo += [x["id"] for x in (by_id.get(at) or {}).get("related", []) if x["kind"] == kind]
        out.append({"id": other["id"], "kind": kind})
    return out


def relations(terms: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    """Every term with the ones it belongs with, read from both sides: Net revenue is part of Revenue, Revenue includes
    Net revenue."""
    by_id = {t["id"]: t for t in terms}
    out: dict[int, list[dict[str, Any]]] = {t["id"]: [] for t in terms}
    for t in terms:
        for r in t.get("related") or []:
            other = by_id.get(r["id"])
            if not other:
                continue
            for owner, seen_from, how, mine in ((t, other, r["kind"], True), (other, t, RELATIONS[r["kind"]], False)):
                out[owner["id"]].append({"id": seen_from["id"], "name": seen_from["name"], "how": how.replace("_", " "),
                                         "kind": r["kind"], "mine": mine, "status": seen_from["status"]})
    for tid, found in out.items():  # two terms that name each other as related show it once
        found.sort(key=lambda x: (not x["mine"], x["how"], x["name"].lower()))
        out[tid] = [x for i, x in enumerate(found) if not any((y["id"], y["how"]) == (x["id"], x["how"]) for y in found[:i])]
    return out


def validate(project: dict[str, Any] | None, fields: dict[str, Any], old: dict[str, Any] | None) -> dict[str, Any]:
    name = str(fields.get("name") or "").strip()
    if not name or len(name) > 120:
        raise GlossaryError("Give the term a name (up to 120 characters)")
    pid = (project or {}).get("id") or (old or {}).get("project_id")
    clash = next((t for t in store.list_terms(pid) if t["name"].lower() == name.lower()
                  and t["id"] != (old or {}).get("id")), None) if pid else None
    if clash:
        raise GlossaryError(f"The glossary already has {clash['name']!r}")
    synonyms = fields.get("synonyms") or []
    if isinstance(synonyms, str):
        synonyms = synonyms.split(",")
    out = {
        "name": name,
        "definition": str(fields.get("definition") or "").strip(),
        "synonyms": sorted({s.strip() for s in synonyms if str(s).strip()}),
        "owner": str(fields.get("owner") or "").strip() or None,
        "domain": str(fields.get("domain") or "").strip() or None,
        "links": _links(project, fields.get("links") or []),
    }
    if fields.get("related") is not None:
        out["related"] = _related(pid, fields["related"], (old or {}).get("id"))
    if not out["definition"]:
        raise GlossaryError("Write a definition")
    return out


def suggest_links(project: dict[str, Any], term: dict[str, Any]) -> list[dict[str, Any]]:
    """Models, columns and metrics whose name matches the term or a synonym (e.g. 'Net revenue' → net_revenue)."""
    m = artifacts.manifest(project)
    if not m:
        return []
    words = {_snake(w) for w in [term["name"], *term.get("synonyms", [])] if _snake(w)}
    have = {(link["unique_id"], link.get("column")) for link in term.get("links", [])}
    out = []
    for uid, n in artifacts.all_nodes(m).items():
        rtype = n.get("resource_type")
        if rtype not in LINK_TYPES:
            continue
        if _snake(n.get("name") or "") in words or _snake(n.get("label") or "") in words:
            if (uid, None) not in have:
                out.append({"unique_id": uid, "column": None, "name": n.get("name"), "resource_type": rtype})
        if rtype in ("model", "source", "seed", "snapshot"):
            for col in (n.get("columns") or {}):
                if _snake(col) in words and (uid, col.lower()) not in have:
                    out.append({"unique_id": uid, "column": col.lower(), "name": n.get("name"), "resource_type": rtype})
    return out[:50]


def describe(project: dict[str, Any] | None, term: dict[str, Any], belongs: dict[int, list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    if belongs is None:
        belongs = relations(store.list_terms(term["project_id"]))
    m = artifacts.manifest(project) if project else None
    nodes = artifacts.all_nodes(m) if m else {}
    links = []
    for link in term["links"]:
        n = nodes.get(link["unique_id"]) or {}
        links.append({**link, "name": n.get("name") or link["unique_id"].split(".")[-1],
                      "resource_type": n.get("resource_type") or link["unique_id"].split(".")[0],
                      "missing": bool(nodes) and link["unique_id"] not in nodes})
    return {**term, "links": links, "related": belongs.get(term["id"], [])}


def for_nodes(project_id: int, uids: set[str]) -> list[dict[str, Any]]:
    """Terms linked to any of these models, metrics or their columns, with the terms they belong with."""
    terms = store.list_terms(project_id)
    belongs = relations(terms)
    out = []
    for t in terms:
        on = [link for link in t["links"] if link["unique_id"] in uids]
        if on:
            out.append({**{k: t[k] for k in ("id", "name", "definition", "status", "owner")}, "related": belongs[t["id"]],
                        "on": [{**link, "name": link["unique_id"].split(".")[-1]} for link in on]})
    return out


def for_fields(project: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """The terms behind the metrics and fields of Explore: metric or dimension name -> its terms. A field gets the
    terms of the column it reads; a metric its own."""
    m = artifacts.manifest(project)
    terms = [t for t in store.list_terms(project["id"]) if t["status"] != "deprecated" and t["links"]] if m else []
    if not terms:
        return {}
    belongs = relations(store.list_terms(project["id"]))
    on: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    for t in terms:
        short = {"id": t["id"], "name": t["name"], "definition": t["definition"], "status": t["status"], "related": belongs[t["id"]]}
        for link in t["links"]:
            on.setdefault((link["unique_id"], link.get("column")), []).append(short)
    out: dict[str, list[dict[str, Any]]] = {}

    def add(name: str, found: list[dict[str, Any]]) -> None:
        have = out.setdefault(name, [])
        have += [f for f in found if all(f["id"] != h["id"] for h in have)]

    for uid, metric in (m.get("metrics") or {}).items():  # type: ignore[union-attr]
        if (uid, None) in on:
            add(metric["name"], on[(uid, None)])
    for sm in (m.get("semantic_models") or {}).values():  # type: ignore[union-attr]
        model = next((d for d in (sm.get("depends_on") or {}).get("nodes") or [] if not d.startswith("macro.")), None)
        entity = sm.get("primary_entity") or next((e["name"] for e in sm.get("entities") or [] if str(e.get("type")).split(".")[-1].lower() == "primary"), None)
        for d in sm.get("dimensions") or []:
            hit = on.get((model or "", str(d.get("expr") or d["name"]).lower()))
            if hit:
                add(f"{entity}__{d['name']}" if entity else d["name"], hit)
    return out


def for_node(project_id: int, unique_id: str) -> list[dict[str, Any]]:
    """Terms linked to a node or one of its columns, for its catalog page."""
    out = []
    for t in store.list_terms(project_id):
        cols = [link["column"] for link in t["links"] if link["unique_id"] == unique_id]
        if cols:
            out.append({"id": t["id"], "name": t["name"], "definition": t["definition"], "status": t["status"],
                        "columns": sorted(c for c in cols if c)})
    return out


# ---- YAML import and export ----------------------------------------------------------------------

def export_yaml(project_id: int) -> str:
    terms = []
    everyone = store.list_terms(project_id)
    names = {t["id"]: t["name"] for t in everyone}
    for t in everyone:
        entry: dict[str, Any] = {"name": t["name"], "definition": t["definition"], "status": t["status"]}
        for k in ("owner", "domain"):
            if t.get(k):
                entry[k] = t[k]
        if t["synonyms"]:
            entry["synonyms"] = t["synonyms"]
        if t["links"]:
            entry["links"] = [{k: v for k, v in link.items() if v} for link in t["links"]]
        related = [{"term": names[r["id"]], "kind": r["kind"]} for r in t["related"] if r["id"] in names]
        if related:
            entry["related"] = related
        terms.append(entry)
    return yaml.safe_dump({"glossary": terms}, sort_keys=False, allow_unicode=True, width=100)


def import_yaml(project: dict[str, Any], text: str, by: str | None, can_approve: bool) -> dict[str, int]:
    try:
        doc = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise GlossaryError(f"Not valid YAML: {exc}") from exc
    items = doc.get("glossary") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        raise GlossaryError("Expected a top-level 'glossary:' list of terms")
    existing = {t["name"].lower(): t for t in store.list_terms(project["id"])}
    known = {*existing, *(str(r.get("name") or "").strip().lower() for r in items if isinstance(r, dict))}
    for raw in items:
        for r in (raw.get("related") if isinstance(raw, dict) else None) or []:
            if not isinstance(r, dict) or str(r.get("term") or "").strip().lower() not in known:
                raise GlossaryError(f"{raw.get('name')} is related to {r.get('term') if isinstance(r, dict) else r!r}, which is not a term")
    created = updated = 0
    later: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []  # relations, once every term exists
    for raw in items:
        if not isinstance(raw, dict):
            raise GlossaryError("Each glossary entry must be a mapping with name and definition")
        old = existing.get(str(raw.get("name") or "").strip().lower())
        fields = validate(project, {k: v for k, v in raw.items() if k != "related"}, old)
        status = raw.get("status") if raw.get("status") in STATUSES else "draft"
        if status == "approved" and not can_approve:
            status = "draft"
        fields["status"] = status
        fields["approved_by"] = by if status == "approved" else None
        saved = store.save_term(project["id"], old["id"] if old else None, fields, by)
        if raw.get("related") is not None:
            later.append((saved, raw["related"]))
        if old:
            updated += 1
        else:
            created += 1
    for term, wanted in later:
        store.save_term(project["id"], term["id"], {"related": _related(project["id"], wanted, term["id"])}, by)
    return {"created": created, "updated": updated}
