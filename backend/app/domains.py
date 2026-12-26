"""A business domain on one page: its products, models, terms, contracts and people, what is wrong in it, and the
domains it reads from and feeds.

A domain is only a name that models, sources, data products, terms and contracts carry; there is nothing to set up.
Names that differ only in case are the same domain.
"""
from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from . import artifacts, contract_checks, entity_health, governance, products, stewardship, store

log = logging.getLogger("eltmo.domains")


def _read(project: dict[str, Any], status: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Lower-case name -> everything that carries it."""
    m = artifacts.manifest(project) or {}
    found: dict[str, dict[str, Any]] = {}

    def of(name: Any) -> dict[str, Any] | None:
        text = str(name or "").strip()
        if not text:
            return None
        d = found.setdefault(text.lower(), {"names": Counter(), "models": [], "sources": [], "products": [], "terms": [], "contracts": []})
        d["names"][text] += 1
        return d

    home: dict[str, str] = {}  # model or source -> its domain
    for r in governance.overview(project).get("models") or []:
        if d := of(r["domain"]):
            d["models"].append(r)
            home[r["unique_id"]] = str(r["domain"]).strip().lower()
    for uid, s in (m.get("sources") or {}).items():
        own = governance.ownership(s)
        if d := of(own["domain"]):
            d["sources"].append({"unique_id": uid, "name": f"{s.get('source_name')}.{s.get('name')}", "owner": own["owner"], "steward": own["steward"], "team": own["team"]})
            home[uid] = str(own["domain"]).strip().lower()
    for p in products.overview(project)["products"]:
        if d := of(p["domain"]):
            d["products"].append({k: p[k] for k in ("name", "title", "status", "owner", "steward", "team", "ready", "description")}
                                 | {"models": len(p["members"]), "readers": len(p["readers"]),
                                    "to_do": [c["label"] for c in p["checklist"] if not c["ok"]], "missing": p["missing"]})
    for t in store.list_terms(project["id"]):
        if d := of(t["domain"]):
            d["terms"].append({k: t[k] for k in ("id", "name", "definition", "status", "owner")})
    try:
        contracts = contract_checks.overview(project)["contracts"]
    except Exception:  # noqa: BLE001 - one broken contract file must not hide the domains
        log.exception("could not read the contracts of project %s", project.get("id"))
        contracts = []
    for c in contracts:
        if "error" in c:
            continue
        if d := of(c.get("domain") or home.get(c.get("target") or "")):
            d["contracts"].append({"name": c["name"], "status": c["status"], "version": c["version"], "owner": c.get("owner"),
                                   "health": (c.get("check") or {}).get("status"), "consumers": c.get("consumers") or 0})
    health = entity_health.compute(project, status)["entities"] if m else {}
    parents = m.get("parent_map") or {}
    for d in found.values():
        d["name"] = d["names"].most_common(1)[0][0]
        d["problems"] = _problems(d, health)
        d["links"] = {"reads": {}, "feeds": {}}
    nodes = artifacts.all_nodes(m)
    for uid, mine in home.items():
        for p in _nearest(parents, home, uid):
            other = home[p]
            if other != mine:
                link = {"from": nodes[p]["name"], "from_id": p, "to": nodes[uid]["name"], "to_id": uid}
                found[mine]["links"]["reads"].setdefault(other, []).append(link)
                found[other]["links"]["feeds"].setdefault(mine, []).append(link)
    return found


def _nearest(parents: dict[str, list[str]], home: dict[str, str], uid: str) -> list[str]:
    """The closest tables upstream that name a domain, through the ones in between that name none."""
    found, seen, todo = [], {uid}, list(parents.get(uid, []))
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        if p in home:
            found.append(p)
        else:
            todo += parents.get(p, [])
    return sorted(found)


def _problems(d: dict[str, Any], health: dict[str, Any]) -> list[dict[str, str]]:
    out = []
    for r in d["models"]:
        at = health.get(r["unique_id"]) or {}
        if at.get("status") == "failing":
            out.append({"kind": "model", "id": r["unique_id"], "name": r["name"], "level": "bad", "text": str(at.get("reason") or "Failing")})
        out += [{"kind": "model", "id": r["unique_id"], "name": r["name"], "level": "warn", "text": i["text"]} for i in r["issues"]]
    for c in d["contracts"]:
        if c["health"] == "breached":
            out.append({"kind": "contract", "id": c["name"], "name": c["name"], "level": "bad", "text": "The contract is broken"})
    for p in d["products"]:
        if p["missing"]:
            out.append({"kind": "product", "id": p["name"], "name": p["title"], "level": "bad", "text": "Lists models that do not exist: " + ", ".join(p["missing"])})
        elif p["status"] == "active" and p["to_do"]:
            out.append({"kind": "product", "id": p["name"], "name": p["title"], "level": "warn", "text": "In use, but not ready. Still to do: " + ", ".join(p["to_do"])})
    drafts = [t for t in d["terms"] if t["status"] == "draft"]
    out += [{"kind": "term", "id": str(t["id"]), "name": t["name"], "level": "warn", "text": "Not approved yet"} for t in drafts]
    return sorted(out, key=lambda x: (x["level"] != "bad", x["name"].lower()))


def _count(d: dict[str, Any]) -> dict[str, Any]:
    return {"name": d["name"], **{k: len(d[k]) for k in ("models", "sources", "products", "terms", "contracts")},
            "certified": sum(1 for r in d["models"] if r["certification"] == "certified"),
            "problems": len(d["problems"]), "failing": sum(1 for p in d["problems"] if p["level"] == "bad"),
            "sensitive": sum(1 for r in d["models"] if r["sensitive_columns"])}


def overview(project: dict[str, Any], status: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted((_count(d) for d in _read(project, status).values()), key=lambda d: d["name"].lower())


def detail(project: dict[str, Any], name: str, status: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    everything = _read(project, status)
    d = everything.get(name.strip().lower())
    if not d:
        return None
    who: dict[str, dict[str, Any]] = {}

    def add(person: str | None, role: str) -> None:
        if person:
            x = who.setdefault(person.lower(), {"name": person, "owns": 0, "looks_after": 0, "steward": False})
            x[role] += 1

    for k in ("models", "sources", "products", "contracts", "terms"):
        for x in d[k]:
            add(x.get("owner"), "owns")
            add(x.get("steward"), "looks_after")
    for username, scope in stewardship.assignments(project["id"]).items():
        if name.strip().lower() in {s.lower() for s in scope.get("domains") or []}:
            who.setdefault(username.lower(), {"name": username, "owns": 0, "looks_after": 0, "steward": True})["steward"] = True
    links = {way: sorted(({"domain": everything[k]["name"], "through": v} for k, v in far.items()), key=lambda x: x["domain"].lower())
             for way, far in d["links"].items()}
    keep = ("unique_id", "name", "owner", "steward", "team", "certification", "readers", "tests", "issues")
    return {"name": d["name"], "counts": _count(d), "models": [{k: r.get(k) for k in keep} | {"sensitive": len(r["sensitive_columns"])} for r in sorted(d["models"], key=lambda r: r["name"])],
            "sources": d["sources"], "products": d["products"], "terms": d["terms"], "contracts": d["contracts"],
            "teams": sorted({x["team"] for k in ("models", "sources", "products") for x in d[k] if x.get("team")}),
            "people": sorted(who.values(), key=lambda x: (not x["steward"], -x["owns"], x["name"].lower())),
            "problems": d["problems"], **links}
