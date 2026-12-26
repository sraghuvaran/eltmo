"""Model health scorecards, the performance and cost advisor, and cost tracking.

Everything here is computed from the manifest and the node results Eltmo already stores for
every run, so it needs no extra warehouse queries.

Health score (0 to 100) per model:
  documentation 20  model description (10) and share of columns described (10)
  tests         25  any test (10), a primary key test: unique + not_null on one column (10),
                    an enforced contract or a unit test (5)
  reliability   25  share of successful builds and passing tests in the window
  freshness     15  built successfully in the last day (15) or week (8)
  ownership     15  a group or meta.owner
Grades: A 90+, B 75+, C 60+, D 40+, F below.

Cost of one node run: BigQuery reports bytes billed, priced per TiB (on-demand, default $6.25).
Other warehouses are priced by run time: execution seconds times a cost per warehouse hour that the
admin sets (e.g. a Snowflake warehouse's credits per hour times the credit price). Without a rate,
cost shows warehouse time only.
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from . import artifacts, governance, store

TIB = 1024 ** 4
DEFAULT_COST = {"per_hour": 0.0, "per_tib": 6.25, "currency": "USD"}
FAILED = ("error", "fail", "runtime error")


class AdvisorError(ValueError):
    pass


# ---- settings -----------------------------------------------------------------------------------

def cost_settings(project_id: int) -> dict[str, Any]:
    raw = store.get_setting(f"cost:{project_id}")
    try:
        saved = json.loads(raw) if raw else {}
    except ValueError:
        saved = {}
    return {**DEFAULT_COST, **{k: v for k, v in saved.items() if k in DEFAULT_COST}}


def save_cost_settings(project_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    out = cost_settings(project_id)
    for key in ("per_hour", "per_tib"):
        if fields.get(key) is not None:
            try:
                value = float(fields[key])
            except (TypeError, ValueError) as exc:
                raise AdvisorError(f"{key} must be a number") from exc
            if value < 0 or value > 100000:
                raise AdvisorError(f"{key} must be between 0 and 100000")
            out[key] = value
    if fields.get("currency"):
        cur = str(fields["currency"]).strip().upper()
        if not (cur.isalpha() and len(cur) == 3):
            raise AdvisorError("Currency is a three-letter code such as USD or EUR")
        out["currency"] = cur
    store.set_setting(f"cost:{project_id}", json.dumps(out))
    return out


# ---- helpers ------------------------------------------------------------------------------------

def _since(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def history(project: dict[str, Any], days: int) -> list[dict[str, Any]]:
    """Node results in the window, as the project is viewed (one environment, or all but CI)."""
    from . import workspaces

    return store.node_results_since(project["id"], _since(days), scopes=workspaces.run_scopes(project))


def _models(m: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {uid: n for uid, n in (m.get("nodes") or {}).items() if n.get("resource_type") == "model"}


def _tests_by_model(m: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for uid, n in (m.get("nodes") or {}).items():
        if n.get("resource_type") == "test":
            for parent in (n.get("depends_on") or {}).get("nodes", []):
                out.setdefault(parent, []).append({"unique_id": uid, **n})
    for uid, n in (m.get("unit_tests") or {}).items():
        for parent in (n.get("depends_on") or {}).get("nodes", []):
            out.setdefault(parent, []).append({"unique_id": uid, "resource_type": "unit_test", **n})
    return out


def _owner(n: dict[str, Any]) -> str | None:
    meta = {**(n.get("meta") or {}), **((n.get("config") or {}).get("meta") or {})}
    owner = meta.get("owner") or meta.get("owners")
    if isinstance(owner, list):
        owner = ", ".join(str(o) for o in owner)
    return n.get("group") or (str(owner) if owner else None)


def _grade(score: float) -> str:
    return "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 40 else "F"


# ---- health scorecards ----------------------------------------------------------------------------

def scorecards(project: dict[str, Any], days: int = 30) -> dict[str, Any]:
    m = artifacts.manifest(project)
    if not m:
        return {"built": False}
    models = _models(m)
    tests = _tests_by_model(m)
    now = datetime.now(timezone.utc)
    runs: dict[str, list[dict[str, Any]]] = {}
    for row in history(project, days):
        runs.setdefault(row["unique_id"], []).append(row)

    cards = []
    for uid, n in models.items():
        issues: list[dict[str, str]] = []
        # documentation
        cols = n.get("columns") or {}
        described = sum(1 for c in cols.values() if c.get("description"))
        doc = (10 if n.get("description") else 0) + (10 * described / len(cols) if cols else 0)
        if not n.get("description"):
            issues.append({"area": "documentation", "text": "Add a model description"})
        if not cols:
            issues.append({"area": "documentation", "text": "Document its columns in a .yml file"})
        elif described < len(cols):
            issues.append({"area": "documentation", "text": f"Describe {len(cols) - described} more column{'s' if len(cols) - described != 1 else ''}"})
        # tests
        mine = tests.get(uid, [])
        by_col: dict[str, set[str]] = {}
        for t in mine:
            name = ((t.get("test_metadata") or {}).get("name") or "").split(".")[-1]
            if t.get("column_name"):
                by_col.setdefault(t["column_name"].lower(), set()).add(name)
        has_pk = any({"unique", "not_null"} <= names for names in by_col.values()) or any(
            ((t.get("test_metadata") or {}).get("name") or "").endswith("unique_combination_of_columns") for t in mine)
        contract = bool((n.get("contract") or {}).get("enforced")) or any(t.get("resource_type") == "unit_test" for t in mine)
        test = (10 if mine else 0) + (10 if has_pk else 0) + (5 if contract else 0)
        if not mine:
            issues.append({"area": "tests", "text": "Add tests: at least unique and not_null on its key"})
        elif not has_pk:
            issues.append({"area": "tests", "text": "Test its primary key with unique and not_null"})
        # reliability: builds of the model and runs of its tests
        mine_ids = {uid} | {t["unique_id"] for t in mine}
        results = [r for i in mine_ids for r in runs.get(i, [])]
        if results:
            ok = sum(1 for r in results if r["status"] not in FAILED)
            rate = ok / len(results)
            reliability = 25 * rate
            if rate < 1:
                fails = len(results) - ok
                issues.append({"area": "reliability", "text": f"{fails} failed build{'s' if fails != 1 else ''} or test{'s' if fails != 1 else ''} in {days} days"})
        else:
            rate, reliability = None, 0.0
            issues.append({"area": "reliability", "text": f"Not built in the last {days} days"})
        # freshness
        built = [_parse(r["at"]) for r in runs.get(uid, []) if r["status"] == "success"]
        last = max((b for b in built if b), default=None)
        age_h = (now - last).total_seconds() / 3600 if last else None
        fresh = 15 if age_h is not None and age_h <= 24 else 8 if age_h is not None and age_h <= 24 * 7 else 0
        if age_h is not None and age_h > 24:
            issues.append({"area": "freshness", "text": f"Last built {round(age_h / 24)} days ago"})
        # ownership: an owner, the team that answers for it and its business domain
        own_info = governance.ownership(n, m.get("groups") or {})
        owner = _owner(n) or own_info["owner"]
        own = (9 if owner else 0) + (3 if own_info["team"] else 0) + (3 if own_info["domain"] else 0)
        if not owner:
            issues.append({"area": "ownership", "text": "Give it an owner: a group, or meta: {owner: ...}"})
        if not own_info["team"]:
            issues.append({"area": "ownership", "text": "Name its team: meta: {team: ...}"})
        if not own_info["domain"]:
            issues.append({"area": "ownership", "text": "Name its domain: meta: {domain: ...}"})
        score = round(doc + test + reliability + fresh + own)
        cards.append({
            "unique_id": uid, "name": n.get("name"), "path": n.get("original_file_path"),
            "materialized": (n.get("config") or {}).get("materialized"), "owner": owner,
            "score": score, "grade": _grade(score),
            "parts": {"documentation": round(doc), "tests": test, "reliability": round(reliability),
                      "freshness": fresh, "ownership": own},
            "success_rate": None if rate is None else round(100 * rate, 1),
            "last_built": last.isoformat(timespec="seconds") if last else None,
            "tests": len(mine), "issues": issues,
        })
    cards.sort(key=lambda c: (c["score"], c["name"] or ""))
    grades = {g: sum(1 for c in cards if c["grade"] == g) for g in "ABCDF"}
    by_area: dict[str, int] = {}
    for c in cards:
        for i in c["issues"]:
            by_area[i["area"]] = by_area.get(i["area"], 0) + 1
    owners: dict[str, list[int]] = {}
    for c in cards:
        owners.setdefault(c["owner"] or "No owner", []).append(c["score"])
    return {
        "built": True, "days": days,
        "score": round(statistics.mean(c["score"] for c in cards)) if cards else 0,
        "grade": _grade(statistics.mean(c["score"] for c in cards)) if cards else "F",
        "grades": grades, "issues_by_area": by_area,
        "unowned": sorted(c["name"] for c in cards if not c["owner"]),
        "owners": sorted(({"owner": k, "models": len(v), "score": round(statistics.mean(v))} for k, v in owners.items()),
                         key=lambda o: o["score"]),
        "models": cards,
    }


# ---- cost -----------------------------------------------------------------------------------------

def _cost(row: dict[str, Any], rates: dict[str, Any]) -> float:
    if row.get("bytes_billed") is not None:
        return row["bytes_billed"] / TIB * rates["per_tib"]
    return (row.get("execution_time") or 0) / 3600 * rates["per_hour"]


def cost(project: dict[str, Any], days: int = 30) -> dict[str, Any]:
    rates = cost_settings(project["id"])
    rows = history(project, days)
    m = artifacts.manifest(project) or {}
    names = {uid: n.get("name") for uid, n in artifacts.all_nodes(m).items()} if m else {}
    daily: dict[str, dict[str, float]] = {}
    nodes: dict[str, dict[str, Any]] = {}
    by_source = {"jobs": 0.0, "development": 0.0}
    seconds = total = 0.0
    billed = 0
    for r in rows:
        c = _cost(r, rates)
        secs = r.get("execution_time") or 0
        day = (r.get("at") or "")[:10]
        d = daily.setdefault(day, {"cost": 0.0, "seconds": 0.0})
        d["cost"] += c
        d["seconds"] += secs
        n = nodes.setdefault(r["unique_id"], {"unique_id": r["unique_id"], "name": names.get(r["unique_id"]) or r["unique_id"].split(".")[-1],
                                              "resource_type": r["resource_type"], "cost": 0.0, "seconds": 0.0, "runs": 0,
                                              "bytes_billed": 0})
        n["cost"] += c
        n["seconds"] += secs
        n["runs"] += 1
        n["bytes_billed"] += r.get("bytes_billed") or 0
        by_source["jobs" if str(r["workspace"]).startswith("env:") or r.get("job_run_id") else "development"] += c
        seconds += secs
        total += c
        billed += r.get("bytes_billed") or 0
    start = datetime.now(timezone.utc).date() - timedelta(days=days - 1)
    first = min((_parse(r.get("at")) for r in rows if _parse(r.get("at"))), default=None)
    span = max(1, min(days, (datetime.now(timezone.utc).date() - first.date()).days + 1)) if first else days
    series = [{"day": (start + timedelta(days=i)).isoformat(), **{k: round(v, 4) for k, v in
               daily.get((start + timedelta(days=i)).isoformat(), {"cost": 0.0, "seconds": 0.0}).items()}}
              for i in range(days)]
    top = sorted(nodes.values(), key=lambda n: (n["cost"], n["seconds"]), reverse=True)[:15]
    for n in top:
        n["cost"] = round(n["cost"], 4)
        n["seconds"] = round(n["seconds"], 1)
        n["share"] = round(100 * (n["cost"] / total if total else n["seconds"] / seconds if seconds else 0), 1)
    priced = rates["per_hour"] > 0 or billed > 0
    return {
        "days": days, "settings": rates, "priced": priced,
        "total": round(total, 2), "warehouse_hours": round(seconds / 3600, 2), "bytes_billed": billed,
        # extrapolate from the days that have runs, so a project set up last week isn't diluted
        "monthly_estimate": round(total / span * 30, 2),
        "span_days": span,
        "by_source": {k: round(v, 2) for k, v in by_source.items()},
        "daily": series, "top": top,
    }


# ---- performance and cost advisor -----------------------------------------------------------------

def advise(project: dict[str, Any], days: int = 30) -> dict[str, Any]:
    m = artifacts.manifest(project)
    if not m:
        return {"built": False, "recommendations": []}
    rates = cost_settings(project["id"])
    nodes = artifacts.all_nodes(m)
    children = m.get("child_map") or {}
    exposed = {p for e in (m.get("exposures") or {}).values() for p in (e.get("depends_on") or {}).get("nodes", [])}
    semantic = {p for s in (m.get("semantic_models") or {}).values() for p in (s.get("depends_on") or {}).get("nodes", [])}
    rows = history(project, days)
    now = datetime.now(timezone.utc)
    times: dict[str, list[tuple[datetime, float, dict[str, Any]]]] = {}
    for r in rows:
        at = _parse(r["at"])
        if at and r["status"] in ("success", "pass", "warn") and r.get("execution_time") is not None:
            times.setdefault(r["unique_id"], []).append((at, float(r["execution_time"]), r))
    recs: list[dict[str, Any]] = []

    def cost_of(uid: str) -> float:
        return sum(_cost(r, rates) for _, _, r in times.get(uid, []))

    def add(kind: str, uid: str, title: str, detail: str, action: str, impact: float, saving: float | None = None) -> None:
        n = nodes.get(uid) or {}
        recs.append({"kind": kind, "unique_id": uid, "name": n.get("name") or uid.split(".")[-1], "title": title,
                     "detail": detail, "action": action, "impact_seconds": round(impact, 1),
                     "monthly_saving": None if saving is None else round(saving, 2)})

    per_month = 30 / days if days else 1
    for uid, series in times.items():
        n = nodes.get(uid)
        if not n:
            continue
        rtype = n.get("resource_type")
        mat = (n.get("config") or {}).get("materialized")
        durations = [d for _, d, _ in series]
        median = statistics.median(durations)
        total = sum(durations)
        kids = [c for c in children.get(uid, []) if (nodes.get(c) or {}).get("resource_type") in ("model", "snapshot")]
        # 1. a slow table rebuilt from scratch each run could be incremental
        if rtype == "model" and mat == "table" and median >= 60 and len(series) >= 2:
            add("incremental", uid, "Make it incremental",
                f"Rebuilds the whole table in {median:.0f} s (median of {len(series)} runs).",
                "Materialize as incremental with a unique_key and an is_incremental() filter on its newest rows.",
                total * per_month * 0.7, cost_of(uid) * per_month * 0.7)
        # 2. it got slower
        recent = [d for at, d, _ in series if at >= now - timedelta(days=7)]
        before = [d for at, d, _ in series if at < now - timedelta(days=7)]
        if len(recent) >= 2 and len(before) >= 2:
            new, old = statistics.median(recent), statistics.median(before)
            if new >= 10 and new > old * 1.5:
                add("regression", uid, "Got slower",
                    f"Median {new:.0f} s this week, up from {old:.0f} s before ({(new / old - 1) * 100:.0f}% slower).",
                    "Check recent changes to its SQL and its upstream row counts; compare the compiled SQL in Runs.",
                    (new - old) * len(recent) * 30 / 7)
        # 3. a heavy view read by several models: computed again by each of them
        if rtype == "model" and mat == "view" and len(kids) >= 3:
            downstream = sum(statistics.median([d for _, d, _ in times[c]]) for c in kids if c in times)
            if downstream >= 30:
                add("materialize", uid, "Materialize as a table",
                    f"A view read by {len(kids)} models that together take {downstream:.0f} s; each one re-runs its SQL.",
                    "Materialize it as a table (or incremental) so the work is done once per run.", downstream / 2)
        # 4. a slow test
        if rtype == "test" and median >= 30:
            add("slow_test", uid, "Speed up a slow test",
                f"Takes {median:.0f} s per run.",
                "Add a where config to test only recent rows, or run it less often with a tag in a separate job.",
                total * per_month * 0.5, cost_of(uid) * per_month * 0.5)
    # 5. built and paid for, but nothing reads it
    for uid, n in nodes.items():
        if n.get("resource_type") != "model" or (n.get("config") or {}).get("materialized") not in ("table", "incremental"):
            continue
        if uid in exposed or uid in semantic or any(not c.startswith("test.") for c in children.get(uid, [])):
            continue
        if uid not in times:
            continue
        secs = sum(d for _, d, _ in times[uid])
        if secs / max(1, len(times[uid])) >= 5:
            add("unused", uid, "Nothing downstream uses it",
                f"No model, exposure or metric reads it, yet it takes {secs / len(times[uid]):.0f} s per run.",
                "Declare the dashboard that reads it as an exposure, or stop building it (disable it or move it to a less frequent job).",
                secs * per_month, cost_of(uid) * per_month)
    recs.sort(key=lambda r: (r["monthly_saving"] or 0, r["impact_seconds"]), reverse=True)
    slowest = sorted(({"unique_id": uid, "name": (nodes.get(uid) or {}).get("name") or uid.split(".")[-1],
                       "resource_type": (nodes.get(uid) or {}).get("resource_type"),
                       "materialized": ((nodes.get(uid) or {}).get("config") or {}).get("materialized"),
                       "median_seconds": round(statistics.median([d for _, d, _ in s]), 1),
                       "runs": len(s)} for uid, s in times.items() if uid in nodes),
                     key=lambda x: x["median_seconds"], reverse=True)[:10]
    return {"built": True, "days": days, "currency": rates["currency"], "recommendations": recs, "slowest": slowest}
