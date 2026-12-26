"""BI dashboards: connectors (against mock servers), matching to dbt nodes, lineage, PR impact,
contract consumers, alerts and exposures."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from fastapi.testclient import TestClient

from test_enterprise import H, _setup, repo  # noqa: F401

# ---- a dbt manifest by hand --------------------------------------------------------------------


def _node(name, rtype="model", schema="analytics", cols=(), **kw):
    uid = f"{rtype}.shop.{name}"
    return uid, {"unique_id": uid, "name": name, "resource_type": rtype, "package_name": "shop", "database": "shop",
                 "schema": schema, "alias": name, "original_file_path": f"models/{name}.sql",
                 "columns": {c: {"name": c} for c in cols}, "config": {"materialized": "table"},
                 "depends_on": {"nodes": []}, **kw}


def manifest(orders_cols=("order_id", "customer_id", "amount", "status")):
    nodes = dict([_node("orders", cols=orders_cols), _node("customers", cols=("customer_id", "name"))])
    src_uid, src = _node("raw_orders", "source", schema="raw", source_name="raw", identifier="raw_orders")
    src_uid = "source.shop.raw.raw_orders"
    src["unique_id"] = src_uid
    return {
        "metadata": {"project_name": "shop", "adapter_type": "duckdb"},
        "nodes": nodes, "sources": {src_uid: src}, "exposures": {}, "metrics": {}, "semantic_models": {},
        "parent_map": {"model.shop.orders": [src_uid], "model.shop.customers": [], src_uid: []},
        "child_map": {src_uid: ["model.shop.orders"], "model.shop.orders": [], "model.shop.customers": []},
    }


# ---- mock BI servers ---------------------------------------------------------------------------

class _BI(BaseHTTPRequestHandler):
    calls: list[tuple[str, str]] = []

    def log_message(self, *a):
        pass

    def _send(self, doc, code=200):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(doc).encode())

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode()
        path = urlsplit(self.path).path
        self.calls.append(("POST", path))
        if path == "/api/session":
            return self._send({"id": "sess-1"})
        if path == "/api/v1/security/login":
            return self._send({"access_token": "ss-token"})
        if path.endswith("/oauth2/v2.0/token"):
            assert "client_secret=shh" in raw
            return self._send({"access_token": "pbi-token"})
        if path.endswith("/admin/workspaces/getInfo"):
            return self._send({"id": "scan-1"})
        self._send({}, 404)

    def do_GET(self):
        path = urlsplit(self.path).path
        self.calls.append(("GET", path))
        h = self.headers
        if path.startswith("/api/v1/") and h.get("Authorization") != "Bearer ss-token":
            return self._send({}, 401)
        if path.startswith("/pbi/") and h.get("Authorization") != "Bearer pbi-token":
            return self._send({}, 401)
        if path.startswith("/api/") and not path.startswith("/api/v1/") and h.get("X-Metabase-Session") != "sess-1" \
                and h.get("X-API-KEY") != "mb-key":
            return self._send({}, 401)
        doc = {
            "/api/dashboard": [{"id": 1, "name": "Revenue"}, {"id": 2, "name": "Old", "archived": True}],
            "/api/dashboard/1": {"id": 1, "name": "Revenue", "description": "Weekly revenue", "creator": {"email": "ann@example.com"},
                                 "collection": {"name": "Finance"}, "dashcards": [
                {"card": {"id": 10}}, {"card": {"id": 11}}, {"card": {"id": 12}}]},
            "/api/card/10": {"id": 10, "name": "Revenue by customer", "dataset_query": {
                "type": "query", "query": {"source-table": 5, "aggregation": [["sum", ["field", 51, None]]],
                                           "breakout": [["field", 52, {"join-alias": None}]]}}},
            "/api/card/11": {"id": 11, "name": "Native", "dataset_query": {
                "type": "native", "native": {"query": "SELECT o.order_id, sum(o.amount) FROM analytics.orders o "
                                                      "WHERE o.order_id > {{min_id}} [[AND o.status = {{s}}]] GROUP BY 1"}}},
            "/api/card/12": {"id": 12, "name": "From a question", "dataset_query": {
                "type": "query", "query": {"source-table": "card__10"}}},
            "/api/table": [{"id": 5, "schema": "analytics", "name": "orders", "db_id": 1},
                           {"id": 6, "schema": "analytics", "name": "customers", "db_id": 1}],
            "/api/field/51": {"id": 51, "name": "AMOUNT", "table_id": 5},
            "/api/field/52": {"id": 52, "name": "customer_id", "table_id": 5},
            "/api/database": {"data": [{"id": 1, "name": "shop"}]},
            # superset
            "/api/v1/dashboard/": {"count": 1, "result": [{"id": 7, "dashboard_title": "Ops", "url": "/superset/dashboard/7/",
                                                          "changed_by_name": "Bo"}]},
            "/api/v1/dashboard/7/charts": {"result": [
                {"id": 70, "slice_name": "Orders", "form_data": {"datasource": "3__table", "groupby": ["customer_id"],
                                                                "metrics": [{"expressionType": "SIMPLE", "column": {"column_name": "amount"}}]}},
                {"id": 71, "slice_name": "Virtual", "form_data": {"datasource": "4__table", "groupby": ["name"]}}]},
            "/api/v1/dataset/3": {"result": {"table_name": "orders", "schema": "analytics", "database": {"database_name": "shop"}}},
            "/api/v1/dataset/4": {"result": {"table_name": "v", "schema": "analytics",
                                             "sql": "select c.name from analytics.customers c"}},
            # power bi
            "/pbi/admin/workspaces/modified": [{"id": "ws1"}],
            "/pbi/admin/workspaces/scanStatus/scan-1": {"status": "Succeeded"},
            "/pbi/admin/workspaces/scanResult/scan-1": {"workspaces": [{"id": "ws1", "name": "Finance WS", "datasets": [
                {"id": "d1", "name": "Sales model", "tables": [
                    {"name": "Orders", "columns": [{"name": "order_id"}, {"name": "Margin", "columnType": "Calculated"}],
                     "source": [{"expression": 'let Source = PostgreSQL.Database("h","shop"), t = Source{[Schema="analytics",Item="orders"]}[Data] in t'}]},
                    {"name": "Custom", "columns": [{"name": "name"}], "source": [{
                        "expression": 'let Source = Value.NativeQuery(db, "select name from analytics.customers", null) in Source'}]}]}],
                "reports": [{"id": "r1", "name": "Sales report", "datasetId": "d1", "createdBy": "cy@example.com"}],
                "dashboards": [{"id": "db1", "displayName": "Sales board", "tiles": [{"reportId": "r1"}]}]}]},
        }.get(path)
        self._send(doc if doc is not None else {}, 200 if doc is not None else 404)


@pytest.fixture()
def bi_server():
    _BI.calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _upstream(d):
    return {(t["schema"], t["table"]): t["columns"] for c in d["charts"] for t in c["tables"]}


# ---- parsing -----------------------------------------------------------------------------------

def test_sql_and_power_query_parsing():
    from app import bi

    t = bi.parse_sql("with x as (select 1) select o.order_id, c.name, amount from analytics.orders o "
                     "join analytics.customers c on c.customer_id = o.customer_id where o.id > {{p}} [[and 1=1]]")
    by = {x["table"]: x["columns"] for x in t}
    assert by["orders"] == ["customer_id", "order_id"] or "order_id" in by["orders"]
    assert "name" in by["customers"] and "amount" not in by["customers"] + by["orders"]  # ambiguous: not attributed
    assert bi.parse_sql("select a, b from t")[0]["columns"] == ["a", "b"]  # one table: bare columns count
    assert bi.parse_sql("not sql at all (((") == []
    m = bi.parse_m_expression('Source{[Schema="analytics",Item="orders"]}[Data] ... Query="select id from raw.o"')
    assert {(x["schema"], x["table"]) for x in m} == {("analytics", "orders"), ("raw", "o")}


def test_connectors_read_dashboards(bi_server):
    from app import bi

    mb = bi.Metabase({"url": bi_server, "username": "u", "password": "p"})
    items = mb.fetch()
    assert [d["name"] for d in items] == ["Revenue"]  # archived ones are skipped
    d = bi._normalize(items[0])
    assert d["owner"] == "ann@example.com" and d["folder"] == "Finance" and d["url"].endswith("/dashboard/1")
    assert [c["name"] for c in d["charts"]] == ["Revenue by customer", "Native", "From a question"]
    assert d["charts"][0]["tables"] == [{"database": "shop", "schema": "analytics", "table": "orders", "columns": ["amount", "customer_id"]}]
    native = d["charts"][1]["tables"][0]
    assert native["table"] == "orders" and native["columns"] == ["amount", "order_id", "status"]
    assert d["charts"][2]["tables"][0]["table"] == "orders"  # through the saved question
    assert ("POST", "/api/session") in _BI.calls
    with pytest.raises(bi.BIError, match="401"):
        bi.Metabase({"url": bi_server, "api_key": "wrong"}).fetch()
    assert bi.Metabase({"url": bi_server, "api_key": "mb-key"}).fetch()

    ss = bi._normalize(bi.Superset({"url": bi_server, "username": "u", "password": "p"}).fetch()[0])
    assert ss["name"] == "Ops" and ss["owner"] == "Bo" and ss["url"].endswith("/superset/dashboard/7/")
    assert _upstream(ss) == {("analytics", "orders"): ["amount", "customer_id"], ("analytics", "customers"): ["name"]}

    pb = bi.PowerBI({"tenant_id": "t", "client_id": "c", "client_secret": "shh", "auth_url": bi_server + "/login",
                     "api_url": bi_server + "/pbi", "web_url": "https://pbi.test"})
    out = {d["name"]: bi._normalize(d) for d in pb.fetch()}
    assert set(out) == {"Sales report", "Sales board"}
    assert out["Sales report"]["kind"] == "report" and out["Sales report"]["url"] == "https://pbi.test/groups/ws1/reports/r1"
    up = _upstream(out["Sales report"])
    assert up[("analytics", "orders")] == ["order_id"]  # calculated columns are not warehouse columns
    assert ("analytics", "customers") in up and len(out["Sales board"]["charts"]) == 1


# ---- matching, lineage, impact, contracts, alerts ----------------------------------------------------

@pytest.fixture()
def client(tmp_path, monkeypatch, bi_server):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    monkeypatch.setenv("ELTMO_SLA_CHECK_SECONDS", "100000")
    from app import auth, main

    auth._failures.clear()
    with TestClient(main.app) as c:
        yield c


def test_dashboards_in_lineage_impact_and_alerts(client, repo, bi_server, monkeypatch):
    from app import alerts, artifacts, bi, contracts, impact, store

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    project = store.get_project(pid)
    target = artifacts.target_dir(project)
    target.mkdir(parents=True, exist_ok=True)
    (target / "manifest.json").write_text(json.dumps(manifest()))
    base = f"/api/projects/{pid}"

    # credentials are stored encrypted and masked on the way out
    res = client.post(f"{base}/bi-connections", headers=H, json={
        "name": "Metabase prod", "kind": "metabase", "sync_minutes": 60,
        "config": {"url": bi_server, "username": "u", "password": "hunter2"}})
    assert res.status_code == 201, res.text
    cid = res.json()["id"]
    assert res.json()["config"]["password"] == bi.MASK
    assert "hunter2" not in json.dumps(store.get_bi_connection(cid)["config"])
    assert client.post(f"{base}/bi-connections", headers=H, json={"name": "x", "kind": "metabase", "config": {"url": bi_server}}).status_code == 400
    assert client.post(f"{base}/bi-connections", headers=H, json={"name": "x", "kind": "nope", "config": {}}).status_code == 400
    # a blank password keeps the stored one
    assert client.put(f"/api/bi-connections/{cid}", headers=H, json={
        "name": "Metabase prod", "kind": "metabase", "sync_minutes": 60,
        "config": {"url": bi_server, "username": "u", "password": bi.MASK}}).status_code == 200
    assert client.post(f"/api/bi-connections/{cid}/test", headers=H).json() == {"dashboards": 1, "charts": 3}

    # an alert channel that listens for broken dashboards, to see the page
    sent = []
    import app.alerts as al

    store.save_channel(pid, None, "ops", "slack", {"webhook_url": vault_enc("https://hooks.test/x"), "events": ["dashboard_broken", "dashboard_at_risk"]})
    monkeypatch.setattr(al, "deliver", lambda project_id, channel_ids, alert, **ref: sent.append(alert))

    out = client.post(f"/api/bi-connections/{cid}/sync", headers=H).json()
    assert out == {"dashboards": 1, "charts": 3, "broken": 0}
    ov = client.get(f"{base}/bi").json()
    d = ov["dashboards"][0]
    assert d["status"] == "ok" and d["owner"] == "ann@example.com" and ov["connections"][0]["dashboards"] == 1
    assert [u["name"] for u in d["upstream"]] == ["orders"]
    cols = {c["name"]: c["status"] for c in d["upstream"][0]["columns"]}
    assert cols == {"amount": "ok", "customer_id": "ok", "order_id": "ok", "status": "ok"}

    # lineage: source -> orders -> dashboard
    g = client.get(f"{base}/lineage").json()
    node = next(n for n in g["nodes"] if n["resource_type"] == "bi_dashboard")
    assert node["name"] == "Revenue" and {"source": "model.shop.orders", "target": node["unique_id"]} in g["edges"]
    # the column view lists the dashboards that read the column
    col = client.get(f"{base}/lineage/column", params={"uid": "model.shop.orders", "column": "amount"}).json()
    assert [x["name"] for x in col["dashboards"]] == ["Revenue"] and "orders.amount" in col["dashboards"][0]["columns"]
    assert client.get(f"{base}/lineage/column", params={"uid": "model.shop.customers", "column": "name"}).json()["dashboards"] == []

    # data contract consumers include the dashboard
    m = artifacts.manifest(project)
    assert [r["name"] for r in contracts.readers(m, "model.shop.orders", project) if r["type"] == "bi_dashboard"] == ["Revenue"]
    assert not [r for r in contracts.readers(m, "model.shop.customers", project) if r["type"] == "bi_dashboard"]

    # PR impact: dropping a documented column the dashboard uses is breaking; a code change just affects it
    head = manifest(orders_cols=("order_id", "customer_id", "status"))
    head["nodes"]["model.shop.orders"]["checksum"] = {"checksum": "changed"}
    result = impact.analyze(manifest(), head)
    dash = bi.affected(project, result, manifest(), head, pid)
    assert [(x["name"], x["severity"]) for x in dash] == [("Revenue", "breaking")] and "amount" in dash[0]["reasons"][0]
    bi.apply_to_impact(result, dash)
    assert result["counts"]["dashboards"] == 1 and any(b["name"] == "Revenue" for b in result["breaking"])
    head2 = manifest()
    head2["nodes"]["model.shop.orders"]["checksum"] = {"checksum": "changed"}
    r2 = impact.analyze(manifest(), head2)
    assert [(x["name"], x["severity"]) for x in bi.affected(project, r2, manifest(), head2, pid)] == [("Revenue", "affected")]
    # a change that no dashboard reads through
    head3 = manifest()
    head3["nodes"]["model.shop.customers"]["checksum"] = {"checksum": "c"}
    assert bi.affected(project, impact.analyze(manifest(), head3), manifest(), head3, pid) == []
    alerts.dashboards_at_risk(pid, 1, "PR #9", dash, "http://x/ci")
    assert any(a.get("summary", "").startswith("PR #9 would break 1 dashboard") for a in sent)

    # the model drops a column: the next check flags the dashboard and pages
    (target / "manifest.json").write_text(json.dumps(manifest(orders_cols=("order_id", "customer_id", "status"))))
    broken = bi.check_broken(project, pid)
    assert [b["name"] for b in broken] == ["Revenue"]
    assert any(a.get("action") == "trigger" and "Revenue" in a["summary"] for a in sent)
    assert bi.overview(project, pid)["counts"]["broken"] == 1  # (a request reads the developer's own workspace)

    # exposures become real dbt exposures
    (target / "manifest.json").write_text(json.dumps(manifest()))
    res = client.post(f"/api/bi-connections/{cid}/exposures", headers=H)
    assert res.status_code == 200, res.text
    path = res.json()["path"]
    assert res.json()["exposures"] == 1
    # the dashboards leave with the connection
    assert client.delete(f"/api/bi-connections/{cid}", headers=H).status_code == 204
    assert client.get(f"{base}/bi").json()["dashboards"] == []
    assert path.endswith("metabase_prod.yml")


def vault_enc(value: str) -> str:
    from app import vault

    return vault.encrypt(value)


def test_viewers_cannot_manage_connections(client, repo, bi_server):
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    client.post("/api/auth/logout", headers=H)
    assert client.post("/api/auth/login", json={"username": "dev", "password": "password-123"}).status_code == 200
    res = client.post(f"/api/projects/{pid}/bi-connections", headers=H, json={
        "name": "x", "kind": "metabase", "config": {"url": bi_server, "api_key": "k"}})
    assert res.status_code == 403
    assert client.get(f"/api/projects/{pid}/bi").status_code == 200
