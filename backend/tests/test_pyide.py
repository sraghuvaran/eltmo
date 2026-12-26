"""The IDE for Python files: checks, format, resources, secrets, requirements, run options and the
preview of a test load."""
from __future__ import annotations

import pytest

pytest.importorskip("dlt")

from test_ingest import _wait, client, project  # noqa: E402,F401  (fixtures)

TWO = '''"""Two resources."""
import dlt


@dlt.resource(name="orders", primary_key="id", write_disposition="merge")
def orders(token=dlt.secrets.value, updated=dlt.sources.incremental("updated", initial_value=0)):
    yield [{"id": i, "updated": i, "lines": [{"sku": "a"}]} for i in range(5)]


@dlt.resource(name="customers")
def customers():
    yield [{"id": 1}, {"id": 2}]


@dlt.source
def shop():
    return orders, customers


if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="two", dataset_name="raw_two")
    print(pipeline.run(shop()))
'''


def _analyze(client, base, path, content):
    r = client.post(f"{base}/ide/py/analyze", json={"path": path, "content": content})
    assert r.status_code == 200, r.text
    return r.json()


def test_analyze_finds_resources_secrets_and_pipeline_mistakes(client, project):
    pid, _ = project
    base = f"/api/projects/{pid}"
    a = _analyze(client, base, "ingest/two.py", TWO)
    assert [r["name"] for r in a["resources"] if r["kind"] != "source"] == ["orders", "customers"]
    orders = a["resources"][0]
    assert orders["incremental"] == "updated" and orders["write_disposition"] == "merge"
    key = a["keys"][0]
    assert key["key"] == "sources.two.token" and key["env"] == "SOURCES__TWO__TOKEN" and not key["present"]
    assert a["pipeline"]["is_pipeline"] and a["pipeline"]["dataset"] == "raw_two"
    assert not [v for v in a["violations"] if v["code"].startswith("DK") and v["code"] != "DK107"]

    bad = TWO.replace('dataset_name="raw_two"', 'destination="duckdb"')
    codes = {v["code"] for v in _analyze(client, base, "ingest/two.py", bad)["violations"]}
    assert {"DK102", "DK103"} <= codes

    broken = _analyze(client, base, "ingest/two.py", "def f(:\n")
    assert broken["syntax_error"] and broken["violations"][0]["code"] == "E999" and broken["violations"][0]["line"] == 1

    missing = _analyze(client, base, "ingest/two.py", TWO.replace("import dlt\n", "import dlt\nimport some_unknown_pkg\n"))
    dk107 = [v for v in missing["violations"] if v["code"] == "DK107"]
    assert dk107 and dk107[0]["package"] == "some_unknown_pkg"

    assert client.post(f"{base}/ide/py/analyze", json={"path": "../../etc/passwd.py", "content": ""}).status_code == 400
    assert client.post(f"{base}/ide/py/analyze", json={"path": "models/x.sql", "content": ""}).status_code == 400


def test_secret_present_when_the_environment_has_it(client, project, monkeypatch):
    pid, _ = project
    monkeypatch.setenv("SOURCES__TWO__TOKEN", "x")
    a = _analyze(client, f"/api/projects/{pid}", "ingest/two.py", TWO)
    assert a["keys"][0]["present"] and "environment variable" in a["keys"][0]["where"]


def test_format_sorts_imports_and_formats(client, project):
    pid, _ = project
    base = f"/api/projects/{pid}"
    r = client.post(f"{base}/ide/py/format", json={"path": "ingest/x.py", "content": "import os\nimport dlt\nx = {  'a':1 }\n"})
    assert r.status_code == 200
    out = r.json()
    assert out["changed"] and out["content"] == "import os\n\nimport dlt\n\nx = {\"a\": 1}\n"
    assert client.post(f"{base}/ide/py/format", json={"path": "ingest/x.py", "content": "def f(:"}).status_code == 400


def test_requirements_are_checked_and_members_listed(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    text = "requests\nfoo==1.0\nfoo==2.0\nnot a requirement!!\ndlt\n"
    problems = client.post(f"{base}/ingest/support/requirements/check", json={"path": "x.txt", "content": text}).json()
    by_line = {p["line"]: p for p in problems}
    assert "no version" in by_line[1]["message"] and by_line[3]["level"] == "error" and by_line[4]["level"] == "error"
    assert "comes with Eltmo" in by_line[5]["message"]

    info = client.get(f"{base}/ingest/support/requirements").json()
    assert not info["exists"] and info["path"] == "ingest/support.requirements.txt" and info["venv"]["needed"] is False
    (dest / "ingest" / "support.requirements.txt").write_text("requests==2.32.3\n")
    info = client.get(f"{base}/ingest/support/requirements").json()
    assert info["exists"] and info["venv"]["needed"] and info["problems"] == []

    names = {m["name"] for m in client.get(f"{base}/ide/py/members", params={"module": "dlt"}).json()}
    assert {"pipeline", "resource", "secrets"} <= names
    sub = {m["name"] for m in client.get(f"{base}/ide/py/members", params={"module": "dlt", "attr": "sources.rest_api"}).json()}
    assert "rest_api_source" in sub
    assert client.get(f"{base}/ide/py/members", params={"module": "os; import sys"}).status_code == 400
    assert client.get(f"{base}/ide/py/members", params={"module": "not_an_installed_pkg"}).json() == []


def test_test_load_of_one_resource_then_preview(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    (dest / "ingest" / "two.py").write_text(TWO.replace("token=dlt.secrets.value, ", ""))
    assert client.get(f"{base}/ingest/two/preview").json()["available"] is False

    bad = client.post(f"{base}/ingest/two/test", json={"resources": ["a b"]})
    assert bad.status_code == 400
    run = _wait(client, client.post(f"{base}/ingest/two/test", json={"resources": ["customers"]}).json()["id"])
    assert run["status"] == "success", run["log"]
    assert "loading only: customers" in run["log"]
    pv = client.get(f"{base}/ingest/two/preview").json()
    assert [t["name"] for t in pv["tables"]] == ["customers"] and pv["tables"][0]["rows"] == 2
    assert pv["rows"]["rows"] and pv["tables"][0]["columns"][0]["name"] == "id"

    run = _wait(client, client.post(f"{base}/ingest/two/test").json()["id"])  # no body: every resource
    assert run["status"] == "success", run["log"]
    pv = client.get(f"{base}/ingest/two/preview", params={"table": "orders"}).json()
    names = {t["name"]: t for t in pv["tables"]}
    assert names["orders"]["rows"] == 5 and names["orders__lines"]["parent"] == "orders"
    assert pv["rows"]["table"] == "orders"
    assert any(c["primary_key"] for c in names["orders"]["columns"])

    runs = client.get(f"{base}/ingest/two/runs").json()
    assert [r["command"] for r in runs][:2] == ["dlt test two", "dlt test two"]

    unknown = _wait(client, client.post(f"{base}/ingest/two/test", json={"resources": ["nope"]}).json()["id"])
    assert unknown["status"] == "error" and "no resource named nope" in unknown["log"]


def test_dlt_sql_database_implies_sqlalchemy_and_driver():
    import ast

    from app import pyide

    src = ('import dlt\nfrom dlt.sources.sql_database import sql_database\n'
           'src = sql_database("postgresql://u:p@h/db")\n')
    implied = pyide.implied_imports(ast.parse(src), "postgres_sync")
    assert implied["sqlalchemy"][1] == "sqlalchemy>=2.0" and implied["psycopg2"][1] == "psycopg2-binary"
    assert implied["sqlalchemy"][0] == 2
    assert pyide.implied_imports(ast.parse("import dlt\n"), "x") == {}


def test_add_requirement_by_package_or_module(client, project):
    pid, _ = project
    base = f"/api/projects/{pid}/ingest/two/requirements"
    r = client.post(f"{base}/add", json={"module": "yaml"})
    assert r.status_code == 200 and r.json()["package"] == "pyyaml" and r.json()["added"]
    assert client.post(f"{base}/add", json={"package": "PyYAML==6.0"}).json()["added"] is False  # same package: not twice
    assert client.post(f"{base}/add", json={"package": "sqlalchemy>=2.0"}).json()["added"]
    text = client.get(base).json()["content"]
    assert text.splitlines() == ["pyyaml", "sqlalchemy>=2.0"]
    assert client.post(f"{base}/add", json={"package": "x @ http://evil/x.zip"}).status_code == 400
    assert client.post(f"{base}/add", json={}).status_code == 400
