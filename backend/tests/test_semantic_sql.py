"""dbt metrics read as a table (semantic.metrics): every answer is checked against SQL written by hand."""
import datetime as dt
import json
import subprocess

import duckdb
import pytest

from app import semantic_sql
from app.sqlquery import QueryError

YAML = """
semantic_models:
- name: orders
  model: ref('orders')
  defaults: {agg_time_dimension: order_date}
  entities:
  - {name: order, type: primary, expr: order_id}
  - {name: customer, type: foreign, expr: customer_id}
  dimensions:
  - {name: order_date, type: time, type_params: {time_granularity: day}}
  - {name: status, type: categorical}
  measures:
  - {name: order_total, agg: sum, expr: amount}
  - {name: order_count, agg: count, expr: order_id}
  - {name: buyers, agg: count_distinct, expr: customer_id}
- name: customers
  model: ref('customers')
  entities:
  - {name: customer, type: primary, expr: customer_id}
  dimensions:
  - {name: region, type: categorical}
metrics:
- {name: revenue, label: Revenue, description: Paid orders, type: simple, type_params: {measure: order_total}, config: {meta: {format: usd0}}}
- {name: orders_placed, label: Orders placed, type: simple, type_params: {measure: order_count}}
- {name: buyers, label: Buyers, type: simple, type_params: {measure: buyers}}
- {name: average_order_value, label: Average order value, type: ratio, type_params: {numerator: revenue, denominator: orders_placed}}
- {name: running_revenue, label: Running revenue, type: cumulative, type_params: {measure: order_total}}
- name: revenue_growth
  label: Revenue growth
  type: derived
  type_params:
    expr: revenue - revenue_before
    metrics:
    - {name: revenue}
    - {name: revenue, offset_window: 1 month, alias: revenue_before}
models:
- name: spine
  time_spine: {standard_granularity_column: date_day}
  columns: [{name: date_day, granularity: day}]
"""


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("semantic")
    (root / "models").mkdir()
    (root / "dbt_project.yml").write_text("name: shop\nversion: '1.0'\nprofile: shop\nmodels: {+materialized: table}\n")
    (root / "profiles.yml").write_text(f"shop:\n  target: dev\n  outputs:\n    dev: {{type: duckdb, path: {root}/w.duckdb}}\n")
    (root / "models/orders.sql").write_text(
        "select i as order_id, i % 7 as customer_id, date '2026-01-01' + ((i * 5) % 150)::int as order_date,\n"
        "  case i % 3 when 0 then 'completed' when 1 then 'placed' else 'returned' end as status,\n"
        "  (i * 37 % 100)::decimal(18, 2) as amount from range(200) t(i)")
    (root / "models/customers.sql").write_text(
        "select i as customer_id, case when i < 3 then 'north' else 'south' end as region from range(7) t(i)")
    (root / "models/spine.sql").write_text(
        "select unnest(generate_series(date '2025-01-01', date '2026-12-31', interval 1 day))::date as date_day")
    (root / "models/schema.yml").write_text(YAML)
    done = subprocess.run(["dbt", "build", "--profiles-dir", str(root)], cwd=root, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout[-2000:]
    return {"id": 1, "path": str(root), "db": str(root / "w.duckdb")}


@pytest.fixture(scope="module")
def ask(project):
    found = semantic_sql.layer(project, "duckdb")
    con = duckdb.connect(project["db"], read_only=True)

    def run(sql):
        def plain(v):
            if isinstance(v, dt.datetime):
                return v.date()
            return round(float(v), 6) if v is not None and not isinstance(v, (str, dt.date)) else v
        return [tuple(plain(v) for v in r) for r in con.execute(semantic_sql.resolve(found, sql, "duckdb")).fetchall()]
    yield run
    con.close()


SAME = {
    "total": ("select max(revenue) from semantic.metrics", "select sum(amount) from orders"),
    "month": ("select date_trunc('month', metric_time) as m, max(revenue) as revenue from semantic.metrics group by all order by m",
              "select date_trunc('month', order_date), sum(amount) from orders group by 1 order by 1"),
    "ratio is not averaged again": (
        "select date_trunc('quarter', metric_time) as q, order__status, avg(average_order_value) v from semantic.metrics group by 1, 2 order by 1, 2",
        "select date_trunc('quarter', order_date), status, sum(amount) / count(*) from orders group by 1, 2 order by 1, 2"),
    "distinct people": ("select order__status s, sum(buyers) from semantic.metrics group by s order by s",
                        "select status, count(distinct customer_id) from orders group by 1 order by 1"),
    "a dimension of another model": (
        "select customer__region, max(revenue), max(average_order_value) from semantic.metrics group by 1 order by 1",
        "select region, sum(amount), sum(amount) / count(*) from orders join customers using (customer_id) group by 1 order by 1"),
    "filters": (
        "select order__status, max(revenue) from semantic.metrics where metric_time >= date '2026-02-01' and metric_time <= date '2026-03-31'"
        " and customer__region in ('north') and (order__status <> 'placed' or order__status is null) group by all order by 1",
        "select status, sum(amount) from orders join customers using (customer_id) where order_date between '2026-02-01' and '2026-03-31'"
        " and region = 'north' and status <> 'placed' group by 1 order by 1"),
    "a filter on the month": (
        "select max(revenue) from semantic.metrics where date_trunc('month', metric_time) = date '2026-02-01'",
        "select sum(amount) from orders where date_trunc('month', order_date) = date '2026-02-01'"),
    "running total": (
        "select metric_time, max(running_revenue) from semantic.metrics where metric_time between date '2026-03-01' and date '2026-03-10' group by 1 order by 1",
        "select date_day, (select sum(amount) from orders where order_date <= date_day) from spine where date_day between '2026-03-01' and '2026-03-10' order by 1"),
    "growth": (
        "select date_trunc('month', metric_time) as m, max(revenue_growth) from semantic.metrics where metric_time >= date '2026-02-01' and metric_time < date '2026-05-01' group by m order by m",
        "with r as (select date_trunc('month', order_date) as m, sum(amount) as a from orders group by 1) "
        "select m, a - (select a from r p where p.m = r.m - interval 1 month) from r where m between '2026-02-01' and '2026-04-30' order by 1"),
    "having, order and limit": (
        "select order__status as s, max(revenue) as revenue from semantic.metrics group by s having max(revenue) > 0 order by revenue desc limit 2",
        "select status, sum(amount) a from orders group by 1 order by a desc limit 2"),
    "arithmetic": ("select max(revenue) / max(orders_placed) from semantic.metrics", "select sum(amount) / count(*) from orders"),
    "a list of values": ("select distinct order__status from semantic.metrics where order__status is not null group by all order by 1",
                         "select distinct status from orders order by 1"),
    "first and last day": ("select min(order__order_date), max(order__order_date) from semantic.metrics",
                           "select min(order_date), max(order_date) from orders"),
    "no aggregate": ("select order__status, revenue from semantic.metrics order by order__status",
                     "select status, sum(amount) from orders group by 1 order by 1"),
    "share of the total": (
        "select order__status, max(revenue) / sum(max(revenue)) over () from semantic.metrics group by 1 order by 1",
        "select status, sum(amount) / (select sum(amount) from orders) from orders group by 1 order by 1"),
    "joined to a model": (
        "with m as (select customer__region as region, max(revenue) as revenue from semantic.metrics group by 1) "
        "select region, revenue / count(*) from m join customers using (region) group by region, revenue order by 1",
        "select region, sum(amount) / count(distinct customer_id) from orders join customers using (customer_id) group by 1 order by 1"),
    "compared with last period": (
        "with a as (select max(revenue) as v from semantic.metrics where metric_time >= date '2026-03-01'), "
        "b as (select max(revenue) as v from semantic.metrics where metric_time < date '2027-03-01' + to_years(-1)) select a.v, b.v from a join b on 1 = 1",
        "select sum(amount) filter (order_date >= '2026-03-01'), sum(amount) filter (order_date < '2026-03-01') from orders"),
}


@pytest.mark.parametrize("name", SAME)
def test_same_as_written_by_hand(project, ask, name):
    sql, by_hand = SAME[name]
    con = duckdb.connect(project["db"], read_only=True)
    want = [tuple(v.date() if isinstance(v, dt.datetime) else round(float(v), 6)
                  if v is not None and not isinstance(v, (str, dt.date)) else v for v in r) for r in con.execute(by_hand).fetchall()]
    assert want and ask(sql) == want


def test_totals_are_calculated_not_added_up(project, ask):
    """What Evidence asks for a table with subtotals: the total of a ratio is the ratio of the totals."""
    rows = ask("select customer__region, order__status as s, max(average_order_value) as v, max(buyers) as b, grouping(order__status) as g,"
               " case when grouping(customer__region) + grouping(order__status) = 2 then 'total' else 'part' end as k"
               " from semantic.metrics group by grouping sets ((customer__region, order__status), (customer__region), ())"
               " order by customer__region nulls last, s nulls last limit 50")
    con = duckdb.connect(project["db"], read_only=True)
    want = con.execute("select region, status, sum(amount) / count(*), count(distinct customer_id), grouping(status),"
                       " case when grouping(region) + grouping(status) = 2 then 'total' else 'part' end from orders join customers"
                       " using (customer_id) group by grouping sets ((region, status), (region), ()) order by 1 nulls last, 2 nulls last").fetchall()
    assert len(rows) == 9
    assert rows == [(r[0], r[1], round(float(r[2]), 6), float(r[3]), float(r[4]), r[5]) for r in want]
    rolled = ask("select order__status, max(revenue) from semantic.metrics group by rollup (order__status) order by 1 nulls last")
    assert len(rolled) == 4 and rolled[-1][0] is None


@pytest.mark.parametrize("sql, says", [
    ("select max(nope) from semantic.metrics", "no dbt metric or dimension called nope"),
    ("select max(revenue) from semantic.metrics where revenue > 5", "HAVING"),
    ("select count(*) from semantic.metrics", "no rows of its own"),
    ("select count(revenue) from semantic.metrics", "already calculated"),
    ("select * from semantic.metrics", "Name the metrics"),
    ("select upper(order__status), max(revenue) from semantic.metrics group by 1", "grouped by a dimension"),
    ("select extract(dow from metric_time), max(revenue) from semantic.metrics group by 1", "grouped by a dimension"),
    ("select sum(case when order__status = 'placed' then revenue end) from semantic.metrics", "mixes a metric and a dimension"),
    ("select order__status, max(revenue) from semantic.metrics", "must be in the GROUP BY"),
    ("select max(revenue) from semantic.metrics m join customers c on true", "on its own"),
    ("select max(revenue) from semantic.metrics where order__status = '{{ 1 }}'", "template markers"),
    ("select max(revenue), max(metric_time) from semantic.metrics", "cannot be combined"),
])
def test_refused_with_a_reason(ask, sql, says):
    with pytest.raises(QueryError, match=says):
        ask(sql)


def test_a_dimension_the_metric_does_not_have(project):
    raw = json.loads((semantic_sql.manifest_file(project)).read_text())
    for m in raw["semantic_models"]:
        if m["name"] == "customers":
            m["measures"] = [{"name": "people", "agg": "count", "expr": "customer_id", "agg_time_dimension": "since"}]
            m["dimensions"].append({"name": "since", "type": "time", "type_params": {"time_granularity": "day"}})
            m["defaults"] = {"agg_time_dimension": "since"}
    raw["metrics"].append({"name": "people", "type": "simple", "type_params": {"measure": {"name": "people"}, "input_measures": [{"name": "people"}]}})
    found = semantic_sql.Layer(json.dumps(raw), "duckdb")
    with pytest.raises(QueryError, match="People cannot be split by order__status. It can be split by: metric_time, customer__region"):
        semantic_sql.resolve(found, "select order__status, max(people) from semantic.metrics group by 1", "duckdb")


# How Evidence writes a week and a filter for each database
WEEKS = {
    "duckdb": ("DATE_TRUNC('week', metric_time)", "DATE '2026-02-01'"),
    "postgres": ("(DATE_TRUNC('week', metric_time + INTERVAL '1 day') - INTERVAL '1 day')", "DATE '2026-02-01'"),
    "redshift": ("(DATE_TRUNC('week', metric_time + INTERVAL '1 day') - INTERVAL '1 day')", "DATE '2026-02-01'"),
    "snowflake": ("DATE_TRUNC('WEEK', metric_time)", "TO_DATE('2026-02-01')"),
    "bigquery": ("DATE_TRUNC(metric_time, WEEK)", "DATE '2026-02-01'"),
    "databricks": ("DATE_TRUNC('WEEK', metric_time)", "DATE '2026-02-01'"),
}


@pytest.mark.parametrize("kind", WEEKS)
def test_every_warehouse(project, kind):
    week, day = WEEKS[kind]
    found = semantic_sql.layer(project, kind)
    out = semantic_sql.resolve(found, f"SELECT {week} AS w, max(revenue) AS revenue, order__status AS s FROM semantic.metrics "
                               f"WHERE (metric_time >= {day}) GROUP BY {week}, order__status ORDER BY w LIMIT 2000", kind)
    assert "semantic" not in out.lower() and "metrics_.metric_time__week AS w" in out.translate(str.maketrans("", "", '"`()'))
    assert "GROUP BY" in out and "ref_" not in out
    totals = semantic_sql.resolve(found, "SELECT order__status AS s, max(revenue) AS r, GROUPING(order__status) AS g FROM semantic.metrics "
                                  "GROUP BY GROUPING SETS ((order__status), ()) ORDER BY g", kind)
    assert "GROUPING" not in totals and "UNION ALL" in totals
    assert len(semantic_sql.columns(found, kind)) == 1 + 3 + 6


def test_what_evidence_is_told(project):
    found = semantic_sql.layer(project, "duckdb")
    view = semantic_sql.evidence_view(found, "duckdb")
    assert view["base"] == "semantic.metrics" and view["date"] == "metric_time"
    assert view["metrics"]["revenue"] == {"sql": "max(revenue)", "label": "Revenue", "description": "Paid orders", "fmt": "usd0"}
    assert set(view["dimensions"]) == {"order__status", "order__order_date", "customer__region"}
    assert semantic_sql.layer(project, "duckdb") is found
    assert [m for m, i in found.metrics.items() if i["additive"]] == ["revenue", "orders_placed"]
