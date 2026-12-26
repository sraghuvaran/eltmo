"""Code quality: SQLFluff lint and fix, project checks, the hosted docs site and packages."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from test_enterprise import H, _login, _setup, _wait_job_run, _why, repo, sh  # noqa: F401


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


def test_lint_checks_docs_and_packages(client, repo, monkeypatch):
    from app import main, packages

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    dev = _login(main.app, "dev", "password-123")
    viewer = _login(main.app, "val", "password-123")

    # lint unsaved editor content, then fix it; nothing is written
    messy = "SELECT a,b from {{ ref('orders') }} where  a=1\n"
    res = dev.post(f"{base}/lint", headers=H, json={"path": "models/marts/scratch.sql", "content": messy})
    assert res.status_code == 200, res.text
    lint = res.json()
    codes = {v["code"] for v in lint["violations"]}
    assert lint["dialect"] == "duckdb" and not lint["own_config"]
    assert {"LT01", "LT09", "CP01"} <= codes, codes
    fixed = dev.post(f"{base}/lint/fix", headers=H, json={"path": "models/marts/scratch.sql", "content": messy}).json()
    assert fixed["changed"] and fixed["content"].startswith("select\n    a,\n    b\nfrom {{ ref('orders') }}")
    assert dev.post(f"{base}/lint", headers=H, json={"path": "models/marts/scratch.sql",
                                                      "content": fixed["content"]}).json()["violations"] == []
    assert dev.post(f"{base}/lint", headers=H, json={"path": "../../etc/passwd.sql"}).status_code == 400
    assert dev.post(f"{base}/lint", headers=H, json={"path": "models/marts/schema.yml"}).status_code == 400
    assert viewer.post(f"{base}/lint", headers=H, json={"path": "models/marts/orders.sql"}).status_code == 403
    whole = dev.get(f"{base}/lint/project").json()
    assert whole["checked"] >= 5 and all(not f["file"].startswith("/") for f in whole["files"])

    # project checks read the manifest
    assert dev.get(f"{base}/checks").json()["available"] is False
    assert _run(dev, pid, command="parse")["status"] == "success"
    assert dev.put(f"{base}/files/content", headers=H, json={
        "path": "models/marts/hard.sql", "content": "-- from raw.not_this\nselect * from main.raw_orders\n"}
    ).status_code == 200
    assert _run(dev, pid, command="parse")["status"] == "success"
    checks = dev.get(f"{base}/checks").json()
    s = checks["summary"]
    assert checks["available"] and s["models"] >= 6 and 0 < s["doc_coverage"] < 100
    found = {(f["rule"], f["name"]) for f in checks["findings"]}
    assert ("hard_coded_reference", "hard") in found and ("root_model", "hard") in found
    assert ("undocumented_model", "hard") in found and ("undocumented_model", "customers") not in found
    assert not any(r == "missing_primary_key" and n == "customers" for r, n in found)
    assert ("staging_naming", "stg_orders") not in found
    assert checks["findings"][0]["severity"] == "error"

    # packages: read, validate, write (in the developer's workspace), search
    pk = dev.get(f"{base}/packages").json()
    assert pk["file"] == "packages.yml"
    bad = dev.put(f"{base}/packages", headers=H, json={"packages": [{"kind": "hub", "name": "dbt_utils", "version": "1"}]})
    assert bad.status_code == 400 and "dbt Hub package name" in bad.json()["detail"]
    assert dev.put(f"{base}/packages", headers=H, json={"packages": [
        {"kind": "hub", "name": "dbt-labs/dbt_utils", "version": ">=1.3.0, <2.0.0"}]}).status_code == 200
    out = dev.get(f"{base}/packages").json()["packages"]
    assert any(p["name"] == "dbt-labs/dbt_utils" and p["version"] == [">=1.3.0", "<2.0.0"] for p in out)
    workspace = dev.get(base).json()["path"]
    assert "dbt_utils" in open(f"{workspace}/packages.yml").read()
    assert "dbt_utils" not in (repo / "analytics" / "packages.yml").read_text() if (repo / "analytics" / "packages.yml").exists() else True

    def offline(path, ttl=3600):
        raise OSError("blocked")

    monkeypatch.setattr(packages, "_get", offline)
    found = dev.get("/api/packages/search?q=expect").json()
    assert found["source"] == "offline" and found["results"][0]["package"] == "metaplane/dbt_expectations"
