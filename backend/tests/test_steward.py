"""Data stewards: governance fields changed in the app, on top of the YAML, without a pull request."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from test_enterprise import H, _login, _setup  # noqa: F401
from test_enterprise import client, app_db  # noqa: F401
from test_governance import P, manifest


@pytest.fixture()
def shop(client, tmp_path):
    folder = tmp_path / "shop"
    (folder / "target").mkdir(parents=True)
    (folder / "models").mkdir()
    (folder / "products").mkdir()
    (folder / "dbt_project.yml").write_text("name: shop\nversion: '1.0'\nprofile: shop\n")
    (folder / "models" / "customers.sql").write_text("select 1 as id")
    (folder / "target" / "manifest.json").write_text(json.dumps(manifest()))
    (folder / "products" / "cust.yml").write_text(
        "kind: DataProduct\nname: cust\nstatus: draft\nowner: ana\ndomain: sales\nmodels: [customers]\n")
    _setup(client)
    for name, role in (("sam", "steward"), ("dana", "steward"), ("cora", "consumer")):
        assert client.post("/api/users", headers=H, json={"username": name, "role": role,
                                                          "password": "password-123"}).status_code == 201
    pid = client.post("/api/projects", headers=H, json={"path": str(folder)}).json()["id"]
    return pid, folder


def test_steward_edits_owner_and_certifies_without_code_access(client, shop):
    from app import main

    pid, folder = shop
    base = f"/api/projects/{pid}"
    sam, val, cora = (_login(main.app, n, "password-123") for n in ("sam", "val", "cora"))
    body = {"uid": P + "orders", "owner": "bo", "steward": "sam", "domain": "sales"}
    assert val.put(f"{base}/metadata/node", headers=H, json=body).status_code == 403
    assert cora.put(f"{base}/metadata/node", headers=H, json=body).status_code == 403
    # a steward cannot touch code
    assert sam.put(f"{base}/files/content", headers=H, json={"path": "models/x.sql", "content": "select 1"}).status_code == 403
    res = sam.put(f"{base}/metadata/node", headers=H, json=body)
    assert res.status_code == 200, res.text
    assert set(res.json()["changed"]) == {"owner", "steward", "domain"}
    node = sam.get(f"{base}/catalog/node", params={"uid": P + "orders"}).json()
    assert node["owner"] == "bo" and node["domain"] == "sales" and node["steward"] == "sam"
    # certifying needs the same readiness a YAML edit does (orders has no description or tests)
    bad = sam.put(f"{base}/metadata/node", headers=H, json={"uid": P + "orders", "certification": "certified"})
    assert bad.status_code == 400 and "cannot be certified" in bad.json()["detail"]
    # the YAML file is untouched
    assert not (folder / "models" / "schema.yml").exists()
    # who and what is listed, and clearing brings the YAML value back
    rows = sam.get(f"{base}/metadata/overrides").json()
    assert {r["field"] for r in rows} == {"owner", "steward", "domain"} and rows[0]["updated_by"] == "sam"
    assert sam.post(f"{base}/metadata/clear", headers=H, json={"kind": "node", "key": P + "orders"}).json()["cleared"] == 3
    assert sam.get(f"{base}/catalog/node", params={"uid": P + "orders"}).json()["owner"] in (None, "")
    audit = [a["detail"] for a in client.get("/api/audit").json() if a["path"].endswith("/metadata/node")]
    assert any("steward edit of orders" in (d or "") for d in audit)


def test_setting_the_yaml_value_removes_the_override_and_columns(client, shop):
    from app import main

    pid, _ = shop
    base = f"/api/projects/{pid}"
    sam = _login(main.app, "sam", "password-123")
    assert sam.put(f"{base}/metadata/node", headers=H, json={"uid": P + "customers", "owner": "zed"}).json()["changed"] == ["owner"]
    assert sam.put(f"{base}/metadata/node", headers=H, json={"uid": P + "customers", "owner": "ana"}).json()["changed"] == ["owner"]
    assert sam.get(f"{base}/metadata/overrides").json() == []
    # email is pii in the YAML: a steward can clear it, and the catalog stops calling it sensitive
    res = sam.put(f"{base}/metadata/node", headers=H, json={"uid": P + "customers", "columns": {"email": None}})
    assert res.status_code == 200 and res.json()["changed"] == ["email sensitivity"]
    cols = {c["name"]: c for c in sam.get(f"{base}/catalog/node", params={"uid": P + "customers"}).json()["columns"]}
    assert not cols["email"].get("sensitivity")
    assert sam.put(f"{base}/metadata/node", headers=H, json={"uid": P + "customers", "columns": {"nope": "pii"}}).status_code == 400


def test_product_status_and_steward_scope(client, shop):
    from app import main

    pid, folder = shop
    base = f"/api/projects/{pid}"
    sam, dana = (_login(main.app, n, "password-123") for n in ("sam", "dana"))
    res = sam.put(f"{base}/metadata/product", headers=H, json={"name": "cust", "status": "deprecated", "steward": "sam"})
    assert res.status_code == 200 and set(res.json()["changed"]) == {"status", "steward"}
    prod = next(p for p in sam.get(f"{base}/products").json()["products"] if p["name"] == "cust")
    assert prod["status"] == "deprecated"
    assert "status: draft" in (folder / "products" / "cust.yml").read_text()
    assert sam.put(f"{base}/metadata/product", headers=H, json={"name": "cust", "status": "gone"}).status_code == 400
    # an admin limits dana to the finance domain
    users = {u["username"]: u["id"] for u in client.get("/api/users").json()}
    assert dana.put(f"{base}/stewards", headers=H, json={}).status_code == 403
    assert client.put(f"{base}/stewards", headers=H, json={"dana": {"domains": ["finance"], "teams": []}}).status_code == 200
    denied = dana.put(f"{base}/metadata/product", headers=H, json={"name": "cust", "status": "active"})
    assert denied.status_code == 403 and "You steward domain finance" in denied.json()["detail"]
    assert dana.put(f"{base}/metadata/node", headers=H, json={"uid": P + "customers", "owner": "q"}).status_code == 403
    assert sam.put(f"{base}/metadata/product", headers=H, json={"name": "cust", "status": "active"}).status_code == 200
    assert users["dana"]


def test_steward_runs_the_glossary_and_approves_terms(client, shop):
    from app import main

    pid, _ = shop
    base = f"/api/projects/{pid}"
    sam, val = (_login(main.app, n, "password-123") for n in ("sam", "val"))
    assert val.post(f"{base}/glossary", headers=H, json={"name": "Churn", "definition": "Lost customers"}).status_code == 403
    term = sam.post(f"{base}/glossary", headers=H, json={"name": "Churn", "definition": "Lost customers"})
    assert term.status_code == 201, term.text
    ok = sam.post(f"/api/glossary/{term.json()['id']}/status", headers=H, json={"status": "approved"})
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
