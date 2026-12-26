"""Complex dlt pipelines: per-pipeline requirements, limits, secrets, incremental state, test runs
and column lineage from dlt columns through dbt sources to models."""
from __future__ import annotations

import zipfile

import duckdb
import pytest

pytest.importorskip("dlt")

from test_ingest import _wait, client, project  # noqa: E402,F401  (fixtures)

WITH_LIB = '''"""Uses a pinned library."""
import dlt
import mylib


@dlt.resource(name="items", primary_key="id", write_disposition="merge")
def items(updated=dlt.sources.incremental("updated", initial_value="2024-01-01")):
    yield [{"id": 1, "label": mylib.label(), "updated": "2024-03-05"}, {"id": 2, "label": "b", "updated": "2024-02-01"}]


if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="withlib", dataset_name="raw_withlib")
    print(pipeline.run(items()))
'''


def _wheel(path):
    with zipfile.ZipFile(path / "mylib-1.0-py3-none-any.whl", "w") as z:
        z.writestr("mylib.py", "def label():\n    return 'from-pinned-lib'\n")
        z.writestr("mylib-1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: mylib\nVersion: 1.0\n")
        z.writestr("mylib-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        z.writestr("mylib-1.0.dist-info/RECORD", "")


def test_requirements_secrets_state_and_test_run(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    ingest = dest / "ingest"
    _wheel(ingest)
    (ingest / "withlib.py").write_text(WITH_LIB)
    (ingest / "withlib.requirements.txt").write_text("./mylib-1.0-py3-none-any.whl\n")
    (ingest / "pipelines.yml").write_text("withlib:\n  timeout_minutes: 30\n  memory_mb: 0\n")
    # a shared module next to the pipelines, and a secret the file reads by name
    (ingest / "support.py").write_text((ingest / "support.py").read_text().replace(
        "import dlt\n", 'import dlt\nfrom _helpers import x  # noqa\nTOKEN = dlt.secrets.get("sources.support.token")\n', 1))

    info = {p["name"]: p for p in client.get(f"{base}/ingest").json()["pipelines"]}
    assert info["withlib"]["settings"]["requirements"] == "withlib.requirements.txt"
    assert info["withlib"]["settings"]["timeout_minutes"] == 30
    assert info["support"]["secrets"] == [{"key": "sources.support.token", "env": "SOURCES__SUPPORT__TOKEN", "present": False}]

    # the first run installs the pipeline's own packages; the next one reuses them
    run = _wait(client, client.post(f"{base}/ingest/withlib/run").json()["id"])
    assert run["status"] == "success", run["log"]
    assert "Installing the packages" in run["log"]
    run = _wait(client, client.post(f"{base}/ingest/withlib/run").json()["id"])
    assert run["status"] == "success" and "Installing the packages" not in run["log"]
    con = duckdb.connect(str(dest / "sample_shop.duckdb"), read_only=True)
    assert con.execute("select label from raw_withlib.items where id = 1").fetchone()[0] == "from-pinned-lib"
    con.close()

    # incremental cursors are visible
    p = {p["name"]: p for p in client.get(f"{base}/ingest").json()["pipelines"]}["withlib"]
    assert p["incremental"][0]["resource"] == "items" and p["incremental"][0]["last_value"].startswith("2024-03-05")

    # a test run loads into a throwaway file and leaves the warehouse alone
    run = _wait(client, client.post(f"{base}/ingest/support/test").json()["id"])
    assert run["status"] == "success", run["log"]
    assert run["command"] == "dlt test support"
    con = duckdb.connect(str(dest / "sample_shop.duckdb"), read_only=True)
    schemas = {r[0] for r in con.execute("select schema_name from information_schema.schemata").fetchall()}
    con.close()
    assert "raw_support" not in schemas

    # a missing requirements file is reported, not ignored
    (ingest / "pipelines.yml").write_text("withlib:\n  requirements: nope.txt\n")
    assert client.post(f"{base}/ingest/withlib/run").status_code == 400


def test_failed_install_fails_the_run(client, project):
    pid, dest = project
    (dest / "ingest" / "support.requirements.txt").write_text("./does-not-exist-1.0-py3-none-any.whl\n")
    run = _wait(client, client.post(f"/api/projects/{pid}/ingest/support/run").json()["id"])
    assert run["status"] == "error" and "Could not install the requirements" in run["log"]


def test_column_lineage_runs_from_dlt_columns_to_models(client, project):
    pid, dest = project
    base = f"/api/projects/{pid}"
    assert _wait(client, client.post(f"{base}/ingest/support/run").json()["id"])["status"] == "success"
    _wait(client, client.post(f"{base}/runs", json={"command": "parse", "refresh_catalog": False}).json()["id"])
    client.post(f"{base}/ingest/support/dbt", json={"staging": True})
    run = _wait(client, client.post(f"{base}/runs", json={"command": "build", "select": "stg_support__tickets",
                                                          "refresh_catalog": True}).json()["id"])
    assert run["status"] == "success", run["log"]
    src = "source.sample_shop.support.tickets"
    out = client.get(f"{base}/lineage/column", params={"uid": "model.sample_shop.stg_support__tickets",
                                                          "column": "subject"}).json()
    edges = {(e["source"], e["source_column"], e["target"], e["target_column"]) for e in out["edges"]}
    assert (src, "subject", "model.sample_shop.stg_support__tickets", "subject") in edges
    assert ("dlt.support.tickets", "subject", src, "subject") in edges
    assert "dlt.support.tickets" in {n["unique_id"] for n in out["nodes"]}


def test_central_environment_packages_are_shared_by_pipelines(client, project, monkeypatch):
    pid, dest = project
    base = f"/api/projects/{pid}"
    ingest = dest / "ingest"
    _wheel(ingest)
    monkeypatch.setenv("PIP_NO_INDEX", "1")  # no network here: take mylib from the local folder
    monkeypatch.setenv("PIP_FIND_LINKS", str(ingest))
    (ingest / "withlib.py").write_text(WITH_LIB)
    env = client.post(f"{base}/environments", json={"name": "Dev", "kind": "development"})
    assert env.status_code == 201, env.text
    env_id = env.json()["id"]

    assert client.put(f"/api/environments/{env_id}/packages", json={"packages": "-e ."}).status_code == 400
    assert client.put(f"/api/environments/{env_id}/packages", json={"packages": "bad line here"}).status_code == 400
    out = client.put(f"/api/environments/{env_id}/packages", json={"packages": "# shared\nmylib==1.0  # pinned\n"})
    assert out.json()["packages"] == "mylib==1.0"
    assert client.get(f"/api/environments/{env_id}/packages").json()["packages"] == "mylib==1.0"

    # installed once, centrally...
    run = _wait(client, client.post(f"/api/environments/{env_id}/packages/install").json()["id"])
    assert run["status"] == "success", run["log"]
    assert run["command"] == "dlt packages Dev" and "Installing the packages" in run["log"]
    # ...then a pipeline with no requirements of its own just uses it
    run = _wait(client, client.post(f"{base}/ingest/withlib/run").json()["id"])
    assert run["status"] == "success", run["log"]
    assert "Installing the packages" not in run["log"]

    # nothing to install when the list is empty
    client.put(f"/api/environments/{env_id}/packages", json={"packages": ""})
    assert client.post(f"/api/environments/{env_id}/packages/install").status_code == 400
