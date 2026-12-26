"""The Explore page: drag dbt metrics and dimensions together, get a table or a chart.

What a person puts together is a small description (rows, columns, values, filters, sort), never SQL. It becomes
one or more SELECTs from ``semantic.metrics`` (semantic_sql.py), so MetricFlow works out every number at exactly
the detail asked for. A pivoted table asks separately for its rows, its cells and its totals: the total of a ratio
or of a count of distinct people is not the sum of its parts.

The queries run like those of the SQL page: read-only, with sensitive columns masked for the person asking.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterator

import sqlglot
from sqlglot import exp

from . import connections, governance, reportcharts, reports, semantic_api, semantic_sql, sqlquery, usage
from .metrics import MetricError
from .sqlquery import QueryError

GRAINS = ("hour", "day", "week", "month", "quarter", "year")
UNITS = ("day", "week", "month", "quarter", "year")
MAX_FIELDS, MAX_METRICS, MAX_FILTERS = 8, 12, 30
MAX_ROWS = 5000
TIME = "metric_time"
DIMENSION_OPS = ("is", "is_not", "contains", "not_contains", "starts", "empty", "not_empty", ">", ">=", "<", "<=")
TIME_OPS = ("last", "this", "between", "from", "before", "empty", "not_empty")
METRIC_OPS = (">", ">=", "<", "<=", "=", "!=", "between")
_COMPARE = {">": exp.GT, ">=": exp.GTE, "<": exp.LT, "<=": exp.LTE, "=": exp.EQ, "!=": exp.NEQ}


def _layer(project: dict[str, Any]) -> semantic_sql.Layer | None:
    try:
        kind = reports._kind(project)
    except reports.ReportError as exc:  # no usable connection
        raise QueryError(str(exc)) from exc
    return semantic_sql.layer(project, kind)


def _base_grain(layer: semantic_sql.Layer, name: str, metrics: list[str] = ()) -> str:
    """The finest detail a date has. Every metric keeps its own, so several together share the coarsest."""
    if name != TIME:
        grain = layer.dimensions[name]["grain"] or "day"
    else:
        found = [layer.metrics[m]["time_grain"] or "day" for m in metrics]
        grain = max(found, key=semantic_sql.GRAINS.index) if found else "day"
    return grain if grain in GRAINS else "hour"


def _is_time(layer: semantic_sql.Layer, name: str) -> bool:
    return name == TIME or layer.dimensions[name]["type"] == "time"


# ---- what there is to explore ----------------------------------------------------------------------

def catalog(project: dict[str, Any], explorations: list[dict[str, Any]], saved_queries: list[dict[str, Any]]) -> dict[str, Any]:
    problem, layer = None, None
    try:
        layer = _layer(project)
    except QueryError as exc:
        problem = str(exc)
    saved = []
    for e in explorations:
        try:
            saved.append({**e, "spec": upgrade(e["spec"])})
        except QueryError as exc:
            saved.append({**e, "spec": None, "problem": str(exc)})
    ready = []
    for q in saved_queries:
        entry = {"name": q["name"], "label": q.get("label") or q["name"], "description": q.get("description") or ""}
        try:
            ready.append({**entry, "spec": from_saved_query(q)})
        except (QueryError, MetricError) as exc:
            ready.append({**entry, "spec": None, "problem": str(exc)})
    return {"available": bool(layer), "problem": problem, "grains": GRAINS,
            "metrics": [{k: m[k] for k in ("name", "label", "description", "type", "dimensions", "time_grain", "additive", "format")}
                        for m in layer.metrics.values()] if layer else [],
            "dimensions": [{k: d[k] for k in ("name", "type", "grain", "label", "description")}
                           for d in layer.dimensions.values()] if layer else [],
            "explorations": saved, "saved_queries": ready}


# ---- reading what the person put together -----------------------------------------------------------

def _fields(items: Any) -> list[dict[str, Any]]:
    out = []
    for f in items or []:
        if not isinstance(f, dict) or not isinstance(f.get("name"), str):
            raise QueryError("A field needs a name")
        grain = f.get("grain") or None
        if grain is not None and grain not in GRAINS:
            raise QueryError(f"Dates can be shown per {', '.join(GRAINS)}")
        out.append({"name": f["name"].lower(), "grain": grain})
    return out


def key(field: dict[str, Any]) -> str:
    return f"{field['name']}__{field['grain']}" if field.get("grain") else field["name"]


def clean(spec: Any) -> dict[str, Any]:
    """The description with its shape checked, whether or not the project (still) has these metrics."""
    if not isinstance(spec, dict):
        raise QueryError("Nothing to explore")
    rows, columns = _fields(spec.get("rows")), _fields(spec.get("columns"))
    values = [str(v).lower() for v in spec.get("values") or []]
    filters = [f for f in spec.get("filters") or [] if isinstance(f, dict) and isinstance(f.get("field"), str)]
    names = [key(f) for f in rows + columns]
    if len(set(names)) != len(names) or len(set(values)) != len(values):
        raise QueryError("Each field can be used once in the rows and columns")
    if len(names) > MAX_FIELDS or len(values) > MAX_METRICS or len(filters) > MAX_FILTERS:
        raise QueryError(f"Use at most {MAX_FIELDS} fields, {MAX_METRICS} metrics and {MAX_FILTERS} filters")
    sort = spec.get("sort") or None
    if sort is not None and (not isinstance(sort, dict) or not isinstance(sort.get("by"), str)):
        raise QueryError("Sort by one of the fields shown")
    try:
        limit = max(1, min(int(spec.get("limit") or 500), MAX_ROWS))
    except (TypeError, ValueError):
        raise QueryError("The number of rows must be a number") from None
    chart = spec.get("chart") if isinstance(spec.get("chart"), dict) else {}
    kept = {k: v for k, v in chart.items() if k in ("type", "together") and isinstance(v, (str, bool)) and len(str(v)) < 30}
    return {"rows": rows, "columns": columns, "values": values,
            "filters": [{**{k: f[k] for k in ("op", "values", "n", "unit") if k in f}, "field": f["field"].lower()} for f in filters],
            "sort": {"by": sort["by"].lower(), "desc": bool(sort.get("desc"))} if sort else None,
            "limit": limit, "totals": spec.get("totals") is not False, "chart": kept}


def upgrade(spec: Any) -> dict[str, Any]:
    """Explorations and links from the older Metrics page say metrics, group_by and grain."""
    if not isinstance(spec, dict) or "metrics" not in spec:
        return clean(spec)
    if spec.get("saved_query"):
        raise QueryError(f"Open the dbt saved query {spec['saved_query']} from the list instead")
    rows = [{"name": TIME, "grain": spec["grain"]}] if spec.get("grain") else []
    rows += [_named(g) for g in spec.get("group_by") or []]
    filters = [_old_filter(f) for f in spec.get("filters") or []]
    start, end = str(spec.get("start") or "")[:10], str(spec.get("end") or "")[:10]
    if start and end:
        filters.append({"field": TIME, "op": "between", "values": [start, end]})
    elif start:
        filters.append({"field": TIME, "op": "from", "values": [start]})
    elif end:
        filters.append({"field": TIME, "op": "before", "values": [str(_date(end) + dt.timedelta(days=1))]})
    # it drew a line per value of the dimension after the date
    split = len(rows) == 2 and rows[0]["name"] == TIME
    return clean({"rows": rows[:1] if split else rows, "columns": rows[1:] if split else [], "values": spec["metrics"],
                  "filters": filters, "limit": spec.get("limit")})


def _named(text: str) -> dict[str, Any]:
    if "(" in text:
        import ast
        try:
            text = semantic_api._ref_name(ast.parse(text.strip(), mode="eval").body)
        except (SyntaxError, MetricError):
            raise QueryError(f"Explore cannot show {text}") from None
    name, grain = semantic_sql._split_grain(text.lower())
    return {"name": name, "grain": grain or ("day" if name == TIME else None)}


def _old_filter(f: dict[str, Any]) -> dict[str, Any]:
    name, op, value = str(f.get("dimension") or "").lower(), str(f.get("op") or "=").lower(), f.get("value")
    if f.get("time") or f.get("grain"):
        day = _date(value) if op not in ("in", "not in") else None
        after = str(day + dt.timedelta(days=1)) if day else ""
        found = {">=": ("from", [str(day)]), ">": ("from", [after]), "<": ("before", [str(day)]), "<=": ("before", [after]),
                 "=": ("between", [str(day), str(day)])}.get(op)
        if not found or f.get("grain") not in (None, "day"):
            raise QueryError(f"Explore cannot show the filter on {name}")
        return {"field": name, "op": found[0], "values": found[1]}
    if op in ("in", "not in"):
        values = f.get("values") if isinstance(f.get("values"), list) else [v.strip() for v in str(value or "").split(",") if v.strip()]
        return {"field": name, "op": "is" if op == "in" else "is_not", "values": values}
    if op == "like":
        text = str(value)
        inner = text.strip("%")
        if "%" in inner or "_" in inner or not text.endswith("%"):
            raise QueryError(f"Explore cannot show the pattern {text}")
        return {"field": name, "op": "contains" if text.startswith("%") else "starts", "values": [inner]}
    return {"field": name, "op": {"=": "is", "!=": "is_not"}.get(op, op), "values": [value]}


def from_saved_query(q: dict[str, Any]) -> dict[str, Any]:
    filters = [_old_filter(f) for w in q.get("where") or [] for f in semantic_api.parse_where(w)]
    rows = [_named(g) for g in q.get("group_by") or []]
    split = len(rows) == 2 and rows[0]["name"] == TIME
    return clean({"rows": rows[:1] if split else rows, "columns": rows[1:] if split else [],
                  "values": [str(m) for m in q.get("metrics") or []], "filters": filters})


def check(layer: semantic_sql.Layer, spec: dict[str, Any]) -> dict[str, Any]:
    """The description against this environment's metrics. Dates without a step get the finest one they have."""
    gone = [n for n in [f["name"] for f in spec["rows"] + spec["columns"]] if n != TIME and n not in layer.dimensions]
    gone += [m for m in spec["values"] if m not in layer.metrics]
    gone += [f["field"] for f in spec["filters"] if f["field"] != TIME and f["field"] not in layer.dimensions and f["field"] not in layer.metrics]
    if gone:
        raise QueryError(f"This environment has no metric or field called {', '.join(dict.fromkeys(gone))}. "
                         "Take it out, or switch to an environment that has it.")
    for f in spec["rows"] + spec["columns"]:
        if not _is_time(layer, f["name"]):
            f["grain"] = None
            continue
        base = _base_grain(layer, f["name"], spec["values"])
        f["grain"] = f["grain"] or base
        if GRAINS.index(f["grain"]) < GRAINS.index(base):
            raise QueryError(f"This date goes no finer than per {base}")
    if not spec["values"] and not [f for f in spec["rows"] + spec["columns"] if f["name"] != TIME]:
        raise QueryError("Add a metric or a field to see something")
    return spec


# ---- filters -----------------------------------------------------------------------------------------

def _date(value: Any) -> dt.date:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        raise QueryError("Fill in the date of the filter, like 2026-01-31") from None


def _start(day: dt.date, unit: str) -> dt.date:
    if unit == "week":
        return day - dt.timedelta(days=day.weekday())
    if unit == "month":
        return day.replace(day=1)
    if unit == "quarter":
        return day.replace(month=(day.month - 1) // 3 * 3 + 1, day=1)
    return day.replace(month=1, day=1) if unit == "year" else day


def _shift(day: dt.date, unit: str, n: int) -> dt.date:
    """``day`` is the first day of its unit."""
    if unit in ("day", "week"):
        return day + dt.timedelta(days=n * (7 if unit == "week" else 1))
    months = day.year * 12 + day.month - 1 + n * {"month": 1, "quarter": 3, "year": 12}[unit]
    return dt.date(months // 12, months % 12 + 1, 1)


def period(f: dict[str, Any], today: dt.date) -> tuple[dt.date | None, dt.date | None]:
    """The dates a filter means: from the first day up to, not including, the second."""
    op, values = f.get("op"), f.get("values") or []
    try:
        if op in ("last", "this"):
            unit = f.get("unit")
            n = int(f.get("n") or 1) if op == "last" else 1
            if unit not in UNITS or not 1 <= n <= 1000:
                raise QueryError("Fill in how far back the date filter goes")
            first = _start(today, unit)
            return _shift(first, unit, 1 - n), _shift(first, unit, 1)
        if op == "between":
            if len(values) != 2:
                raise QueryError("Fill in both dates of the filter")
            first, last = sorted(_date(v) for v in values)
            return first, last + dt.timedelta(days=1)
        first = _date(values[0] if values else "")
        return (first, None) if op == "from" else (None, first)
    except (OverflowError, ValueError) as exc:
        if isinstance(exc, QueryError):
            raise
        raise QueryError("That date filter goes too far") from exc


def _literal(value: Any) -> exp.Expression:
    if isinstance(value, bool):
        return exp.true() if value else exp.false()
    if isinstance(value, (int, float)):
        return exp.Literal.number(value) if value >= 0 else exp.Neg(this=exp.Literal.number(-value))
    text = str(value)
    if len(text) > 1000:
        raise QueryError("That filter value is too long")
    return exp.Literal.string(text)


def _number(value: Any) -> exp.Expression:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise QueryError("Fill in the number of the filter") from None
    if number != number or abs(number) == float("inf"):
        raise QueryError("Fill in the number of the filter")
    return _literal(int(number) if number.is_integer() and abs(number) < 1e15 else number)


def _dimension(f: dict[str, Any]) -> exp.Expression:
    col = exp.column(f["field"])
    op, values = f.get("op"), list(f.get("values") or [])
    empty = exp.Is(this=col.copy(), expression=exp.null())
    if op == "empty":
        return empty
    if op == "not_empty":
        return exp.Not(this=empty)
    if op not in DIMENSION_OPS:
        raise QueryError(f"Pick how to filter {f['field']}")
    if not values or len(values) > 1000 or any(isinstance(v, (dict, list)) for v in values):
        raise QueryError(f"Pick a value to filter {f['field']} by")
    if op in _COMPARE:
        return _COMPARE[op](this=col, expression=_number(values[0]))
    if op in ("contains", "not_contains", "starts"):
        text = str(values[0]).lower()
        if not text:
            raise QueryError(f"Fill in the text to look for in {f['field']}")
        at = exp.StrPosition(this=exp.Lower(this=exp.cast(col, "text")), substr=_literal(text))
        if op == "starts":
            return exp.EQ(this=at, expression=exp.Literal.number(1))
        if op == "contains":
            return exp.GT(this=at, expression=exp.Literal.number(0))
        return exp.paren(exp.or_(exp.EQ(this=at, expression=exp.Literal.number(0)), empty))
    known = [_literal(v) for v in values if v is not None]
    if op == "is":
        parts = ([exp.In(this=col, expressions=known) if len(known) > 1 else exp.EQ(this=col, expression=known[0])] if known else [])
        return exp.paren(exp.or_(*parts, *([empty] if None in values else [])))
    # "is not Paid" keeps the rows without a value: they are not Paid either
    if not known:
        return exp.Not(this=empty)
    other = exp.Not(this=exp.In(this=col, expressions=known)) if len(known) > 1 else exp.NEQ(this=col, expression=known[0])
    return other if None in values else exp.paren(exp.or_(other, empty))


def conditions(layer: semantic_sql.Layer, spec: dict[str, Any], today: dt.date) -> tuple[list[exp.Expression], list[exp.Expression]]:
    """(what goes in WHERE, what goes in HAVING)"""
    where, having = [], []
    for f in spec["filters"]:
        name, op, values = f["field"], f.get("op"), f.get("values") or []
        if name in layer.metrics:
            if op not in METRIC_OPS or len(values) < (2 if op == "between" else 1):
                raise QueryError(f"Fill in the filter on {layer.metrics[name]['label']}")
            value = exp.Max(this=exp.column(name))
            if op == "between":
                having += [exp.GTE(this=value, expression=_number(values[0])), exp.LTE(this=value.copy(), expression=_number(values[1]))]
            else:
                having.append(_COMPARE[op](this=value, expression=_number(values[0])))
        elif _is_time(layer, name) and op not in ("empty", "not_empty"):
            if op not in TIME_OPS:
                raise QueryError("Pick how to filter the date")
            first, until = period(f, today)
            for day, kind in ((first, exp.GTE), (until, exp.LT)):
                if day:
                    where.append(kind(this=exp.column(name), expression=exp.cast(exp.Literal.string(str(day)), "date")))
        else:
            where.append(_dimension(f))
    return where, having


# ---- asking --------------------------------------------------------------------------------------------

def _select(fields: list[dict[str, Any]], values: list[str], where: list[exp.Expression], having: list[exp.Expression],
            order: list[tuple[str, bool]]) -> exp.Select:
    keys = [key(f) for f in fields]
    q = exp.select(*[exp.alias_(exp.column(k), k, quoted=True) for k in keys],
                   *[exp.alias_(exp.Max(this=exp.column(m)), m, quoted=True) for m in values])
    q = q.from_(exp.table_(semantic_sql.TABLE, db=semantic_sql.SCHEMA))
    if where:
        q = q.where(*[w.copy() for w in where])
    if keys:
        q = q.group_by(*[exp.Literal.number(i + 1) for i in range(len(keys))])
    if having:
        q = q.having(*[h.copy() for h in having])
    outputs = keys + values
    for name, desc in order:
        q = q.order_by(exp.Ordered(this=exp.Literal.number(outputs.index(name) + 1), desc=desc, nulls_first=False))
    return q


def _order(spec: dict[str, Any], layer: semantic_sql.Layer) -> tuple[list[tuple[str, bool]], bool]:
    """(what to sort by, whether to turn the rows round afterwards).

    Unless the person sorts, dates run forward and everything else starts with the biggest. When there are more
    dates than fit, the latest are the ones to keep: ask from the latest back, then turn round."""
    rows, values = [key(f) for f in spec["rows"]], spec["values"]
    sort = spec["sort"]
    if sort and sort["by"] in rows + values:
        order = [(sort["by"], sort["desc"])]
    elif spec["rows"] and _is_time(layer, spec["rows"][0]["name"]):
        order = [(rows[0], True)] + ([(values[0], False)] if values and len(rows) > 1 else [])
        order += [(r, True) for r in rows if r not in [o[0] for o in order]]
        return order, True
    else:
        order = [(values[0], True)] if values and rows else []
    return order + [(r, False) for r in rows if r not in [o[0] for o in order]], False


def plain_sql(layer: semantic_sql.Layer, spec: dict[str, Any], dialect: str | None, today: dt.date) -> str:
    """The query behind a checked description, to see what it reads."""
    where, having = conditions(layer, spec, today)
    return semantic_sql.resolve(layer, _select(spec["rows"] + spec["columns"], spec["values"], where, having, []).sql(dialect=dialect), dialect)


def query(project: dict[str, Any], user: dict[str, Any] | None, spec: Any, today: dt.date | None = None) -> dict[str, Any]:
    started = time.monotonic()
    layer = _layer(project)
    if layer is None:
        raise QueryError("This environment has no dbt metrics yet. Define one in a semantic model and build the project.")
    spec = check(layer, upgrade(spec))
    today = today or dt.datetime.now(dt.timezone.utc).date()
    dialect = connections.adapter_for(project)[0].dialect
    where, having = conditions(layer, spec, today)
    order, turn = _order(spec, layer)
    rows, columns, values = spec["rows"], spec["columns"], spec["values"]
    asks: dict[str, tuple[exp.Select, int]] = {"rows": (_select(rows, values, where, having, order), spec["limit"])}
    # with a filter on a metric, a total would still count the rows it hides
    totals = bool(spec["totals"] and values and not having)
    if columns:
        asks["cells"] = (_select(rows + columns, values, where, [], []), sqlquery.max_rows())
        if totals and rows:
            asks["column_totals"] = (_select(columns, values, where, [], []), sqlquery.max_rows())
    if totals and rows:
        asks["total"] = (_select([], values, where, [], []), 1)

    def ask(item: tuple[str, tuple[exp.Select, int]]) -> tuple[str, dict[str, Any]]:
        name, (select, limit) = item
        sql = semantic_sql.resolve(layer, select.sql(dialect=dialect), dialect)
        found = sqlquery.execute(project, sql, limit)
        governance.apply_mask(project, user, found, sql, dialect)
        usage.record_sql(project, sql, (user or {}).get("username"), "eltmo")
        return name, {**found, "sql": sql}

    with ThreadPoolExecutor(max_workers=len(asks)) as pool:
        got = dict(pool.map(ask, asks.items()))
    if turn:
        got["rows"]["rows"].reverse()
    main = got.get("cells") or got["rows"]
    cells = got.get("cells")
    return {
        "spec": spec, "rows": got["rows"]["rows"], "truncated": got["rows"]["truncated"], "sql": main["sql"],
        "cells": cells["rows"] if cells else None, "cells_truncated": bool(cells and cells["truncated"]),
        "column_totals": got["column_totals"]["rows"] if "column_totals" in got else None,
        "total": (got["total"]["rows"] or [None])[0] if "total" in got else None,
        "totals_off": bool(spec["totals"] and values and having),
        "masked": sorted({c for g in got.values() for c in g["masked"]}),
        "periods": [_said(f, today) if _is_time_filter(layer, f) else None for f in spec["filters"]],
        "elapsed": round(time.monotonic() - started, 2)}


def _is_time_filter(layer: semantic_sql.Layer, f: dict[str, Any]) -> bool:
    return f["field"] not in layer.metrics and _is_time(layer, f["field"]) and f.get("op") not in ("empty", "not_empty")


def _said(f: dict[str, Any], today: dt.date) -> list[str | None]:
    first, until = period(f, today)
    return [str(first) if first else None, str(until - dt.timedelta(days=1)) if until else None]


def values_of(project: dict[str, Any], user: dict[str, Any] | None, field: str, search: str = "", limit: int = 200) -> dict[str, Any]:
    """The values a dimension has, to pick a filter from."""
    layer = _layer(project)
    field = field.lower()
    if layer is None or field not in layer.dimensions:
        raise QueryError("There is no such field in this environment")
    if _is_time(layer, field):
        raise QueryError("Filter a date by period")
    dialect = connections.adapter_for(project)[0].dialect
    where = [_dimension({"field": field, "op": "contains", "values": [search]})] if search.strip() else []
    sql = semantic_sql.resolve(layer, _select([{"name": field}], [], where, [], [(field, False)]).sql(dialect=dialect), dialect)
    found = sqlquery.execute(project, sql, max(1, min(limit, 1000)))
    governance.apply_mask(project, user, found, sql, dialect)
    if found["masked"]:
        raise QueryError("The values of this field are hidden because it is sensitive")
    return {"values": [r[0] for r in found["rows"]], "more": found["truncated"]}


# ---- as part of a report ---------------------------------------------------------------------------------

_CHARTS = {"line": "line_chart", "area": "area_chart", "column": "bar_chart", "stacked": "bar_chart", "bar": "horizontal_bar_chart"}


def report_blocks(project: dict[str, Any], spec: Any, chart: str, title: str = "", today: dt.date | None = None) -> list[dict[str, Any]]:
    """The exploration as blocks of a report, which reads the same metrics and stays up to date by itself."""
    layer = _layer(project)
    if layer is None:
        raise QueryError("This environment has no dbt metrics yet")
    spec = check(layer, upgrade(spec))
    if not spec["values"]:
        raise QueryError("Add a metric first: a report shows numbers")
    dialect = connections.adapter_for(project)[0].dialect
    today = today or dt.datetime.now(dt.timezone.utc).date()
    data = reportcharts.METRICS_TABLE
    _, having = conditions(layer, spec, today)
    shared: dict[str, Any] = {}
    # "last 30 days" keeps moving in the report too: dates are written as a calculation on today's date
    where = [w for f in spec["filters"] if f["field"] not in layer.metrics for w in _moving(layer, f, today)]
    if where:
        shared["where"] = exp.and_(*where).sql(dialect=dialect)
    if having:
        shared["having"] = exp.and_(*having).sql(dialect=dialect)
    dims, values, sort = spec["rows"] + spec["columns"], spec["values"], spec["sort"]
    label = lambda m: layer.metrics[m]["label"]  # noqa: E731
    fmt = lambda m: layer.metrics[m]["format"]  # noqa: E731

    if not dims:
        return [{"kind": "tag", "tag": "big_value", "attrs": {
            "data": data, "value": f"max({m})", "title": title if title and len(values) == 1 else label(m), **shared,
            **({"fmt": fmt(m)} if fmt(m) else {})}} for m in values]
    order, _ = _order(spec, layer)
    tag = _CHARTS.get(chart)
    if tag and len(dims) <= 2:
        out = []
        # several metrics on one axis are one chart. Charts that take metrics by name give each its label and format
        named = tag != "horizontal_bar_chart"
        together = bool(spec["chart"].get("together")) and len(values) > 1 and len(dims) == 1 and chart in ("line", "column")
        for ms in [values] if together else [[m] for m in values]:
            m = ms[0]
            axis, value = ("y", "x") if tag == "horizontal_bar_chart" else ("x", "y")
            said = title or ", ".join(map(label, ms))
            if title and len(values) > 1 and not together:
                said = f"{title} · {label(m)}"
            attrs: dict[str, Any] = {**({"metric": ms if together else m} if named else {"data": data}), axis: dims[0]["name"],
                                     **({} if named else {value: f"max({m})"}), "title": said, **shared}
            if dims[0]["grain"]:
                attrs["date_grain"] = dims[0]["grain"]
            elif len(dims) == 1:
                by, desc = (sort["by"], sort["desc"]) if sort and sort["by"] in [*ms, dims[0]["name"]] else (m, True)
                attrs |= {"order": f"{by if by == dims[0]['name'] else f'max({by})'} {'desc' if desc else 'asc'}", "limit": min(spec["limit"], 50)}
            if len(dims) == 2:
                attrs["series"] = dims[1]["name"]
            if together and tag == "bar_chart":
                attrs["stacked"] = False
            elif tag in ("bar_chart", "area_chart", "horizontal_bar_chart") and len(dims) == 2:
                attrs["stacked"] = bool(layer.metrics[m]["additive"] and chart in ("stacked", "area", "bar"))
            if tag == "horizontal_bar_chart":
                attrs["x_axis_options"] = {"title": label(m)}
            if fmt(m) and not named:
                attrs[f"{value}_fmt"] = fmt(m)
            out.append({"kind": "tag", "tag": tag, "attrs": attrs})
        return out
    first = order[0] if order else ("", False)
    if sort is None and dims[0]["grain"]:
        first = (key(dims[0]), False)

    def part(tag_: str, f: dict[str, Any]) -> dict[str, Any]:
        info = layer.dimensions.get(f["name"], {})
        name = info.get("label") or f["name"].split("__")[-1].replace("_", " ").capitalize()
        return {"tag": tag_, "attrs": {"value": f["name"], **({} if tag_ == "pivot" else {"title": "Date" if f["name"] == TIME else name}),
                                       **({"date_grain": f["grain"]} if f["grain"] else {}),
                                       **({"sort": "desc" if first[1] else "asc"} if key(f) == first[0] else {})}}

    return [{"kind": "tag", "tag": "table", "attrs": {"data": data, **({"title": title} if title else {}), **shared},
             "parts": [*(part("dimension", f) for f in spec["rows"]), *(part("pivot", f) for f in spec["columns"]),
                       *({"tag": "measure", "attrs": {"value": f"max({m})", "title": label(m),
                                                      **({"fmt": fmt(m)} if fmt(m) else {}),
                                                      **({"sort": "desc" if first[1] else "asc"} if m == first[0] else {})}}
                         for m in values)]}]


def _moving(layer: semantic_sql.Layer, f: dict[str, Any], today: dt.date) -> list[exp.Expression]:
    if not _is_time_filter(layer, f) or f.get("op") not in ("last", "this"):
        return conditions(layer, {"filters": [f]}, today)[0]
    period(f, today)  # checks it
    unit, n = f["unit"], int(f.get("n") or 1) if f["op"] == "last" else 1
    now = exp.cast(exp.CurrentDate(), "date")
    first = exp.DateTrunc(this=now, unit=exp.Literal.string(unit)) if unit != "day" else now
    size, step = {"week": (7, "day"), "quarter": (3, "month")}.get(unit, (1, unit))

    def moved(by: int) -> exp.Expression:
        made = exp.Interval(this=exp.Literal.number(abs(by) * size), unit=exp.var(step.upper()))
        return first.copy() if not by else (exp.Add if by > 0 else exp.Sub)(this=first.copy(), expression=made)

    return [exp.GTE(this=exp.column(f["field"]), expression=moved(1 - n)), exp.LT(this=exp.column(f["field"]), expression=moved(1))]


# -- and back: a chart of a report, opened to be changed

# What the exploration decides about a block. Everything else someone set (colors, size, which filters it follows) stays.
_OWN = {"data", "metric", "x", "y", "value", "date_grain", "series", "stacked", "where", "having", "title"}
_CHART_OWN = {"order", "limit"}
_PART_OWN = {"value", "metric", "date_grain", "sort"}
# Settings that change the numbers in a way Explore cannot show: these blocks are changed in their form
_BEYOND = {"y2", "date_range", "qualify", "dimensions", "pivots", "measures"}


class _Other(Exception):
    """Explore has no way to show this."""


def _metric_of(value: Any) -> str:
    found = re.fullmatch(r"max\(\s*(\w+)\s*\)", value, re.I) if isinstance(value, str) else None
    if not found:
        raise _Other
    return found[1].lower()


def _metrics_of(attrs: dict[str, Any], at: str) -> list[str]:
    if attrs.get("metric") not in (None, "", []):
        named = attrs["metric"] if isinstance(attrs["metric"], list) else [attrs["metric"]]
        if not all(isinstance(m, str) and re.fullmatch(r"\w+", m) for m in named):
            raise _Other
        return [m.lower() for m in named]
    if str(attrs.get("data") or "").lower() != reportcharts.METRICS_TABLE:
        raise _Other
    given = attrs.get(at)
    return [_metric_of(v) for v in (given if isinstance(given, list) else [given])]


def _field_of(layer: semantic_sql.Layer, name: Any, grain: Any) -> dict[str, Any]:
    if not isinstance(name, str) or (name.lower() != TIME and name.lower() not in layer.dimensions) or (grain or "day") not in GRAINS:
        raise _Other
    return {"name": name.lower(), "grain": grain if _is_time(layer, name.lower()) else None}


def _plain(e: exp.Expression, dialect: str) -> str:
    return sqlglot.parse_one(e.sql(dialect=dialect), read=dialect).unnest().sql(dialect=dialect)


def _read_filters(layer: semantic_sql.Layer, text: Any, dialect: str, today: dt.date) -> list[dict[str, Any]]:
    """The filters behind a condition. Each one is written out again and must come out the same, so a condition is
    never read as something it is not."""
    if text in (None, ""):
        return []
    if not isinstance(text, str) or "{{" in text or "$" in text:
        raise _Other
    try:
        tree = sqlglot.parse_one(text, read=dialect)
    except sqlglot.errors.SqlglotError:
        raise _Other from None
    parts = list(tree.flatten(unnest=False)) if isinstance(tree, exp.And) else [tree]
    said, out, i = [_plain(p, dialect) for p in parts], [], 0
    while i < len(parts):
        names = {c.name.lower() for c in parts[i].find_all(exp.Column)}
        name = names.pop() if len(names) == 1 else ""
        for f in _guesses(layer, name, parts[i:i + 2], today):
            try:
                where, having = conditions(layer, {"filters": [f]}, today)
                made = [_plain(e, dialect) for e in (having if name in layer.metrics else _moving(layer, f, today) or where)]
            except QueryError:
                continue
            if made == said[i:i + len(made)]:
                out.append(f)
                i += len(made)
                break
        else:
            raise _Other
    return out


def _guesses(layer: semantic_sql.Layer, name: str, parts: list[exp.Expression], today: dt.date) -> Iterator[dict[str, Any]]:
    def literals(e: exp.Expression) -> list[Any]:
        out: list[Any] = []
        for x in e.find_all(exp.Literal, exp.Boolean, bfs=False):
            if isinstance(x, exp.Boolean):
                out.append(bool(x.this))
            elif x.is_string:
                out.append(x.this)
            else:
                number = float(x.this)
                number = int(number) if number.is_integer() else number
                out.append(-number if isinstance(x.parent, exp.Neg) else number)
        return out

    here, both = literals(parts[0]), [v for p in parts for v in literals(p)]
    if name in layer.metrics:
        yield {"field": name, "op": "between", "values": both[:2]}
        yield from ({"field": name, "op": op, "values": here[:1]} for op in METRIC_OPS if op != "between")
        return
    if name != TIME and name not in layer.dimensions:
        return
    yield from ({"field": name, "op": op} for op in ("empty", "not_empty"))
    if _is_time(layer, name):
        yield from ({"field": name, "op": "this", "unit": unit} for unit in UNITS)
        for back in {int(n) for n in re.findall(r"\d+", parts[0].sql())}:
            for unit, size in (("day", 1), ("week", 7), ("month", 1), ("quarter", 3), ("year", 1)):
                if back and back % size == 0 and back // size < 1000:
                    yield {"field": name, "op": "last", "n": back // size + 1, "unit": unit}
        days = [str(v)[:10] for v in both if re.match(r"\d{4}-\d\d-\d\d", str(v))]
        if len(days) == 2:
            yield {"field": name, "op": "between", "values": [days[0], str(dt.date.fromisoformat(days[1]) - dt.timedelta(days=1))]}
        if days:
            yield from ({"field": name, "op": op, "values": days[:1]} for op in ("from", "before"))
        return
    texts = [v for v in here if isinstance(v, str)]
    for op in DIMENSION_OPS:
        if op not in ("empty", "not_empty"):
            for values in ((texts[:1],) if op in ("contains", "not_contains", "starts") else (here, [*here, None], [None])):
                if values:
                    yield {"field": name, "op": op, "values": values}


def _read(layer: semantic_sql.Layer, block: dict[str, Any], dialect: str, today: dt.date) -> dict[str, Any]:
    """A block as the description Explore works with, and its title. Raises _Other when that would lose something."""
    tag, attrs, parts = block.get("tag"), block.get("attrs"), block.get("parts") or []
    if block.get("kind") != "tag" or not attrs or _BEYOND & set(attrs) or any("date_range" in p["attrs"] for p in parts):
        raise _Other
    spec: dict[str, Any] = {"rows": [], "columns": [], "values": [], "sort": None, "chart": {}, "limit": 500,
                            "filters": [*_read_filters(layer, attrs.get("where"), dialect, today), *_read_filters(layer, attrs.get("having"), dialect, today)]}
    if tag == "big_value":
        spec["values"] = _metrics_of(attrs, "value")
    elif tag == "table":
        sorts = []
        for p in parts:
            a = p["attrs"]
            if p["tag"] == "measure":
                found = _metrics_of({"data": attrs.get("data") or a.get("data"), **a}, "value")
                spec["values"] += found
                name = found[0]
            else:
                f = _field_of(layer, a.get("value"), a.get("date_grain"))
                spec["rows" if p["tag"] == "dimension" else "columns"].append(f)
                name = key(f)
            if a.get("sort"):
                sorts.append((p["tag"], {"by": name, "desc": a["sort"] == "desc"}))
        if len(sorts) > 1 or not spec["rows"] + spec["columns"]:
            raise _Other
        if sorts and (sorts[0][0] != "pivot" or spec["rows"] or sorts[0][1]["desc"]):
            if sorts[0][0] == "pivot":
                raise _Other
            spec["sort"] = sorts[0][1]
        spec["chart"] = {"type": "none"}
    elif tag in _CHARTS.values():
        across, up = ("y", "x") if tag == "horizontal_bar_chart" else ("x", "y")
        spec["values"] = _metrics_of(attrs, up)
        x = attrs.get(across) or (TIME if attrs.get("metric") else None)
        spec["rows"] = [_field_of(layer, x, attrs.get("date_grain"))]
        if attrs.get("series"):
            spec["columns"] = [_field_of(layer, attrs["series"], None)]
        split, stacked = bool(attrs.get("series")), attrs.get("stacked", True) is not False
        adds = all(layer.metrics[m]["additive"] for m in spec["values"] if m in layer.metrics)
        if len(spec["values"]) > 1:  # several on one axis: side by side, never on top of each other
            if split or tag in ("area_chart", "horizontal_bar_chart") or (tag == "bar_chart" and stacked):
                raise _Other
            spec["chart"]["together"] = True
        if split and tag in ("area_chart", "horizontal_bar_chart") and stacked != adds:
            raise _Other
        kind = {"line_chart": "line", "area_chart": "area", "horizontal_bar_chart": "bar"}.get(tag) or ("stacked" if split and stacked and adds else "column")
        spec["chart"]["type"] = kind
        if attrs.get("order"):
            said = re.fullmatch(r"(max\(\s*\w+\s*\)|\w+)(?:\s+(asc|desc))?", str(attrs["order"]).strip(), re.I)
            by = said and (_metric_of(said[1]) if "(" in said[1] else said[1].lower())
            if not said or by not in [*spec["values"], spec["rows"][0]["name"]] or split or spec["rows"][0]["grain"]:
                raise _Other
            spec["sort"] = {"by": by, "desc": (said[2] or "").lower() == "desc"}
            if spec["sort"] == {"by": spec["values"][0], "desc": True}:
                spec["sort"] = None
        if attrs.get("limit") is not None:
            if not isinstance(attrs["limit"], int) or split or spec["rows"][0]["grain"]:
                raise _Other
            spec["limit"] = attrs["limit"]
    else:
        raise _Other
    try:
        spec = check(layer, clean(spec))
    except QueryError:
        raise _Other from None
    title = attrs.get("title") or ""
    if not isinstance(title, str) or "{{" in title:
        raise _Other
    # the name it gets by itself follows the metric when that changes
    return {"spec": spec, "title": "" if title == ", ".join(layer.metrics[m]["label"] for m in spec["values"]) else title}


def from_report(project: dict[str, Any], report: str, path: list[int], today: dt.date | None = None) -> dict[str, Any]:
    """A chart of a report to change in Explore; without a spec when only the form can show everything it does."""
    text = reports.page_text(project, report)
    try:
        block = reportcharts._at(reportcharts.outline(text), path)[0]
    except reportcharts.ChartError as exc:
        raise reports.ReportError(str(exc)) from exc
    layer = _layer(project)
    if block is None or layer is None:
        return {"spec": None}
    try:
        found = _read(layer, block, connections.adapter_for(project)[0].dialect, today or dt.datetime.now(dt.timezone.utc).date())
    except _Other:
        return {"spec": None}
    return {**found, "mark": reportcharts.revision(text[block["start"]:block["end"]])}


def _keep(old: dict[str, Any], new: dict[str, Any], sorted_: bool) -> dict[str, Any]:
    """The new block with what someone had set by hand on the old one, as far as the new kind of block knows it."""
    known = reportcharts.catalog()["tags"][new["tag"]]
    takes = {a["name"] for a in known["attributes"]}
    was, now = old["attrs"], dict(new["attrs"])
    chart = old["tag"] in _CHARTS.values()
    up = lambda b: "x" if b["tag"] == "horizontal_bar_chart" else "value" if b["tag"] == "big_value" else "y"  # noqa: E731
    try:
        same = new["tag"] != "table" and _metrics_of(was, up(old)) == _metrics_of(now, up(new))
    except _Other:
        same = False
    follows = {f"{up(old)}_fmt", "fmt", f"{up(old)}_axis_options"}  # these are about the metric it showed
    for k, v in was.items():
        if k not in _OWN | (_CHART_OWN if chart else set()) and k in takes and (same or k not in follows):
            now[k] = v
    if chart and old["tag"] == new["tag"] and not sorted_ and was.get("x" if up(old) == "y" else "y") == now.get("x" if up(new) == "y" else "y"):
        for k in _CHART_OWN & set(now):
            if k not in was:  # it had no order of its own
                now.pop(k)
    if same and now.get("limit") == 50 and isinstance(was.get("limit"), int):
        now["limit"] = was["limit"]
    out = {**new, "attrs": now}
    before = old.get("parts") or []
    if new["tag"] == "table" and old["tag"] == "table":
        name = lambda p: (p["tag"] == "measure", str(p["attrs"].get("metric") or p["attrs"].get("value")).lower().removeprefix("max(").removesuffix(")").strip())  # noqa: E731
        by, plain = {name(p): p["attrs"] for p in before}, not sorted_ and not any(p["attrs"].get("sort") for p in before)
        out["parts"] = [{**p, "attrs": {**{k: v for k, v in p["attrs"].items() if not (plain and k == "sort")},
                                        **{k: v for k, v in by.get(name(p), {}).items() if k not in _PART_OWN}}} for p in new["parts"]]
    elif new["tag"] != "table":
        kept = [p for p in before if p["tag"] in (known.get("children") or [])]
        if kept:
            out["parts"] = kept
    return out


def add_to_report(project: dict[str, Any], spec: Any, chart: str, title: str, report: str, new_title: str,
                  today: dt.date | None = None, into: list[int] | None = None, path: list[int] | None = None, mark: str = "") -> dict[str, str]:
    """Put the exploration in a report: at the end, inside a layout block (``into``) or in place of the chart it was
    opened from (``path``, and ``mark`` to know it again). Without a report it starts one. All are changes to files in
    Development. ``before`` is the page as it was, for Undo."""
    made = report_blocks(project, spec, chart, " ".join((title or "").split())[:120], today)
    try:
        for b in made:
            reportcharts.render(b)  # so that nothing is written when a block would be refused
        slug = report or reports.create(project, new_title)["slug"]
        before = text = reports.page_text(project, slug)
        if path:
            path = _find(text, path, mark)
            old = reportcharts._at(reportcharts.outline(text), path)[0]
            made[0] = _keep(old, made[0], bool(clean(upgrade(spec))["sort"]))
            text = reportcharts.change(text, {"action": "replace", "path": path, "block": made[0]})
            for n, b in enumerate(made[1:], 1):
                text = reportcharts.change(text, {"action": "add", "parent": path[:-1], "at": path[-1] + n, "block": b})
        else:
            for b in made:
                text = reportcharts.change(text, {"action": "add", "parent": into or [], "block": b})
    except reportcharts.ChartError as exc:
        raise reports.ReportError(str(exc)) from exc
    reports.write_page(project, slug, before, text)
    return {"slug": slug, "before": before}


def _find(text: str, path: list[int], mark: str) -> list[int]:
    """Where the chart is now: the report may have changed while the person was exploring."""
    def every(found: list[dict[str, Any]], above: list[int]) -> Iterator[tuple[list[int], dict[str, Any]]]:
        for i, b in enumerate(found):
            yield [*above, i], b
            yield from every(b.get("children") or [], [*above, i])

    same = [p for p, b in every(reportcharts.outline(text), []) if reportcharts.revision(text[b["start"]:b["end"]]) == mark]
    if path in same or len(same) == 1:
        return path if path in same else same[0]
    raise reportcharts.ChartError("Someone changed this chart in the meantime. Open it again from the report.")


def safe_today(text: str | None) -> dt.date:
    """The date where the person is, when it is believable; else the server's."""
    here = dt.datetime.now(dt.timezone.utc).date()
    if text and re.fullmatch(r"\d{4}-\d\d-\d\d", text):
        try:
            day = dt.date.fromisoformat(text)
        except ValueError:
            return here
        if abs((day - here).days) <= 1:
            return day
    return here
