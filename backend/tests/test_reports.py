"""Reports: Evidence pages behind Eltmo. Evidence itself is replaced by a small stand-in server, except in the
last test, which runs when the real program is installed."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import reports, sqlquery

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"
FAKE = f"""#!{sys.executable}
import http.server, json, os, sys
port = int(sys.argv[sys.argv.index("--port") + 1])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/env":
            body, kind = json.dumps(dict(os.environ)).encode(), "application/json"
        elif self.path == "/headers":
            body, kind = json.dumps(dict(self.headers)).encode(), "application/json"
        elif self.path == "/logo.svg":
            body, kind = b"<svg/>", "image/svg+xml"
        elif self.path == "/moved":
            self.send_response(308); self.send_header("Location", "/second"); self.end_headers(); return
        else:
            page = "home" if self.path == "/" else self.path[1:]
            text = open(f"pages/{{page}}.md").read()
            body, kind = ("<html><head></head><body>" + text + "<script>__sveltekit_x = 1</script><script>evil()</script></body></html>").encode(), "text/html"
        self.send_response(200); self.send_header("Content-Type", kind); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
"""


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    exe = tmp_path / "evidence"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ELTMO_EVIDENCE_BIN", str(exe))
    yield
    reports.stop_all()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    monkeypatch.setenv("ELTMO_SECRET_KEY", "do-not-leak")
    from app import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def built(client, tmp_path):
    dest = tmp_path / "sample_shop"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    pid = client.post("/api/projects", json={"path": str(dest)}).json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs", json={"command": "build", "refresh_catalog": True}).json()["id"]
    deadline = time.time() + 180
    while time.time() < deadline and client.get(f"/api/runs/{run_id}").json()["status"] == "running":
        time.sleep(0.5)
    return pid, dest


def query(client, pid, sql, env=0):
    return client.post(f"/api/projects/{pid}/reports/view/{env}/api/query", json={"sql": sql},
                       headers={"Referer": f"http://testserver/api/projects/{pid}/reports/view/{env}/sales"})


def test_create_list_and_view(client, built, fake):
    pid, dest = built
    base = f"/api/projects/{pid}/reports"
    assert client.get(base).json()["pages"] == []
    made = client.post(base, json={"title": "Sales: overview", "model": "orders"})
    assert made.status_code == 201, made.text
    text = (dest / made.json()["file"]).read_text()
    assert 'data="dbt.orders"' in text and "date_grain" in text
    assert client.post(base, json={"title": "Sales: overview", "model": "orders"}).status_code == 400
    assert client.post(base, json={"title": "x", "model": "nope"}).status_code == 400
    (dest / "reports/pages/home.md").write_text("Hi {% html %} dbt.gone")
    pages = client.get(base).json()["pages"]
    assert [p["path"] for p in pages] == ["/", "/sales-overview"]
    assert pages[0]["missing"] == ["gone"] and pages[0]["blocked"] == []
    assert pages[1]["title"] == "Sales: overview" and pages[1]["models"][0]["name"] == "orders"

    res = client.get(f"{base}/view/0/")
    assert res.status_code == 200 and "Hi" in res.text
    policy = res.headers["content-security-policy"]
    nonce = policy.split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">__sveltekit_x' in res.text
    assert "<script>evil()" in res.text  # no nonce, so the browser refuses it
    assert "x-frame-options" not in res.headers and "frame-ancestors 'self'" in policy
    assert res.text.index("_eltmo.js") < res.text.index("__sveltekit")
    assert client.get(f"{base}/view/0/moved", follow_redirects=False).headers["location"] == f"{base}/view/0/second"
    assert "sandbox" in client.get(f"{base}/view/0/logo.svg").headers["content-security-policy"]
    assert client.get(f"{base}/view/0/api/docs/list").status_code == 404
    assert client.get("/api/health").headers["x-frame-options"] == "DENY"

    # an edit shows at the next load
    (dest / "reports/pages/home.md").write_text("Edited just now")
    assert "Edited just now" in client.get(f"{base}/view/0/").text


def test_server_gets_no_secrets_links_or_cookies(client, built, fake, tmp_path):
    pid, dest = built
    (dest / "reports/pages").mkdir(parents=True)
    (dest / "reports/pages/home.md").write_text("x")
    (dest / "reports/connection.yaml").write_text("type: postgres\npassword: real\n")
    secret = tmp_path / "secret.md"
    secret.write_text("top secret")
    os.symlink(secret, dest / "reports/pages/leak.md")
    base = f"/api/projects/{pid}/reports/view/0"
    env = client.get(f"{base}/env").json()
    assert not any("ELTMO" in k for k in env) and "do-not-leak" not in json.dumps(env)
    sent = client.get(f"{base}/headers", headers={"Cookie": "eltmo_session=abc", "Authorization": "Bearer x"})
    assert "abc" not in sent.text and "Bearer" not in sent.text
    site = next(iter(reports._sites.values())).folder / "site"
    assert not (site / "pages/leak.md").exists()
    assert "real" not in (site / "connection.yaml").read_text()


def test_queries_are_read_only_resolved_and_audited(client, built):
    pid, _ = built
    out = query(client, pid, 'SELECT count(*) AS "n", max(order_date) AS "d" FROM dbt.orders GROUP BY ALL').json()
    assert out["rows"][0]["n"] > 0
    assert [c["jsType"] for c in out["columns"]] == ["number", "date"]
    assert query(client, pid, "select dbt.orders.order_id from dbt.orders limit 1").status_code == 200
    assert query(client, pid, "with a as (select * from dbt.orders) select count(*) c from a").status_code == 200
    for bad in ("drop table orders", "delete from dbt.orders", "select 1; select 2", "select * from dbt.nope"):
        res = query(client, pid, bad)
        assert res.status_code == 400 and res.json()["error"], bad
    from app import store
    rows = store.audit_by_path(f"/api/projects/{pid}/reports/view/0/api/query", None, 50)
    assert any("report=/sales" in (r["detail"] or "") and "rows=" in r["detail"] for r in rows)
    assert any("refused" in (r["detail"] or "") for r in rows)


def test_metadata_lists_models_under_dbt(client, built):
    pid, _ = built
    out = query(client, pid, """SELECT table_schema || '.' || table_name as "tableName", column_name as "columnName",
        data_type as "columnType" FROM information_schema.columns""").json()
    assert any(r["tableName"] == "dbt.orders" and r["columnName"] == "order_id" for r in out["rows"])


def test_too_many_rows_is_an_error_not_a_wrong_chart(client, built, monkeypatch):
    pid, _ = built
    monkeypatch.setattr(sqlquery, "max_rows", lambda: 2)
    res = query(client, pid, "select * from dbt.orders")
    assert res.status_code == 400 and "more than 2 rows" in res.json()["error"]


def test_access_per_environment(tmp_path, monkeypatch, fake):
    """The environment comes from the address: a Consumer sees Production only, the values are masked for them, and an
    environment of another project does not open that project."""
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    from app import auth, governance, main, store

    dest = tmp_path / "shop"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    (dest / "reports/pages").mkdir(parents=True)
    (dest / "reports/pages/home.md").write_text("Hello")
    with TestClient(main.app) as c:
        admin = store.create_user(username="root", name="root", role="admin", provider="local", password_hash=auth.hash_password("x" * 12))
        biz = store.create_user(username="biz", name="biz", role="consumer", provider="local", password_hash=auth.hash_password("x" * 12))
        head = {"X-Requested-With": "eltmo"}

        def sign_in(user):
            c.cookies.set(auth.SESSION_COOKIE, auth.new_session(user["id"]))

        sign_in(admin)
        pid = c.post("/api/projects", json={"path": str(dest)}, headers=head).json()["id"]
        other = c.post("/api/projects", json={"path": str(shutil.copytree(dest, tmp_path / "other"))}, headers=head).json()["id"]
        envs = {}
        for p in (pid, other):
            for kind in ("staging", "production"):
                res = c.post(f"/api/projects/{p}/environments", json={"name": kind, "kind": kind}, headers=head)
                assert res.status_code in (200, 201), res.text
                envs[p, kind] = res.json()["id"]
        assert c.put(f"/api/projects/{other}/access", json={"restricted": True}, headers=head).status_code == 200
        import duckdb
        from app import connections
        path = connections.resolve(store.get_project(pid), None)["path"]
        with duckdb.connect(str(path if os.path.isabs(path) else dest / path)) as d:
            d.execute("create or replace table people as select 'a@b.c' email, 1 id")
        monkeypatch.setattr(governance, "masked_names", lambda project, uids=None: {"email"})
        prod = envs[pid, "production"]
        ask = lambda env, p=pid, h=head: c.post(f"/api/projects/{p}/reports/view/{env}/api/query", json={"sql": "select email as e, id from people"}, headers=h)
        assert ask(prod).json()["rows"][0]["e"] == "a@b.c"
        assert ask(prod, h={}).status_code == 403  # the header that other sites cannot send

        sign_in(biz)
        assert ask(prod).json()["rows"][0]["e"] == governance.MASK
        assert c.get(f"/api/projects/{pid}/reports/view/{prod}/").status_code == 200
        for env in (0, envs[pid, "staging"], envs[other, "production"]):
            assert ask(env).status_code == 403, env
            assert c.get(f"/api/projects/{pid}/reports/view/{env}/").status_code == 403, env
        assert ask(envs[other, "production"], other).status_code == 404
        assert c.post(f"/api/projects/{pid}/reports", json={"title": "x", "model": "orders"}, headers=head).status_code == 403
        c.cookies.clear()
        assert c.get(f"/api/projects/{pid}/reports/view/{prod}/").status_code == 401


def test_dbt_metrics_in_reports(client, built, fake):
    """A metric is defined once, in dbt: reports read that definition, and a second one is not used."""
    pid, dest = built
    (dest / "reports/pages").mkdir(parents=True)
    (dest / "reports/metrics").mkdir()
    (dest / "reports/metrics/own.yaml").write_text("base: x\nmetrics: {revenue: {sql: sum(wrong)}}\n")
    (dest / "reports/pages/sales.md").write_text(
        '# Sales\n{% line_chart metric="revenue" /%}\n{% bar_chart metric=["average_order_value", "gone"] /%}\n')
    page = client.get(f"/api/projects/{pid}/reports").json()["pages"][0]
    assert page["metrics"] == [{"name": "average_order_value", "label": "Average order value"}, {"name": "revenue", "label": "Revenue"}]
    assert page["missing_metrics"] == ["gone"]
    assert client.get(f"/api/projects/{pid}/reports/view/0/sales").status_code == 200
    site = next(iter(reports._sites.values()))
    assert [p.name for p in (site.folder / "site/metrics").iterdir()] == ["dbt.yaml"]
    assert "max(revenue)" in (site.folder / "site/metrics/dbt.yaml").read_text()

    got = query(client, pid, "select order__status, max(average_order_value) as v from semantic.metrics group by all order by 1").json()
    want = query(client, pid, "select status, sum(amount) / count(*) as v from dbt.orders group by 1 order by 1").json()
    assert len(got["rows"]) > 1 and [round(r["v"], 6) for r in got["rows"]] == [round(r["v"], 6) for r in want["rows"]]
    refused = query(client, pid, "select max(revenue) from semantic.metrics; drop table x")
    assert refused.status_code == 400
    assert "HAVING" in query(client, pid, "select max(revenue) from semantic.metrics where revenue > 1").json()["error"]
    listed = query(client, pid, """SELECT table_schema || '.' || table_name as "tableName", column_name as "columnName", data_type as "columnType"
        FROM information_schema.columns""").json()["rows"]
    assert {"tableName": "semantic.metrics", "columnName": "revenue", "columnType": "DOUBLE"} in listed


def test_metrics_are_masked_like_the_sql_page(client, built, monkeypatch):
    from app import governance
    pid, _ = built
    seen = {}

    def mask(project, user, result, sql, dialect=None):
        seen["sql"] = sql
        return {**result, "masked": []}
    monkeypatch.setattr(governance, "apply_mask", mask)
    query(client, pid, "select max(revenue) as r from semantic.metrics")
    assert "semantic" not in seen["sql"] and "orders" in seen["sql"]  # the real tables, so masking can trace them


def test_answers_are_kept_but_masked_for_each_person(client, built, monkeypatch):
    from app import governance
    pid, dest = built
    asked, hide = [], {"on": False}
    real = sqlquery.execute
    monkeypatch.setattr(sqlquery, "execute", lambda *a, **k: asked.append(a[1]) or real(*a, **k))

    def mask(project, user, result, sql=None, dialect=None):
        if not hide["on"]:
            return {**result, "masked": []}
        return {**result, "rows": [["***"] for _ in result["rows"]], "masked": ["status"]}
    monkeypatch.setattr(governance, "apply_mask", mask)
    sql = "select status from dbt.orders order by 1 limit 1"
    first = query(client, pid, sql).json()
    hide["on"] = True
    assert query(client, pid, sql).json()["rows"] == [{"status": "***"}]
    hide["on"] = False
    assert query(client, pid, sql).json() == first and first["rows"] != [{"status": "***"}]
    assert len(asked) == 1
    client.get(f"/api/projects/{pid}/reports?fresh=true")
    query(client, pid, sql)
    assert len(asked) == 2  # Refresh asks the warehouse again
    results = dest / "target" / "run_results.json"
    results.write_text(results.read_text() + " ")
    query(client, pid, sql)
    assert len(asked) == 3  # and so does a new build
    monkeypatch.setenv("ELTMO_REPORTS_CACHE_SECONDS", "0")
    query(client, pid, sql), query(client, pid, sql)
    assert len(asked) == 5


def test_an_edit_shows_without_a_restart(client, built, fake):
    pid, dest = built
    folder = dest / "reports" / "pages"
    (folder / "team").mkdir(parents=True)
    (folder / "home.md").write_text("one")
    (folder / "team" / "old.md").write_text("old")
    view = f"/api/projects/{pid}/reports/view/0"
    assert "one" in client.get(f"{view}/").text
    site = next(iter(reports._sites.values()))
    (folder / "home.md").write_text("another")
    (folder / "new.md").write_text("brand new")
    (folder / "team" / "old.md").unlink()
    assert "another" in client.get(f"{view}/").text and "brand new" in client.get(f"{view}/new").text
    assert next(iter(reports._sites.values())) is site and site.alive()
    assert not (site.folder / "site" / "pages" / "team").exists()
    (dest / "reports" / "theme.yaml").write_text("a: 1")  # read by Evidence only when it starts
    client.get(f"{view}/")
    assert next(iter(reports._sites.values())) is not site


def test_reports_in_lineage_and_impact(client, built, fake, monkeypatch):
    import copy

    from app import artifacts, contracts, impact, reportaccess, reportlineage, store
    pid, dest = built
    folder = dest / "reports" / "pages" / "finance"
    folder.mkdir(parents=True)
    (folder / "sales.md").write_text('---\ntitle: Sales\n---\n\n{% bar_chart data="dbt.orders" x="status" y="sum(amount)" title="By customer_id" /%}\n')
    (folder / "kpi.md").write_text('---\ntitle: KPIs\n---\n\n{% big_value metric="average_order_value" /%}\n')
    (folder / "sql.md").write_text('---\ntitle: Query\n---\n\n```sql q\nselect customer_id from dbt.orders\n```\n\n{% table data="q" /%}\n')
    graph = client.get(f"/api/projects/{pid}/lineage").json()
    edges = {(e["source"].split(".")[-1], e["target"]) for e in graph["edges"] if e["target"].startswith("report.")}
    assert edges == {("orders", "report.finance/sales"), ("average_order_value", "report.finance/kpi"), ("orders", "report.finance/sql")}
    assert [n["url"] for n in graph["nodes"] if n["unique_id"] == "report.finance/sales"] == [f"/p/{pid}/reports?report=/finance/sales"]
    orders = next(n["unique_id"] for n in graph["nodes"] if n["name"] == "orders" and n["resource_type"] == "model")
    around = client.get(f"/api/projects/{pid}/lineage", params={"focus": "report.finance/kpi"}).json()
    assert orders in {n["unique_id"] for n in around["nodes"]}

    def using(column):
        out = client.get(f"/api/projects/{pid}/lineage/column", params={"uid": orders, "column": column}).json()
        return {r["name"] for r in out["reports"]}
    assert using("status") == {"Sales"}
    assert using("customer_id") == {"Query"}  # the word in a title is not a column
    assert using("amount") == {"Sales", "KPIs"}  # KPIs through the metric's calculation

    project = store.get_project(pid)
    head = artifacts.manifest(project)
    assert {r["name"] for r in contracts.readers(head, orders, project) if r["type"] == "report"} == {"Sales", "KPIs", "Query"}
    base = copy.deepcopy(head)
    base["nodes"][orders]["columns"]["status"] = {"name": "status"}
    base["nodes"][orders]["checksum"] = {"name": "sha256", "checksum": "other"}
    head2 = copy.deepcopy(head)
    head2["nodes"][orders]["columns"].pop("status", None)
    found = {r["name"]: r for r in reportlineage.affected(project, impact.analyze(base, head2), base, head2)}
    assert found["Sales"]["severity"] == "breaking" and "status" in found["Sales"]["reasons"][0]
    assert found["KPIs"]["severity"] == "affected" and found["Query"]["severity"] == "affected"
    gone = copy.deepcopy(head)
    metric = next(u for u, x in gone["metrics"].items() if x["name"] == "average_order_value")
    del gone["metrics"][metric]
    broken = [r for r in reportlineage.affected(project, impact.analyze(head, gone), head, gone) if r["severity"] == "breaking"]
    assert [(r["name"], r["reasons"]) for r in broken] == [("KPIs", ["the metric average_order_value is removed"])]

    monkeypatch.setattr(reportaccess.View, "sees", lambda self, slug: slug != "finance/sales")  # not theirs to see
    shown = client.get(f"/api/projects/{pid}/lineage").json()["nodes"]
    assert "report.finance/sales" not in {n["unique_id"] for n in shown} and "report.finance/sql" in {n["unique_id"] for n in shown}
    assert "Sales" not in using("status")


def test_chart_builder(client, built, fake):
    pid, dest = built
    base = f"/api/projects/{pid}/reports"
    fields = client.get(f"{base}/fields").json()
    assert {"revenue", "average_order_value"} <= {m["name"] for m in fields["metrics"]} and "orders" in fields["models"]
    assert "order__status" in fields["dimensions"]
    cols = {c["name"]: c["kind"] for c in client.get(f"{base}/fields", params={"model": "orders"}).json()["columns"]}
    assert cols["order_date"] == "time" and cols["amount"] == "number" and cols["status"] == "text"

    tags = client.get(f"{base}/catalog").json()["tags"]
    assert {"bar_chart", "sankey_chart", "map", "dropdown", "tabs"} <= set(tags)

    chart = {"tag": "bar_chart", "attrs": {"metric": "revenue", "x": "order__status"}}
    shown = client.post(f"{base}/preview", json={"block": chart})  # before there is any report
    assert shown.status_code == 200, shown.text
    assert 'metric="revenue"' in client.get(f"{base}/view/0{shown.json()['path']}").text
    assert not (dest / "reports").exists()

    assert client.post(base, json={"title": "Sales"}).status_code == 201
    page = client.get(f"{base}/blocks", params={"report": "sales"}).json()
    assert [b["kind"] for b in page["blocks"]] == ["text"] and page["settings"]["title"] == "Sales"

    def change(rev, op, report="sales"):
        return client.post(f"{base}/blocks", json={"report": report, "rev": rev, "op": op})

    made = change(page["rev"], {"action": "add", "block": chart}).json()
    assert made["blocks"][1]["attrs"] == chart["attrs"]
    assert (dest / "reports/pages/sales.md").read_text() == made["text"]
    listed = client.get(base).json()["pages"][0]
    assert [m["name"] for m in listed["metrics"]] == ["revenue"]
    stale = change(page["rev"], {"action": "remove", "path": [1]})
    assert stale.status_code == 400 and "changed in the meantime" in stale.json()["detail"]
    assert change(made["rev"], {"action": "remove", "path": [1]}).json()["text"] == page["text"]
    assert change(page["rev"], {"action": "restore", "text": made["text"]}).json()["rev"] == made["rev"]
    for bad in ("../dbt_project", "nope"):
        assert change(made["rev"], {"action": "add", "block": chart}, bad).status_code == 400
        assert client.get(f"{base}/blocks", params={"report": bad}).status_code == 400
    assert client.post(f"{base}/preview", json={"block": {**chart, "attrs": {"metric": "x /%} {% html %}"}}}).status_code == 400


def test_outside_content_can_be_turned_off(client, built, fake, monkeypatch):
    pid, dest = built
    (dest / "reports/pages").mkdir(parents=True)
    (dest / "reports/pages/home.md").write_text("{% map %}{% /map %}\n")
    base = f"/api/projects/{pid}/reports"
    policy = client.get(f"{base}/view/0/").headers["content-security-policy"]
    assert "tiles.openfreemap.org" in policy and "frame-src 'self' https:" in policy
    assert client.get(base).json()["pages"][0]["blocked"] == []
    frame = client.get(f"{base}/view/0/{reports.FRAME_PATH}")
    assert frame.headers["content-security-policy"].startswith("sandbox allow-scripts;") and "allow-same-origin" not in frame.headers["content-security-policy"]
    monkeypatch.setenv("ELTMO_REPORTS_OUTSIDE", "off")
    policy = client.get(f"{base}/view/0/").headers["content-security-policy"]
    assert "openfreemap" not in policy and "unsafe-eval" not in policy and "frame-src 'self';" in policy
    assert client.get(base).json()["pages"][0]["blocked"] == ["map"]
    assert "if (!false) return false" in client.get(f"{base}/view/0/{reports.SHIM_PATH}").text


def test_turned_off(client, built, monkeypatch):
    pid, _ = built
    monkeypatch.setenv("ELTMO_REPORTS", "off")
    assert client.get(f"/api/projects/{pid}/reports").json()["available"] is False
    assert client.get(f"/api/projects/{pid}/reports/view/0/").status_code == 400


@pytest.mark.skipif(not shutil.which("evidence"), reason="the Evidence program is not installed")
@pytest.mark.parametrize("kind", sorted(reports._CONNECTIONS))
def test_real_evidence_serves_every_warehouse(kind, tmp_path):
    root = tmp_path / "reports"
    (root / "pages").mkdir(parents=True)
    (root / "pages/home.md").write_text('# Hello\n\n{% big_value data="dbt.orders" value="count(*)" /%}\n')
    site = reports._start("t", root, kind, "x", shutil.which("evidence"))
    try:
        status, _, body = reports.fetch(site, "", "", "text/html", False)
        assert status == 200 and b"Hello" in body and b"connection.yaml is invalid" not in body
        html, policy = reports.rewrite_html(body, "/base")
        assert policy.split("'nonce-")[1].split("'")[0].encode() in html
    finally:
        site.stop()
