"""The metrics explorer: metrics and dimensions from the semantic manifest, MetricFlow queries
with structured filters, saved explorations, and self-serve access for viewers."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from test_enterprise import H, _login, _setup, repo, sh  # noqa: F401


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    from app import auth, main

    auth._failures.clear()
    with TestClient(main.app) as c:
        yield c


def _run(c, pid, **body):
    res = c.post(f"/api/projects/{pid}/runs", headers=H, json={"refresh_catalog": False, **body})
    assert res.status_code == 201, res.text
    deadline = time.time() + 180
    while time.time() < deadline:
        run = c.get(f"/api/runs/{res.json()['id']}").json()
        if run["status"] not in ("running", "queued"):
            return run
        time.sleep(0.5)
    raise AssertionError("run did not finish")


def test_metrics_explorer(client, repo):
    from app import main, metrics

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    viewer = _login(main.app, "val", "password-123")
    assert client.get(f"{base}/metrics").json()["available"] is False
    for cmd in ("seed", "build"):
        assert _run(client, pid, command=cmd)["status"] == "success"

    # viewers may query (their own view has no manifest here, so MetricFlow is not reached)
    probe = viewer.post(f"{base}/metrics/query", headers=H, json={"metrics": ["revenue"]})
    assert probe.status_code == 400 and "semantic manifest" in probe.json()["detail"]
    cat = client.get(f"{base}/metrics").json()
    names = {m["name"]: m for m in cat["metrics"]}
    assert {"revenue", "orders_placed", "average_order_value"} <= set(names)
    dims = {d["name"] for d in names["revenue"]["dimensions"]}
    assert {"order__status", "order__order_date"} <= dims
    assert names["average_order_value"]["type"] == "ratio"

    res = client.post(f"{base}/metrics/query", headers=H, json={
        "metrics": ["revenue", "orders_placed"], "grain": "month", "group_by": ["order__status"],
        "filters": [{"dimension": "order__status", "op": "!=", "value": "returned"}], "limit": 100})
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["columns"] == ["metric_time__month", "order__status", "revenue", "orders_placed"]
    assert out["rows"] and all(r[1] != "returned" for r in out["rows"])
    assert "SUM" in out["sql"].upper() and "returned" in out["sql"]
    total = client.post(f"{base}/metrics/query", headers=H, json={"metrics": ["orders_placed"]}).json()
    assert total["columns"] == ["orders_placed"] and total["rows"][0][0] > 0

    # filters are structured: values are quoted, names checked
    assert metrics.where_clause([{"dimension": "order__status", "op": "in", "value": "a, b'c"}]) == [
        "{{ Dimension('order__status') }} IN ('a', 'b''c')"]
    for bad in ({"metrics": ["revenue; drop"]}, {"metrics": ["revenue"], "group_by": ["x) or (1"]},
                {"metrics": ["revenue"], "grain": "hour"}, {"metrics": []},
                {"metrics": ["revenue"], "filters": [{"dimension": "order__status", "op": "or 1=1", "value": 1}]},
                {"metrics": ["revenue"], "start": "yesterday"}):
        assert client.post(f"{base}/metrics/query", headers=H, json=bad).status_code == 400, bad
    err = client.post(f"{base}/metrics/query", headers=H, json={"metrics": ["no_such_metric"]})
    assert err.status_code == 400 and "no_such_metric" in err.json()["detail"]

    # saved explorations: anyone can save; only the author or an admin deletes
    saved = viewer.post(f"{base}/metrics/explorations", headers=H, json={
        "name": "Revenue by month", "spec": {"metrics": ["revenue"], "grain": "month"}})
    assert saved.status_code == 201, saved.text
    listed = client.get(f"{base}/metrics").json()["explorations"]
    assert [e["name"] for e in listed] == ["Revenue by month"] and listed[0]["created_by"] == "val"
    dev = _login(main.app, "dev", "password-123")
    assert dev.delete(f"/api/metric-explorations/{listed[0]['id']}", headers=H).status_code == 403
    assert viewer.delete(f"/api/metric-explorations/{listed[0]['id']}", headers=H).status_code == 204
    # other writes stay closed to viewers
    assert viewer.post(f"{base}/runs", headers=H, json={"command": "build"}).status_code == 403
