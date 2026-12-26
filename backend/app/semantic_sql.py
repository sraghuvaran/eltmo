"""dbt metrics as a table: ``semantic.metrics``.

Reports write plain SQL. This lets that SQL read the project's dbt metrics, so a metric is defined once, in dbt:

    select date_trunc('month', metric_time), order__status, max(revenue)
    from semantic.metrics where metric_time >= date '2026-01-01' group by 1, 2

There is no such table. Each SELECT that reads it is handed to MetricFlow as "revenue by month and status, since
January", and the SQL MetricFlow writes takes the table's place. MetricFlow therefore works out every number, at
exactly the detail asked for, whatever kind of metric it is: ratios and averages are never averaged again,
cumulative and offset metrics look at the right days, and dimensions of other models are joined.

MetricFlow returns one row per combination of the grouped dimensions, so the aggregate around a metric (``max``,
``sum``...) sees a single value and does not change it. A query for which that would not hold is refused with an
explanation instead of answered with a wrong number.
"""
from __future__ import annotations

import logging
import re
import secrets
import threading
from collections import OrderedDict
from itertools import combinations
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from . import artifacts
from .sqlquery import QueryError

log = logging.getLogger("eltmo.semantic")

SCHEMA, TABLE = "semantic", "metrics"
GRAINS = ("second", "minute", "hour", "day", "week", "month", "quarter", "year")
_ALIAS = "metrics_"
_MARKERS = re.compile(r"\{\{|\{%|\{#|\}\}|%\}|#\}")
_ADAPTERS = {"duckdb", "postgres", "redshift", "snowflake", "bigquery", "databricks"}
_KEEP_ENGINES = 8
_KEEP_SQL = 500


# ---- MetricFlow, in this process -------------------------------------------------------------------

class _Client:
    """What MetricFlow needs to know to write SQL. It never gets a connection: Eltmo runs the SQL."""

    def __init__(self, kind: str):
        from dbt_metricflow.cli.dbt_connectors.adapter_backed_client import SupportedAdapterTypes
        adapter = SupportedAdapterTypes(kind)
        self.sql_engine_type = adapter.sql_engine_type
        self.sql_plan_renderer = adapter.sql_plan_renderer

    def render_bind_parameter_key(self, key: str) -> str:
        return key


class Layer:
    """One environment's metrics, with the dimensions each can be grouped by."""

    def __init__(self, text: str, kind: str):
        from metricflow.engine.metricflow_engine import MetricFlowEngine
        from metricflow_semantics.model.dbt_manifest_parser import parse_manifest_from_dbt_generated_manifest
        from metricflow_semantics.model.semantic_manifest_lookup import SemanticManifestLookup

        manifest = parse_manifest_from_dbt_generated_manifest(manifest_json_string=text)
        self._engine = MetricFlowEngine(SemanticManifestLookup(manifest), _Client(kind))
        self._lock = threading.Lock()
        self._sql: OrderedDict[tuple, str] = OrderedDict()
        self.metrics: dict[str, dict[str, Any]] = {}
        self.dimensions: dict[str, dict[str, Any]] = {}  # each with the semantic models it is defined in ("models")
        for m in manifest.metrics:
            if m.name.startswith("__") or getattr(m.type_params, "is_private", False):
                continue
            meta = getattr(m.config, "meta", None) or {}
            dims, time_grain = self._dimensions(m.name)
            self.metrics[m.name.lower()] = {
                "name": m.name, "label": m.label or m.name.replace("_", " ").capitalize(),
                "description": m.description or "", "type": str(getattr(m.type, "value", m.type)),
                "additive": self._additive(m), "format": str(meta["format"]) if isinstance(meta.get("format"), str) else None,
                "dimensions": sorted(dims), "time_grain": time_grain}
            for name, d in dims.items():
                self.dimensions.setdefault(name.lower(), {**d, "models": set()})["models"].update(d["models"])

    @staticmethod
    def _additive(metric: Any) -> bool:
        """Whether the parts add up to the total, so that they may be stacked."""
        how = getattr(metric.type_params, "metric_aggregation_params", None)
        agg = getattr(how, "agg", None)
        return str(getattr(agg, "value", agg)) in ("sum", "count", "sum_boolean")

    def _dimensions(self, metric: str) -> tuple[dict[str, dict[str, Any]], str | None]:
        found: dict[str, dict[str, Any]] = {}
        time_grain = None
        try:
            listed = self._engine.simple_dimensions_for_metrics([metric])
        except Exception as exc:  # noqa: BLE001 - one broken metric must not hide the others
            log.warning("could not list the dimensions of %s: %s", metric, exc)
            return {}, None
        for d in listed:
            name = d.dunder_name
            is_time = str(getattr(d.type, "value", d.type)) == "time"
            grain = None
            if is_time:
                base, _, last = name.rpartition("__")
                if last in GRAINS and base:
                    name, grain = base, last
                else:
                    unit = getattr(d.type_params, "time_granularity", None) if d.type_params else None
                    grain = str(getattr(unit, "value", unit) or "day")
            if name == "metric_time":
                time_grain = grain
                continue
            home = getattr(d, "semantic_model_reference", None)
            found[name] = {"name": name, "models": {home.semantic_model_name} if home else set(), "type": "time" if is_time else "categorical", "grain": grain,
                           "label": getattr(d, "label", None), "description": getattr(d, "description", None)}
        return found, time_grain

    def compile(self, metrics: list[str], group_by: list[str], where: str | None) -> str:
        from metricflow.engine.metricflow_engine import MetricFlowQueryRequest
        from metricflow_semantics.errors.error_classes import MetricFlowException

        key = (tuple(metrics), tuple(group_by), where)
        with self._lock:
            if key in self._sql:
                self._sql.move_to_end(key)
                return self._sql[key]
            try:
                request = MetricFlowQueryRequest.create(metric_names=metrics or None, group_by_names=group_by or None,
                                                        where_constraints=[where] if where else None)
                made = self._engine.explain(request).sql_statement.without_descriptions.sql
            except MetricFlowException as exc:
                raise QueryError(self._explain_error(metrics, group_by, str(exc))) from exc
            except Exception as exc:  # noqa: BLE001 - MetricFlow also raises plain errors for bad input
                log.warning("MetricFlow could not write SQL for %s by %s: %s", metrics, group_by, exc)
                raise QueryError(f"MetricFlow could not answer this: {str(exc).strip()[:400]}") from exc
            self._sql[key] = made
            while len(self._sql) > _KEEP_SQL:
                self._sql.popitem(last=False)
            return made

    def _explain_error(self, metrics: list[str], group_by: list[str], text: str) -> str:
        for m in metrics:
            info = self.metrics[m.lower()]
            for g in group_by:
                name = _split_grain(g)[0]
                if name != "metric_time" and name not in info["dimensions"]:
                    return (f"{info['label']} cannot be split by {name}. It can be split by: "
                            f"{', '.join(['metric_time', *info['dimensions']])}")
        return "MetricFlow could not answer this: " + re.sub(r"\n\s*\n+", "\n", text).strip()[:600]


def _split_grain(name: str) -> tuple[str, str | None]:
    base, _, last = name.rpartition("__")
    return (base, last) if base and last in GRAINS else (name, None)


_layers: OrderedDict[tuple, Layer | QueryError] = OrderedDict()
_guard = threading.Lock()


def manifest_file(project: dict[str, Any]) -> Path:
    return artifacts.target_dir(project) / "semantic_manifest.json"


def preload() -> None:
    """MetricFlow's own program code, which takes seconds to load the first time."""
    from dbt_metricflow.cli.dbt_connectors import adapter_backed_client  # noqa: F401
    from metricflow.engine import metricflow_engine  # noqa: F401
    from metricflow_semantics.model import dbt_manifest_parser, semantic_manifest_lookup  # noqa: F401


def layer(project: dict[str, Any], kind: str) -> Layer | None:
    """The metrics of the environment being viewed; None when it has none. Kept until dbt writes a new manifest."""
    path = manifest_file(project)
    try:
        st = path.stat()
    except OSError:
        return None
    if kind not in _ADAPTERS:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size, kind)
    with _guard:
        made = _layers.get(key)
        if made is None:
            try:
                made = Layer(path.read_text(), kind)
            except Exception as exc:  # noqa: BLE001 - e.g. no time spine; the rest of the reports still work
                log.warning("the semantic manifest %s could not be used: %s", path, exc)
                made = QueryError(f"The project's dbt metrics could not be loaded: {str(exc).strip()[:300]}")
            for old in [k for k in _layers if k[0] == key[0] and k[3] == kind]:
                del _layers[old]
            _layers[key] = made
            while len(_layers) > _KEEP_ENGINES:
                _layers.popitem(last=False)
        else:
            _layers.move_to_end(key)
    if isinstance(made, QueryError):
        raise made
    return made if made.metrics else None


# ---- reading the SQL ---------------------------------------------------------------------------------

def mentions(sql: str) -> bool:
    return bool(re.search(rf"\b{SCHEMA}\b[\"`]?\s*\.\s*[\"`]?{TABLE}\b", sql, re.I))


def _is_metrics(node: Any) -> bool:
    return isinstance(node, exp.Table) and node.name.lower() == TABLE and node.db.lower() == SCHEMA and not node.catalog


def resolve(found: Layer | None, sql: str, dialect: str | None) -> str:
    """``sql`` with every SELECT from ``semantic.metrics`` reading MetricFlow's SQL instead."""
    if not mentions(sql):
        return sql
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.SqlglotError:
        return sql  # the read-only check that follows explains what is wrong with it
    if not any(_is_metrics(t) for t in tree.find_all(exp.Table)):
        return sql
    if found is None:
        raise QueryError("This environment has no dbt metrics yet. Define one in a semantic model and build the project.")
    holder = exp.Paren(this=tree)  # so that the outermost SELECT can be replaced like any other
    for select in reversed(list(holder.find_all(exp.Select))):
        source = select.args.get("from_") or select.args.get("from")
        if source is not None and _is_metrics(source.this):
            _Rewrite(found, select, source, dialect).run()
    if any(_is_metrics(t) for t in holder.find_all(exp.Table)):
        raise QueryError(f"Read {SCHEMA}.{TABLE} on its own, in a subquery or a WITH, and join the result to other tables.")
    return holder.this.sql(dialect=dialect)


def _strip(node: exp.Expression) -> exp.Expression:
    while isinstance(node, (exp.Alias, exp.Paren, exp.Cast, exp.TryCast)):
        node = node.this
    return node


def _unit(node: exp.Expression) -> str | None:
    unit = node.args.get("unit")
    if type(unit).__name__ in ("WeekStart", "Week"):  # BigQuery's WEEK and WEEK(MONDAY)
        return "week"
    name = unit
    text = str(getattr(name, "name", name) or "").lower()
    if text.startswith(("week", "isoweek")):
        return "week"
    return text if text in GRAINS else None


def _own(select: exp.Expression) -> list[exp.Expression]:
    """Every node of this SELECT, leaving out those of a SELECT inside it."""
    return [n for n in select.walk(prune=lambda n: n is not select and isinstance(n, exp.Query))
            if n is select or not isinstance(n, exp.Query)]


_TRUNC = (exp.DateTrunc, exp.TimestampTrunc, exp.DatetimeTrunc)
_SAFE_AGGREGATES = (exp.Max, exp.Min, exp.Sum, exp.Avg, exp.AnyValue, exp.Median)


class _Rewrite:
    def __init__(self, found: Layer, select: exp.Select, source: exp.Expression, dialect: str | None):
        self.layer, self.select, self.source, self.dialect = found, select, source, dialect
        self.names = {TABLE, source.this.alias.lower()} if source.this.alias else {TABLE}
        self.aliases = {p.alias.lower() for p in select.selects if p.alias}

    # -- what a piece of SQL means

    def kind(self, col: exp.Column) -> str | None:
        """'metric', 'dimension', or None for the name of an output column."""
        if col.table and col.table.lower() not in self.names:
            raise QueryError(f"{col.sql()} is not part of {SCHEMA}.{TABLE}")
        name = col.name.lower()
        if not col.table and name in self.aliases and self._sorting(col):
            return None
        if name in self.layer.metrics:
            return "metric"
        if name == "metric_time" or name in self.layer.dimensions:
            return "dimension"
        if _split_grain(name)[1] and (_split_grain(name)[0] == "metric_time"
                                      or _split_grain(name)[0] in self.layer.dimensions):
            return "dimension"
        if not col.table and name in self.aliases:
            return None
        raise QueryError(f"There is no dbt metric or dimension called {col.name} in this environment. Metrics: "
                         f"{', '.join(list(self.layer.metrics)[:12])}")

    def _sorting(self, col: exp.Column) -> bool:
        """In ORDER BY a bare name means the output column, as in SQL itself."""
        node = col.parent
        while node is not None and node is not self.select:
            if isinstance(node, exp.AggFunc):
                return False
            if isinstance(node, exp.Order):
                return node.parent is self.select
            node = node.parent
        return False

    def time_part(self, col: exp.Column) -> tuple[exp.Expression, str | None]:
        """The whole expression that rounds this column to a week, month..., and which it is.

        Some databases are asked for Sunday weeks as ``date_trunc('week', x + 1 day) - 1 day``. dbt metrics use the
        database's own weeks (from Monday), here as everywhere else, so that whole expression is the week."""
        node: exp.Expression = col
        while isinstance(node.parent, (exp.Paren, exp.Cast)):
            node = node.parent
        shifted = isinstance(node.parent, exp.Add) and node.parent.this is node
        if shifted:
            node = node.parent
            while isinstance(node.parent, (exp.Paren, exp.Cast)):
                node = node.parent
        if not (isinstance(node.parent, _TRUNC) and node.parent.this is node):
            return col, None
        node = node.parent
        grain = _unit(node)
        if grain is None:
            raise QueryError(f"dbt metrics cannot be grouped by {node.sql(dialect=self.dialect)}")
        if shifted:
            if grain != "week" or not isinstance(node.parent, exp.Sub):
                raise QueryError(f"dbt metrics cannot be grouped by {node.sql(dialect=self.dialect)}")
            node = node.parent
        return node, grain

    def field(self, col: exp.Column) -> tuple[exp.Expression, str]:
        """(the expression to replace, the MetricFlow name for it)"""
        name, grain = _split_grain(col.name.lower())
        is_time = name == "metric_time" or self.layer.dimensions.get(name, {}).get("type") == "time"
        if not is_time:
            return col, col.name.lower()
        node, asked = self.time_part(col)
        grain = asked or grain or self.base_grain(name)
        return node, f"{name}__{grain}"

    def base_grain(self, name: str) -> str:
        if name != "metric_time":
            return self.layer.dimensions[name]["grain"] or "day"
        grains = [self.layer.metrics[m]["time_grain"] or "day" for m in self.used]
        return max(grains, key=GRAINS.index) if grains else "day"

    # -- the rewrite

    def run(self) -> None:
        s = self.select
        if s.args.get("joins") or s.args.get("laterals") or s.args.get("pivots"):
            raise QueryError(f"Read {SCHEMA}.{TABLE} on its own, in a subquery or a WITH, and join the result to other tables.")
        if any(isinstance(n, exp.Star) and not isinstance(n.parent, exp.Count) for n in _own(s)):
            raise QueryError(f"Name the metrics and dimensions to read: {SCHEMA}.{TABLE} has no fixed rows, so * cannot be used.")
        self.used = sorted({c.name.lower() for c in _own(s) if isinstance(c, exp.Column) and self.kind(c) == "metric"})
        sets = self.grouping_sets()
        if sets is None:
            self.single(s)
        else:
            self.expand(sets)

    def grouping_sets(self) -> list[list[exp.Expression]] | None:
        group = self.select.args.get("group")
        if group is None:
            return None

        def items(node: exp.Expression) -> list[exp.Expression]:
            if isinstance(node, exp.Tuple):
                return list(node.expressions)
            return [node.this] if isinstance(node, exp.Paren) else [node]

        plain: list[exp.Expression] = []
        specs: list[list[list[exp.Expression]]] = []
        for g in [*group.expressions, *(x for a in ("grouping_sets", "rollup", "cube") for x in group.args.get(a) or [])]:
            cols = list(g.expressions) if isinstance(g, (exp.GroupingSets, exp.Rollup, exp.Cube)) else []
            if isinstance(g, exp.GroupingSets):
                specs.append([items(e) for e in cols])
            elif isinstance(g, (exp.Rollup, exp.Cube)):
                if not cols or len(cols) > 4:
                    raise QueryError("Write rollup(a, b) or cube(a, b), with up to four dimensions, for subtotals of dbt metrics")
                specs.append([cols[:n] for n in range(len(cols), -1, -1)] if isinstance(g, exp.Rollup) else
                             [list(c) for n in range(len(cols), -1, -1) for c in combinations(cols, n)])
            else:
                plain.append(g)
        if not specs:
            return None
        out = [plain]
        for spec in specs:
            out = [done + more for done in out for more in spec]
        return out

    def expand(self, sets: list[list[exp.Expression]]) -> None:
        """Totals and subtotals: a separate MetricFlow query for each, because the total of a ratio or a count of
        distinct people is not the sum of its parts."""
        s, d = self.select, self.dialect
        if any(isinstance(n, exp.Window) for n in _own(s)):
            raise QueryError("Subtotals of dbt metrics cannot be combined with window functions")
        sets = sorted(sets, key=len, reverse=True)  # the fullest first: it decides the type of each column
        every = {self.resolve_key(k).sql(dialect=d) for one in sets for k in one}
        order = s.args.get("order")
        outputs = {_strip(p).sql(dialect=d): p.alias_or_name for p in s.selects}
        if order is not None:
            order = order.copy()
            for o in order.expressions:
                name = outputs.get(o.this.sql(dialect=d))
                if name:
                    o.this.replace(exp.column(name, quoted=True))
        branches = []
        for one in sets:
            keys = [self.resolve_key(k) for k in one]
            texts = {k.sql(dialect=d) for k in keys}
            branch = s.copy()
            for arg in ("order", "limit", "offset", "with_", "with", "group"):
                branch.set(arg, None)
            for n in _own(branch):
                args = (n.expressions if type(n).__name__ == "Grouping"
                        or isinstance(n, exp.Anonymous) and n.name.lower() == "grouping" else None)
                if args:
                    bits = 0
                    for a in args:
                        bits = bits * 2 + (0 if self.resolve_key(a).sql(dialect=d) in texts else 1)
                    n.replace(exp.Literal.number(bits))
            for p in branch.selects:
                for n in list(p.walk(prune=lambda x: isinstance(x, exp.AggFunc))):
                    text = n.sql(dialect=d) if isinstance(n, (exp.Column, *_TRUNC, exp.Sub)) else None
                    if text in every and text not in texts:
                        n.replace(exp.null())
            if keys:
                branch.set("group", exp.Group(expressions=[k.copy() for k in keys]))
            one_ = _Rewrite(self.layer, branch, branch.args.get("from_") or branch.args.get("from"), d)
            one_.used = self.used
            one_.single(branch, total=not keys)
            branches.append(branch)
        body: exp.Expression = branches[0]
        for b in branches[1:]:
            body = exp.Union(this=body, expression=b, distinct=False)
        outer = exp.select("*").from_(exp.Subquery(this=body, alias=exp.TableAlias(this=exp.to_identifier("levels_"))))
        for arg, value in (("order", order), *((a, s.args.get(a)) for a in ("limit", "offset", "with_", "with"))):
            if value is not None:
                outer.set(arg, value)
        s.replace(outer)

    def resolve_key(self, key: exp.Expression) -> exp.Expression:
        """``group by 1`` and ``group by month`` mean the expression selected there."""
        key = _strip(key) if isinstance(key, (exp.Alias, exp.Paren)) else key
        if isinstance(key, exp.Literal) and key.is_int:
            n = int(key.name)
            if not 1 <= n <= len(self.select.selects):
                raise QueryError(f"GROUP BY {n} is not in the select list")
            return self.select.selects[n - 1].unalias()
        if isinstance(key, exp.Column) and not key.table:
            name = key.name.lower()
            if name not in self.layer.metrics and name not in self.layer.dimensions and _split_grain(name)[0] != "metric_time":
                match = next((p for p in self.select.selects if p.alias.lower() == name), None)
                if match is not None:
                    return match.unalias()
        return key

    def single(self, s: exp.Select, total: bool = False) -> None:
        group = s.args.get("group")
        nodes = _own(s)
        aggregates = [n for n in nodes if isinstance(n, exp.AggFunc) and not isinstance(n.parent, exp.Window)]
        where = s.args.get("where")
        in_where = {id(n) for n in where.walk()} if where is not None else set()
        inside = {id(n) for a in aggregates for n in a.walk()}
        columns = [n for n in nodes if isinstance(n, exp.Column) and id(n) not in in_where]

        # 1. the detail asked for
        group_by: list[str] = []
        by_all = group is not None and bool(group.args.get("all"))
        grouped = total or bool(aggregates) or group is not None
        if grouped:
            keys = [self.resolve_key(k) for k in group.expressions] if group is not None else []
            if by_all:
                keys = [p.unalias() for p in s.selects if not any(isinstance(n, (exp.AggFunc, exp.Window)) for n in _own(p))]
            for k in keys:
                self.add_key(k, group_by)
        else:
            for c in columns:
                if self.kind(c) == "dimension":
                    self.add(self.field(c)[1], group_by)
        for a in aggregates:
            cols = [c for c in _own(a) if isinstance(c, exp.Column)]
            kinds = {self.kind(c) for c in cols}
            if not cols:
                raise QueryError(f"{SCHEMA}.{TABLE} has no rows of its own to count. Use a metric that counts, or count rows of the model.")
            if "metric" in kinds:
                if not isinstance(a, _SAFE_AGGREGATES) or a.find(exp.Distinct):
                    raise QueryError(f"{a.sql(dialect=self.dialect)}: a metric is already calculated. Write max({cols[0].name}).")
                if "dimension" in kinds:
                    raise QueryError(f"{a.sql(dialect=self.dialect)} mixes a metric and a dimension. Filter with WHERE, or split the chart by the dimension.")
            elif "dimension" in kinds:
                if self.used:
                    raise QueryError(f"{a.sql(dialect=self.dialect)} cannot be combined with a metric in one query. Ask for them separately.")
                for c in cols:
                    self.add(self.field(c)[1], group_by)
        if not self.used and not group_by:
            raise QueryError(f"Name at least one metric or dimension to read from {SCHEMA}.{TABLE}")

        # 2. the filter goes to MetricFlow, which applies it before it calculates
        condition = self.condition(where) if where is not None else None
        s.set("where", None)

        # 3. MetricFlow's SQL takes the table's place, and each name points at its column
        made = self.layer.compile([self.layer.metrics[m]["name"] for m in self.used], group_by, condition)
        for c in columns:
            kind = self.kind(c)
            if kind == "metric":
                c.replace(exp.column(c.name.lower(), table=_ALIAS))
            elif kind == "dimension":
                node, name = self.field(c)
                if grouped and id(c) not in inside and name not in group_by:
                    raise QueryError(f"{c.name} must be in the GROUP BY to be shown")
                node.replace(exp.column(name, table=_ALIAS))
        inner = sqlglot.parse_one(made, read=self.dialect)
        source = s.args.get("from_") or s.args.get("from")
        source.this.replace(exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(_ALIAS))))

    @staticmethod
    def add(name: str, group_by: list[str]) -> None:
        if name not in group_by:
            group_by.append(name)

    def add_key(self, key: exp.Expression, group_by: list[str]) -> None:
        cols = [c for c in _own(key) if isinstance(c, exp.Column)]
        if not cols:
            return  # a constant
        if all(self.kind(c) == "metric" for c in cols):
            return  # follows from the dimensions
        node, name = self.field(cols[0]) if len(cols) == 1 and self.kind(cols[0]) == "dimension" else (None, "")
        if node is None or _strip(key) is not _strip(node):
            raise QueryError(f"dbt metrics can be grouped by a dimension, or by its day, week, month, quarter or year, "
                             f"not by {key.sql(dialect=self.dialect)}. Wrap the query to calculate with the result.")
        self.add(name, group_by)

    def condition(self, where: exp.Expression) -> str:
        """The WHERE as MetricFlow writes it, with ``{{ Dimension('order__status') }}`` for each dimension."""
        clause = exp.Paren(this=where.this.copy())
        token = "ref_" + secrets.token_hex(6)
        refs: dict[str, str] = {}
        for c in [n for n in _own(clause) if isinstance(n, exp.Column)]:
            if self.kind(c) != "dimension":
                raise QueryError(f"{c.name} is a metric: it is calculated after WHERE. Filter it with HAVING.")
            node, name = self.field(c)
            base, grain = _split_grain(name)
            key = f"{token}_{len(refs)}_"
            refs[key] = (f"{{{{ TimeDimension('{base}', '{grain}') }}}}" if grain else f"{{{{ Dimension('{base}') }}}}")
            node.replace(exp.column(key))
        text = clause.this.sql(dialect=self.dialect)
        if _MARKERS.search(text):  # MetricFlow renders this as a template: a value must never be able to open one
            raise QueryError("A filter on dbt metrics cannot contain template markers such as {{ or {%")
        for key, ref in refs.items():
            text = text.replace(key, ref)
        return text


# ---- telling Evidence about them ---------------------------------------------------------------------

_COLUMN_TYPES = {  # number, time, text, as each database's information_schema calls them
    "duckdb": ("DOUBLE", "TIMESTAMP", "VARCHAR"),
    "postgres": ("double precision", "timestamp without time zone", "text"),
    "redshift": ("double precision", "timestamp without time zone", "character varying"),
    "snowflake": ("FLOAT", "TIMESTAMP_NTZ", "TEXT"),
    "bigquery": ("FLOAT64", "DATETIME", "STRING"),
    "databricks": ("DOUBLE", "TIMESTAMP", "STRING"),
}


def columns(found: Layer, kind: str) -> list[tuple[str, str]]:
    number, time_, text = _COLUMN_TYPES[kind]
    return [("metric_time", time_),
            *((d["name"], time_ if d["type"] == "time" else text) for d in found.dimensions.values()),
            *((m["name"], number) for m in found.metrics.values())]


def evidence_view(found: Layer, dialect: str | None) -> dict[str, Any]:
    """The dbt metrics in the form Evidence reads from metrics/*.yaml, for ``{% line_chart metric="revenue" /%}``."""
    out = {}
    for m in found.metrics.values():
        plain = m["name"].upper() not in sqlglot.Dialect.get_or_raise(dialect).tokenizer_class.KEYWORDS
        entry = {"sql": f"max({exp.column(m['name'], quoted=not plain).sql(dialect=dialect)})", "label": m["label"]}
        if m["description"]:
            entry["description"] = m["description"]
        if m["format"]:
            entry["fmt"] = m["format"]
        out[m["name"]] = entry
    return {"base": f"{SCHEMA}.{TABLE}", "date": "metric_time", "default_date_grain": "month",
            "dimensions": {d["name"]: d["name"] for d in found.dimensions.values()}, "metrics": out}
