"""The Semantic Layer API for BI tools: SQL syntax, GET/CSV access, tokens, dimension values."""
from __future__ import annotations

import pytest
from test_metrics import _run, client  # noqa: F401
from test_enterprise import H, _login, _setup, repo  # noqa: F401

from app import metrics, semantic_api


def test_parse_sql():
    spec = semantic_api.parse_sql(
        "select metric_time__month, revenue from {{ semantic_layer.query(metrics=['revenue', 'orders_placed'], "
        "group_by=[TimeDimension('metric_time', 'month'), Dimension('order__status')], "
        "where=\"{{ Dimension('order__status') }} in ('a', 'b') AND {{ TimeDimension('metric_time', 'day') }} >= '2025-01-01'\", "
        "order_by=[-TimeDimension('metric_time', 'month')], limit=10) }} limit 5;")
    assert spec["metrics"] == ["revenue", "orders_placed"]
    assert spec["group_by"] == ["metric_time__month", "order__status"]
    assert spec["order"] == ["-metric_time__month"] and spec["limit"] == 5
    assert spec["columns"] == ["metric_time__month", "revenue"]
    assert spec["filters"][0] == {"dimension": "order__status", "op": "in", "values": ["a", "b"]}
    assert spec["filters"][1]["time"] and spec["filters"][1]["grain"] == "day"
    # everything parsed goes through the explorer's quoting
    assert metrics.where_clause(spec["filters"])[0] == "{{ Dimension('order__status') }} IN ('a', 'b')"


@pytest.mark.parametrize("bad", [
    "select * from orders",
    "select * from {{ semantic_layer.query(metrics=[__import__('os').system('x')]) }}",
    "select * from {{ semantic_layer.query(metrics=['m'], where=\"1=1; drop table x\") }}",
    "select * from {{ semantic_layer.query(metrics=['m'], where=\"{{ Dimension('a') }} = 'x' OR 1=1\") }}",
    "select * from {{ semantic_layer.query(metrics=['m'], bogus=1) }}",
    "select * from {{ other.query(metrics=['m']) }}",
    "select * from {{ semantic_layer.query(metrics=['m'], group_by=[TimeDimension('metric_time', 'hour')]) }}",
])
def test_parse_sql_rejects(bad):
    with pytest.raises(metrics.MetricError):
        spec = semantic_api.parse_sql(bad)
        metrics._args(spec)


def test_shapes():
    res = {"columns": ["a", "b"], "rows": [["=1+1", None], ["x", 2]], "sql": "SELECT 1", "elapsed": 0.1, "row_count": 2}
    assert semantic_api.shape(res, "csv") == "a,b\n'=1+1,\nx,2\n"
    assert semantic_api.shape(res, "records")["data"][1] == {"a": "x", "b": 2}
    assert semantic_api.project_columns(res, ["b"])["rows"] == [[None], [2]]
    with pytest.raises(metrics.MetricError):
        semantic_api.project_columns(res, ["zzz"])
    params = semantic_api.spec_from_params(metrics_="a,b", group_by="x", grain="month", filters=["x:!=:y"],
                                           start=None, end=None, order="", limit=5, saved_query=None)
    assert params["filters"] == [{"dimension": "x", "op": "!=", "value": "y"}]


def test_sl_api(client, repo):
    from app import main

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}/sl"
    for cmd in ("seed", "build"):
        assert _run(client, pid, command=cmd)["status"] == "success"

    cat = client.get(f"{base}/metrics").json()
    assert cat["available"] and "revenue" in {m["name"] for m in cat["metrics"]}

    csv_res = client.get(f"{base}/query", params={"metrics": "revenue,orders_placed", "group_by": "order__status",
                                                  "filter": "order__status:!=:returned", "format": "csv"})
    assert csv_res.status_code == 200 and csv_res.headers["content-type"].startswith("text/csv")
    lines = csv_res.text.strip().splitlines()
    assert lines[0] == "order__status,revenue,orders_placed" and len(lines) > 1
    assert not any(l.startswith("returned") for l in lines[1:])

    rec = client.post(f"{base}/query", headers=H, json={"metrics": ["orders_placed"], "format": "records"}).json()
    assert rec["data"][0]["orders_placed"] > 0

    sql = client.post(f"{base}/sql", headers=H, json={
        "sql": "select order__status, revenue from {{ semantic_layer.query(metrics=['revenue'], "
               "group_by=[Dimension('order__status')], order_by=[Dimension('order__status')]) }} limit 2"}).json()
    assert sql["columns"] == ["order__status", "revenue"] and len(sql["rows"]) == 2

    compiled = client.post(f"{base}/query", headers=H, json={"metrics": ["revenue"], "compile_only": True}).json()
    assert "SELECT" in compiled["sql"].upper() and "rows" not in compiled

    vals = client.get(f"{base}/dimension-values", params={"metric": "revenue", "dimension": "order__status"}).json()
    assert vals["values"] and "returned" in vals["values"]
    info = client.get(f"{base}/connect").json()
    assert "format=csv" in info["csv_url"] and "Authorization" in info["curl"]

    for bad in ({"sql": "select * from orders"}, {"sql": "select zz from {{ semantic_layer.query(metrics=['revenue']) }}"}):
        assert client.post(f"{base}/sql", headers=H, json=bad).status_code == 400
    assert client.get(f"{base}/query", params={"metrics": "revenue", "format": "xml"}).status_code == 400

    # viewers can query; an API token works without a session; nothing is open without one
    viewer = _login(main.app, "val", "password-123")
    assert viewer.get(f"{base}/query", params={"metrics": "orders_placed", "format": "csv"}).status_code == 400
    tok = client.post("/api/me/tokens", headers=H, json={"name": "bi"})
    assert tok.status_code == 201, tok.text
    from fastapi.testclient import TestClient
    with TestClient(main.app) as bare:
        res = bare.get(f"{base}/query", params={"metrics": "orders_placed", "format": "csv"},
                       headers={"Authorization": f"Bearer {tok.json()['token']}"})
        assert res.status_code == 200, res.text
        assert bare.get(f"{base}/query", params={"metrics": "orders_placed"}).status_code == 401
