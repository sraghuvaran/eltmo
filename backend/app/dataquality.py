"""Data quality on top of dbt tests, Elementary and profiles.

Nothing here re-implements a test framework. dbt runs the tests, Elementary (an open-source dbt package)
watches for anomalies, dbt-expectations supplies richer checks. Eltmo adds the parts around them:

* suggested tests, derived from a model's latest profile and from what it already tests,
* Elementary monitors (volume, freshness, schema changes, column anomalies) that a user switches on from
  the UI, written into the model's YAML file with comments kept (ruamel.yaml),
* a drill-down from a failed test to the rows that fail,
* a quality score per model, domain and project, kept as a daily history.
"""
from __future__ import annotations

import io
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import artifacts, profiling, sqlquery, store

try:  # round-trip YAML keeps the team's comments and layout
    from ruamel.yaml import YAML
except ImportError:  # pragma: no cover - listed in requirements.txt
    YAML = None  # type: ignore[assignment,misc]


class QualityError(ValueError):
    pass


KEY_NAME = re.compile(r"(^id$|_id$|_key$|_uuid$|_sk$|^pk_)", re.I)
NON_NEGATIVE = re.compile(r"(amount|price|qty|quantity|count|total|cost|revenue|rate|sales|units|balance)", re.I)
TS_NAME = re.compile(r"(updated|created|loaded|ingested|inserted|modified|event|order|_at$|_ts$|timestamp|date)", re.I)
MONITORS = {
    "volume_anomalies": {"scope": "model", "label": "Volume",
                         "text": "Alert when the number of new rows per day is unusually high or low"},
    "freshness_anomalies": {"scope": "model", "label": "Freshness",
                            "text": "Alert when new data arrives later than it usually does"},
    "schema_changes": {"scope": "model", "label": "Schema changes",
                       "text": "Alert when columns are added, removed or change type"},
    "column_anomalies": {"scope": "column", "label": "Column metrics",
                         "text": "Alert when a column's null rate, min, max or average drifts"},
    "dimension_anomalies": {"scope": "model", "label": "Dimension volume",
                            "text": "Alert when the share of rows per category shifts"},
}
COLUMN_METRICS = {"number": ["null_count", "zero_count", "min", "max", "average"],
                  "text": ["null_count", "missing_count", "min_length", "max_length"],
                  "time": ["null_count"], "bool": ["null_count"], "uuid": ["null_count"], "other": ["null_count"]}


# ---- what the project has -----------------------------------------------------------------------------

def _dbt_minor(m: dict[str, Any]) -> tuple[int, int]:
    found = re.match(r"(\d+)\.(\d+)", str((m.get("metadata") or {}).get("dbt_version") or ""))
    return (int(found.group(1)), int(found.group(2))) if found else (1, 8)


def _tests(m: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Tests of the project by the unique id of the node they are attached to."""
    out: dict[str, list[dict[str, Any]]] = {}
    for uid, n in (m.get("nodes") or {}).items():
        if n.get("resource_type") != "test":
            continue
        meta = n.get("test_metadata") or {}
        target = n.get("attached_node") or next(iter((n.get("depends_on") or {}).get("nodes") or []), None)
        if target:
            out.setdefault(target, []).append({
                "unique_id": uid, "name": n.get("name"), "test": meta.get("name") or "singular",
                "namespace": meta.get("namespace"), "column": n.get("column_name"), "kwargs": meta.get("kwargs") or {},
                "severity": (n.get("config") or {}).get("severity"),
                "store_failures": bool((n.get("config") or {}).get("store_failures")),
            })
    return out


def _has_package(m: dict[str, Any], package: str) -> bool:
    prefix = f"macro.{package}."
    return any(k.startswith(prefix) for k in (m.get("macros") or {}))


def packages(m: dict[str, Any]) -> dict[str, bool]:
    return {p: _has_package(m, p) for p in ("elementary", "dbt_expectations", "dbt_utils")}


# how each package is written in packages.yml / dependencies.yml (hub name, git URL or folder)
_DECLARED_AS = {"elementary": ("elementary", "dbt-data-reliability"), "dbt_expectations": ("dbt-expectations", "dbt_expectations"),
                "dbt_utils": ("dbt-utils", "dbt_utils")}


def declared(project: dict[str, Any]) -> dict[str, bool]:
    """Which packages the project's packages.yml (or dependencies.yml) lists, whether or not dbt has installed
    them and a manifest has loaded them yet. Lets the page say "added, not built yet" instead of "not in this project"."""
    from . import packages as pk

    try:
        names = [str(e.get("name") or "").lower() for e in pk.read(project)["packages"]]
    except Exception:  # noqa: BLE001 - an unreadable packages file: nothing is declared
        names = []
    return {p: any(any(a in n for a in aliases) for n in names) for p, aliases in _DECLARED_AS.items()}


# ---- suggested tests ------------------------------------------------------------------------------------

def _entry(test: str, column: str | None, args: dict[str, Any] | None, reason: str, confidence: str,
           package: str | None = None, have: bool = True) -> dict[str, Any]:
    return {"test": test, "column": column, "args": args or {}, "reason": reason, "confidence": confidence,
            "package": package, "package_installed": have}


def suggest(project: dict[str, Any], uid: str) -> dict[str, Any]:
    """Tests worth adding to a node, from its newest profile, skipping what it already tests."""
    m = artifacts.manifest(project)
    if not m:
        raise QualityError("Build the project first so Eltmo can read its manifest")
    node = profiling.nodes(project).get(uid)
    if not node:
        raise QualityError("That node has no table in the warehouse")
    env = (project.get("environment") or {}).get("name") or "Development"
    profiles = store.list_profiles(project["id"], uid, 1, env)
    if not profiles:
        return {"profiled": False, "suggestions": [], "existing": []}
    prof = profiles[0]
    have = packages(m)
    existing = _tests(m).get(uid, [])
    covered = {(t["column"], t["test"]) for t in existing}
    sampled = prof["sampled"]
    n = prof["row_count"] or 0
    out: list[dict[str, Any]] = []
    models = {u: x for u, x in (m.get("nodes") or {}).items() if x.get("resource_type") == "model"}
    for c in prof["columns"]:
        name, kind, nn = c["name"], c["kind"], c.get("non_null") or 0
        if not nn:
            continue
        key = bool(KEY_NAME.search(name))
        if c.get("null_pct") == 0 and (name, "not_null") not in covered and n >= 1:
            out.append(_entry("not_null", name, None, f"No nulls in {'a sample of ' if sampled else ''}"
                              f"{prof['sample_rows']:,} rows", "medium" if sampled else "high"))
        if key and c.get("distinct") == nn and nn > 1 and (name, "unique") not in covered:
            out.append(_entry("unique", name, None, f"Every one of {nn:,} values is different"
                              + (" in the sample" if sampled else ""), "medium" if sampled else "high"))
        top = c.get("top") or []
        if kind == "text" and 1 < (c.get("distinct") or 0) <= profiling.TOP_N and len(top) == c["distinct"] \
                and not sampled and (name, "accepted_values") not in covered:
            out.append(_entry("accepted_values", name, {"values": [t["value"] for t in top]},
                              f"Only {c['distinct']} distinct values: {', '.join(t['value'] for t in top)}", "medium"))
        if kind == "number" and not c.get("negatives") and (c.get("min") or 0) >= 0 and NON_NEGATIVE.search(name):
            pkg = "dbt_utils" if have["dbt_utils"] or not have["dbt_expectations"] else "dbt_expectations"
            test = "accepted_range" if pkg == "dbt_utils" else "expect_column_values_to_be_between"
            if (name, test) not in covered:
                out.append(_entry(test, name, {"min_value": 0}, "Never negative so far", "low", pkg, have[pkg]))
        if key and name.lower() not in ("id",) and (name, "relationships") not in covered:
            base = re.sub(r"_(id|key|uuid|sk)$", "", name.lower())
            target = next((u for u, x in models.items() if x["name"].lower() in (base, base + "s", "dim_" + base,
                                                                                  "dim_" + base + "s", "stg_" + base + "s")
                           and u != uid and x["name"].lower() != node["name"].lower()), None)
            if target:
                tcols = {k.lower() for k in (models[target].get("columns") or {})}
                field = name if name.lower() in tcols else "id" if "id" in tcols else None
                if field:
                    out.append(_entry("relationships", name,
                                      {"to": f"ref('{models[target]['name']}')", "field": field},
                                      f"Looks like a key of {models[target]['name']}", "low"))
    order = {"high": 0, "medium": 1, "low": 2}
    out.sort(key=lambda s: (order[s["confidence"]], s["column"] or ""))
    return {"profiled": True, "profile_id": prof["id"], "profiled_at": prof["profiled_at"], "sampled": sampled,
            "suggestions": out, "existing": existing, "packages": have}


# ---- Elementary monitors -----------------------------------------------------------------------------------

def monitors(project: dict[str, Any], uid: str) -> dict[str, Any]:
    """The Elementary monitors a node has and the ones it could have, with a recommended timestamp column."""
    m = artifacts.manifest(project)
    if not m:
        raise QualityError("Build the project first so Eltmo can read its manifest")
    if uid not in profiling.nodes(project):
        raise QualityError("That node has no table in the warehouse")
    have = packages(m)
    existing = [t for t in _tests(m).get(uid, []) if t["namespace"] == "elementary" or t["test"] in MONITORS]
    env = (project.get("environment") or {}).get("name") or "Development"
    profs = store.list_profiles(project["id"], uid, 1, env)
    cols = profs[0]["columns"] if profs else []
    times = [c for c in cols if c["kind"] == "time"]
    times.sort(key=lambda c: (0 if re.search(r"(updated|loaded|ingested|inserted|modified)", c["name"], re.I)
                              else 1 if TS_NAME.search(c["name"]) else 2, c["name"]))
    ts = times[0]["name"] if times else None
    present = {t["test"] for t in existing}
    avail = []
    for key, spec in MONITORS.items():
        if key in present and spec["scope"] == "model":
            continue
        args: dict[str, Any] = {"anomaly_sensitivity": 3}
        if key in ("volume_anomalies", "freshness_anomalies", "column_anomalies") and ts:
            args["timestamp_column"] = ts
        if key == "schema_changes":
            args = {}
        if key == "column_anomalies":
            continue  # offered per column below
        if key == "dimension_anomalies":
            dims = [c["name"] for c in cols if c["kind"] in ("text", "bool") and 1 < (c.get("distinct") or 0) <= 10]
            if not dims:
                continue
            args["dimensions"] = dims[:1]
        avail.append({"test": key, **spec, "args": args, "column": None,
                      "needs_timestamp": key in ("freshness_anomalies",) and not ts})
    for c in cols:
        if c["kind"] in ("number", "text") and c.get("non_null") and not any(
                t["test"] == "column_anomalies" and t["column"] == c["name"] for t in existing):
            args = {"column_anomalies": COLUMN_METRICS[c["kind"]], "anomaly_sensitivity": 3}
            if ts:
                args["timestamp_column"] = ts
            avail.append({"test": "column_anomalies", **MONITORS["column_anomalies"], "args": args,
                          "column": c["name"], "needs_timestamp": False})
    return {"installed": have["elementary"], "declared": declared(project)["elementary"], "packages": have,
            "existing": existing, "available": avail,
            "timestamp_column": ts, "profiled": bool(profs)}


# ---- writing tests into YAML --------------------------------------------------------------------------------

def _yaml() -> Any:
    if YAML is None:
        raise QualityError("ruamel.yaml is not installed on the server")
    y = YAML()
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    y.width = 4096
    return y


def _find_file(project: dict[str, Any], uid: str, m: dict[str, Any]) -> tuple[Path, str, str]:
    """(yaml file, top-level key, entry name) that describes this node, or where a new one belongs."""
    root = Path(project["path"]).resolve()
    nodes = m.get("nodes") or {}
    if uid in (m.get("sources") or {}):
        s = m["sources"][uid]
        return root / s["original_file_path"], "sources", s["source_name"]
    n = nodes[uid]
    kind = {"model": "models", "seed": "seeds", "snapshot": "snapshots"}[n["resource_type"]]
    patch = n.get("patch_path")
    if patch:
        return root / patch.split("://", 1)[-1], kind, n["name"]
    folder = (root / n["original_file_path"]).parent
    old = folder / f"_{n['name']}__datakiln.yml"  # made before the rename: keep adding to it
    return old if old.exists() else folder / f"_{n['name']}__eltmo.yml", kind, n["name"]


def _arg_style(m: dict[str, Any]) -> str:
    major, minor = _dbt_minor(m)
    return "arguments" if (major, minor) >= (1, 10) else "flat"


def _test_item(test: str, package: str | None, args: dict[str, Any], style: str, namespace: str | None = None) -> Any:
    name = f"{namespace}.{test}" if namespace else f"{package}.{test}" if package else test
    if not args:
        return name
    return {name: ({"arguments": dict(args)} if style == "arguments" else dict(args))}


def _name_of(item: Any) -> str:
    return str(item if isinstance(item, str) else next(iter(item)))


def apply_tests(project: dict[str, Any], uid: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Add tests to the node's YAML. Each item: {test, column?, args?, package?}. Returns what changed."""
    if project.get("read_only"):
        raise QualityError("This environment is read-only; switch to your development workspace to edit files")
    m = artifacts.manifest(project)
    if not m or (uid not in (m.get("nodes") or {}) and uid not in (m.get("sources") or {})):
        raise QualityError("That node is not in the project's manifest")
    if not items:
        raise QualityError("Choose at least one test")
    path, kind, entry_name = _find_file(project, uid, m)
    root = Path(project["path"]).resolve()
    if not path.resolve().is_relative_to(root):
        raise QualityError("That YAML file is outside the project")
    y = _yaml()
    doc = y.load(path.read_text()) if path.exists() else None
    if doc is None:
        doc = {"version": 2}
    if kind == "sources":
        owner = next((s for s in doc.get("sources") or [] if s.get("name") == entry_name), None)
        if owner is None:
            raise QualityError(f"Source {entry_name} was not found in {path.name}")
        table = (m["sources"][uid]).get("name")
        entry = next((t for t in owner.get("tables") or [] if t.get("name") == table), None)
        if entry is None:
            raise QualityError(f"Table {table} was not found in {path.name}")
    else:
        entries = doc.setdefault(kind, [])
        entry = next((e for e in entries if e.get("name") == entry_name), None)
        if entry is None:
            entry = {"name": entry_name}
            entries.append(entry)
    style = _arg_style(m)
    key_of = lambda target: next((k for k in ("data_tests", "tests") if k in target), None)  # noqa: E731
    default_key = "data_tests" if _dbt_minor(m) >= (1, 8) else "tests"
    added, skipped = [], []
    for it in items:
        test = str(it.get("test") or "").strip()
        if not re.fullmatch(r"[A-Za-z_][\w]*", test):
            raise QualityError(f"{test!r} is not a test name")
        column = it.get("column")
        package = it.get("package") or None
        if package and not re.fullmatch(r"[A-Za-z_]\w*", str(package)):
            raise QualityError("Bad package name")
        namespace = "elementary" if test in MONITORS else None
        if column:
            cols = entry.setdefault("columns", [])
            target = next((c for c in cols if str(c.get("name")).lower() == str(column).lower()), None)
            if target is None:
                target = {"name": column}
                cols.append(target)
        else:
            target = entry
        key = key_of(target) or default_key
        lst = target.setdefault(key, [])
        want = _test_item(test, package, it.get("args") or {}, style, namespace)
        if any(_name_of(x) == _name_of(want) for x in lst):
            skipped.append({"test": test, "column": column, "why": "already there"})
            continue
        lst.append(want)
        added.append({"test": test, "column": column})
    if added:
        buf = io.StringIO()
        y.dump(doc, buf)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(buf.getvalue())
    return {"file": str(path.relative_to(root)), "added": added, "skipped": skipped}


# ---- failing rows ------------------------------------------------------------------------------------------

def _test_sql(project: dict[str, Any], node: dict[str, Any]) -> str | None:
    code = node.get("compiled_code") or node.get("compiled_sql")
    if code:
        return code
    root = Path(project["path"])
    candidates = []
    if node.get("compiled_path"):
        candidates.append(root / node["compiled_path"])
    pkg, path, name = node.get("package_name"), node.get("original_file_path"), node.get("name")
    if pkg and path and name:
        candidates.append(artifacts.target_dir(project) / "compiled" / pkg / path / f"{name}.sql")
    for c in candidates:
        try:
            if c.is_file():
                return c.read_text()
        except OSError:
            continue
    return None


def failing_rows(project: dict[str, Any], test_uid: str, limit: int = 50) -> dict[str, Any]:
    """Run a test's SQL read-only and return the rows that make it fail."""
    m = artifacts.manifest(project)
    node = ((m or {}).get("nodes") or {}).get(test_uid)
    if not node or node.get("resource_type") != "test":
        raise QualityError("That is not a test in the manifest")
    stored = node.get("relation_name") if (node.get("config") or {}).get("store_failures") else None
    sql = _test_sql(project, node)
    source = "stored failures" if stored else "test query"
    if stored:
        run = f"select * from {stored}"
    elif sql:
        run = sql.strip().rstrip(";")
    else:
        raise QualityError("Eltmo has no SQL for this test yet. Run dbt compile (or dbt test) first.")
    limit = max(1, min(int(limit), 200))
    try:
        res = sqlquery.execute(project, run, limit)
        total = None
        if not stored:
            try:
                total = int(sqlquery.execute(project, f"select count(*) as n from ({run}) as failing", 1)["rows"][0][0])
            except sqlquery.QueryError:
                total = None
    except sqlquery.QueryError as exc:
        raise QualityError(str(exc)) from exc
    tm = node.get("test_metadata") or {}
    return {"test": node.get("name"), "kind": tm.get("name") or "singular", "column": node.get("column_name"),
            "model": next(iter((node.get("depends_on") or {}).get("nodes") or []), None), "source": source,
            "total": total if total is not None else res["row_count"] if not res["truncated"] else None,
            "columns": res["columns"], "rows": res["rows"], "truncated": res["truncated"], "sql": run,
            "kwargs": tm.get("kwargs") or {}}


# ---- quality scores ------------------------------------------------------------------------------------------

def _grade(score: float) -> str:
    return "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 40 else "F"


def _domain(n: dict[str, Any], root: str | None) -> str:
    meta = {**(n.get("meta") or {}), **((n.get("config") or {}).get("meta") or {})}
    if meta.get("domain"):
        return str(meta["domain"])
    if n.get("group"):
        return str(n["group"])
    parts = Path(n.get("original_file_path") or "").parts
    marts = [p for p in parts[1:-1] if p.lower() not in ("staging", "intermediate", "marts", "models")]
    if marts:
        return marts[0]
    return "unassigned"


def scores(project: dict[str, Any], status: dict[str, dict[str, Any]], snapshot: bool = False) -> dict[str, Any]:
    """Data quality score (0-100) of every model, rolled up by domain and for the project.

    Per model: 40 test results (share of its tests whose latest run passed), 25 test coverage (key tested,
    columns with a test), 15 Elementary monitors (volume, freshness, schema), 20 profile (recent, and no
    drift flagged since the previous one).
    """
    m = artifacts.manifest(project)
    if not m:
        return {"built": False}
    root = (m.get("metadata") or {}).get("project_name")
    tests = _tests(m)
    env = (project.get("environment") or {}).get("name") or "Development"
    latest = store.latest_profiles(project["id"], env)
    now = datetime.now(timezone.utc)
    cards = []
    for uid, n in (m.get("nodes") or {}).items():
        if n.get("resource_type") != "model" or n.get("package_name") != root:
            continue
        mine = tests.get(uid, [])
        results = [status[t["unique_id"]]["status"] for t in mine if t["unique_id"] in status]
        issues: list[str] = []
        if mine and results:
            ok = sum(1 for s in results if s in ("pass", "success", "warn"))
            tests_part = 40 * ok / len(results)
            if ok < len(results):
                issues.append(f"{len(results) - ok} of {len(results)} tests failing")
        elif mine:
            tests_part = 20.0
            issues.append("Tests have not run yet")
        else:
            tests_part = 0.0
            issues.append("No tests")
        cols = n.get("columns") or {}
        tested = {t["column"].lower() for t in mine if t["column"]}
        by_col: dict[str, set[str]] = {}
        for t in mine:
            if t["column"]:
                by_col.setdefault(t["column"].lower(), set()).add(t["test"])
        has_key = any({"unique", "not_null"} <= s for s in by_col.values()) or any(
            t["test"] in ("unique_combination_of_columns", "expect_compound_columns_to_be_unique") for t in mine)
        col_names = {k.lower() for k in cols}
        pool = col_names or tested
        cover = 10 * len(tested & pool) / len(pool) if pool else (10 if mine else 0)
        coverage = (15 if has_key else 0) + cover
        if not has_key:
            issues.append("Key not tested (unique + not_null)")
        monitors_found = {t["test"] for t in mine if t["namespace"] == "elementary" or t["test"] in MONITORS}
        mon = min(15, 8 * len(monitors_found & {"volume_anomalies", "freshness_anomalies", "schema_changes"}))
        if not monitors_found:
            issues.append("No anomaly monitors")
        prof = latest.get(uid)
        prof_part = 0.0
        if prof:
            age = (now - datetime.fromisoformat(prof["profiled_at"])).days
            prof_part = 10 if age <= 7 else 5 if age <= 30 else 0
            if age > 7:
                issues.append(f"Profile is {age} days old")
            drift = profiling.changes(
                (store.list_profiles(project["id"], uid, 2, env) + [None, None])[1], prof)
            if any(c["level"] in ("warn", "bad") for c in drift):
                issues.append(drift[0]["text"])
            else:
                prof_part += 10
        else:
            issues.append("Never profiled")
        score = round(tests_part + coverage + mon + prof_part)
        cards.append({"unique_id": uid, "name": n.get("name"), "domain": _domain(n, root), "score": score,
                      "grade": _grade(score), "tests": len(mine), "failing": sum(1 for s in results if s in ("fail", "error")),
                      "parts": {"tests": round(tests_part), "coverage": round(coverage), "monitors": mon,
                                "profile": round(prof_part)}, "issues": issues,
                      "profiled_at": prof["profiled_at"] if prof else None})
    cards.sort(key=lambda c: (c["score"], c["name"] or ""))
    doms: dict[str, list[dict[str, Any]]] = {}
    for c in cards:
        doms.setdefault(c["domain"], []).append(c)
    domains = sorted(({"domain": d, "models": len(v), "score": round(sum(x["score"] for x in v) / len(v)),
                       "failing_tests": sum(x["failing"] for x in v),
                       "worst": [x["name"] for x in v[:3]]} for d, v in doms.items()), key=lambda d: d["score"])
    for d in domains:
        d["grade"] = _grade(d["score"])
    total = round(sum(c["score"] for c in cards) / len(cards)) if cards else 0
    if snapshot and cards:
        store.save_quality_snapshot(project["id"], now.date().isoformat(), total,
                                    {d["domain"]: d["score"] for d in domains}, env)
    return {"built": True, "environment": env, "score": total, "grade": _grade(total), "models": cards,
            "domains": domains, "history": [{"day": s["day"], "score": s["score"]}
                                           for s in store.list_quality_snapshots(project["id"], environment=env)],
            "profiled": sum(1 for c in cards if c["profiled_at"]), "weights": {
                "tests": 40, "coverage": 25, "monitors": 15, "profile": 20}}


def snapshot_all() -> None:
    """Once a day, per project and environment: keep the quality score so the page can chart it."""
    from . import environments

    today = datetime.now(timezone.utc).date().isoformat()
    for project in store.list_projects():
        views = [("Development", lambda p=project: (environments.dev_view(p, None, create=False),
                                                    store.latest_node_status(p["id"], "main")))]
        for env in store.list_environments(project["id"]):
            if env["kind"] != "development":
                views.append((env["name"], lambda p=project, e=env: (
                    environments.deploy_view(p, e, create=False), store.latest_node_status(p["id"], f"env:{e['name']}"))))
        for name, make in views:
            try:
                if any(s["day"] == today for s in store.list_quality_snapshots(project["id"], 1, name)):
                    continue
                view, status = make()
                if artifacts.manifest(view):
                    scores(view, status, snapshot=True)
            except Exception:  # noqa: BLE001 - never stop the other projects or environments
                continue
