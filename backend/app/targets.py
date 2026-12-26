"""Quality targets: what "good enough" means for a group of models, and whether they meet it.

Targets live in the repository, in `quality-targets.yml` in the app's folder (repofiles.py), so a change goes through the same
pull request as the models. Each target selects models and states objectives; the Data quality page
shows a scorecard per target for the picked environment, and a missed target shows up on the Issues page.

    targets:
      - name: finance-marts            # stable id
        title: Finance marts
        owner: ana                     # optional
        critical: true                 # a miss pages on-call like a failing issue (default: a warning)
        select:                        # every key narrows; a list means any of
          domain: finance              # meta.domain, dbt group or folder under models/
          # group, tag, path, owner, team, models: [a, b], product: <meta.data_product>
        objectives:
          min_quality_score: 85        # average data quality score of the models
          min_test_pass_pct: 100       # share of tests whose latest result passes
          max_failing_tests: 0
          min_test_coverage_pct: 100   # share of models with at least one test
          max_age_hours: 24            # every model built successfully within this long
          min_build_success_pct: 98    # share of the last 30 builds of each model that succeeded
          max_open_issues: 0           # models with a failing or warning signal

Targets of a data product live in the product's own file (`products/<name>.yml`, key `targets:`), with the same
objectives (and optional `critical: true`), and apply to the product's models. This file is for groups that are
not products. `select: {product: <name>}` here also resolves a product by name, so one place per target is enough.

It only needs dbt results: no objective depends on Elementary. The quality score includes monitor
points that are zero where Elementary is not installed (for example on DuckDB), so a target on the
score alone is stricter there; use the test and freshness objectives to keep it independent.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import yaml

from . import alerts, artifacts, dataquality, entity_health, files, governance, products, repofiles, store

FILE = "quality-targets.yml"
MAX_MODELS = 400
OBJECTIVES: dict[str, tuple[str, str, bool]] = {
    # key: (label, unit, higher_is_better)
    "min_quality_score": ("Quality score", "", True),
    "min_test_pass_pct": ("Tests passing", "%", True),
    "max_failing_tests": ("Failing tests", "", False),
    "min_test_coverage_pct": ("Models with tests", "%", True),
    "max_age_hours": ("Oldest build", " h", False),
    "min_build_success_pct": ("Builds succeeding (last 30)", "%", True),
    "max_open_issues": ("Models with issues", "", False),
}
SELECT_KEYS = ("models", "domain", "group", "tag", "path", "owner", "team", "product")
NAME_OK = __import__("re").compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$")


class TargetError(ValueError):
    pass


def file_of(project: dict[str, Any]) -> str:
    return repofiles.locate(project["path"], FILE)


def load(project: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        raw = yaml.safe_load(files.read(project, file_of(project))) or {}
    except (files.FileError, yaml.YAMLError):
        return []
    items = raw.get("targets") if isinstance(raw, dict) else None
    return [t for t in items or [] if isinstance(t, dict) and t.get("name")]


def validate(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out, seen = [], set()
    for t in items:
        name = str(t.get("name") or "").strip().lower()
        if not NAME_OK.match(name):
            raise TargetError(f"Target name {name!r} must be lowercase letters, digits, - or _")
        if name in seen:
            raise TargetError(f"Two targets are called {name}")
        seen.add(name)
        select = {k: v for k, v in (t.get("select") or {}).items() if k in SELECT_KEYS and v not in (None, "", [])}
        bad = [k for k in (t.get("select") or {}) if k not in SELECT_KEYS]
        if bad:
            raise TargetError(f"Unknown selector {bad[0]!r} in {name}; use {', '.join(SELECT_KEYS)}")
        if not select:
            raise TargetError(f"{name} must select something (for example a domain, group, tag or list of models)")
        obj: dict[str, float] = {}
        for k, v in (t.get("objectives") or {}).items():
            if k not in OBJECTIVES:
                raise TargetError(f"Unknown objective {k!r} in {name}; use {', '.join(OBJECTIVES)}")
            if v in (None, ""):
                continue
            try:
                obj[k] = float(v)
            except (TypeError, ValueError) as exc:
                raise TargetError(f"{name}: {k} must be a number") from exc
            if obj[k] < 0 or (k.endswith("_pct") or k == "min_quality_score") and obj[k] > 100:
                raise TargetError(f"{name}: {k} is out of range")
        if not obj:
            raise TargetError(f"{name} needs at least one objective")
        out.append({"name": name, "title": str(t.get("title") or name)[:80], "owner": (str(t["owner"]) if t.get("owner") else None),
                    "critical": bool(t.get("critical")), "select": select, "objectives": obj})
    return out


def save(project: dict[str, Any], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clean = validate(items)
    body = {"targets": [{k: v for k, v in t.items() if v not in (None, False)} for t in clean]}
    header = "# Quality targets. See docs/quality-targets.md. Reviewed through pull requests like the models.\n"
    files.write(project, file_of(project), header + yaml.safe_dump(body, sort_keys=False))
    return clean


def product_targets(project: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Targets written in data product files, as targets over the product's models, and what was wrong
    with the ones that could not be used."""
    out, problems = [], []
    m = artifacts.manifest(project) or {}
    for p in products.read_all(project):
        doc = p.get("doc") or {}
        raw = doc.get("targets")
        if not isinstance(raw, dict) or not raw:
            continue
        name = f"product-{p['name']}"
        try:
            t = validate([{"name": re.sub(r"[^a-z0-9_\-]+", "-", name.lower()).strip("-")[:64],
                           "title": f"{doc.get('title') or p['name']} (data product)",
                           "owner": doc.get("owner"), "critical": raw.get("critical"),
                           "select": {"models": ["_"]},  # replaced below by the product's models
                           "objectives": {k: v for k, v in raw.items() if k not in ("critical", "owner")}}])[0]
        except TargetError as exc:
            problems.append(f"{p['file']}: {exc}")
            continue
        uids, _missing = products.resolve(m, products._names(doc.get("models")))  # noqa: SLF001
        t["select"] = {"_uids": uids}
        t["product"] = p["name"]
        out.append(t)
    return out, problems


def all_targets(project: dict[str, Any]) -> list[dict[str, Any]]:
    mine = validate(load(project))
    taken = {t["name"] for t in mine}
    return mine + [t for t in product_targets(project)[0] if t["name"] not in taken]


def _as_list(v: Any) -> list[str]:
    return [str(x).lower() for x in (v if isinstance(v, list) else [v])]


def select_models(m: dict[str, Any], select: dict[str, Any], project: dict[str, Any] | None = None) -> list[tuple[str, dict[str, Any]]]:
    """Models of the project that match every selector."""
    if "_uids" in select:  # a data product's own list of models
        nodes = m.get("nodes") or {}
        return [(u, nodes[u]) for u in select["_uids"] if u in nodes and nodes[u].get("resource_type") == "model"][:MAX_MODELS]
    in_product: set[str] = set()
    if "product" in select and project is not None:
        wanted = set(_as_list(select["product"]))
        for p in products.read_all(project):
            if p["name"].lower() in wanted and p.get("doc"):
                in_product |= set(products.resolve(m, products._names(p["doc"].get("models")))[0])  # noqa: SLF001
    root = (m.get("metadata") or {}).get("project_name")
    groups = m.get("groups") or {}
    out = []
    for uid, n in (m.get("nodes") or {}).items():
        if n.get("resource_type") != "model" or n.get("package_name") not in (root, None):
            continue
        meta = {**(n.get("meta") or {}), **((n.get("config") or {}).get("meta") or {})}
        own = governance.ownership(n, groups)
        checks = {
            "models": lambda v: str(n.get("name") or "").lower() in _as_list(v),
            "domain": lambda v: dataquality._domain(n, root).lower() in _as_list(v),  # noqa: SLF001
            "group": lambda v: str(n.get("group") or "").lower() in _as_list(v),
            "tag": lambda v: bool({str(t).lower() for t in (n.get("tags") or [])} & set(_as_list(v))),
            "path": lambda v: any(str(n.get("original_file_path") or "").startswith(p) for p in [str(x) for x in (v if isinstance(v, list) else [v])]),
            "owner": lambda v: str(own.get("owner") or "").lower() in _as_list(v),
            "team": lambda v: str(own.get("team") or "").lower() in _as_list(v),
            "product": lambda v: uid in in_product or str(meta.get("data_product") or "").lower() in _as_list(v),
        }
        if all(checks[k](v) for k, v in select.items() if k in checks):
            out.append((uid, n))
    return out[:MAX_MODELS]


def _age_hours(ts: str | None, now: datetime) -> float | None:
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (now - (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))).total_seconds() / 3600


def evaluate(project: dict[str, Any], status: dict[str, dict[str, Any]], items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    m = artifacts.manifest(project)
    items = all_targets(project) if items is None else items
    if not m:
        return {"built": False, "targets": []}
    env = (project.get("environment") or {}).get("name") or "Development"
    now = datetime.now(timezone.utc)
    tests = dataquality._tests(m)  # noqa: SLF001
    need = {k for t in items for k in t["objectives"]}
    cards = {c["unique_id"]: c for c in (dataquality.scores(project, status).get("models") or [])} if "min_quality_score" in need else {}
    health = entity_health.compute(project, status)["entities"] if "max_open_issues" in need else {}
    scopes = None
    out = []
    for t in items:
        picked = select_models(m, t["select"], project)
        uids = [u for u, _ in picked]
        rows = []
        for key, target in t["objectives"].items():
            label, unit, higher = OBJECTIVES[key]
            actual: float | None = None
            detail = ""
            if not uids:
                detail = "No model matches the selection"
            elif key == "min_quality_score":
                vals = [cards[u]["score"] for u in uids if u in cards]
                actual = round(sum(vals) / len(vals), 1) if vals else None
                worst = sorted((cards[u] for u in uids if u in cards), key=lambda c: c["score"])[:3]
                detail = "Lowest: " + ", ".join(f"{c['name']} ({c['score']})" for c in worst) if worst else ""
            elif key in ("min_test_pass_pct", "max_failing_tests"):
                results = [(tt, status.get(tt["unique_id"])) for u in uids for tt in tests.get(u, [])]
                ran = [(tt, s["status"]) for tt, s in results if s]
                failing = [tt for tt, s in ran if s in ("fail", "error")]
                if key == "max_failing_tests":
                    actual = float(len(failing)) if ran or not results else None
                elif ran:
                    actual = round(100 * (len(ran) - len(failing)) / len(ran), 1)
                detail = (f"{len(ran)} of {len(results)} tests have run" if results else "These models have no tests")
                if failing:
                    detail += "; failing: " + ", ".join(sorted({str(tt.get("name")) for tt in failing})[:3])
            elif key == "min_test_coverage_pct":
                with_tests = [u for u in uids if tests.get(u)]
                actual = round(100 * len(with_tests) / len(uids), 1)
                missing = [n.get("name") for u, n in picked if not tests.get(u)][:3]
                detail = ("No tests on: " + ", ".join(missing)) if missing else ""
            elif key == "max_age_hours":
                ages = []
                for u in uids:
                    s = status.get(u)
                    ages.append(_age_hours(s["started_at"], now) if s and s["status"] in ("success", "pass") else None)
                built = [a for a in ages if a is not None]
                if built:
                    actual = round(max(built), 1)
                unbuilt = [n.get("name") for (u, n), a in zip(picked, ages) if a is None][:3]
                detail = ("Not built successfully: " + ", ".join(unbuilt)) if unbuilt else ""
                if unbuilt:
                    actual = None if not built else actual
            elif key == "min_build_success_pct":
                if scopes is None:
                    from . import workspaces

                    scopes = workspaces.run_scopes(project)
                total = ok = 0
                for u in uids:
                    for h in store.node_history(project["id"], u, 30, scopes):
                        st = (h.get("status") or "").lower()
                        if st in ("skipped", ""):
                            continue
                        total += 1
                        ok += st in ("success", "pass")
                actual = round(100 * ok / total, 1) if total else None
                detail = f"{ok} of {total} recent builds" if total else "No builds yet"
            elif key == "max_open_issues":
                bad = [health[u]["name"] for u in uids if u in health and health[u]["own"] in (entity_health.FAILING, entity_health.WARNING)]
                actual = float(len(bad))
                detail = ("Affected: " + ", ".join(bad[:3])) if bad else ""
            met = None if actual is None else (actual >= target if higher else actual <= target)
            rows.append({"key": key, "label": label, "unit": unit, "target": target, "actual": actual, "met": met,
                         "higher_is_better": higher, "detail": detail})
        known = [r for r in rows if r["met"] is not None]
        status_ = "unknown" if not known else "met" if all(r["met"] for r in known) and len(known) == len(rows) \
            else "missed" if any(r["met"] is False for r in known) else "unknown"
        out.append({"name": t["name"], "title": t["title"], "owner": t["owner"], "critical": t["critical"],
                    "select": {k: v for k, v in t["select"].items() if k != "_uids"} or ({"product": t["product"]} if t.get("product") else {}),
                    "product": t.get("product"), "objectives": rows, "models": len(uids), "status": status_,
                    "met": sum(1 for r in rows if r["met"]), "total": len(rows)})
    days = store.list_target_days(project["id"], env, 30)
    by: dict[str, list[dict[str, Any]]] = {}
    for d in days:
        by.setdefault(d["target"], []).append(d)
    for t in out:
        h = by.get(t["name"], [])
        judged = [d for d in h if d["status"] in ("met", "missed")]
        t["history"] = [{"day": d["day"], "status": d["status"]} for d in h]
        t["compliance_pct"] = round(100 * sum(1 for d in judged if d["status"] == "met") / len(judged)) if judged else None
    counts = {s: sum(1 for t in out if t["status"] == s) for s in ("met", "missed", "unknown")}
    return {"built": True, "environment": env, "targets": out, "counts": counts, "file": file_of(project),
            "product_problems": product_targets(project)[1],
            "objectives": {k: {"label": v[0], "unit": v[1], "higher_is_better": v[2]} for k, v in OBJECTIVES.items()},
            "selectors": list(SELECT_KEYS)}


def issues(project: dict[str, Any], status: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Missed targets as Monitor issues: a warning, or failing (paged) when the target is critical."""
    items = all_targets(project)
    if not items:
        return []
    out = []
    for t in evaluate(project, status, items)["targets"]:
        if t["status"] != "missed":
            continue
        missed = [r for r in t["objectives"] if r["met"] is False]
        detail = "; ".join(f"{r['label']} {r['actual']:g}{r['unit']} (target {'at least' if r['higher_is_better'] else 'at most'} {r['target']:g}{r['unit']})"
                           for r in missed)
        out.append({"key": f"target:{t['name']}", "kind": "target", "title": f"Target missed: {t['title']}", "unique_id": None,
                    "resource_type": "quality_target", "severity": "failing" if t["critical"] else "warning",
                    "signals": [{"key": "target", "label": "Quality target", "state": "fail" if t["critical"] else "warn",
                                 "category": "Target", "detail": detail}],
                    "reason": detail, "hint": "Open Data quality > Targets to see which models pull it down.",
                    "owner": t["owner"], "team": None, "domain": None, "since_evidence": None, "run_id": None, "jobs": [],
                    "impact": None, "target": t["name"]})
    return out


def snapshot_all() -> None:
    """Once a day per project and environment, keep how each target stands, and tell the channels when a
    target that was met is now missed."""
    from . import environments

    today = datetime.now(timezone.utc).date().isoformat()
    for project in store.list_projects():
        views = [("Development", lambda p=project: (environments.dev_view(p, None, create=False), store.latest_node_status(p["id"], "main")))]
        for env in store.list_environments(project["id"]):
            if env["kind"] != "development":
                views.append((env["name"], lambda p=project, e=env: (
                    environments.deploy_view(p, e, create=False), store.latest_node_status(p["id"], f"env:{e['name']}"))))
        for name, make in views:
            try:
                view, status = make()
                if not artifacts.manifest(view):
                    continue
                prev = {d["target"]: d["status"] for d in store.list_target_days(project["id"], name, 7)}
                for t in evaluate(view, status)["targets"]:
                    store.save_target_day(project["id"], name, t["name"], today, t["status"], t["met"], t["total"])
                    if t["status"] == "missed" and prev.get(t["name"]) == "met":
                        alerts.notify(project["id"], "target_missed",
                                      {"action": "trigger", "key": f"eltmo-target-{project['id']}-{name}-{t['name']}",
                                       "severity": "error" if t["critical"] else "warning", "component": t["title"],
                                       "link": f"/p/{project['id']}/data-quality",
                                       "summary": f"Quality target {t['title']} is missed in {name}",
                                       "description": "\n".join(f"• {r['label']}: {r['actual']} (target {r['target']})"
                                                               for r in t["objectives"] if r["met"] is False)})
            except Exception:  # noqa: BLE001 - never stop the other projects or environments
                continue
