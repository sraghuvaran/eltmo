"""The Semantic Layer API for BI tools and scripts.

It sits on the same MetricFlow queries as the Metrics explorer and adds what outside tools need:

* a flat query endpoint (JSON, records or CSV), also as a plain GET so Excel, Power BI, Google
  Sheets, Tableau and Python can load a metric from a URL with an API token;
* a SQL endpoint that takes the dbt Semantic Layer's own syntax,
  ``select * from {{ semantic_layer.query(metrics=['revenue'], group_by=[Dimension('order__status')]) }}``;
* dimension values for filter pickers, and ready-to-paste connection snippets.

Nothing here runs raw SQL. A SQL request is read as a template call whose arguments are literals,
and ``where`` text must be conditions on Dimension/TimeDimension/Entity references; both end up
as the structured spec the explorer uses, so values are quoted and names are checked.
"""
from __future__ import annotations

import ast
import csv
import io
import re
from typing import Any

from . import metrics
from .metrics import GRAINS, MetricError

MAX_ROWS = metrics.MAX_ROWS
FORMATS = ("json", "records", "csv")

_CALL = re.compile(r"^\s*select\s+(?P<cols>.+?)\s+from\s*\{\{(?P<call>.+)\}\}\s*"
                   r"(?:order\s+by\s+(?P<order>[^;]+?))?\s*(?:limit\s+(?P<limit>\d+))?\s*;?\s*$",
                   re.I | re.S)
_REF = (r"\{\{\s*(?P<kind>Dimension|TimeDimension|Entity)\(\s*'(?P<name>[A-Za-z_]\w*(?:__[A-Za-z_]\w*)*)'"
        r"(?:\s*,\s*'(?P<grain>\w+)')?\s*\)\s*\}\}")
_COND = re.compile(rf"^\s*{_REF}\s*(?P<op>!=|>=|<=|=|>|<|not\s+in|in|like)\s*(?P<rhs>.+?)\s*$", re.I | re.S)
_REFS = {"Dimension", "TimeDimension", "Entity"}


# ---- SQL syntax ---------------------------------------------------------------------------------

def _split_and(text: str) -> list[str]:
    """Split on AND outside quotes and brackets."""
    parts, depth, quote, cur, i = [], 0, "", "", 0
    while i < len(text):
        ch = text[i]
        if quote:
            cur += ch
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            cur += ch
        elif ch in "({":
            depth += 1
            cur += ch
        elif ch in ")}":
            depth -= 1
            cur += ch
        elif depth == 0 and re.match(r"\s+and\s+", text[i:], re.I):
            parts.append(cur)
            cur = ""
            i += re.match(r"\s+and\s+", text[i:], re.I).end()
            continue
        else:
            cur += ch
        i += 1
    parts.append(cur)
    return [p for p in parts if p.strip()]


def _literal(text: str) -> Any:
    try:
        value = ast.literal_eval(text.strip())
    except (ValueError, SyntaxError):
        raise MetricError(f"Cannot read the value {text.strip()[:40]!r}: use a quoted string, a number or "
                          "a list in brackets or parentheses") from None
    return value


def parse_where(text: str) -> list[dict[str, Any]]:
    """`{{ Dimension('order__status') }} = 'x' AND ...` as structured filters."""
    filters = []
    for part in _split_and(text or ""):
        m = _COND.match(part)
        if not m:
            raise MetricError(f"Cannot read the filter {part.strip()[:60]!r}: use "
                              "{{ Dimension('name') }} = 'value'")
        op = re.sub(r"\s+", " ", m["op"].lower())
        value = _literal(m["rhs"])
        if op in ("in", "not in"):
            if not isinstance(value, (list, tuple)):
                raise MetricError("in needs a list, like ('a', 'b')")
            f: dict[str, Any] = {"dimension": m["name"], "op": op, "values": list(value)}
        else:
            if isinstance(value, (list, tuple, dict, set)):
                raise MetricError(f"{op} needs a single value")
            f = {"dimension": m["name"], "op": op, "value": value}
        if m["kind"] == "TimeDimension":
            f["time"] = True
            if m["grain"]:
                f["grain"] = m["grain"]
        filters.append(f)
    return filters


def _ref_name(node: ast.AST) -> str:
    """`'a__b'`, `Dimension('a__b')`, `TimeDimension('metric_time', 'month')` -> the group-by name."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _REFS and not node.keywords:
        args = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        if len(args) == len(node.args) and 1 <= len(args) <= 2:
            if len(args) == 2:
                if args[1] not in GRAINS:
                    raise MetricError(f"Time grain must be one of {', '.join(GRAINS)}")
                return f"{args[0]}__{args[1]}"
            return args[0]
    raise MetricError("Use plain names or Dimension('name'), TimeDimension('name', 'grain') in the list")


def _names(node: ast.AST) -> list[str]:
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_ref_name(e) for e in node.elts]
    return [_ref_name(node)]


def parse_sql(sql: str) -> dict[str, Any]:
    """A `select ... from {{ semantic_layer.query(...) }}` request as a query spec.

    Also returns `columns` (the select list, or None for *) to project the result onto."""
    if len(sql) > 8000:
        raise MetricError("The query is too long")
    m = _CALL.match(sql)
    if not m:
        raise MetricError("Write the query as: select * from {{ semantic_layer.query(metrics=['revenue'], "
                          "group_by=[Dimension('order__status')]) }}")
    try:
        call = ast.parse(m["call"].strip(), mode="eval").body
    except SyntaxError:
        raise MetricError("Could not read semantic_layer.query(...): check the brackets and quotes") from None
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "query"
            and isinstance(call.func.value, ast.Name) and call.func.value.id == "semantic_layer" and not call.args):
        raise MetricError("Only semantic_layer.query(...) is supported")
    spec: dict[str, Any] = {"metrics": [], "group_by": [], "filters": [], "order": [], "limit": 500}
    for kw in call.keywords:
        key, val = kw.arg, kw.value
        if key == "metrics":
            spec["metrics"] = _names(val)
        elif key == "group_by":
            spec["group_by"] = _names(val)
        elif key == "where":
            text = _literal(ast.unparse(val))
            if not isinstance(text, str):
                raise MetricError("where must be a string")
            spec["filters"] = parse_where(text)
        elif key == "order_by":
            names = []
            for e in (val.elts if isinstance(val, (ast.List, ast.Tuple)) else [val]):
                desc = isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.USub)
                names.append(("-" if desc else "") + _ref_name(e.operand if desc else e))
            spec["order"] = names
        elif key == "limit":
            spec["limit"] = _literal(ast.unparse(val))
        elif key == "saved_query":
            spec["saved_query"] = _literal(ast.unparse(val))
        elif key in ("start", "end"):
            spec[key] = _literal(ast.unparse(val))
        else:
            raise MetricError(f"semantic_layer.query does not take {key!r}")
    if m["order"]:
        spec["order"] = [("-" if re.search(r"\s+desc$", o.strip(), re.I) else "") + re.sub(r"\s+(asc|desc)$", "", o.strip(), flags=re.I)
                         for o in m["order"].split(",")]
    if m["limit"]:
        spec["limit"] = int(m["limit"])
    try:
        spec["limit"] = int(spec["limit"])
    except (TypeError, ValueError):
        raise MetricError("limit must be a number") from None
    cols = m["cols"].strip()
    spec["columns"] = None if cols == "*" else [c.strip().strip('"') for c in cols.split(",")]
    return spec


def project_columns(result: dict[str, Any], columns: list[str] | None) -> dict[str, Any]:
    if not columns:
        return result
    missing = [c for c in columns if c not in result["columns"]]
    if missing:
        raise MetricError(f"No column {missing[0]!r} in the result; it has {', '.join(result['columns'])}")
    idx = [result["columns"].index(c) for c in columns]
    return {**result, "columns": columns, "rows": [[row[i] for i in idx] for row in result["rows"]]}


# ---- GET parameters -----------------------------------------------------------------------------

def _csv_list(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def spec_from_params(*, metrics_: str | None, group_by: str | None, grain: str | None, filters: list[str],
                     start: str | None, end: str | None, order: str | None, limit: int,
                     saved_query: str | None) -> dict[str, Any]:
    """A GET request's parameters as a spec. Each `filter` is `dimension:op:value`, e.g.
    `order__status:!=:returned` or `order__status:in:a,b`."""
    conds = []
    for raw in filters:
        parts = raw.split(":", 2)
        if len(parts) != 3:
            raise MetricError(f"Filter {raw!r} should look like dimension:op:value")
        dim, op, value = parts
        conds.append({"dimension": dim, "op": op.lower().replace("_", " "), "value": value})
    return {"metrics": _csv_list(metrics_), "group_by": _csv_list(group_by), "grain": grain or None,
            "filters": conds, "start": start, "end": end, "order": _csv_list(order), "limit": limit,
            "saved_query": saved_query or None}


# ---- output -------------------------------------------------------------------------------------

def shape(result: dict[str, Any], fmt: str) -> Any:
    """Rows in the format a client asked for. `csv` returns text."""
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(result["columns"])
        for row in result["rows"]:
            writer.writerow(["" if v is None else _csv_safe(v) for v in row])
        return buf.getvalue()
    if fmt == "records":
        return {"data": [dict(zip(result["columns"], row)) for row in result["rows"]],
                "row_count": result["row_count"], "sql": result["sql"], "elapsed": result["elapsed"]}
    if fmt == "json":
        return result
    raise MetricError(f"format must be one of {', '.join(FORMATS)}")


def _csv_safe(value: Any) -> Any:
    """Stop a spreadsheet from running a cell that starts like a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def dimension_values(project: dict[str, Any], metric: str, dimension: str, limit: int = 200, run: Any = None) -> dict[str, Any]:
    """Distinct values of a dimension, as seen through a metric (for filter pickers). `run` also hides sensitive columns."""
    res = (run or metrics.query)(project, {"metrics": [metric], "group_by": [dimension], "order": [dimension],
                                  "limit": max(1, min(limit, 1000))})
    col = res["columns"].index(dimension) if dimension in res["columns"] else 0
    if res["columns"][col] in (res.get("masked") or []):
        raise metrics.MetricError("The values of this field are hidden because it is sensitive")
    return {"dimension": dimension, "metric": metric, "values": [r[col] for r in res["rows"]]}


def connect_info(base_url: str, project_id: int, example: dict[str, Any] | None) -> dict[str, Any]:
    """Copy-ready snippets for connecting BI tools, built around a real metric when one exists."""
    root = f"{base_url.rstrip('/')}/api/projects/{project_id}/sl"
    metric = (example or {}).get("metric") or "revenue"
    dim = (example or {}).get("dimension")
    params = f"metrics={metric}&grain=month" + (f"&group_by={dim}" if dim else "")
    sql = (f"select * from {{{{ semantic_layer.query(metrics=['{metric}'], "
           f"group_by=[TimeDimension('metric_time', 'month')"
           + (f", Dimension('{dim}')" if dim else "") + "]) }}")
    return {
        "base_url": root,
        "csv_url": f"{root}/query?{params}&format=csv",
        "auth": "Send an API token (Settings > API tokens) as 'Authorization: Bearer dkln_...'.",
        "curl": f"curl -H 'Authorization: Bearer $ELTMO_TOKEN' '{root}/query?{params}&format=csv'",
        "curl_sql": (f"curl -X POST -H 'Authorization: Bearer $ELTMO_TOKEN' "
                     f"-H 'Content-Type: application/json' -d '{{\"sql\": \"{sql}\"}}' {root}/sql"),
        "python": ("import os, pandas as pd, requests\n"
                   f"r = requests.get('{root}/query', params={{'metrics': '{metric}', 'grain': 'month', "
                   "'format': 'records'}, headers={'Authorization': 'Bearer ' + os.environ['ELTMO_TOKEN']})\n"
                   "df = pd.DataFrame(r.json()['data'])"),
        "power_bi": f"Get data > Web > Advanced: URL {root}/query?{params}&format=csv, header "
                    "Authorization = Bearer <token>. Choose Text/CSV.",
        "excel": "Data > From Web > Advanced, same URL and header as Power BI (Excel and Power BI share the connector).",
        "sheets": "Google Sheets cannot send a bearer header: use Apps Script UrlFetchApp.fetch(url, "
                  "{headers: {Authorization: 'Bearer ' + token}}) and Utilities.parseCsv.",
        "tableau": "Web Data Connector or a Python/TabPy script using the Python snippet; "
                   "JDBC/ODBC is not offered (see docs/semantic-layer.md).",
    }
