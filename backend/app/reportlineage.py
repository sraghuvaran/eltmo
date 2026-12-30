"""Reports in lineage: which models, metrics and columns each report reads, and what a change does to them.

It is read from the report files themselves, so it is right for the branch or environment someone is looking at, and
needs no sync. Reports a person may not open are left out wherever a person asks (reportaccess.py).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from . import artifacts, bi, config, reportaccess, reportcharts, reports

log = logging.getLogger("eltmo.reports")

NODE_PREFIX = "report."
_WORD = re.compile(r"[A-Za-z_]\w*")
_PROSE = {"title", "subtitle", "label", "description", "info", "placeholder", "empty_message"}  # words for people

_kept: dict[str, tuple[tuple[int, int], tuple[set[str], set[str], dict[str, set[str]]]]] = {}


def _words(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set().union(*[_words(v) for k, v in value.items() if k not in _PROSE])
    if isinstance(value, list):
        return set().union(*[_words(v) for v in value])
    return {w.lower() for w in _WORD.findall(value)} if isinstance(value, str) else set()


def _reads(path: Path) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """Models and metrics a report names, and for each model (and ``""`` for the metrics) the words used with it, among
    which are its columns."""
    st = path.stat()
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _kept.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    text = path.read_text(errors="replace")
    models = {n.lower() for n in reports._MODEL_REF.findall(text)}
    words: dict[str, set[str]] = {}
    found = list(reportcharts.flat(reportcharts.outline(text)))
    queries = {b["name"]: b["text"] for b in found if b["kind"] == "sql"}
    for b in found:
        if b["kind"] == "sql" or (b["kind"] == "tag" and b["attrs"] is None and not b.get("children")):
            own, source = _words(b["text"]), b["text"]
        elif b["kind"] == "tag" and b["attrs"]:
            own = _words(b["attrs"]) | _words([p["attrs"] for p in b.get("parts") or []])
            source = str(b["attrs"].get("data") or "")
            source = queries.get(source, source)
        else:
            continue
        for model in {n.lower() for n in reports._MODEL_REF.findall(source)}:
            words.setdefault(model, set()).update(own)
        if reports.semantic_sql.mentions(source) or (b["kind"] == "tag" and (b["attrs"] or {}).get("metric")):
            words.setdefault("", set()).update(own)
    out = (models, reportcharts.metric_names(text), words)
    if len(_kept) > 2000:
        _kept.clear()
    _kept[str(path)] = (stamp, out)
    return out


def _measures(m: dict[str, Any], metric: dict[str, Any], seen: frozenset[str] = frozenset()) -> dict[str, set[str]]:
    """model unique_id -> the words of the calculation a metric makes on it."""
    params = metric.get("type_params") or {}
    by_name = {x.get("name"): x for x in (m.get("metrics") or {}).values()}
    out: dict[str, set[str]] = {}
    wanted = {i.get("name") for i in [*(params.get("input_measures") or []), params.get("measure") or {}]}
    how = params.get("metric_aggregation_params") or {}
    for sm in (m.get("semantic_models") or {}).values():
        model = next((d for d in (sm.get("depends_on") or {}).get("nodes") or [] if not d.startswith("macro.")), None)
        if not model:
            continue
        for x in sm.get("measures") or []:
            if x.get("name") in wanted:
                out.setdefault(model, set()).update(_words(str(x.get("expr") or x["name"])))
        if how.get("semantic_model") == sm.get("name"):
            out.setdefault(model, set()).update(_words(str(params.get("expr") or how.get("expr") or "")))
    inputs = [*(params.get("metrics") or []), params.get("numerator"), params.get("denominator")]
    for name in {i.get("name") for i in inputs if isinstance(i, dict)} - seen - {metric.get("name")}:
        if name in by_name:
            for model, words in _measures(m, by_name[name], seen | {metric.get("name")}).items():
                out.setdefault(model, set()).update(words)
    return out


def _columns(m: dict[str, Any], cat: dict[str, Any] | None, uid: str, words: set[str]) -> list[str]:
    return sorted({c["name"].lower() for c in artifacts.node_columns(m, cat, uid)} & words)


def resolved(project: dict[str, Any], everyone: bool = False) -> list[dict[str, Any]]:
    """Every report the person may open (``everyone``: all of them, for checks no person asked for), with the nodes it
    reads in this environment and, as far as the report names them, the columns."""
    m = artifacts.manifest(project)
    if not m or not (Path(project["path"]) / reports.FOLDER / "pages").is_dir():
        return []
    cat = artifacts.catalog(project)
    view = None if everyone else reportaccess.View(project)
    metrics = {str(x.get("name", "")).lower(): (uid, x) for uid, x in (m.get("metrics") or {}).items()}
    out = []
    for page in reports.pages(project):
        if view and not view.sees(page["slug"]):
            continue
        _, named, words = _reads(Path(project["path"]) / page["file"])
        upstream = [{"unique_id": x["unique_id"], "name": x["name"], "columns": _columns(m, cat, x["unique_id"], words.get(x["name"].lower(), set()))}
                    for x in page["models"]]
        through: dict[str, set[str]] = {}  # the columns behind its metrics; the lines in the graph go through the metric
        for name in sorted(named):
            uid, metric = metrics.get(name.lower(), (None, None))
            if not uid:
                continue
            upstream.append({"unique_id": uid, "name": metric["name"], "columns": []})
            for model, used in _measures(m, metric).items():
                through.setdefault(model, set()).update(used | {w.rsplit("__", 1)[-1] for w in words.get("", set()) if "__" in w})
        nodes = m.get("nodes") or {}
        out.append({**page, "node": NODE_PREFIX + page["slug"], "upstream": upstream,
                    "url": f"/p/{project['id']}/reports?report={page['path']}",
                    "through": [{"unique_id": u, "name": (nodes.get(u) or {}).get("name") or u, "columns": _columns(m, cat, u, w)}
                                for u, w in through.items()]})
    return out


def graph_extras(project: dict[str, Any]) -> tuple[dict[str, dict], list[dict]]:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    for r in resolved(project):
        nodes[r["node"]] = {
            "unique_id": r["node"], "name": r["title"], "label": None, "resource_type": "report", "description": r["description"],
            "schema": None, "path": r["file"], "url": r["url"], "materialized": r["slug"].rpartition("/")[0] or "report page", "tags": [], "column_count": 0,
            "relation_name": None, "source_name": None, "owner": None}
        edges += [{"source": u["unique_id"], "target": r["node"]} for u in r["upstream"]]
    return nodes, edges


def using(project: dict[str, Any], pairs: set[tuple[str, str]]) -> list[dict[str, Any]]:
    """Reports that read any of these (node, column) pairs, for the column lineage view."""
    out = []
    for r in resolved(project):
        hits = sorted({f"{u['name']}.{c}" for u in [*r["upstream"], *r["through"]] for c in u["columns"] if (u["unique_id"], c) in pairs})
        if hits:
            out.append({"id": r["node"], "name": r["title"], "url": r["url"], "columns": hits, "kind": "report", "unique_id": r["node"]})
    return out


def readers(project: dict[str, Any], uids: set[str], known: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Reports that read any of these nodes, themselves or through a metric. ``known``: what ``resolved`` returned, for
    callers that ask about many nodes."""
    out = []
    for r in resolved(project) if known is None else known:
        hit = next((u for u in [*r["upstream"], *r["through"]] if u["unique_id"] in uids), None)
        if hit:
            out.append({"unique_id": r["node"], "name": r["title"], "type": "report", "owner": None, "team": None,
                        "url": r["url"], "via": hit["name"]})
    return out


# ---- PR impact -----------------------------------------------------------------------------------

def affected(project: dict[str, Any], result: dict[str, Any], base: dict[str, Any] | None, head: dict[str, Any]) -> list[dict[str, Any]]:
    """What a change does to the reports as they are on the branch that is checked: ``breaking`` when a model, metric or
    documented column a report reads is gone, ``affected`` when something it reads (or that feeds it) changes."""
    pages = Path(project["path"]) / reports.FOLDER / "pages"
    if not pages.is_dir():
        return []
    base = base or {}
    changed = {m["unique_id"]: m for m in result.get("modified", [])}
    via = {**{u: u for u in changed}, **bi.reached(base, head, set(changed))}

    def names(m: dict[str, Any], uid: str) -> set[str]:
        return {c.lower() for c in ((m.get("nodes") or {}).get(uid) or {}).get("columns") or {}}

    def index(m: dict[str, Any]) -> dict[tuple[str, str], str]:
        found = {("model", str(n.get("name", "")).lower()): u for u, n in (m.get("nodes") or {}).items()
                 if n.get("resource_type") in ("model", "seed", "snapshot")}
        found.update({("metric", str(n.get("name", "")).lower()): u for u, n in (m.get("metrics") or {}).items()})
        return found

    before, after = index(base), index(head)
    metrics = {**(base.get("metrics") or {}), **(head.get("metrics") or {})}
    out = []
    for page in reports.pages(project):
        models, named, words = _reads(Path(project["path"]) / page["file"])
        hit, reasons = set(), set()
        for kind, name in [*(("model", n) for n in models), *(("metric", n.lower()) for n in named)]:
            uid = after.get((kind, name))
            if not uid and (kind, name) in before:
                reasons.add(f"{'the metric ' if kind == 'metric' else ''}{name} is removed")
                hit.add(name)
                continue
            if not uid or uid not in via:
                continue
            hit.add(name)
            uses = {uid: words.get(name, set())} if kind == "model" else _measures({**head, "metrics": metrics}, metrics[uid])
            for model, used in uses.items():
                if lost := sorted((names(base, model) - names(head, model)) & used):
                    reasons.add(f"{((head.get('nodes') or {}).get(model) or {}).get('name') or model} no longer documents {', '.join(lost)}, which it uses")
        if hit:
            out.append({"id": NODE_PREFIX + page["slug"], "name": page["title"], "kind": "report", "owner": None,
                        "url": f"{config.public_url()}/p/{project['id']}/reports?report={page['path']}",
                        "unique_id": NODE_PREFIX + page["slug"], "severity": "breaking" if reasons else "affected",
                        "reasons": sorted(reasons), "models": sorted(hit)})
    out.sort(key=lambda x: (x["severity"] != "breaking", x["name"]))
    return out
