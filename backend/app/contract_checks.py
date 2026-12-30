"""Checking data contracts: does the data still keep the promise?

Nothing here is a new test framework. A contract is checked against what Eltmo already knows:

* schema:    the columns and types dbt documented and the warehouse reports (catalog), with ``required`` and
             ``unique`` proven by dbt tests or by the latest profile,
* quality:   the contract's ODCS rules against the latest profile (row count, nulls, duplicates), the dbt,
             Elementary and dbt-expectations tests that run on the model, and optional SQL rules,
* freshness: the SLA against when the source loaded, the pipeline ran, or the model last built,
* lint:      an owner, a support channel and a purpose, so a consumer knows who to ask.

Results are kept per environment as a history, an alert goes to the project's channels when an active contract
breaks (and again when it recovers), and registered consumers are named in it.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import alerts, artifacts, config, contractform, contracts, dataquality, git_ops, governance, ingest, people, sqlquery, store

log = logging.getLogger(__name__)

PASSED, FAILED, WARNING, SKIPPED, INFO = "passed", "failed", "warning", "skipped", "info"
CONSUMER_KINDS = ("team", "model", "dashboard", "pipeline", "application", "other")


def statuses(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Latest run result per node as the caller sees it (same rules as the catalog)."""
    from . import workspaces

    if str(project.get("workspace", "")).startswith("env:"):
        return store.latest_node_status(project["id"], project["workspace"])
    if not workspaces.enabled():
        return store.latest_node_status(project["id"])
    out = store.latest_node_status(project["id"], workspaces.MAIN)
    if project.get("workspace") not in (None, workspaces.MAIN):
        out.update(store.latest_node_status(project["id"], project["workspace"]))
    return out


def env_name(project: dict[str, Any]) -> str:
    return (project.get("environment") or {}).get("name") or "Development"


class Ctx:
    """What a check needs to know about a project, read once for all contracts."""

    def __init__(self, project: dict[str, Any], live: bool = True, static: bool = False,
                 manifest: dict[str, Any] | None = None, status: dict[str, dict[str, Any]] | None = None) -> None:
        self.project = project
        self.live = live and not static
        self.static = static
        self.m = manifest if manifest is not None else artifacts.manifest(project)
        self.cat = None if static else artifacts.catalog(project)
        self.env = env_name(project)
        self.profiles = {} if static else store.latest_profiles(project["id"], self.env)
        self.status = {} if static else (status if status is not None else statuses(project))
        self._tests: dict[str, list[dict[str, Any]]] | None = None
        self._sources: dict[str, datetime] | None = None
        self._dlt: dict[str, dict[str, Any]] = {}

    def tests(self, uid: str) -> list[dict[str, Any]]:
        if self._tests is None:
            self._tests = dataquality._tests(self.m) if self.m else {}
        return self._tests.get(uid, [])

    def source_times(self) -> dict[str, datetime]:
        if self._sources is None:
            self._sources = {}
            data = artifacts._load(artifacts.target_dir(self.project) / "sources.json") or {}
            for res in data.get("results") or []:
                at = alerts._parse(res.get("max_loaded_at"))
                if at and res.get("unique_id"):
                    self._sources[res["unique_id"]] = at
        return self._sources

    def dlt(self, pipeline: str) -> dict[str, Any]:
        if pipeline not in self._dlt:
            self._dlt[pipeline] = (ingest.loaded_schema_any(self.project, pipeline) if self.live
                                   else ingest.loaded_schema(self.project, pipeline))
        return self._dlt[pipeline]


def _c(cid: str, kind: str, title: str, status: str, detail: str = "", column: str | None = None,
       severity: str = "error") -> dict[str, Any]:
    return {"id": cid, "kind": kind, "title": title, "status": status, "detail": detail, "column": column,
            "severity": severity}


# ---- finding what a contract is about --------------------------------------------------------------

def resolve(ctx: Ctx, doc: dict[str, Any]) -> dict[str, Any] | None:
    tgt = contracts.target(doc)
    if tgt and tgt.startswith("dlt:"):
        return {"kind": "dlt", "pipeline": tgt[4:], "uid": tgt}
    if not ctx.m:
        return None
    nodes = artifacts.all_nodes(ctx.m)
    uid = tgt if tgt in nodes else None
    if not uid:
        root = (ctx.m.get("metadata") or {}).get("project_name")
        names = {str(t.get("name")) for t in contracts.tables(doc)} | {str(doc.get("name"))}
        for u, n in nodes.items():
            if n.get("resource_type") in ("model", "seed", "snapshot") and n.get("package_name") == root \
                    and (n.get("alias") or n.get("name")) in names:
                uid = u
                break
    if not uid:
        return None
    node = nodes[uid]
    cols = {c["name"].lower(): c for c in artifacts.node_columns(ctx.m, ctx.cat, uid)}
    live = contracts.warehouse_columns(ctx.project, node) if ctx.live else None
    if live:  # what the warehouse has now wins over docs and a catalog that may be older than the last build
        cols = {c["name"].lower(): {**cols.get(c["name"].lower(), {}), "name": c["name"], "type": c["type"]} for c in live}
    return {"kind": "dbt", "uid": uid, "node": node, "columns": cols, "type": node.get("resource_type"),
            "in_warehouse": bool(live)}


def _tests_by_column(ctx: Ctx, uid: str) -> dict[str | None, list[dict[str, Any]]]:
    out: dict[str | None, list[dict[str, Any]]] = {}
    for t in ctx.tests(uid):
        out.setdefault((t.get("column") or "").lower() or None, []).append(t)
    return out


def _test_state(ctx: Ctx, tests: list[dict[str, Any]], names: tuple[str, ...]) -> str | None:
    """pass / fail / warn / unknown for the tests of one kind, or None when there are none."""
    found = [t for t in tests if t["test"] in names or any(str(t["test"]).endswith("." + n) for n in names)]
    if not found:
        return None
    states = []
    for t in found:
        res = ctx.status.get(t["unique_id"]) or {}
        states.append(str(res.get("status") or "unknown"))
    if any(s in ("fail", "error") for s in states):
        return "fail"
    if any(s == "warn" for s in states):
        return "warn"
    return "pass" if all(s in ("pass", "success") for s in states) else "unknown"


# ---- schema ---------------------------------------------------------------------------------------

def _schema_checks(ctx: Ctx, doc: dict[str, Any], info: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if info["kind"] == "dlt":
        return _dlt_schema(ctx, doc, info)
    tabs = contracts.tables(doc)
    table = tabs[0]
    cols: dict[str, Any] = info["columns"]
    if not cols:
        out.append(_c("schema:columns", "schema", "Columns", SKIPPED,
                      "The model documents no columns and the warehouse has not been read; build it and generate docs"))
        return out
    by_col = _tests_by_column(ctx, info["uid"])
    profile = ctx.profiles.get(info["uid"]) or {}
    pcols = {c["name"].lower(): c for c in profile.get("columns") or []}
    declared = set()
    for prop in contracts.properties(table):
        name = str(prop["name"])
        declared.add(name.lower())
        col = cols.get(name.lower())
        if col is None:
            out.append(_c(f"schema:{name}", "schema", name, FAILED, f"The column is missing from {info['node'].get('name')}", name))
            continue
        problems, warns, notes = [], [], []
        want, actual = prop.get("logicalType"), contracts.logical_of(col.get("type"))
        if want and actual and not contracts.compatible(want, actual):
            problems.append(f"type is {col.get('type')} ({actual}), the contract says {want}")
        elif prop.get("physicalType") and col.get("type") \
                and contracts.physical_base(prop["physicalType"]) != contracts.physical_base(col["type"]):
            warns.append(f"physical type is {col['type']}, the contract says {prop['physicalType']}")
        if not ctx.static:
            tests = by_col.get(name.lower(), [])
            pc = pcols.get(name.lower()) or {}
            if prop.get("required") or prop.get("primaryKey"):
                _enforce(ctx, "required", ("not_null",), tests, pc, profile, problems, warns, notes)
            if prop.get("unique") or prop.get("primaryKey"):
                _enforce(ctx, "unique", ("unique",), tests, pc, profile, problems, warns, notes)
        if problems:
            out.append(_c(f"schema:{name}", "schema", name, FAILED, "; ".join(problems), name))
        elif warns:
            out.append(_c(f"schema:{name}", "schema", name, WARNING, "; ".join(warns), name, "warning"))
        else:
            out.append(_c(f"schema:{name}", "schema", name, PASSED,
                          "; ".join([str(col.get("type") or "type unknown"), *notes]), name))
    extra = sorted(c["name"] for k, c in cols.items() if k not in declared)
    if extra and declared:
        out.append(_c("schema:undeclared", "schema", "Columns not in the contract", INFO,
                      f"{len(extra)} column{"s" if len(extra) != 1 else ""} not promised: {', '.join(extra[:12])}" + (" ..." if len(extra) > 12 else "")))
    return out


def _enforce(ctx: Ctx, what: str, names: tuple[str, ...], tests: list[dict[str, Any]], pc: dict[str, Any],
             profile: dict[str, Any], problems: list[str], warns: list[str], notes: list[str]) -> None:
    state = _test_state(ctx, tests, names)
    pct = pc.get("null_pct") if what == "required" else pc.get("distinct_pct")
    ok_value = 0 if what == "required" else 100
    if state == "fail":
        problems.append(f"the {names[0]} test is failing")
    elif pct is not None and (pct > ok_value if what == "required" else pct < ok_value):
        problems.append(f"{pct}% {'null' if what == 'required' else 'distinct'} in the latest profile"
                        + (" (a sample)" if profile.get("sampled") else ""))
    elif state == "pass":
        notes.append(f"{what} (tested)")
    elif pct is not None and not profile.get("sampled"):
        notes.append(f"{what} (profile)")
    elif state in ("warn", "unknown"):
        warns.append(f"{what}: the {names[0]} test has not passed yet")
    else:
        warns.append(f"{what} is promised, but no {names[0]} test or profile proves it")


def _dlt_schema(ctx: Ctx, doc: dict[str, Any], info: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    loaded = ctx.dlt(info["pipeline"])
    tabs = {t["name"]: t for t in loaded["tables"]}
    if not tabs:
        return [_c("schema:pipeline", "schema", "Pipeline schema", SKIPPED, "The pipeline has not run yet, so its schema is unknown")]
    for table in contracts.tables(doc):
        tname = str(table.get("physicalName") or table.get("name"))
        actual = tabs.get(tname)
        if actual is None:
            out.append(_c(f"schema:{tname}", "schema", tname, FAILED, "The pipeline no longer loads this table"))
            continue
        have = {c["name"].lower(): c for c in actual["columns"]}
        for prop in contracts.properties(table):
            col = have.get(str(prop["name"]).lower())
            cid = f"schema:{tname}.{prop['name']}"
            if col is None:
                out.append(_c(cid, "schema", f"{tname}.{prop['name']}", FAILED, "The column is no longer loaded", prop["name"]))
                continue
            want, got = prop.get("logicalType"), contracts.dlt_logical(col.get("type"))
            if want and got and not contracts.compatible(want, got):
                out.append(_c(cid, "schema", f"{tname}.{prop['name']}", FAILED,
                              f"type is {col.get('type')} ({got}), the contract says {want}", prop["name"]))
            else:
                out.append(_c(cid, "schema", f"{tname}.{prop['name']}", PASSED, str(col.get("type") or ""), prop["name"]))
        names = {str(p["name"]).lower() for p in contracts.properties(table)}
        extra = sorted(c["name"] for c in actual["columns"] if c["name"].lower() not in names)
        if extra and names:
            out.append(_c(f"schema:{tname}.undeclared", "schema", f"{tname}: columns not in the contract", INFO,
                          f"{len(extra)} new columns: {', '.join(extra[:12])}"))
    return out


# ---- quality rules ----------------------------------------------------------------------------------

def _compare(op: str, expected: Any, value: float) -> bool:
    try:
        if op == "mustBe":
            return value == float(expected)
        if op == "mustNotBe":
            return value != float(expected)
        if op == "mustBeGreaterThan":
            return value > float(expected)
        if op == "mustBeGreaterOrEqualTo":
            return value >= float(expected)
        if op == "mustBeLessThan":
            return value < float(expected)
        if op == "mustBeLessOrEqualTo":
            return value <= float(expected)
        lo, hi = float(expected[0]), float(expected[1])
        return lo <= value <= hi if op == "mustBeBetween" else not lo <= value <= hi
    except (TypeError, ValueError, IndexError):
        raise contracts.ContractError(f"{op} needs a number{' pair' if 'Between' in op else ''}") from None


def _expect_text(op: str, expected: Any, unit: str) -> str:
    words = {"mustBe": "= ", "mustNotBe": "not ", "mustBeGreaterThan": "> ", "mustBeGreaterOrEqualTo": ">= ",
             "mustBeLessThan": "< ", "mustBeLessOrEqualTo": "<= ", "mustBeBetween": "between ", "mustNotBeBetween": "outside "}
    val = " and ".join(str(x) for x in expected) if isinstance(expected, list) else str(expected)
    return f"{words[op]}{val}{'%' if unit == 'percent' else ''}"


def _metric(metric: str, unit: str, profile: dict[str, Any], pc: dict[str, Any] | None) -> tuple[float | None, str]:
    n = profile.get("row_count")
    sample = profile.get("sample_rows") or n or 0
    if metric == "rowCount":
        return (float(n), "") if n is not None else (None, "")
    if not pc:
        return None, ""
    if metric == "nullValues":
        pct = pc.get("null_pct")
    elif metric == "missingValues":
        pct = round(100 * ((sample - (pc.get("non_null") or 0)) + (pc.get("empty") or 0)) / sample, 2) if sample else None
    elif metric == "duplicateValues":
        nn, nd = pc.get("non_null") or 0, pc.get("distinct")
        pct = round(100 * (nn - nd) / nn, 2) if nd is not None and nn else (0.0 if nd is not None else None)
    else:
        return None, ""
    if pct is None:
        return None, ""
    if unit == "percent":
        return float(pct), ""
    return float(round(pct / 100 * (n or 0))), " (estimated from a sample)" if profile.get("sampled") else ""


def _rule_checks(ctx: Ctx, info: dict[str, Any], holder: dict[str, Any], table: dict[str, Any],
                 column: str | None, tests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    profile = ctx.profiles.get(info["uid"]) or {}
    pc = {c["name"].lower(): c for c in profile.get("columns") or []}.get((column or "").lower())
    scope = f"{column}" if column else "table"
    for i, rule in enumerate(holder.get("quality") or []):
        if not isinstance(rule, dict):
            continue
        kind = rule.get("type") or ("library" if rule.get("metric") else "sql" if rule.get("query") else "text")
        label = rule.get("name") or rule.get("metric") or ("SQL rule" if kind == "sql" else "Rule")
        cid = f"quality:{table.get('name')}:{column or '*'}:{i}"
        title = f"{scope}: {label}"
        sev = "warning" if str(rule.get("severity") or "").lower() in ("warn", "warning") else "error"
        op = contracts.operator_of(rule)
        if kind in ("text", "custom") or not op:
            out.append(_c(cid, "quality", title, INFO, str(rule.get("description") or "Not machine-checked"), column, sev))
            continue
        unit = str(rule.get("unit") or "rows")
        expect = _expect_text(op[0], op[1], unit)
        try:
            if kind == "library" and rule.get("metric") == "invalidValues":
                state = _test_state(ctx, tests, ("accepted_values", "expect_column_values_to_be_in_set"))
                if state is None:
                    out.append(_c(cid, "quality", title, SKIPPED, "Add an accepted_values test; Eltmo reads its result", column, sev))
                else:
                    out.append(_c(cid, "quality", title, PASSED if state == "pass" else FAILED if state == "fail" else WARNING,
                                  f"accepted_values test: {state}", column, sev))
                continue
            if kind == "library":
                if ctx.static or not profile:
                    out.append(_c(cid, "quality", title, SKIPPED, "Profile this model to evaluate it" if not ctx.static else "", column, sev))
                    continue
                value, note = _metric(str(rule.get("metric")), unit, profile, pc)
                if value is None:
                    out.append(_c(cid, "quality", title, SKIPPED, "The latest profile has no value for this", column, sev))
                    continue
            else:
                value, note = _run_sql(ctx, info, table, column, rule)
                if value is None:
                    out.append(_c(cid, "quality", title, SKIPPED,
                                  "Needs a warehouse connection" if not ctx.live else (note or "The query returned nothing"), column, sev))
                    continue
                note = ""
            ok = _compare(op[0], op[1], value)
            shown = f"{value:g}{'%' if unit == 'percent' else ''}"
            out.append(_c(cid, "quality", title, PASSED if ok else FAILED,
                          f"{shown}, must be {expect}{note}", column, sev))
        except (contracts.ContractError, sqlquery.QueryError) as exc:
            out.append(_c(cid, "quality", title, SKIPPED, str(exc)[:240], column, sev))
    return out


def _run_sql(ctx: Ctx, info: dict[str, Any], table: dict[str, Any], column: str | None,
             rule: dict[str, Any]) -> tuple[float | None, str]:
    if not ctx.live or info["kind"] != "dbt":
        return None, ""
    node = info["node"]
    profile = ctx.profiles.get(info["uid"]) or {}
    rel = profile.get("relation") or ".".join(x for x in (node.get("schema"), node.get("alias") or node.get("identifier") or node.get("name")) if x)
    sql = str(rule.get("query"))
    for key, val in (("table", rel), ("object", rel), ("column", column or ""), ("field", column or ""),
                     ("schema", str(node.get("schema") or ""))):
        sql = sql.replace("${" + key + "}", val).replace("{" + key + "}", val)
    res = sqlquery.execute(ctx.project, sql, 2)
    if not res["rows"] or res["rows"][0][0] is None:
        return None, "The query returned no value"
    try:
        return float(res["rows"][0][0]), ""
    except (TypeError, ValueError):
        return None, "The query must return one number"


def _quality_checks(ctx: Ctx, doc: dict[str, Any], info: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if info["kind"] == "dlt":
        for table in contracts.tables(doc):
            for holder, col in [(table, None)] + [(p, p["name"]) for p in contracts.properties(table)]:
                out += _rule_checks(ctx, {**info, "node": {}}, holder, table, col, [])
        return out
    table = contracts.tables(doc)[0]
    by_col = _tests_by_column(ctx, info["uid"])
    out += _rule_checks(ctx, info, table, table, None, by_col.get(None, []))
    for p in contracts.properties(table):
        out += _rule_checks(ctx, info, p, table, p["name"], by_col.get(str(p["name"]).lower(), []))
    return out


# ---- dbt, Elementary and dbt-expectations tests ---------------------------------------------------------

def _test_check(ctx: Ctx, info: dict[str, Any]) -> list[dict[str, Any]]:
    if info["kind"] != "dbt" or ctx.static:
        return []
    tests = ctx.tests(info["uid"])
    if not tests:
        return [_c("tests", "tests", "dbt tests", WARNING,
                   "No dbt tests run on this model, so nothing proves the promises hold", severity="warning")]
    bad, ran = [], 0
    for t in tests:
        res = ctx.status.get(t["unique_id"])
        if not res or res.get("status") == "skipped":  # skipped because something before it failed: it proves nothing
            continue
        ran += 1
        if res.get("status") in ("fail", "error"):
            warn = str(t.get("severity") or "").lower() == "warn"
            bad.append((t, warn))
    if not ran:
        return [_c("tests", "tests", "dbt tests", SKIPPED, f"{len(tests)} tests are defined; none has run yet", severity="warning")]
    hard = [t for t, warn in bad if not warn]
    if hard:
        names = ", ".join(f"{t['name']}" for t in hard[:4])
        return [_c("tests", "tests", "dbt tests", FAILED, f"{len(hard)} of {ran} tests failing: {names}")]
    if bad:
        return [_c("tests", "tests", "dbt tests", WARNING, f"{len(bad)} of {ran} tests warn", severity="warning")]
    return [_c("tests", "tests", "dbt tests", PASSED, f"{ran} of {len(tests)} tests ran and pass")]


# ---- freshness and other SLAs -------------------------------------------------------------------------

def _parse_time(value: Any) -> datetime | None:
    return alerts._parse(value if isinstance(value, str) else None)


def _as_time(value: Any) -> datetime | None:
    """A time from a timestamp, an ISO string, or seconds since 1970 (dlt's _dlt_load_id is one, as text)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        num = float(value)
        if 946684800 <= num <= 4102444800:  # 2000 to 2100: seconds since 1970
            return datetime.fromtimestamp(num, timezone.utc)
    except (TypeError, ValueError):
        pass
    at = _parse_time(str(value))
    if at and not at.tzinfo:
        at = at.replace(tzinfo=timezone.utc)
    return at


def _newest(ctx: Ctx, info: dict[str, Any], column: str) -> datetime | None:
    """The newest value of the SLA's element column, read from the warehouse (one max() query)."""
    node = info.get("node") or {}
    if info["kind"] != "dbt" or not node.get("schema"):
        return None
    name = (node.get("identifier") or node.get("name")) if node.get("resource_type") == "source" else (node.get("alias") or node.get("name"))
    q = lambda x: '"' + str(x).replace('"', '""') + '"'  # noqa: E731
    try:
        from . import connections

        res = connections.query(ctx.project, f"select max({q(column)}) as newest from {q(node['schema'])}.{q(name)}",
                                (), limit=1, portable=True)
    except Exception:  # noqa: BLE001 - no such column or no connection: fall back to the profile
        return None
    return _as_time(res["rows"][0].get("newest")) if res.get("rows") else None


def last_updated(ctx: Ctx, info: dict[str, Any], element: str | None) -> tuple[datetime | None, str]:
    if info["kind"] == "dlt":
        return _parse_time(ctx.dlt(info["pipeline"]).get("loaded_at")), "the pipeline's last load"
    uid = info["uid"]
    if element:
        col = element.split(".")[-1].lower()
        at = _newest(ctx, info, element.split(".")[-1]) if ctx.live else None
        if not at:
            pc = {c["name"].lower(): c for c in (ctx.profiles.get(uid) or {}).get("columns") or []}.get(col)
            at = _as_time(pc.get("max")) if pc else None
        if at:
            return at, f"the newest {col}"
    if info["type"] == "source":
        return ctx.source_times().get(uid), "the source's last load"
    ws = ctx.project.get("workspace")
    return _parse_time(store.last_node_success(ctx.project["id"], uid, ws if ws not in (None, "") else None)), "the last build"


def _sla_checks(ctx: Ctx, doc: dict[str, Any], info: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for sla in doc.get("slaProperties") or []:
        if not isinstance(sla, dict) or not sla.get("property"):
            continue
        prop = str(sla["property"])
        cid = f"sla:{prop}"
        if prop != "freshness":
            val = f"{sla.get('value')}{sla.get('unit') or ''}"
            out.append(_c(cid, "sla", prop, INFO, f"Promised {val}; Eltmo records it but does not measure it"))
            continue
        limit = contracts.sla_minutes(sla)
        if limit is None:
            out.append(_c(cid, "sla", "Freshness", SKIPPED, "The freshness value is not a duration"))
            continue
        if ctx.static:
            continue
        at, how = last_updated(ctx, info, sla.get("element"))
        promised = f"{sla.get('value')}{sla.get('unit') or 'h'}"
        if not at:
            out.append(_c(cid, "sla", f"Freshness within {promised}", SKIPPED,
                          "No load time is known yet. Run the model, source freshness or pipeline."))
            continue
        age = (datetime.now(timezone.utc) - at).total_seconds() / 60
        if age > limit:
            out.append(_c(cid, "sla", f"Freshness within {promised}", FAILED, f"{alerts._age(age)} old (from {how}), promised {promised}"))
        else:
            out.append(_c(cid, "sla", f"Freshness within {promised}", PASSED, f"{alerts._age(age)} old (from {how})"))
    return out


def _lint_check(doc: dict[str, Any]) -> dict[str, Any]:
    warns = [p["text"] for p in contracts.validate(doc) if p["level"] == "warning" and p["path"] != "apiVersion"]
    if warns:
        return _c("lint", "lint", "Contract hygiene", WARNING, "; ".join(warns[:3]), severity="warning")
    return _c("lint", "lint", "Contract hygiene", PASSED, "Owner, support and purpose are set")


# ---- evaluating one contract -------------------------------------------------------------------------

def evaluate(ctx: Ctx, doc: dict[str, Any]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    info = resolve(ctx, doc)
    if not ctx.m and not (info and info["kind"] == "dlt"):
        results.append(_c("target", "schema", "Project artifacts", SKIPPED, "Parse or build the project first, so Eltmo can read its manifest"))
    elif info is None:
        results.append(_c("target", "schema", "Target", FAILED,
                          f"No model or source matches this contract ({contracts.target(doc) or doc.get('name')}). "
                          "Was it renamed or removed?"))
    else:
        results += _schema_checks(ctx, doc, info)
        results += _quality_checks(ctx, doc, info)
        results += _test_check(ctx, info)
        results += _sla_checks(ctx, doc, info)
    if not ctx.static:
        results.append(_lint_check(doc))
    return {"status": rollup(results), "summary": summarize(results), "results": results}


def summarize(results: list[dict[str, Any]]) -> dict[str, int]:
    out = {"total": len(results), PASSED: 0, FAILED: 0, WARNING: 0, SKIPPED: 0, INFO: 0}
    for r in results:
        out[r["status"]] += 1
    return out


def rollup(results: list[dict[str, Any]]) -> str:
    """breached, warning, healthy, or unknown when nothing could be evaluated."""
    if any(r["status"] == FAILED and r["severity"] == "error" for r in results):
        return "breached"
    if any(r["status"] in (FAILED, WARNING) for r in results):
        return "warning"
    if not any(r["status"] == PASSED for r in results):
        return "unknown"
    return "healthy"


# ---- running, storing, alerting ----------------------------------------------------------------------

def run(project: dict[str, Any], names: list[str] | None = None, trigger: str = "manual",
        live: bool = True) -> list[dict[str, Any]]:
    """Check some or all contracts and store the results. Blocking; call from a worker thread."""
    entries = [e for e in contracts.discover(project) if e["doc"] and (names is None or e["name"] in names)]
    if names:
        missing = set(names) - {e["name"] for e in entries}
        if missing:
            raise contracts.ContractError(f"No contract named {', '.join(sorted(missing))}")
    ctx = Ctx(project, live=live)
    out = []
    for e in entries:
        try:
            res = evaluate(ctx, e["doc"])
        except Exception as exc:  # noqa: BLE001 - one broken contract must not stop the others
            log.exception("contract %s could not be checked", e["name"])
            res = {"status": "unknown", "summary": summarize([]),
                   "results": [_c("error", "schema", "Check failed", FAILED, str(exc)[:300])]}
        prev = store.list_contract_checks(project["id"], e["name"], ctx.env, 1)
        saved = store.save_contract_check(project["id"], e["name"], str(e["doc"].get("version")), ctx.env,
                                          res["status"], res["summary"], res["results"], trigger)
        _alert(project, e["doc"], prev[0] if prev else None, saved)
        out.append(saved)
    return out


def consumers_of(project_id: int, name: str) -> list[dict[str, Any]]:
    return store.list_consumers(project_id, name)


def _alert(project: dict[str, Any], doc: dict[str, Any], prev: dict[str, Any] | None, now: dict[str, Any]) -> None:
    cfg = contracts.settings(project["id"])
    channels = cfg["channel_ids"]
    if doc.get("status") != "active":
        return
    name = str(doc["name"])
    env = now.get("environment") or env_name(project)
    # one incident per contract and environment: Staging recovering must not resolve Production's page
    key = f"eltmo-contract-{project['id']}-{name}" + ("" if env == "Development" else f"-{env.lower()}")
    link = f"{config.public_url()}/p/{project['id']}/contracts/{name}"
    was = prev["status"] if prev else None
    if now["status"] == "breached" and was != "breached":
        failed = [r for r in now["results"] if r["status"] == FAILED and r["severity"] == "error"]
        who = []
        if cfg["notify_consumers"]:
            who = [f"{c['consumer']}" + (f" ({c['contact']})" if c.get("contact") else "") for c in consumers_of(project["id"], name)]
        owner = contracts.owner_of(doc)
        text = "; ".join(f"{r['title']}: {r['detail']}" for r in failed[:2])
        alerts.notify(project["id"], "contract_breached", {
            "action": "trigger", "key": key, "severity": "error", "component": name, "link": link,
            "summary": f"Data contract {name} v{doc.get('version')} breached in {env} ({len(failed)} checks): {text}"[:300],
            "details": {"contract": name, "version": str(doc.get("version")), "owner": owner or "",
                        "failed": ", ".join(r["title"] for r in failed[:10]),
                        "consumers": ", ".join(who) or "none registered", "environment": now.get("environment") or ""}}, channels)
        if cfg["notify_consumers"]:
            tell_consumers(project, name, f"Data contract {name} is broken in {env}",
                           f"The data contract {name} v{doc.get('version')} you rely on is not keeping its promise in {env}.\n"
                           + "\n".join(f"- {r['title']}: {r['detail']}" for r in failed[:8])
                           + (f"\nOwner: {owner}" if owner else ""), link)
    elif was == "breached" and now["status"] != "breached":
        alerts.notify(project["id"], "contract_breached", {"action": "resolve", "key": key, "link": link,
                                                           "summary": f"Data contract {name} is keeping its promise again in {env}"}, channels)
        if cfg["notify_consumers"]:
            tell_consumers(project, name, f"Data contract {name} is fine again in {env}",
                           f"The data contract {name} is keeping its promise again in {env}.", link)


def tell_consumers(project: dict[str, Any], name: str, subject: str, text: str, link: str) -> list[dict[str, Any]]:
    """Email the consumers of a contract, by their contact, else their team, else their own name."""
    return people.tell(project["id"], [{"who": c.get("contact") or c.get("team") or c["consumer"], "consumer": c["consumer"]}
                                       for c in consumers_of(project["id"], name)], subject, text, link)


def notify_change(project: dict[str, Any], doc: dict[str, Any], changes: dict[str, Any] | None, by: str | None) -> dict[str, Any]:
    """Tell the consumers of a published contract, and the project's email and chat channels (never a pager),
    that it changed. Returns the number of channels and each consumer with whether they were reached."""
    cfg = contracts.settings(project["id"])
    out: dict[str, Any] = {"channels": 0, "consumers": []}
    if not changes or changes["old_version"] == changes["new_version"] or doc.get("status") not in ("active", "deprecated"):
        return out
    subscribed = alerts.subscribers(project["id"], "contract_changed")
    cids = list(dict.fromkeys([*(cfg["channel_ids"] if cfg["notify_consumers"] or subscribed else []), *subscribed]))
    name = str(doc["name"])
    consumers = consumers_of(project["id"], name)
    kind = "BREAKING " if changes["breaking"] else ""
    lines = (changes["breaking"] + changes["additive"] + changes["changes"])[:8]
    link = f"{config.public_url()}/p/{project['id']}/contracts/{name}"
    summary = f"{kind}Data contract {name} changed from {changes['old_version']} to {changes['new_version']}" + (f" by {by}" if by else "")
    for cid in cids:
        ch = store.get_channel(int(cid))
        if not ch or ch["kind"] in ("pagerduty", "opsgenie"):
            continue
        out["channels"] += 1
        alerts.deliver(project["id"], [ch["id"]], {"event": "contract_changed",
            "action": "trigger", "key": f"eltmo-contract-change-{project['id']}-{name}-{doc.get('version')}",
            "severity": "warning", "component": name, "link": link, "summary": summary,
            "description": "\n".join(lines),
            "details": {"changes": "; ".join(lines), "consumers": ", ".join(
                f"{c['consumer']}" + (f" ({c['contact']})" if c.get("contact") else "") for c in consumers) or "none registered"}})
    if cfg["notify_consumers"]:
        out["consumers"] = tell_consumers(project, name, summary, summary + ".\n" + "\n".join(f"- {x}" for x in lines)
                                          + ("\nPlease acknowledge the new version on the contract page." if changes["breaking"] else ""),
                                          f"{link}?tab=consumers")
    return out


# ---- scheduling ---------------------------------------------------------------------------------------

_running: set[int] = set()
_lock = threading.Lock()


def _scheduled(project: dict[str, Any], cfg: dict[str, Any]) -> None:
    """Check the contracts in the chosen environment, or in every environment when none is chosen: a
    contract is a promise about Production first, so Production must not go unchecked."""
    from . import environments

    try:
        envs = store.list_environments(project["id"])
        if cfg.get("environment_id"):
            envs = [e for e in envs if e["id"] == cfg["environment_id"]]
        for env in envs or [None]:
            try:
                if env and env["kind"] != "development":
                    view = environments.deploy_view(project, env, create=False)
                else:
                    view = environments.dev_view(project, None, create=False)
                run(view, None, "schedule")
            except Exception:  # noqa: BLE001 - one environment's trouble must not stop the others
                log.exception("scheduled contract checks failed for project %s in %s", project["id"],
                              env["name"] if env else "Development")
    finally:
        with _lock:
            _running.discard(project["id"])


def maybe_scheduled() -> None:
    """Called by the leader replica every few seconds: check the contracts of projects that are due."""
    for project in store.list_projects():
        try:
            cfg = contracts.settings(project["id"])
            if not cfg["enabled"]:
                continue
            last = store.get_setting(f"contracts_last:{project['id']}")
            now = datetime.now(timezone.utc)
            if last is None:
                store.set_setting(f"contracts_last:{project['id']}", now.isoformat(timespec="seconds"))
                continue
            if now < datetime.fromisoformat(last) + timedelta(minutes=cfg["every_minutes"]):
                continue
            with _lock:
                if project["id"] in _running:
                    continue
                _running.add(project["id"])
            store.set_setting(f"contracts_last:{project['id']}", now.isoformat(timespec="seconds"))
            threading.Thread(target=_scheduled, args=(project, cfg), daemon=True).start()
        except Exception:  # noqa: BLE001
            log.exception("contract schedule failed for project %s", project["id"])


# ---- consumers ------------------------------------------------------------------------------------------

def _needs_ack(consumer: dict[str, Any], version: Any) -> bool:
    ack, cur = contracts.version_tuple(consumer.get("acknowledged_version")), contracts.version_tuple(version)
    return bool(cur and (not ack or ack[0] != cur[0]))


def consumer_view(consumer: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    return {**consumer, "needs_ack": _needs_ack(consumer, doc.get("version")), "current_version": str(doc.get("version"))}


def clean_consumer(fields: dict[str, Any]) -> dict[str, Any]:
    name = str(fields.get("consumer") or "").strip()
    if not name:
        raise contracts.ContractError("Say who consumes this (a team, dashboard or pipeline)")
    kind = str(fields.get("kind") or "team")
    if kind not in CONSUMER_KINDS:
        raise contracts.ContractError(f"Kind is one of {', '.join(CONSUMER_KINDS)}")
    uses = [str(u).strip() for u in (fields.get("uses") or []) if str(u).strip()]
    return {"consumer": name[:120], "team": (str(fields.get("team") or "").strip() or None), "kind": kind,
            "contact": (str(fields.get("contact") or "").strip() or None), "uses": uses,
            "version_pin": (str(fields.get("version_pin") or "").strip() or None),
            "note": (str(fields.get("note") or "").strip() or None)}


def register_consumer(project: dict[str, Any], contract: str, fields: dict[str, Any], by: str | None,
                      consumer_id: int | None = None) -> dict[str, Any]:
    """Sign somebody up. With `consumer_id`, change that sign-up, its name included."""
    entry = contracts.find(project, contract)
    if not entry["doc"]:
        raise contracts.ContractError(entry["error"])
    data = clean_consumer(fields)
    existing = next((c for c in store.list_consumers(project["id"], contract) if c["consumer"] == data["consumer"]), None)
    if consumer_id is not None:
        if existing and existing["id"] != consumer_id:
            raise contracts.ContractError(f"{data['consumer']} is already signed up for {contract}")
        existing = {"id": consumer_id}
    if not existing:
        data["acknowledged_version"] = str(entry["doc"].get("version"))
    saved = store.save_consumer(project["id"], contract, existing["id"] if existing else None, data, by)
    return consumer_view(saved, entry["doc"])


def acknowledge(project: dict[str, Any], consumer_id: int) -> dict[str, Any]:
    c = store.get_consumer(consumer_id)
    if not c or c["project_id"] != project["id"]:
        raise contracts.ContractError("Consumer not found")
    entry = contracts.find(project, c["contract"])
    saved = store.save_consumer(project["id"], c["contract"], consumer_id,
                                {"acknowledged_version": str(entry["doc"].get("version"))}, None)
    return consumer_view(saved, entry["doc"])


def detected_consumers(project: dict[str, Any], doc: dict[str, Any]) -> list[dict[str, Any]]:
    """What reads the contracted node in the dbt project, so a team can be registered in one click."""
    m = artifacts.manifest(project)
    if not m:
        return []
    info = resolve(Ctx(project, static=True, manifest=m), doc)
    if not info or info["kind"] != "dbt":
        return []
    return contracts.readers(m, info["uid"], project)


# ---- the pages' data -----------------------------------------------------------------------------------

def _entry_summary(e: dict[str, Any], check: dict[str, Any] | None, people: list[dict[str, Any]]) -> dict[str, Any]:
    doc = e["doc"]
    if not doc:
        return {"name": e["name"], "file": e["file"], "error": e["error"]}
    problems = contracts.validate(doc)
    sla = next((s for s in doc.get("slaProperties") or [] if isinstance(s, dict) and s.get("property") == "freshness"), None)
    tabs = contracts.tables(doc)
    return {
        "name": e["name"], "file": e["file"], "version": str(doc.get("version")), "status": doc.get("status"),
        "direction": contracts.direction(doc), "target": contracts.target(doc), "owner": contracts.owner_of(doc),
        "team": contracts.team_of(doc), "domain": doc.get("domain"), "purpose": contracts.purpose(doc),
        "tables": [t.get("name") for t in tabs], "columns": sum(len(contracts.properties(t)) for t in tabs),
        "freshness": f"{sla.get('value')}{sla.get('unit') or 'h'}" if sla else None,
        "errors": sum(1 for p in problems if p["level"] == "error"),
        "warnings": sum(1 for p in problems if p["level"] == "warning"),
        "check": None if not check else {"status": check["status"], "checked_at": check["checked_at"],
                                         "summary": check["summary"], "version": check["version"]},
        "consumers": len(people), "awaiting_ack": sum(1 for c in people if _needs_ack(c, doc.get("version"))),
    }


def coverage(project: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Public or certified models, sources and dlt pipelines that no contract covers yet."""
    m = artifacts.manifest(project)
    covered = {contracts.target(e["doc"]) for e in entries if e["doc"]} | {str(e["doc"].get("name")) for e in entries if e["doc"]}
    covered_tables = {str(t.get("name")) for e in entries if e["doc"] for t in contracts.tables(e["doc"])}
    out: dict[str, Any] = {"models": [], "sources": [], "pipelines": []}
    if m:
        root = (m.get("metadata") or {}).get("project_name")
        groups = m.get("groups")
        outside = contracts.outside_readers(project)
        for uid, n in (m.get("nodes") or {}).items():
            if n.get("resource_type") != "model" or n.get("package_name") != root or uid in covered or n.get("name") in covered_tables:
                continue
            access = n.get("access") or (n.get("config") or {}).get("access")
            cert = governance.certification(n)
            why = "public" if access == "public" else "certified" if cert == "certified" else None
            if why:
                r = contracts.readers(m, uid, project, outside)
                out["models"].append({"unique_id": uid, "name": n["name"], "why": why, "readers": len(r),
                                      "owner": governance.ownership(n, groups)["owner"]})
        for uid, s in (m.get("sources") or {}).items():
            if s.get("package_name") == root and uid not in covered:
                r = contracts.readers(m, uid, project, outside)
                out["sources"].append({"unique_id": uid, "name": f"{s.get('source_name')}.{s['name']}", "readers": len(r),
                                       "freshness": bool(contracts._freshness_from_node(s))})
        out["sources"].sort(key=lambda x: (-x["readers"], x["name"]))
        out["sources"] = out["sources"][:200]
        out["models"].sort(key=lambda x: (-x["readers"], x["name"]))
    try:
        for p in ingest.discover(project, with_runs=False):
            if f"dlt:{p['name']}" not in covered:
                out["pipelines"].append({"name": p["name"], "target": f"dlt:{p['name']}"})
    except Exception:  # noqa: BLE001 - ingestion is optional
        pass
    return out


def overview(project: dict[str, Any]) -> dict[str, Any]:
    entries = contracts.discover(project)
    env = env_name(project)
    latest = store.latest_contract_checks(project["id"], env)
    people: dict[str, list[dict[str, Any]]] = {}
    for c in store.list_consumers(project["id"]):
        people.setdefault(c["contract"], []).append(c)
    items = [_entry_summary(e, latest.get(e["name"]), people.get(e["name"], [])) for e in entries]
    good = [i for i in items if "error" not in i]
    counts = {"contracts": len(good), "breached": 0, "warning": 0, "healthy": 0, "unknown": 0,
              "awaiting_ack": sum(i["awaiting_ack"] for i in good), "invalid": len(items) - len(good)}
    for i in good:
        counts[(i["check"] or {}).get("status") or "unknown"] += 1
    cov = coverage(project, entries)
    return {"environment": env, "contracts": items, "counts": counts, "coverage": cov,
            "settings": contracts.settings(project["id"]), "cli": bool(contracts.cli_path()),
            "channels": [{"id": c["id"], "name": c["name"], "kind": c["kind"]} for c in store.list_channels(project["id"])],
            "environments": [{"id": e["id"], "name": e["name"]} for e in store.list_environments(project["id"])]}


def detail(project: dict[str, Any], name: str) -> dict[str, Any]:
    e = contracts.find(project, name)
    if not e["doc"]:
        return {"name": name, "file": e["file"], "yaml": e["text"], "error": e["error"]}
    doc = e["doc"]
    env = env_name(project)
    checks = store.list_contract_checks(project["id"], name, env, 30)
    people = [consumer_view(c, doc) for c in store.list_consumers(project["id"], name)]
    known = {c["consumer"].lower() for c in people}
    detected = [d for d in detected_consumers(project, doc) if d["name"].lower() not in known]
    return {
        "name": name, "file": e["file"], "yaml": e["text"], "doc": doc, "form": contractform.read(e["text"]), "problems": contracts.validate(doc),
        "version": str(doc.get("version")), "status": doc.get("status"), "direction": contracts.direction(doc),
        "target": contracts.target(doc), "owner": contracts.owner_of(doc), "team": contracts.team_of(doc),
        "check": checks[0] if checks else None,
        "history": [{"id": c["id"], "status": c["status"], "checked_at": c["checked_at"], "version": c["version"],
                     "failed": c["summary"].get("failed", 0)} for c in checks],
        "consumers": people, "detected_consumers": detected,
        "versions": [{k: v[k] for k in ("id", "version", "change_summary", "saved_by", "saved_at")}
                     for v in store.list_contract_versions(project["id"], name)],
        "environment": env, "cli": bool(contracts.cli_path()),
    }


def for_node(project: dict[str, Any], uid: str) -> list[dict[str, Any]]:
    """The contracts that cover one node, for its catalog page."""
    out = []
    latest = store.latest_contract_checks(project["id"], env_name(project))
    m = artifacts.manifest(project)
    name = ((m or {}).get("nodes") or {}).get(uid, {}).get("name") or ((m or {}).get("sources") or {}).get(uid, {}).get("name")
    for e in contracts.discover(project):
        doc = e["doc"]
        if not doc:
            continue
        if contracts.target(doc) == uid or (not contracts.target(doc) and name and any(t.get("name") == name for t in contracts.tables(doc))):
            chk = latest.get(e["name"])
            out.append({"name": e["name"], "version": str(doc.get("version")), "status": doc.get("status"),
                        "direction": contracts.direction(doc), "check": chk["status"] if chk else None})
    return out


# ---- pull request CI ------------------------------------------------------------------------------------------

def _base_contracts(folder: Path, base_ref: str | None) -> dict[str, dict[str, Any]]:
    """Contract files as they are on the pull request's base branch (best effort: needs the ref locally)."""
    if not base_ref:
        return {}
    ref = f"origin/{base_ref}"
    try:
        git_ops.git(["rev-parse", "--verify", "--quiet", ref], folder)
    except git_ops.GitError:
        try:
            git_ops.git(["fetch", "--quiet", "origin", base_ref], folder, network=True, timeout=120)
        except git_ops.GitError:
            return {}
    try:
        listing = git_ops.git(["ls-tree", "-r", "--name-only", ref, "--", contracts.FOLDER], folder)
    except git_ops.GitError:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for rel in listing.split():
        if not rel.endswith((".yaml", ".yml")):
            continue
        try:
            doc = contracts.parse(git_ops.git(["show", f"{ref}:./{rel}"], folder))
        except (git_ops.GitError, contracts.ContractError):
            continue
        if doc.get("kind") == "DataContract":
            out[str(doc.get("name"))] = doc
    return out


def ci_merge(project: dict[str, Any], folder: Path, base_ref: str | None, head_manifest: dict[str, Any],
             gov: dict[str, Any]) -> dict[str, Any]:
    """Fold contract problems of a pull request into its governance result, so an admin must approve them.

    Looks at active contracts only: columns or tables a contract promises that the head no longer has, a
    contract file removed, and a breaking contract change without a new major version.
    """
    cfg = contracts.settings(project["id"])
    entries = contracts.read_folder(folder)
    head = {e["name"]: e for e in entries if e["doc"]}
    ctx = Ctx(project, static=True, manifest=head_manifest)
    base = _base_contracts(folder, base_ref)
    found: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    for name, e in head.items():
        doc = e["doc"]
        people = store.list_consumers(project["id"], name)
        readers = [c["consumer"] for c in people]
        reasons: list[str] = []
        old = base.get(name)
        if old and old.get("status") == "active" or doc.get("status") == "active":
            res = evaluate(ctx, doc)
            reasons += [f"{r['title']}: {r['detail']}" for r in res["results"] if r["status"] == FAILED]
        if old:
            d = contracts.diff(old, doc)
            if d["breaking"] and old.get("status") == "active":
                if not d["version_ok"]:
                    reasons.append(f"breaking contract change without a new major version "
                                   f"({d['old_version']} to {d['new_version']}, needs {d['needed_version']}): " + "; ".join(d["breaking"][:4]))
                else:
                    notes.append({"contract": name, "from": d["old_version"], "to": d["new_version"],
                                  "breaking": d["breaking"][:6], "consumers": readers})
            elif d["required_bump"] != "none" and d["old_version"] != d["new_version"]:
                notes.append({"contract": name, "from": d["old_version"], "to": d["new_version"],
                              "breaking": [], "consumers": readers})
        if reasons:
            found.append({"unique_id": contracts.target(doc), "name": f"contract {name}", "reasons": reasons[:8],
                          "access": None, "contract_enforced": True, "version": str(doc.get("version")),
                          "readers": readers[:10], "reader_count": len(readers), "needs_approval": True,
                          "advice": "Restore what the contract promises, or publish a new major version of the contract "
                                    "and have its consumers acknowledge it."})
    for name, old in base.items():
        if name not in head and old.get("status") == "active":
            readers = [c["consumer"] for c in store.list_consumers(project["id"], name)]
            found.append({"unique_id": contracts.target(old), "name": f"contract {name}", "reasons": ["the contract file was removed"],
                          "access": None, "contract_enforced": True, "version": str(old.get("version")),
                          "readers": readers[:10], "reader_count": len(readers), "needs_approval": True,
                          "advice": "Set the contract's status to deprecated or retired instead of deleting it."})
    out = {**gov}
    out["breaking"] = [*(gov.get("breaking") or []), *found]
    block = cfg["block_ci"] and governance.settings(project["id"])["require_breaking_approval"]
    out["needs_approval"] = bool(gov.get("needs_approval") or (found and block))
    out["contracts"] = {"checked": len(head), "violations": len(found), "changes": notes}
    return out
