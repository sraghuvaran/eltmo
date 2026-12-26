"""Where sensitive data goes: from the column it enters in to the models, reports, dashboards and people it reaches."""
from __future__ import annotations

import logging
from typing import Any

from . import artifacts, governance, lineage, people, usage

log = logging.getLogger("eltmo.reach")
SENSITIVE = ("confidential", "restricted", "pii")
Column = tuple[str, str]


def _spread(project: dict[str, Any], declared: dict[Column, str]) -> dict[Column, dict[Column, bool]]:
    """For each tagged column, every column it is copied or calculated into: column -> whether it is only calculated from
    it. A column tagged public or internal ends the way: somebody decided that it is no longer sensitive."""
    by_source: dict[Column, list[tuple[Column, bool]]] = {}
    for e in lineage.column_graph(project)["edges"]:
        by_source.setdefault((e["source"], e["source_column"]), []).append(
            ((e["target"], e["target_column"]), e["transformation"] != "passthrough"))
    out = {}
    for start, level in declared.items():
        if level not in SENSITIVE:
            continue
        found: dict[Column, bool] = {}
        todo = [(start, False)]
        while todo:
            at, derived = todo.pop()
            for target, changed in by_source.get(at, []):
                now = derived or changed
                if target == start or declared.get(target, "pii") not in SENSITIVE:
                    continue
                if target not in found or (found[target] and not now):
                    found[target] = now
                    todo.append((target, now))
        out[start] = found
    return out


def sensitive(project: dict[str, Any], main_id: int, days: int = 30) -> dict[str, Any]:
    from . import bi, reportlineage

    m = artifacts.manifest(project)
    if not m:
        return {"built": False, "columns": []}
    declared = governance.declared_levels(m)
    problem = None
    try:
        spread = _spread(project, declared)
    except Exception:  # noqa: BLE001 - say so rather than claim that nothing carries it
        log.exception("could not follow the columns of project %s", project.get("id"))
        spread, problem = {c: {} for c, lvl in declared.items() if lvl in SENSITIVE}, "Column lineage could not be read, so only the tagged tables are shown."
    fed = {c for found in spread.values() for c in found}  # tagged, but the way starts at another tagged column
    nodes = artifacts.all_nodes(m)
    try:
        reports = reportlineage.resolved(project)
    except Exception:  # noqa: BLE001 - reports are an addition
        reports = []
    try:
        dashboards = bi.resolved(project, main_id)
    except Exception:  # noqa: BLE001 - and so are dashboards
        dashboards = []
    use = usage.totals(project, days)
    book = people.Directory()
    sees: dict[str, bool] = {}

    def person(name: str) -> dict[str, Any]:
        if name not in sees:
            users = book.find(name)
            sees[name] = any(governance.can_see_sensitive(u, project) for u in users)
        return {"name": name, "sees_values": sees[name]}

    out = []
    for start, found in spread.items():
        if start in fed:
            continue
        pairs = {start, *found}
        uids = {u for u, _ in pairs}
        models: dict[str, dict[str, Any]] = {}
        for (uid, col), derived in found.items():
            if uid == start[0]:
                continue
            x = models.setdefault(uid, {"unique_id": uid, "name": (nodes.get(uid) or {}).get("name") or uid, "columns": [], "untagged": []})
            x["columns"].append(col)
            if not derived and (uid, col) not in declared:
                x["untagged"].append(col)
        in_reports = [{"name": r["title"], "url": r["url"], "columns": hits} for r in reports
                      if (hits := sorted({f"{u['name']}.{c}" for u in [*r["upstream"], *r["through"]] for c in u["columns"] if (u["unique_id"], c) in pairs}))]
        in_dashboards = [{"name": d["name"], "url": d.get("url"), "columns": hits} for d in dashboards
                         if (hits := sorted({f"{u['name']}.{c['name']}" for u in d["upstream"] for c in u["columns"] if (u["unique_id"], c["name"]) in pairs}))]
        exposures = [{"name": e.get("label") or e["name"], "unique_id": uid} for uid, e in (m.get("exposures") or {}).items()
                     if uids & set((e.get("depends_on") or {}).get("nodes") or [])]
        readers = sorted({x for u in uids for x in use.get(u, {}).get("users", set())})
        node = nodes.get(start[0]) or {}
        out.append({
            "unique_id": start[0], "table": node.get("name") or start[0], "source": node.get("source_name"), "type": node.get("resource_type"),
            "column": start[1], "level": declared[start],
            "models": sorted(({**x, "columns": sorted(x["columns"]), "untagged": sorted(x["untagged"])} for x in models.values()), key=lambda x: x["name"]),
            "reports": in_reports, "dashboards": in_dashboards, "exposures": exposures,
            "people": [person(x) for x in readers],
        })
    out.sort(key=lambda x: (-governance.RANK[x["level"]], -len(x["models"]), x["table"], x["column"]))
    return {"built": True, "days": days, "columns": out, "problem": problem, "masked": governance.settings(project["id"])["mask"]}
