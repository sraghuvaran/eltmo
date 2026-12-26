"""One data health status for every entity: sources, dlt pipelines, models, seeds, snapshots,
exposures and BI dashboards.

Nothing here is a new scoring system. It reads what Eltmo already records and rolls it up:

  build      the latest run of the model, seed, snapshot or dlt pipeline
  tests      dbt tests on the entity (unit tests too), from the latest run results
  monitors   Elementary / dbt-expectations anomaly tests (volume, freshness, schema, columns)
  freshness  sources: `dbt source freshness` results (sources.json). Models: age of the last successful
             build against meta.freshness_hours (failing past it), or a week by default (warning)
  contract   the latest check of every data contract that covers the entity
  drift      the profile of the entity against the one before it (row count, nulls, schema)
  sync       BI dashboards: charts that read a column that no longer exists

Status of an entity: failing if any signal fails, warning if any warns, healthy if at least one
passes, unknown if nothing has run yet. Problems also flow downstream along the lineage: an entity
whose own signals pass but whose upstream is failing shows as warning with the culprits named, which
is how a dashboard says "upstream failing". The complete dbt quality score and the scorecards stay
where they are (data quality, health scorecards); this is the operational "can I trust it now" view.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

from . import artifacts, dataquality, store

HEALTHY, WARNING, FAILING, UNKNOWN = "healthy", "warning", "failing", "unknown"
OK, WARN, FAIL, NONE = "ok", "warn", "fail", "none"
RANK = {UNKNOWN: 0, HEALTHY: 1, WARNING: 2, FAILING: 3}
_PASS = ("pass", "success")
_BAD = ("fail", "failed", "error", "runtime error")
BUILT = ("model", "seed", "snapshot")
DEFAULT_MAX_AGE_HOURS = 24 * 7
_CACHE: dict[tuple, tuple[float, int, dict[str, Any]]] = {}  # when, for which results (_results), the answer
_LOCKS: dict[tuple, threading.Lock] = {}
TTL = 10.0
_GEN = 0  # bumped by invalidate(); a compute that started before it must not be cached


def _sig(key: str, label: str, state: str, detail: str = "", items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """``items`` are the separate things behind the detail, when there are any: text, and the test or contract it is about."""
    return {"key": key, "label": label, "state": state, "detail": detail, "items": items or []}


def _and_more(texts: list[str], shown: int = 1) -> str:
    rest = len(texts) - shown
    return ", ".join(texts[:shown]) + (f" and {rest} more" if rest > 0 else "")


def _from_status(value: str | None) -> str:
    if value in _PASS:
        return OK
    if value == "warn":
        return WARN
    if value in _BAD:
        return FAIL
    return NONE


def _parse(ts: Any) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _meta(n: dict[str, Any]) -> dict[str, Any]:
    return {**(n.get("meta") or {}), **((n.get("config") or {}).get("meta") or {})}


def _hours(h: float) -> str:
    return f"{h / 24:.1f} days".replace(".0 ", " ") if h >= 48 else f"{h:.0f} h"


def rollup(states: list[str]) -> str:
    if FAIL in states:
        return FAILING
    if WARN in states:
        return WARNING
    if OK in states:
        return HEALTHY
    return UNKNOWN


# ---- signals ------------------------------------------------------------------------------------

def _test_signals(tests: list[dict[str, Any]], status: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    out = []
    for key, label, group in (
        ("tests", "Tests", [t for t in tests if not _is_monitor(t)]),
        ("monitors", "Anomaly monitors", [t for t in tests if _is_monitor(t)]),
    ):
        if not group:
            continue
        results = [(t, _from_status((status.get(t["unique_id"]) or {}).get("status"))) for t in group]
        ran = [r for r in results if r[1] != NONE]
        if not ran:
            out.append(_sig(key, label, NONE, f"{len(group)} defined, none has run yet"))
            continue
        failed = [t for t, s in ran if s == FAIL]
        warned = [t for t, s in ran if s == WARN]
        items = [{"text": t.get("name") or t["unique_id"], "node": t["unique_id"]} for t in failed + warned]
        if failed:
            out.append(_sig(key, label, FAIL, f"{len(failed)} of {len(ran)} failing: {_names(failed)}", items))
        elif warned:
            out.append(_sig(key, label, WARN, f"{len(warned)} of {len(ran)} warning: {_names(warned)}", items))
        else:
            out.append(_sig(key, label, OK, f"{len(ran)} passing"))
    return out


def _names(tests: list[dict[str, Any]]) -> str:
    return _and_more(sorted({t.get("name") or t["unique_id"] for t in tests}), 3)


def _is_monitor(t: dict[str, Any]) -> bool:
    return t.get("namespace") == "elementary" or t.get("test") in dataquality.MONITORS


def _freshness_signal(n: dict[str, Any], last: dict[str, Any] | None, now: datetime) -> dict[str, str] | None:
    if not last or last["status"] not in _PASS:
        return None
    when = _parse(last.get("started_at"))
    if not when:
        return None
    meta = _meta(n)
    health = meta.get("health") if isinstance(meta.get("health"), dict) else {}
    limit = meta.get("freshness_hours") or health.get("max_age_hours")
    try:
        limit = float(limit) if limit else None
    except (TypeError, ValueError):
        limit = None
    age = (now - when).total_seconds() / 3600
    if limit:
        if age > limit:
            return _sig("freshness", "Freshness", FAIL, f"Built {_hours(age)} ago, limit {_hours(limit)}")
        return _sig("freshness", "Freshness", OK, f"Built {_hours(age)} ago, limit {_hours(limit)}")
    if age > DEFAULT_MAX_AGE_HOURS:
        return _sig("freshness", "Freshness", WARN, f"Last built {_hours(age)} ago")
    return _sig("freshness", "Freshness", OK, f"Built {_hours(age)} ago")


def _source_freshness(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    data = artifacts._load(artifacts.target_dir(project) / "sources.json") or {}  # noqa: SLF001
    return {r.get("unique_id"): r for r in data.get("results") or [] if r.get("unique_id")}


def _contract_map(project: dict[str, Any], m: dict[str, Any], env: str) -> dict[str, list[dict[str, Any]]]:
    """Contract check results by the unique id of the node each contract covers."""
    from . import contracts

    try:
        found = contracts.discover(project)
    except Exception:  # noqa: BLE001 - contracts are optional
        return {}
    if not found:
        return {}
    latest = store.latest_contract_checks(project["id"], env)
    by_name: dict[str, list[str]] = {}
    for uid, n in artifacts.all_nodes(m).items():
        if n.get("resource_type") in ("model", "seed", "snapshot", "source"):
            by_name.setdefault(n.get("name"), []).append(uid)
    out: dict[str, list[dict[str, Any]]] = {}
    for e in found:
        doc = e.get("doc")
        if not doc:
            continue
        uids = [contracts.target(doc)] if contracts.target(doc) else \
            [u for t in contracts.tables(doc) for u in by_name.get(t.get("name"), [])]
        chk = latest.get(e["name"])
        for uid in uids:
            out.setdefault(uid, []).append({"name": e["name"], "check": chk["status"] if chk else None,
                                             "problems": _contract_problems(chk) if chk else []})
    return out


def _contract_problems(check: dict[str, Any]) -> list[str]:
    """What is wrong in the latest check of a contract, broken promises first."""
    found = [r for r in check.get("results") or [] if r.get("status") in ("failed", "warning")]
    found.sort(key=lambda r: (r["status"] != "failed" or r.get("severity") == "warning"))
    return [r["detail"] if r.get("kind") == "lint" and r.get("detail") else f"{r['title']}: {r['detail']}" if r.get("detail") else r["title"]
            for r in found]


def _contract_signal(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    checked = [i for i in items if i["check"]]
    if not checked:
        return _sig("contract", "Data contract", NONE, f"{', '.join(i['name'] for i in items)}: not checked yet")
    bad = [i for i in checked if i["check"] == "breached"]
    warn = [i for i in checked if i["check"] == "warning"]
    if bad or warn:
        texts = [f"{i['name']}{' is broken' if i in bad else ''}" + (f": {_and_more(i['problems'])}" if i["problems"] else "")
                 for i in bad or warn]
        return _sig("contract", "Data contract", FAIL if bad else WARN, "; ".join(texts),
                    [{"text": t, "contract": i["name"]} for i in bad + warn for t in i["problems"]])
    return _sig("contract", "Data contract", OK, f"{len(checked)} contract{'s' if len(checked) != 1 else ''} healthy")


def _drift_signal(profiles: list[dict[str, Any]]) -> dict[str, str] | None:
    """From the newest two profiles of the entity."""
    from . import profiling

    if not profiles:
        return None
    prev = profiles[1] if len(profiles) > 1 else None
    found = profiling.changes(prev, profiles[0]) if prev else []
    bad = [c for c in found if c["level"] == "bad"]
    warn = [c for c in found if c["level"] == "warn"]
    if bad:
        return _sig("drift", "Profile and schema drift", FAIL, _and_more([c["text"] for c in bad]), [{"text": c["text"]} for c in bad + warn])
    if warn:
        return _sig("drift", "Profile and schema drift", WARN, _and_more([c["text"] for c in warn]), [{"text": c["text"]} for c in warn])
    return _sig("drift", "Profile and schema drift", OK, "No change since the previous profile")


# ---- the rollup -----------------------------------------------------------------------------------

def graph_extras(project: dict[str, Any], m: dict[str, Any]) -> tuple[dict[str, dict], list[dict]]:
    """dlt pipelines and BI dashboards with their edges, the same extras the lineage page draws."""
    from . import bi, ingest

    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    for fn, args in ((ingest.graph_extras, (project, m)), (bi.graph_extras, (project, m, project["id"]))):
        try:
            n, e = fn(*args)
        except Exception:  # noqa: BLE001 - additions never break health
            continue
        nodes.update(n)
        edges += e
    return nodes, edges


def _results(status: dict[str, dict[str, Any]]) -> int:
    """Changes when a run reports something, so a finished run shows at once instead of after TTL."""
    return hash(frozenset((uid, s.get("status"), str(s.get("started_at"))) for uid, s in status.items()))


def compute(project: dict[str, Any], status: dict[str, dict[str, Any]], use_cache: bool = True) -> dict[str, Any]:
    """{"built", "entities": {uid: record}, "counts"}; see `_entity` for the record."""
    m = artifacts.manifest(project)
    if not m:
        return {"built": False, "entities": {}, "counts": {}}
    env = (project.get("environment") or {}).get("name") or "Development"
    key = (project["id"], project.get("workspace"), env)
    if not use_cache:
        return _compute(project, status, m, env, key)
    seen = _results(status)
    hit = _CACHE.get(key)
    if hit and hit[1] == seen and time.monotonic() - hit[0] < TTL:
        return hit[2]
    # a page asks for its nodes and its health at the same time: the second waits for the first's answer
    with _LOCKS.setdefault(key, threading.Lock()):
        hit = _CACHE.get(key)
        if hit and hit[1] == seen and time.monotonic() - hit[0] < TTL:
            return hit[2]
        return _compute(project, status, m, env, key)


def _compute(project: dict[str, Any], status: dict[str, dict[str, Any]], m: dict[str, Any], env: str,
             key: tuple) -> dict[str, Any]:
    gen = _GEN
    now = datetime.now(timezone.utc)
    nodes = artifacts.all_nodes(m)
    extra_nodes, extra_edges = graph_extras(project, m)
    tests = dataquality._tests(m)  # noqa: SLF001
    for uid, u in (m.get("unit_tests") or {}).items():
        for parent in (u.get("depends_on") or {}).get("nodes", []):
            tests.setdefault(parent, []).append({"unique_id": uid, "name": u.get("name"), "test": "unit_test",
                                                 "namespace": None, "column": None})
    contracts_by_uid = _contract_map(project, m, env)
    freshness = _source_freshness(project)
    profiles = store.recent_profiles(project["id"], env, 2)

    parents: dict[str, list[str]] = {}
    ent: dict[str, dict[str, Any]] = {}
    kinds = BUILT + ("source", "exposure")
    for uid, n in nodes.items():
        if n.get("resource_type") not in kinds:
            continue
        rtype = n["resource_type"]
        signals: list[dict[str, str]] = []
        last = status.get(uid)
        if rtype in BUILT:
            state = _from_status(last["status"]) if last else NONE
            signals.append(_sig("build", "Latest build", state,
                                f"{last['status']}" if last else "Not built in this environment yet"))
            fresh = _freshness_signal(n, last, now)
            if fresh:
                signals.append(fresh)
        elif rtype == "source":
            res = freshness.get(uid)
            if res:
                state = _from_status(res.get("status"))
                age = res.get("max_loaded_at_time_ago_in_s")
                detail = f"Newest row {_hours(age / 3600)} old" if isinstance(age, (int, float)) else str(res.get("status"))
                signals.append(_sig("freshness", "Source freshness", state, detail))
            else:
                signals.append(_sig("freshness", "Source freshness", NONE, "No `dbt source freshness` result yet"))
        signals += _test_signals(tests.get(uid, []), status)
        c = contracts_by_uid.get(uid)
        if c:
            signals.append(_contract_signal(c))
        if rtype in BUILT + ("source",):
            drift = _drift_signal(profiles.get(uid, []))
            if drift:
                signals.append(drift)
        ent[uid] = _entity(uid, n.get("name"), rtype, n, signals)
        parents[uid] = list((n.get("depends_on") or {}).get("nodes") or [])
        if rtype == "source":
            ent[uid]["source_name"] = n.get("source_name")
    for uid, n in (m.get("exposures") or {}).items():
        ent[uid] = _entity(uid, n.get("name"), "exposure", n, [])
        parents[uid] = list((n.get("depends_on") or {}).get("nodes") or [])
    for uid, n in extra_nodes.items():
        signals = []
        if n["resource_type"] == "dlt_pipeline":
            last = n.get("last_run")
            signals.append(_sig("build", "Latest pipeline run", _from_status(last["status"]) if last else NONE,
                                last["status"] if last else "Never run"))
        elif n["resource_type"] == "bi_dashboard":
            broken = n.get("bi_status") == "broken"
            ok = n.get("bi_status") == "ok"
            signals.append(_sig("sync", "Charts match the data", FAIL if broken else OK if ok else NONE,
                                "A chart reads a column that no longer exists" if broken else
                                "Every column its charts read exists" if ok else "Reads tables outside this project"))
        ent[uid] = _entity(uid, n["name"], n["resource_type"], n, signals)
        parents[uid] = []
    for e in extra_edges:
        if e["target"] in parents:
            parents[e["target"]].append(e["source"])

    _propagate(ent, parents)
    counts = {s: sum(1 for e in ent.values() if e["status"] == s) for s in (HEALTHY, WARNING, FAILING, UNKNOWN)}
    result = {"built": True, "environment": env, "entities": ent, "counts": counts, "_parents": parents}
    if gen == _GEN:
        _CACHE[key] = (time.monotonic(), _results(status), result)
    return result


def _entity(uid: str, name: str | None, rtype: str, node: dict[str, Any], signals: list[dict[str, str]]) -> dict[str, Any]:
    own = rollup([s["state"] for s in signals])
    return {"unique_id": uid, "name": name, "resource_type": rtype, "own": own, "status": own, "signals": signals,
            "upstream": {"failing": [], "warning": []}, "reason": _reason(signals),
            "owner": node.get("owner") or _meta(node).get("owner")}


def _reason(signals: list[dict[str, str]]) -> str:
    for state in (FAIL, WARN):
        hit = next((s for s in signals if s["state"] == state), None)
        if hit:
            return f"{hit['label']}: {hit['detail']}" if hit["detail"] else hit["label"]
    return ""


def _propagate(ent: dict[str, dict[str, Any]], parents: dict[str, list[str]]) -> None:
    """Attach the failing and warning ancestors of every entity, nearest first, and let an entity
    whose own signals are fine (or absent) take a warning from a failing upstream."""
    order: list[str] = []
    seen: set[str] = set()

    def visit(start: str) -> None:
        stack = [(start, iter(parents.get(start, [])))]
        seen.add(start)
        while stack:
            node, it = stack[-1]
            for p in it:
                if p in ent and p not in seen:
                    seen.add(p)
                    stack.append((p, iter(parents.get(p, []))))
                    break
            else:
                order.append(node)
                stack.pop()

    for uid in ent:
        if uid not in seen:
            visit(uid)
    bad: dict[str, dict[str, int]] = {}   # uid -> {ancestor uid: distance} for failing ancestors
    warn: dict[str, dict[str, int]] = {}
    for uid in order:  # parents before children
        b: dict[str, int] = {}
        w: dict[str, int] = {}
        for p in parents.get(uid, []):
            if p not in ent:
                continue
            for src, dst in ((bad.get(p, {}), b), (warn.get(p, {}), w)):
                for k, d in src.items():
                    dst[k] = min(dst.get(k, 99), d + 1)
            if ent[p]["own"] == FAILING:
                b[p] = 1
            elif ent[p]["own"] == WARNING:
                w[p] = 1
        bad[uid], warn[uid] = b, w
        e = ent[uid]
        ref = lambda d: [{"unique_id": k, "name": ent[k]["name"], "resource_type": ent[k]["resource_type"], "distance": v}  # noqa: E731
                         for k, v in sorted(d.items(), key=lambda kv: (kv[1], ent[kv[0]]["name"] or ""))[:10]]
        e["upstream"] = {"failing": ref(b), "warning": ref(w)}
        if b and e["own"] in (HEALTHY, UNKNOWN):
            e["status"] = WARNING
            e["reason"] = f"Upstream failing: {ent[min(b, key=b.get)]['name']}"
            e["upstream_only"] = True
        elif e["own"] == UNKNOWN and not b:
            # nothing of its own to judge (a dashboard, an exposure): it is as healthy as what it reads
            ups = [ent[p]["status"] for p in parents.get(uid, []) if p in ent]
            if ups and not e["signals"]:
                e["status"] = WARNING if WARNING in ups else HEALTHY if HEALTHY in ups else UNKNOWN
                if w:
                    e["reason"] = f"Upstream warning: {ent[min(w, key=w.get)]['name']}"


def invalidate() -> None:
    global _GEN
    _GEN += 1
    _CACHE.clear()


def summary(project: dict[str, Any], status: dict[str, dict[str, Any]]) -> dict[str, Any]:
    data = compute(project, status)
    if not data["built"]:
        return {"built": False}
    rows = [{k: e[k] for k in ("unique_id", "name", "resource_type", "status", "own", "reason", "upstream_only")
             if k in e} for e in data["entities"].values()]
    rows.sort(key=lambda r: (-RANK[r["status"]], r["resource_type"], r["name"] or ""))
    by_type: dict[str, dict[str, int]] = {}
    for r in rows:
        by_type.setdefault(r["resource_type"], {}).setdefault(r["status"], 0)
        by_type[r["resource_type"]][r["status"]] += 1
    snaps = store.list_health_snapshots(project["id"], data["environment"], 30)
    return {"built": True, "environment": data["environment"], "counts": data["counts"], "total": len(rows),
            "by_type": by_type, "entities": rows,
            "history": [{"day": s["day"], **s["counts"]} for s in snaps]}


def downstream_of(data: dict[str, Any], uid: str) -> list[dict[str, Any]]:
    """Everything that reads the entity, directly or not, nearest first."""
    children = data.get("_children")
    if children is None:
        children = {}
        for c, ps in data["_parents"].items():
            for p in ps:
                children.setdefault(p, []).append(c)
        data["_children"] = children
    affected, queue, seen = [], deque([(uid, 0)]), {uid}
    while queue:
        cur, d = queue.popleft()
        for c in children.get(cur, []):
            if c in seen or c not in data["entities"]:
                continue
            seen.add(c)
            queue.append((c, d + 1))
            affected.append({"unique_id": c, "name": data["entities"][c]["name"],
                             "resource_type": data["entities"][c]["resource_type"],
                             "status": data["entities"][c]["status"], "distance": d + 1})
    return affected


def detail(project: dict[str, Any], status: dict[str, dict[str, Any]], uid: str) -> dict[str, Any] | None:
    data = compute(project, status)
    e = data["entities"].get(uid)
    if not e:
        return None
    e = {**e, "signals": _with_messages(project, uid, e["signals"])}
    affected = downstream_of(data, uid)
    snaps = store.list_health_snapshots(project["id"], data["environment"], 30)
    history = [{"day": s["day"], "status": s["entities"].get(uid)} for s in snaps if uid in s["entities"]]
    return {**e, "environment": data["environment"], "downstream": affected[:50],
            "downstream_total": len(affected), "history": history}


def attach(nodes: list[dict[str, Any]], project: dict[str, Any], status: dict[str, dict[str, Any]]) -> None:
    """Add a compact `health` to catalog and lineage nodes."""
    try:
        data = compute(project, status)
    except Exception:  # noqa: BLE001 - badges are an addition; never break the page
        return
    for n in nodes:
        e = data["entities"].get(n["unique_id"])
        if e:
            n["health"] = {"status": e["status"], "reason": e["reason"], "upstream_only": bool(e.get("upstream_only"))}


def _with_messages(project: dict[str, Any], uid: str, signals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The signals of one entity with what dbt said about a failed build or test. Read only when somebody looks at that one."""
    from . import workspaces

    def said(node: str) -> str:
        last = store.node_history(project["id"], node, 1, workspaces.run_scopes(project))
        return " ".join(str((last[0].get("message") if last else None) or "").split())[:300]

    out = []
    for s in signals:
        if s["state"] in (FAIL, WARN):
            items = [{**i, "text": f"{i['text']}: {m}"} if i.get("node") and n < 10 and (m := said(i["node"])) else i for n, i in enumerate(s["items"])]
            if s["key"] == "build" and (m := said(uid)):
                items = [{"text": m}]
            s = {**s, "items": items}
        out.append(s)
    return out


def explain(node: dict[str, Any], project: dict[str, Any], status: dict[str, dict[str, Any]]) -> None:
    """`attach` for the page of one node, plus everything that is wrong, one line each: the reason alone names only the first."""
    attach([node], project, status)
    if (node.get("health") or {}).get("status") not in (WARNING, FAILING):
        return
    e = compute(project, status)["entities"][node["unique_id"]]
    problems = []
    for state in (FAIL, WARN):
        for s in _with_messages(project, e["unique_id"], [s for s in e["signals"] if s["state"] == state]):
            problems += [{"label": s["label"], "text": i["text"]} for i in s["items"]] or [{"label": s["label"], "text": s["detail"]}]
    if not problems:  # nothing of its own: name what it reads
        problems = [{"label": what, "text": r["name"], "unique_id": r["unique_id"], "resource_type": r["resource_type"]}
                    for what, key in (("Upstream failing", "failing"), ("Upstream warning", "warning")) for r in e["upstream"][key]]
    node["health"]["problems"] = problems


# ---- history ------------------------------------------------------------------------------------

def snapshot(project: dict[str, Any], status: dict[str, dict[str, Any]]) -> None:
    data = compute(project, status, use_cache=False)
    if not data["built"] or not data["entities"]:
        return
    day = datetime.now(timezone.utc).date().isoformat()
    store.save_health_snapshot(project["id"], data["environment"], day, data["counts"],
                               {uid: e["status"] for uid, e in data["entities"].items()})


def snapshot_all() -> None:
    """Once a day, per project: keep every entity's status so pages can show how it has been."""
    from . import environments

    today = datetime.now(timezone.utc).date().isoformat()
    for project in store.list_projects():
        try:
            view = environments.dev_view(project, None, create=False)
            if not artifacts.manifest(view):
                continue
            env = (view.get("environment") or {}).get("name") or "Development"
            if any(s["day"] == today for s in store.list_health_snapshots(project["id"], env, 1)):
                continue
            snapshot(view, store.latest_node_status(project["id"], "main"))
        except Exception:  # noqa: BLE001 - never stop the other projects
            continue
