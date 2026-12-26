"""The Explore page: what people drag together, checked against SQL written by hand."""
import datetime as dt

import pytest

from app import explore, governance, store, usage
from app.sqlquery import QueryError
from test_semantic_sql import project  # noqa: F401 - the shop with orders and customers

TODAY = dt.date(2026, 5, 20)


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    store.init()


@pytest.fixture()
def ask(project, monkeypatch):  # noqa: F811
    monkeypatch.setattr(usage, "record_sql", lambda *a, **k: None)
    return lambda **spec: explore.query(project, None, spec, TODAY)


@pytest.fixture()
def by_hand(project):  # noqa: F811
    import duckdb

    def run(sql):
        with duckdb.connect(project["db"], read_only=True) as con:
            return [[float(v) if hasattr(v, "quantize") else str(v) if isinstance(v, (dt.date, dt.datetime)) else v for v in r]
                    for r in con.execute(sql).fetchall()]
    return run


def plain(rows):
    return [[str(v)[:10] if isinstance(v, str) and v[4:5] == "-" else float(v) if isinstance(v, (int, float)) else v for v in r] for r in rows]


def test_rows_run_forward_in_time_and_down_from_the_biggest(ask, by_hand):
    got = ask(rows=[{"name": "metric_time", "grain": "month"}], values=["revenue", "average_order_value"])
    assert plain(got["rows"]) == plain(by_hand(
        "select date_trunc('month', order_date)::date::text, sum(amount), sum(amount) / count(*) from orders group by 1 order by 1"))
    # the total of an average is the average of everything, not the sum of the averages
    assert plain([got["total"]]) == plain(by_hand("select sum(amount), sum(amount) / count(*) from orders"))
    got = ask(rows=[{"name": "order__status"}], values=["revenue"])
    assert plain(got["rows"]) == plain(by_hand("select status, sum(amount) from orders group by 1 order by 2 desc"))
    # too many dates: the latest stay, still in order
    got = ask(rows=[{"name": "metric_time", "grain": "month"}], values=["revenue"], limit=2)
    assert got["truncated"] and [r[0][:7] for r in got["rows"]] == ["2026-04", "2026-05"]


def test_pivot_has_its_own_totals(ask, by_hand):
    got = ask(rows=[{"name": "customer__region"}], columns=[{"name": "order__status"}], values=["buyers"])
    joined = "from orders join customers using (customer_id)"
    assert sorted(plain(got["cells"])) == sorted(plain(by_hand(f"select region, status, count(distinct customer_id) {joined} group by 1, 2")))
    assert sorted(plain(got["rows"])) == sorted(plain(by_hand(f"select region, count(distinct customer_id) {joined} group by 1")))
    assert sorted(plain(got["column_totals"])) == sorted(plain(by_hand("select status, count(distinct customer_id) from orders group by 1")))
    assert got["total"] == [7]


@pytest.mark.parametrize("filters, where", [
    ([{"field": "order__status", "op": "is", "values": ["placed", "completed"]}], "status in ('placed', 'completed')"),
    ([{"field": "order__status", "op": "is_not", "values": ["placed"]}], "status <> 'placed'"),
    ([{"field": "order__status", "op": "contains", "values": ["LACE"]}], "status = 'placed'"),
    ([{"field": "order__status", "op": "not_contains", "values": ["e"]}], "status not like '%e%'"),
    ([{"field": "order__status", "op": "starts", "values": ["ret"]}], "status = 'returned'"),
    ([{"field": "order__status", "op": "contains", "values": ["_"]}], "false"),  # not a wildcard
    ([{"field": "order__status", "op": "is", "values": ["it's {b"]}], "false"),
    ([{"field": "customer__region", "op": "is", "values": ["north"]}], "customer_id < 3"),
    ([{"field": "metric_time", "op": "last", "n": 2, "unit": "month"}], "order_date >= '2026-04-01' and order_date < '2026-06-01'"),
    ([{"field": "metric_time", "op": "last", "n": 7, "unit": "day"}], "order_date between '2026-05-14' and '2026-05-20'"),
    ([{"field": "metric_time", "op": "this", "unit": "week"}], "order_date between '2026-05-18' and '2026-05-24'"),
    ([{"field": "metric_time", "op": "last", "n": 2, "unit": "quarter"}], "order_date >= '2026-01-01' and order_date < '2026-07-01'"),
    ([{"field": "order__order_date", "op": "between", "values": ["2026-03-10", "2026-02-10"]}], "order_date between '2026-02-10' and '2026-03-10'"),
    ([{"field": "metric_time", "op": "before", "values": ["2026-02-01"]}, {"field": "order__status", "op": "not_empty"}], "order_date < '2026-02-01'"),
])
def test_filters(ask, by_hand, filters, where):
    got = ask(values=["orders_placed"], filters=filters)
    assert (got["rows"][0][0] or 0) == by_hand(f"select count(*) from orders where {where}")[0][0]


def test_a_filter_on_a_metric_hides_rows_and_the_total(ask, by_hand):
    got = ask(rows=[{"name": "metric_time", "grain": "week"}], values=["orders_placed"],
              filters=[{"field": "revenue", "op": ">", "values": ["500"]}])
    assert len(got["rows"]) == by_hand("select count(*) from (select 1 from orders group by date_trunc('week', order_date) having sum(amount) > 500)")[0][0]
    assert got["total"] is None and got["totals_off"]


def test_sorting_and_fields_without_a_metric(ask):
    up = ask(rows=[{"name": "order__status"}], values=["revenue"], sort={"by": "revenue", "desc": False})["rows"]
    assert [r[1] for r in up] == sorted(r[1] for r in up)
    assert [r[0] for r in ask(rows=[{"name": "customer__region"}])["rows"]] == ["north", "south"]


@pytest.mark.parametrize("spec, says", [
    ({}, "Add a metric"), ({"rows": [{"name": "metric_time"}]}, "Add a metric"),
    ({"values": ["nope"]}, "called nope"), ({"values": ["revenue"], "rows": [{"name": "x) or (1"}]}, "called"),
    ({"values": ["revenue"], "rows": [{"name": "metric_time", "grain": "hour"}]}, "no finer than per day"),
    ({"values": ["revenue"], "rows": [{"name": "order__status"}, {"name": "order__status"}]}, "used once"),
    ({"values": ["revenue"], "filters": [{"field": "order__status", "op": "or 1=1", "values": [1]}]}, "how to filter"),
    ({"values": ["revenue"], "filters": [{"field": "order__status", "op": "is", "values": ["{{ x }}"]}]}, "template"),
    ({"values": ["revenue"], "filters": [{"field": "metric_time", "op": "from", "values": ["yesterday"]}]}, "date"),
    ({"values": ["revenue"], "filters": [{"field": "metric_time", "op": "last", "n": 5000, "unit": "year"}]}, "how far"),
    ({"values": ["revenue"], "filters": [{"field": "revenue", "op": ">", "values": ["nan"]}]}, "number"),
])
def test_refusals(ask, spec, says):
    with pytest.raises(QueryError, match=says):
        ask(**spec)


def test_values_to_pick_from(project, monkeypatch):  # noqa: F811
    monkeypatch.setattr(governance, "masked_names", lambda p, uids=None: set())
    assert explore.values_of(project, None, "order__status")["values"] == ["completed", "placed", "returned"]
    assert explore.values_of(project, None, "order__status", "PLA")["values"] == ["placed"]
    # a sensitive field is masked in a result and gives away no values
    monkeypatch.setattr(governance, "masked_names", lambda p, uids=None: {"region"})
    monkeypatch.setattr(governance, "can_see_sensitive", lambda u, p: False)
    monkeypatch.setattr(usage, "record_sql", lambda *a, **k: None)
    with pytest.raises(QueryError, match="sensitive"):
        explore.values_of(project, None, "customer__region")
    got = explore.query(project, None, {"rows": [{"name": "customer__region"}], "values": ["revenue"]}, TODAY)
    assert got["masked"] == ["customer__region"] and "north" not in str(got["rows"])


def test_links_and_explorations_of_the_old_page_still_open(ask):
    old = {"metrics": ["revenue"], "grain": "month", "group_by": ["order__status"], "limit": 500, "saved_query": None,
           "filters": [{"dimension": "order__status", "op": "!=", "value": "returned"}, {"dimension": "order__status", "op": "in", "value": "placed, completed"}],
           "start": "2026-02-01", "end": "2026-03-31"}
    got = ask(**old)
    assert got["spec"]["rows"] == [{"name": "metric_time", "grain": "month"}] and got["spec"]["columns"][0]["name"] == "order__status"
    assert len(got["rows"]) == 2 and {r[1] for r in got["cells"]} == {"placed", "completed"}
    assert got["periods"][-1] == ["2026-02-01", "2026-03-31"]
    saved = {"metrics": ["revenue"], "group_by": ["TimeDimension('metric_time', 'month')", "Dimension('order__status')"],
             "where": ["{{ TimeDimension('metric_time', 'day') }} >= '2026-03-01'"]}
    assert ask(**explore.from_saved_query(saved))["rows"][0][0].startswith("2026-03")
    with pytest.raises(QueryError):
        explore.from_saved_query({**saved, "where": ["{{ Dimension('order__status') }} like '%a_b%'"]})


def test_as_part_of_a_report(project):  # noqa: F811
    from app import reportcharts
    month = {"name": "metric_time", "grain": "month"}
    spec = {"rows": [month], "columns": [{"name": "order__status"}], "values": ["revenue", "average_order_value"],
            "filters": [{"field": "metric_time", "op": "last", "n": 6, "unit": "month"}, {"field": "order__status", "op": "is", "values": ["placed"]}]}
    made = explore.report_blocks(project, spec, "stacked", "Sales", TODAY)
    text = [reportcharts.render(b) for b in made]
    assert len(text) == 2 and "stacked=true" in text[0] and "stacked=false" in text[1]  # an average does not stack
    assert "current_date" in text[0].lower() and "2026" not in text[0]  # keeps moving
    table = reportcharts.render(explore.report_blocks(project, spec, "table", "Sales", TODAY)[0])
    assert "{% pivot" in table and table.count("{% measure") == 2
    assert explore.report_blocks(project, {"values": ["revenue"]}, "table")[0]["tag"] == "big_value"


def test_the_api_does_not_list_the_values_of_a_hidden_field():
    from app import metrics, semantic_api

    def run(masked):
        return lambda project, spec: {"columns": ["customer__email", "revenue"], "rows": [["a", 1]], "masked": masked}

    assert semantic_api.dimension_values({}, "revenue", "customer__email", run=run([]))["values"] == ["a"]
    with pytest.raises(metrics.MetricError, match="sensitive"):
        semantic_api.dimension_values({}, "revenue", "customer__email", run=run(["customer__email"]))


# ---- a chart of a report, opened in Explore and put back ----------------------------------------------------------

MONTH, STATUS = {"name": "metric_time", "grain": "month"}, {"name": "order__status"}


@pytest.fixture()
def page(project, monkeypatch):  # noqa: F811
    """One report kept in memory: page["text"] is its file."""
    from app import reports
    kept = {"text": "# Sales\n"}
    monkeypatch.setattr(reports, "page_text", lambda p, slug: kept["text"])
    monkeypatch.setattr(reports, "write_page", lambda p, slug, before, text: kept.update(text=text))
    return kept


@pytest.mark.parametrize("spec, chart", [
    ({"rows": [MONTH], "values": ["revenue"]}, "line"),
    ({"rows": [MONTH], "values": ["revenue"]}, "column"),
    ({"rows": [MONTH], "columns": [STATUS], "values": ["revenue"]}, "stacked"),
    ({"rows": [MONTH], "columns": [STATUS], "values": ["revenue"]}, "column"),
    ({"rows": [MONTH], "columns": [STATUS], "values": ["average_order_value"]}, "area"),
    ({"rows": [STATUS], "values": ["revenue"]}, "bar"),
    ({"rows": [STATUS], "values": ["revenue"], "sort": {"by": "revenue", "desc": False}}, "bar"),
    ({"rows": [STATUS], "values": ["revenue"], "sort": {"by": "order__status", "desc": False}}, "column"),
    ({"rows": [MONTH], "values": ["revenue", "average_order_value"], "chart": {"together": True}}, "line"),
    ({"rows": [MONTH], "values": ["revenue", "average_order_value"], "chart": {"together": True}}, "column"),
    ({"rows": [STATUS], "columns": [MONTH], "values": ["revenue", "buyers"]}, "none"),
    ({"rows": [STATUS, MONTH], "values": ["revenue"], "sort": {"by": "metric_time__month", "desc": True}}, "none"),
    ({"values": ["buyers"]}, "none"),
])
def test_a_chart_comes_back_as_it_was_put_together(project, page, spec, chart):  # noqa: F811
    explore.add_to_report(project, spec, chart, "", "sales", "", TODAY)
    path = [1]
    got = explore.from_report(project, "sales", path, TODAY)
    want = explore.clean(spec)
    assert [got["spec"][k] for k in ("rows", "columns", "values", "filters")] == [want[k] for k in ("rows", "columns", "values", "filters")]
    assert spec.get("sort") in (None, got["spec"]["sort"]) and got["title"] == ""
    if spec.get("rows"):
        assert got["spec"]["chart"]["type"] == chart
    # saved without a change, the file stays as it is
    before = page["text"]
    explore.add_to_report(project, got["spec"], chart, got["title"], "sales", "", TODAY, None, path, got["mark"])
    assert page["text"] == before


@pytest.mark.parametrize("f", [
    {"field": "metric_time", "op": "last", "n": 6, "unit": "month"}, {"field": "metric_time", "op": "last", "n": 30, "unit": "day"},
    {"field": "metric_time", "op": "last", "n": 2, "unit": "quarter"}, {"field": "metric_time", "op": "last", "n": 4, "unit": "week"},
    {"field": "metric_time", "op": "this", "unit": "year"}, {"field": "metric_time", "op": "between", "values": ["2026-01-01", "2026-03-31"]},
    {"field": "metric_time", "op": "from", "values": ["2026-01-01"]}, {"field": "metric_time", "op": "before", "values": ["2026-01-01"]},
    {"field": "order__status", "op": "is", "values": ["placed"]}, {"field": "order__status", "op": "is", "values": ["it's", None]},
    {"field": "order__status", "op": "is_not", "values": ["a", "b"]}, {"field": "order__status", "op": "is_not", "values": ["a", None]},
    {"field": "order__status", "op": "contains", "values": ["la"]}, {"field": "order__status", "op": "not_contains", "values": ["la"]},
    {"field": "order__status", "op": "starts", "values": ["la"]}, {"field": "order__status", "op": "empty"},
    {"field": "order__status", "op": "not_empty"}, {"field": "revenue", "op": ">=", "values": [-5.5]},
    {"field": "revenue", "op": "between", "values": [1, 50]},
])
@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "snowflake", "bigquery", "databricks", "redshift"])
def test_every_filter_is_read_back(project, f, dialect):  # noqa: F811
    from sqlglot import exp
    layer = explore._layer(project)
    more = {"field": "customer__region", "op": "is", "values": ["EU"]}
    parts = [w for x in ([f] if f["field"] == "revenue" else [f, more])
             for w in (explore.conditions(layer, {"filters": [x]}, TODAY)[1] if x["field"] == "revenue" else explore._moving(layer, x, TODAY))]
    assert explore._read_filters(layer, exp.and_(*parts).sql(dialect=dialect), dialect, TODAY) == ([f] if f["field"] == "revenue" else [f, more])


def test_what_was_set_by_hand_stays(project, page):  # noqa: F811
    page["text"] = """# Sales

{% row %}
{% line_chart metric="revenue" title="Money in" x="metric_time" date_grain="month" where="order__status = 'placed'" filters=["region"] height=300 %}
{% reference_line y=10 label="Goal" /%}
{% /line_chart %}
{% /row %}

The end.
"""
    got = explore.from_report(project, "sales", [1, 0], TODAY)
    assert got["title"] == "Money in" and got["spec"]["filters"] == [{"field": "order__status", "op": "is", "values": ["placed"]}]
    page["text"] = "New first line.\n\n" + page["text"]  # someone else worked on the report: the chart is found again
    spec = {**got["spec"], "values": ["revenue", "buyers"], "rows": [{"name": "metric_time", "grain": "week"}], "chart": {}}
    explore.add_to_report(project, spec, "column", "Money in", "sales", "", TODAY, None, [1, 0], got["mark"])
    text = page["text"]
    assert "line_chart" not in text and text.count("bar_chart") >= 2 and 'height=300' in text and 'filters=["region"]' in text and "Goal" in text
    assert text.index("{% row") < text.index('metric="buyers"') < text.index("{% /row") and text.rstrip().endswith("The end.")
    from app.reports import ReportError
    with pytest.raises(ReportError, match="meantime"):  # it is another chart now
        explore.add_to_report(project, spec, "column", "", "sales", "", TODAY, None, [1, 0], got["mark"])


@pytest.mark.parametrize("block", [
    '{% line_chart data="dbt.orders" x="day" y="sum(amount)" /%}',
    '{% line_chart metric="revenue" y2="max(buyers)" /%}',
    '{% line_chart metric="revenue" where="order__status = {{status}}" /%}',
    '{% line_chart metric="revenue" date_range="last 7 days" /%}',
    '{% line_chart metric="revenue" date_grain="{{grain}}" /%}',
    '{% line_chart metric="revenue" where="order__status = \'a\' or customer__region = \'b\'" /%}',
    '{% line_chart metric="gone" /%}',
    '{% bar_chart metric=["revenue", "buyers"] /%}',
    '{% pie_chart category="order__status" metric="revenue" /%}',
    "Just text.",
])
def test_what_explore_cannot_show_keeps_its_form(project, page, block):  # noqa: F811
    page["text"] = block + "\n"
    assert explore.from_report(project, "sales", [0], TODAY) == {"spec": None}
