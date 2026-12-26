"""What the people who read and govern data may do, and what they must not see."""
from __future__ import annotations

import json

import pytest

from app import contract_checks, elementary, governance, sqlquery, store
from app.warehouses.base import WarehouseError
from test_enterprise import H, _login, _setup  # noqa: F401
from test_enterprise import client, app_db  # noqa: F401
from test_governance import P, _model, manifest, project  # noqa: F401
from test_governance_fixes import _masked, shop  # noqa: F401
from test_steward import shop as steward_shop  # noqa: F401


# ---- masking ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("sql", "columns"), [
    ("select name.upper() from customers", ["x"]),
    ("select c.name.upper() as x from customers c", ["x"]),
    ("select * from query('select name as x from customers')", ["x"]),
    ("select k.min from (summarize customers) k", ["min"]),
    ("select #2 as x from customers", ["x"]),
    ("select max(columns('na.*')) as x from customers", ["x"]),
    ("select e.value from customers c, json_each(to_json(c)) e", ["value"]),
])
def test_no_way_of_writing_a_query_shows_a_masked_column(shop, sql, columns):  # noqa: F811
    _, proj, _ = shop
    assert _masked(proj, sql, columns) == columns


def test_what_never_touches_a_masked_column_stays_readable(shop):  # noqa: F811
    _, proj, _ = shop
    assert _masked(proj, "select g.n, p.name from generate_series(1, 3) g(n), products p", ["n", "name"]) == []
    assert _masked(proj, "select count(*) as n from customers", ["n"]) == []


@pytest.mark.parametrize("sql", [
    "select pg_read_file('/etc/passwd')", "select * from pg_ls_dir('.')", "select lo_import('/etc/passwd')",
    "select * from dblink('host=x', 'select 1') as t(a int)", "select pg_terminate_backend(1)",
    "select set_config('role', 'postgres', false)",
])
def test_functions_that_reach_past_the_tables_are_refused(sql):
    with pytest.raises(sqlquery.QueryError):
        sqlquery.parse_read_only(sql, "postgres")


# ---- Elementary results ----------------------------------------------------------------------------------

def test_test_history_needs_a_build_and_hides_failing_rows(monkeypatch):
    def nothing_built(project):
        raise WarehouseError("no such database")

    monkeypatch.setattr(elementary, "find_location", nothing_built)
    assert elementary.test_history({"id": 1}, "test.a") == []

    asked = []

    class Adapter:
        @staticmethod
        def relation_name(*parts):
            return ".".join(str(p) for p in parts)

    monkeypatch.setattr(elementary, "find_location", lambda p: ("db", "main"))
    monkeypatch.setattr(elementary, "_table", lambda *a: "elementary_test_results")
    monkeypatch.setattr(elementary.connections, "adapter_for", lambda p: (Adapter, {}))
    monkeypatch.setattr(elementary, "_query", lambda project, sql, *a, **k: asked.append(sql) or [])
    elementary.test_history({"id": 1}, "test.a")
    elementary.test_history({"id": 1}, "test.a", samples=True)
    assert "result_rows" not in asked[0] and "result_rows" in asked[1]


# ---- owners ----------------------------------------------------------------------------------------------

def test_the_owner_of_a_group_owns_its_models():
    node = {**_model("m"), "group": "finance", "package_name": "shop"}
    groups = {"group.shop.finance": {"owner": {"name": "Finance"}}}
    assert "has no owner" in governance.readiness(node, 1)
    assert "has no owner" not in governance.readiness(node, 1, groups=groups)
    assert "has no owner" in governance.readiness(node, 1, "", groups) or governance.ownership(node, groups)["owner"] == "Finance"


def test_an_exposure_shows_its_dbt_owner():
    from app import artifacts

    out = artifacts.summarize("exposure.shop.board", {"name": "board", "resource_type": "exposure", "owner": {"name": "BI", "email": "bi@example.com"}}, None)
    assert out["owner"] == "BI"
    assert artifacts.summarize("model.shop.m", _model("m"), None)["owner"] is None


def test_deprecation_dates_are_dates(client, steward_shop):  # noqa: F811
    from app import main

    pid, _ = steward_shop
    sam = _login(main.app, "sam", "password-123")
    for bad in ("soon", "2027-02-31"):
        res = sam.put(f"/api/projects/{pid}/metadata/node", headers=H, json={"uid": P + "orders", "deprecation_date": bad})
        assert res.status_code == 400 and "YYYY-MM-DD" in res.json()["detail"]
    assert sam.put(f"/api/projects/{pid}/metadata/node", headers=H, json={"uid": P + "orders", "deprecation_date": "2027-02-28"}).status_code == 200
    with pytest.raises(governance.GovernanceError):
        governance.update_model(store.get_project(pid), P + "orders", {"deprecation_date": "soon"}, None, None)
    assert client.put(f"/api/projects/{pid}/deprecations/settings", headers=H, json={"notice_days": "x"}).status_code == 422


# ---- what a Consumer and a Viewer may do -------------------------------------------------------------------

def test_people_look_after_their_own_account_and_sign_ups(client, steward_shop, monkeypatch):  # noqa: F811
    from app import access, main

    pid, folder = steward_shop
    base = f"/api/projects/{pid}"
    (folder / "contracts").mkdir()
    (folder / "contracts" / "orders.yaml").write_text(
        "apiVersion: v3.0.2\nkind: DataContract\nid: orders\nname: orders\nversion: 1.0.0\nstatus: active\n"
        "schema:\n  - name: orders\n    properties: [{name: order_id, logicalType: string}]\n")
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    # the checkout of an environment is another folder: read the project's own here
    monkeypatch.setattr(main, "_project", lambda p, *a, **k: store.get_project(p))
    cora, val, sam = (_login(main.app, n, "password-123") for n in ("cora", "val", "sam"))
    ph = {**H, "X-Eltmo-Environment": str(prod["id"])}

    # a Consumer reaches the Account page: password, tokens
    assert cora.get("/api/me/tokens", headers=H).status_code == 200
    assert cora.get("/api/users", headers=H).status_code == 403

    sign = cora.post(f"{base}/contracts/orders/consumers", headers=ph, json={"consumer": "BI", "contact": "bi@example.com"})
    assert sign.status_code == 201, sign.text
    url = f"{base}/contract-consumers/{sign.json()['id']}"
    # nobody else at the same level can take it over, whichever way they try
    for res in (val.post(f"{base}/contracts/orders/consumers", headers=H, json={"consumer": "BI", "contact": "me@example.com"}),
                val.put(url, headers=H, json={"consumer": "BI", "contact": "me@example.com"}), val.delete(url, headers=H)):
        assert res.status_code == 403 and "signed up by cora" in res.json()["detail"]
    other = val.post(f"{base}/contracts/orders/consumers", headers=H, json={"consumer": "Ops"}).json()
    clash = val.put(f"{base}/contract-consumers/{other['id']}", headers=H, json={"consumer": "BI"})
    assert clash.status_code == 400 and "already signed up" in clash.json()["detail"]
    # a new name is the same sign-up, not a second one
    assert cora.put(url, headers=ph, json={"consumer": "BI team"}).status_code == 200
    assert cora.post(url + "/acknowledge", headers=ph).status_code == 200
    assert sorted(c["consumer"] for c in store.list_consumers(pid, "orders")) == ["BI team", "Ops"]
    # a data steward looks after all of them
    assert sam.put(url, headers=H, json={"consumer": "BI team", "contact": "new@example.com"}).status_code == 200
    assert sam.delete(f"{base}/contract-consumers/{other['id']}", headers=H).status_code == 204
    assert cora.delete(url, headers=ph).status_code == 204


def test_a_project_admin_tidies_saved_explorations(client, steward_shop):  # noqa: F811
    from app import main

    pid, _ = steward_shop
    val = _login(main.app, "val", "password-123")
    ids = {u["username"]: u["id"] for u in client.get("/api/users", headers=H).json()}
    made = store.create_exploration(pid, "x", {}, "dana")
    assert val.delete(f"/api/metric-explorations/{made['id']}", headers=H).status_code == 403
    assert client.post(f"/api/projects/{pid}/grants", headers=H, json={"principal": "user", "principal_id": ids["val"], "role": "admin"}).status_code < 300
    assert val.delete(f"/api/metric-explorations/{made['id']}", headers=H).status_code == 204


# ---- evidence for an audit --------------------------------------------------------------------------------

def test_the_permission_report_names_who_got_what(client, steward_shop):  # noqa: F811
    pid, _ = steward_shop
    ids = {u["username"]: u["id"] for u in client.get("/api/users", headers=H).json()}
    kim = client.post("/api/users", headers=H, json={"username": "kim", "role": "viewer", "password": "password-123"}).json()["id"]
    client.patch(f"/api/users/{kim}", headers=H, json={"role": "steward"})
    client.patch(f"/api/users/{kim}", headers=H, json={"password": "password-456", "disabled": True})
    team = client.post("/api/teams", headers=H, json={"name": "Sales", "member_ids": [kim]}).json()["id"]
    client.put(f"/api/teams/{team}", headers=H, json={"name": "Sales", "member_ids": [ids["val"]]})
    grants = client.post(f"/api/projects/{pid}/grants", headers=H, json={"principal": "team", "principal_id": team, "role": "developer"}).json()["grants"]
    client.delete(f"/api/grants/{next(g['id'] for g in grants if g['principal'] == 'team')}", headers=H)
    client.put(f"/api/projects/{pid}/stewards", headers=H, json={"sam": {"domains": ["Finance"], "teams": []}})
    client.put(f"/api/projects/{pid}/governance/settings", headers=H, json={"mask": False, "unmask_user_ids": [ids["val"]]})
    token = client.post("/api/me/tokens", headers=H, json={"name": "ci", "role": "viewer", "days": 30}).json()
    client.delete(f"/api/me/tokens/{token['id']}", headers=H)
    client.delete(f"/api/users/{kim}", headers=H)

    what = [r["what"] for r in client.get("/api/compliance/reports/permission_changes", headers=H).json()["rows"]]
    for line in ("added user kim with the viewer role", "user kim: role changed from viewer to steward",
                 "user kim: account disabled, password reset", "added team Sales: added kim", "team Sales: added val; removed kim",
                 "deleted user kim (steward)", "created API token ci for ada, at most viewer, for 30 days", "revoked API token ci of ada"):
        assert line in what, (line, what)
    assert any(w.startswith("gave Sales the developer role in ") for w in what)
    assert any(w.startswith("removed Sales's developer role in ") for w in what)
    assert any(w.startswith("changed what data stewards look after in ") and w.endswith("sam: Finance") for w in what)
    assert any(w == "governance settings: mask=False; users who see masked values: val" for w in what)
    assert not any("password-456" in w for w in what)


def test_the_sensitive_data_report_counts_the_owner_of_a_group(monkeypatch):
    from app import compliance

    node = {**_model("churn"), "group": "cx", "package_name": "shop"}
    node["columns"] = {"email": {"name": "email", "meta": {"sensitivity": "pii"}}}
    uid = P + "churn"
    monkeypatch.setattr(store, "list_projects", lambda: [{"id": 1, "name": "Shop"}])
    monkeypatch.setattr(store, "list_environments", lambda pid: [])
    monkeypatch.setattr(governance, "settings", lambda pid: {"mask": True, "masked_levels": ["pii"]})
    monkeypatch.setattr(governance, "effective_levels", lambda p: {(uid, "email"): {"level": "pii", "declared": True, "inherited_from": [], "derived": False}})
    monkeypatch.setattr(compliance.artifacts, "manifest", lambda p: {"nodes": {uid: node}, "groups": {"group.shop.cx": {"owner": {"name": "Customer Experience"}}}})
    report = compliance.pii_inventory()
    assert [r["owner"] for r in report["rows"]] == ["Customer Experience"]
    assert {"label": "No owner", "value": 0} in report["summary"]


def test_ai_can_start_at_the_steward_role():
    from app import ai

    assert "steward" in ai.MIN_ROLES
