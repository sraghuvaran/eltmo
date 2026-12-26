"""The dbt Semantic Layer: browse metrics and query them with MetricFlow.

Metrics, dimensions and saved queries are read from target/semantic_manifest.json (written by
`dbt parse`). Queries run through the MetricFlow command line (`mf query`, from the
dbt-metricflow package) in the project folder the caller sees, so viewing Production queries
Production's metrics on Production's connection.

Filters are built from structured conditions (dimension, operator, values) into MetricFlow's
where syntax with quoted literals, so people exploring metrics never write raw SQL.
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

from . import artifacts, config, connections

GRAINS = ("day", "week", "month", "quarter", "year")
NAME_OK = re.compile(r"^[A-Za-z_][\w]*$")
GROUP_OK = re.compile(r"^[A-Za-z_][\w]*(__[A-Za-z_][\w]*)*$")
OPS = {"=": "=", "!=": "!=", ">": ">", ">=": ">=", "<": "<", "<=": "<=", "in": "IN", "not in": "NOT IN",
       "like": "LIKE"}
MAX_ROWS = 5000


class MetricError(ValueError):
    pass


def _exe() -> str:
    found = shutil.which("mf") or str(Path(sys.executable).with_name("mf"))
    if not Path(found).exists():
        raise MetricError("MetricFlow is not installed on the server (pip install dbt-metricflow)")
    return found


def semantic_manifest(project: dict[str, Any]) -> dict[str, Any] | None:
    path = artifacts.target_dir(project) / "semantic_manifest.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _model_dims(sm: dict[str, Any]) -> tuple[str | None, list[dict[str, Any]]]:
    primary = next((e["name"] for e in sm.get("entities") or [] if e.get("type") in ("primary", "unique", "natural")),
                   None)
    dims = []
    for d in sm.get("dimensions") or []:
        prefix = primary or sm["name"]
        dims.append({"name": f"{prefix}__{d['name']}", "type": d.get("type"), "description": d.get("description"),
                     "label": d.get("label"),
                     "grain": (d.get("type_params") or {}).get("time_granularity") if d.get("type") == "time" else None})
    return primary, dims


def catalog(project: dict[str, Any]) -> dict[str, Any]:
    """Metrics with the dimensions each can be grouped by, and saved queries."""
    sem = semantic_manifest(project)
    if not sem:
        return {"available": False, "metrics": [], "saved_queries": [], "grains": GRAINS}
    models = sem.get("semantic_models") or []
    by_measure: dict[str, dict[str, Any]] = {}
    info: dict[str, tuple[str | None, list[dict[str, Any]], set[str]]] = {}
    for sm in models:
        primary, dims = _model_dims(sm)
        foreign = {e["name"] for e in sm.get("entities") or [] if e.get("type") == "foreign"}
        info[sm["name"]] = (primary, dims, foreign)
        for m in sm.get("measures") or []:
            by_measure[m["name"]] = sm
    by_primary = {p: (name, dims) for name, (p, dims, _f) in info.items() if p}

    def reachable(sm_name: str) -> dict[str, dict[str, Any]]:
        primary, dims, foreign = info[sm_name]
        out = {d["name"]: d for d in dims}
        for ent in foreign:  # one hop through a foreign key to the entity's own semantic model
            if ent in by_primary:
                for d in by_primary[ent][1]:
                    out.setdefault(d["name"], d)
        return out

    metrics = []
    for metric in sem.get("metrics") or []:
        measures = [m["name"] for m in (metric.get("type_params") or {}).get("input_measures") or []]
        dims: dict[str, dict[str, Any]] | None = None
        for measure in measures:
            sm = by_measure.get(measure)
            found = reachable(sm["name"]) if sm else {}
            dims = found if dims is None else {k: v for k, v in dims.items() if k in found}
        dims = dims or {}
        metrics.append({
            "name": metric["name"], "label": metric.get("label") or metric["name"],
            "description": metric.get("description") or "", "type": metric.get("type"),
            "filter": bool(metric.get("filter")),
            "semantic_models": sorted({by_measure[m]["name"] for m in measures if m in by_measure}),
            "dimensions": sorted(dims.values(), key=lambda d: (d["type"] != "time", d["name"])),
        })
    metrics.sort(key=lambda m: m["name"])
    saved = [{"name": q["name"], "description": q.get("description") or "", "label": q.get("label"),
              "metrics": (q.get("query_params") or {}).get("metrics") or [],
              "group_by": (q.get("query_params") or {}).get("group_by") or [],
              "where": [w["where_sql_template"] for w in
                        ((q.get("query_params") or {}).get("where") or {}).get("where_filters") or []]}
             for q in sem.get("saved_queries") or []]
    return {"available": True, "metrics": metrics, "saved_queries": saved, "grains": GRAINS}


# ---- querying ---------------------------------------------------------------------------------------------

def _literal(value: Any) -> str:
    if isinstance(value, str) and re.search(r"\{\{|\{%|\{#|\}\}|%\}", value):
        # MetricFlow renders --where as a Jinja template: a value must never be able to open one
        raise MetricError("A filter value cannot contain template markers such as {{ or {%")
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value)
    if re.fullmatch(r"-?\d+(\.\d+)?", text):
        return text
    return "'" + text.replace("'", "''") + "'"


def where_clause(filters: list[dict[str, Any]]) -> list[str]:
    out = []
    for f in filters or []:
        dim = str(f.get("dimension") or "")
        op = str(f.get("op") or "=").lower()
        if not GROUP_OK.match(dim):
            raise MetricError(f"{dim!r} is not a dimension name")
        if op not in OPS:
            raise MetricError(f"Unknown operator {op!r}")
        grain = f.get("grain")
        ref = (f"{{{{ TimeDimension('{dim}', '{grain}') }}}}" if grain in GRAINS
               else f"{{{{ TimeDimension('{dim}') }}}}" if f.get("time") else f"{{{{ Dimension('{dim}') }}}}")
        if op in ("in", "not in"):
            values = f.get("values") if isinstance(f.get("values"), list) else str(f.get("value") or "").split(",")
            values = [v.strip() if isinstance(v, str) else v for v in values if str(v).strip()]
            if not values:
                raise MetricError(f"Give at least one value for {dim}")
            out.append(f"{ref} {OPS[op]} ({', '.join(_literal(v) for v in values)})")
        else:
            out.append(f"{ref} {OPS[op]} {_literal(f.get('value'))}")
    return out


def _profiles(project: dict[str, Any]) -> str:
    """MetricFlow uses the profile's default target: point it at the target this view uses."""
    pdir = connections.profiles_dir(project)
    target = project.get("target")
    if not target:
        return str(pdir)
    data = yaml.safe_load((pdir / "profiles.yml").read_text()) or {}
    name = connections.profile_name(project)
    if name not in data or data[name].get("target") == target:
        return str(pdir)
    data = {name: {**data[name], "target": target}}
    out = config.data_dir() / "profiles" / str(project["id"]) / "mf" / re.sub(r"\W", "_", target)
    out.mkdir(parents=True, exist_ok=True)
    (out / "profiles.yml").write_text(yaml.safe_dump(data, sort_keys=False))
    (out / "profiles.yml").chmod(0o600)
    return str(out)


def _args(spec: dict[str, Any]) -> list[str]:
    args: list[str] = []
    if spec.get("saved_query"):
        if not NAME_OK.match(spec["saved_query"]):
            raise MetricError("Bad saved query name")
        args += ["--saved-query", spec["saved_query"]]
    else:
        metrics = [m for m in spec.get("metrics") or [] if m]
        if not metrics:
            raise MetricError("Pick at least one metric")
        for m in metrics:
            if not NAME_OK.match(m):
                raise MetricError(f"{m!r} is not a metric name")
        args += ["--metrics", ",".join(metrics)]
        group = []
        grain = spec.get("grain")
        if grain:
            if grain not in GRAINS:
                raise MetricError(f"Time grain must be one of {', '.join(GRAINS)}")
            group.append(f"metric_time__{grain}")
        for g in spec.get("group_by") or []:
            if not GROUP_OK.match(g):
                raise MetricError(f"{g!r} is not a dimension name")
            if g not in group:
                group.append(g)
        if group:
            args += ["--group-by", ",".join(group)]
        for clause in where_clause(spec.get("filters") or []):
            args += ["--where", clause]
        order = spec.get("order") or ([f"-metric_time__{grain}"] if grain else [])
        for o in order:
            if not GROUP_OK.match(o.lstrip("-")):
                raise MetricError(f"Cannot order by {o!r}")
        if order:
            args += ["--order", ",".join(order)]
    for key, flag in (("start", "--start-time"), ("end", "--end-time")):
        value = str(spec.get(key) or "").strip()
        if value:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?", value):
                raise MetricError(f"{key} must be a date like 2025-01-31")
            args += [flag, value]
    limit = int(spec.get("limit") or 500)
    args += ["--limit", str(max(1, min(limit, MAX_ROWS)))]
    return args


def _run(project: dict[str, Any], args: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    env = {**os.environ, "NO_COLOR": "1", "DBT_PROFILES_DIR": _profiles(project), "TERM": "dumb",
           **connections.env_vars(project)}
    try:
        return subprocess.run([_exe(), *args], cwd=project["path"], capture_output=True, text=True,
                              timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        raise MetricError(f"MetricFlow took longer than {timeout} seconds") from exc


def _clean(text: str) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", text or "")
    lines = [ln for ln in text.splitlines() if ln.strip() and not re.match(r"^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏✔]", ln.strip())]
    return "\n".join(lines)


def _error(res: subprocess.CompletedProcess) -> str:
    text = _clean(res.stdout + "\n" + res.stderr)
    for marker in ("ERROR:", "Error:", "error:", "Exception"):
        if marker in text:
            text = text[text.index(marker):]
            break
    return text.strip()[:1500] or "MetricFlow failed"


def _explain(project: dict[str, Any], args: list[str]) -> str:
    explain = _run(project, ["query", *args, "--explain"])
    if explain.returncode != 0:
        raise MetricError(_error(explain))
    out = _clean(explain.stdout)
    return out[out.index("SELECT"):] if "SELECT" in out else out


def compile_sql(project: dict[str, Any], spec: dict[str, Any]) -> str:
    """The warehouse SQL MetricFlow would run, without running it."""
    if not semantic_manifest(project):
        raise MetricError("No semantic manifest yet: run dbt parse first")
    return _explain(project, _args(spec)).strip()


def query(project: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Run a metric query. Returns the SQL MetricFlow generated and the rows."""
    if not semantic_manifest(project):
        raise MetricError("No semantic manifest yet: run dbt parse first")
    args = _args(spec)
    started = time.monotonic()
    sql = _explain(project, args)
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "out.csv"
        res = _run(project, ["query", *args, "--csv", str(target)])
        if res.returncode != 0 or not target.exists():
            raise MetricError(_error(res))
        with target.open(newline="") as fh:
            reader = csv.reader(fh)
            columns = next(reader, [])
            rows = [[_num(v) for v in row] for row in reader]
    return {"columns": columns, "rows": rows, "sql": sql.strip(), "elapsed": round(time.monotonic() - started, 3),
            "row_count": len(rows)}


def _num(value: str) -> Any:
    if value == "":
        return None
    try:
        return int(value)
    except ValueError:
        try:
            return float(value)
        except ValueError:
            return value
