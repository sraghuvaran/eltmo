"""Governance: ownership, sensitive columns, contracts and breaking changes, certification."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import governance

P = "model.shop."


def _model(name, cols=None, meta=None, access=None, contract=False, desc="d", **extra):
    return {"resource_type": "model", "name": name, "package_name": "shop", "description": desc,
            "original_file_path": f"models/{name}.sql", "patch_path": "shop://models/schema.yml",
            "columns": cols or {}, "meta": meta or {}, "config": {"materialized": "table"},
            "access": access, "contract": {"enforced": contract}, "depends_on": {"nodes": []}, **extra}


def _col(name, **kw):
    return {"name": name, "description": "", "meta": kw.get("meta", {}), "tags": kw.get("tags", []),
            "data_type": kw.get("data_type")}


def manifest(**over):
    m = {
        "metadata": {"project_name": "shop"},
        "nodes": {
            P + "customers": _model("customers", {"email": _col("email", meta={"sensitivity": "pii"}),
                                                  "id": _col("id", data_type="int")},
                                    meta={"owner": "ana", "team": "crm", "domain": "sales", "certification": "certified"},
                                    access="public", contract=True),
            P + "orders": _model("orders", {"order_id": _col("order_id")}, desc=""),
            P + "old": _model("old", meta={"owner": "x", "certification": "deprecated"}),
            P + "report": _model("report", meta={"owner": "bo"}, depends_on={"nodes": [P + "old", P + "customers"]}),
            "test.shop.t1": {"resource_type": "test", "name": "t1", "depends_on": {"nodes": [P + "customers"]}},
        },
        "sources": {}, "unit_tests": {}, "groups": {},
        "parent_map": {P + "report": [P + "old", P + "customers"]},
        "child_map": {P + "customers": [P + "report", "test.shop.t1"], P + "old": [P + "report"]},
    }
    m.update(over)
    return m


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    folder = tmp_path / "shop"
    (folder / "target").mkdir(parents=True)
    (folder / "models").mkdir()
    (folder / "dbt_project.yml").write_text("name: shop\nversion: '1.0'\nprofile: shop\n")
    (folder / "models" / "schema.yml").write_text(
        "# keep this comment\nversion: 2\nmodels:\n  - name: orders\n    description: x\n    columns:\n"
        "      - name: order_id\n        description: id\n")
    (folder / "models" / "customers.sql").write_text("select 1 as id, 'a@b.co' as email")
    (folder / "target" / "manifest.json").write_text(json.dumps(manifest()))
    from app import main

    with TestClient(main.app) as c:
        res = c.post("/api/projects", json={"path": str(folder)})
        assert res.status_code in (200, 201), res.text
        yield c, res.json()["id"], folder


def test_certification_and_ownership_rules():
    m = manifest()["nodes"]
    assert governance.certification(m[P + "customers"]) == "certified"
    assert governance.certification(m[P + "orders"]) == "draft"
    assert governance.certification(m[P + "old"]) == "deprecated"
    assert governance.certification({"deprecation_date": "2020-01-01"}) == "deprecated"
    assert governance.certification({"deprecation_date": "2999-01-01"}) == "draft"
    assert governance.ownership(m[P + "customers"]) == {"owner": "ana", "team": "crm", "domain": "sales", "steward": None}
    assert governance.column_level({"tags": ["PII"]}) == "pii"
    assert governance.column_level({"meta": {"sensitivity": "restricted"}}) == "restricted"
    assert governance.column_level({"meta": {"pii": True}}) == "pii"
    assert governance.column_level({}) is None


def test_overview_flags_gaps(project):
    c, pid, _ = project
    data = c.get(f"/api/projects/{pid}/governance").json()
    rows = {m["name"]: m for m in data["models"]}
    assert data["counts"]["unowned"] == 1 and data["counts"]["certified"] == 1 and data["counts"]["deprecated"] == 1
    assert {i["kind"] for i in rows["orders"]["issues"]} == {"ownership"}
    assert any("deprecated" == i["kind"] for i in rows["report"]["issues"])
    assert rows["customers"]["sensitive_columns"][0]["column"] == "email"
    assert rows["customers"]["ready_to_certify"] and not rows["orders"]["ready_to_certify"]
    assert c.get(f"/api/projects/{pid}/scorecards").json()["unowned"] == ["orders"]


def test_suggestions_by_name_and_values():
    assert governance.classify_name("customer_email") == ("email", "pii")
    assert governance.classify_name("ssn") == ("national id", "restricted")
    assert governance.classify_name("order_total") is None
    assert governance.classify_name("first_name")[0] == "name"
    assert governance.classify_values(["a@b.co", "c@d.org", "e@f.io", None])[0] == "email"
    assert governance.classify_values(["a", "b", "c"]) is None


def test_suggest_skips_tagged_columns(project):
    c, pid, _ = project
    sugg = c.get(f"/api/projects/{pid}/governance/suggestions").json()
    assert sugg["built"] and not any(s["column"] == "email" for s in sugg["suggestions"])


def test_sensitivity_flows_through_lineage(project, monkeypatch):
    c, pid, _ = project
    from app import lineage

    edges = [
        {"source": P + "customers", "source_column": "email", "target": P + "report", "target_column": "email",
         "transformation": "passthrough"},
        {"source": P + "report", "source_column": "email", "target": P + "orders", "target_column": "domain",
         "transformation": "transformed"},
    ]
    monkeypatch.setattr(lineage, "column_graph", lambda project: {"edges": edges, "columns": {}, "warnings": {}})
    cols = {(x["unique_id"], x["column"]): x for x in c.get(f"/api/projects/{pid}/lineage/sensitivity").json()["columns"]}
    assert cols[(P + "customers", "email")]["declared"]
    assert not cols[(P + "report", "email")]["declared"] and not cols[(P + "report", "email")]["derived"]
    assert cols[(P + "orders", "domain")]["derived"]
    # untagged pass-through carrier is flagged on the model
    rows = {m["name"]: m for m in c.get(f"/api/projects/{pid}/governance").json()["models"]}
    assert any(i["kind"] == "sensitivity" for i in rows["report"]["issues"])


def test_masking(project):
    c, pid, _ = project
    result = {"columns": ["id", "email", "e"], "rows": [[1, "a@b.co", "a@b.co"], [2, None, None]]}
    from app import store

    out = governance.apply_mask(store.get_project(pid), {"id": 5, "role": "viewer"}, dict(result), None, None)
    # auth is off, so everyone is an admin and sees everything
    assert out["masked"] == []
    from app import access

    orig = access.project_role
    access.project_role = lambda *a, **k: "developer"
    try:
        out = governance.apply_mask(store.get_project(pid), {"id": 5}, json.loads(json.dumps(result)),
                                    "select id, email, email as e from customers", "postgres")
        assert out["masked"] == ["email", "e"]
        assert out["rows"][0] == [1, governance.MASK, governance.MASK] and out["rows"][1] == [2, None, None]
        rows = {"columns": ["email"], "rows": [{"email": "x"}]}
        assert governance.apply_mask(store.get_project(pid), {"id": 5}, rows)["rows"] == [{"email": governance.MASK}]
        governance.save_settings(store.get_project(pid), {"mask": False})
        assert governance.apply_mask(store.get_project(pid), {"id": 5}, {"columns": ["email"], "rows": [["x"]]})["masked"] == []
    finally:
        access.project_role = orig


@pytest.mark.parametrize("dialect,columns,sql,hidden", [
    ("postgres", ["x"], "select x from (select email as x from c) t", [0]),
    ("postgres", ["id", "x"], "with t as (select id, email as x from c) select * from t", [1]),
    ("postgres", ["a", "b"], "with t(a, b) as (select id, email from c) select * from t", [1]),
    ("postgres", ["name"], "select name from c union all select email from c", [0]),
    ("postgres", ["t"], "select row_to_json(t) as t from c t", [0]),
    ("postgres", ["x"], "select x from c as t(id, x)", [0]),
    ("postgres", ["x"], "select max(x) as x from (select substr(email, 1, 3) as x from c) t", [0]),
    ("postgres", ["x"], "select l.x from c, lateral (select c.email) as l(x)", [0]),
    ("postgres", ["x"], "select x from c, unnest(array[email]) as u(x)", [0]),
    ("duckdb", ["id", "x"], "select * rename (email as x) from c", [1]),
    ("duckdb", ["k", "v"], "select k, v from c unpivot (v for k in (email))", [0, 1]),
    ("postgres", ["x"], "this is not sql (", [0]),
    ("postgres", ["n"], "select count(distinct email) as n from c", []),
    ("postgres", ["country", "n"], "with t as (select country, email from c) select country, count(email) as n from t group by 1", []),
    ("postgres", ["id", "amount"], "select o.id, sum(o.amount) as amount from orders o join c on o.cid = c.id group by 1", []),
])
def test_masking_follows_renames(monkeypatch, dialect, columns, sql, hidden):
    monkeypatch.setattr(governance, "can_see_sensitive", lambda *a: False)
    monkeypatch.setattr(governance, "masked_names", lambda project, uids=None: {"email"})
    monkeypatch.setattr(governance.artifacts, "manifest", lambda project: {"nodes": {}})
    out = governance.apply_mask({"id": 1}, {"id": 5}, {"columns": columns, "rows": [["v"] * len(columns)]}, sql, dialect)
    assert out["rows"] == [[governance.MASK if i in hidden else "v" for i in range(len(columns))]]


def test_edit_writes_yaml_and_keeps_comments(project):
    c, pid, folder = project
    uid = P + "orders"
    res = c.put(f"/api/projects/{pid}/catalog/node/governance", params={"uid": uid},
                json={"owner": "dana", "team": "growth", "domain": "sales", "columns": {"order_id": "pii"}})
    assert res.status_code == 200, res.text
    text = (folder / "models" / "schema.yml").read_text()
    assert "# keep this comment" in text and "owner: dana" in text and "sensitivity: pii" in text
    # clearing removes the keys again
    c.put(f"/api/projects/{pid}/catalog/node/governance", params={"uid": uid},
          json={"owner": "", "team": "", "domain": "", "columns": {"order_id": None}})
    text = (folder / "models" / "schema.yml").read_text()
    assert "owner" not in text and "sensitivity" not in text
    bad = c.put(f"/api/projects/{pid}/catalog/node/governance", params={"uid": uid}, json={"columns": {"nope": "pii"}})
    assert bad.status_code == 400
    bad = c.put(f"/api/projects/{pid}/catalog/node/governance", params={"uid": uid}, json={"certification": "great"})
    assert bad.status_code == 400


def test_certifying_needs_a_ready_model(project):
    c, pid, folder = project
    r = c.put(f"/api/projects/{pid}/catalog/node/governance", params={"uid": P + "orders"},
              json={"certification": "certified"})
    assert r.status_code == 400 and "no owner" in r.text and "no tests" in r.text
    r = c.put(f"/api/projects/{pid}/catalog/node/governance", params={"uid": P + "customers"},
              json={"certification": "deprecated", "deprecation_date": "2027-06-01"})
    assert r.status_code == 200
    text = (folder / "models" / "schema.yml").read_text()
    assert "deprecation_date: '2027-06-01'" in text and "name: customers" in text  # new entry added to the file


def test_owner_set_in_the_same_edit_counts_for_certification():
    node = manifest()["nodes"][P + "orders"]
    assert "has no owner" in governance.readiness(node, 1)
    assert "has no owner" not in governance.readiness(node, 1, owner="ana@x.io")
    assert "has no owner" in governance.readiness(node, 1, owner="")


def test_new_properties_file_is_created_next_to_the_model(project, tmp_path):
    c, pid, folder = project
    m = manifest()
    m["nodes"][P + "report"]["patch_path"] = None
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    r = c.put(f"/api/projects/{pid}/catalog/node/governance", params={"uid": P + "report"}, json={"team": "bi"})
    assert r.status_code == 200 and r.json() == {"file": "models/report.yml", "created": True}
    assert "team: bi" in (folder / "models" / "report.yml").read_text()


def test_breaking_changes():
    base = manifest()
    head = manifest()
    assert governance.breaking_changes(base, head) == []
    assert governance.breaking_changes(None, head) == []
    head["nodes"][P + "customers"] = _model("customers", {"id": _col("id", data_type="text")},
                                            meta={"owner": "ana"}, access="protected", contract=False)
    # the base customers has the columns {email, id}; email removed, id retyped, contract off, access narrowed
    base["nodes"][P + "customers"]["columns"]["id"]["data_type"] = "int"
    found = governance.breaking_changes(base, head)
    assert len(found) == 1 and found[0]["needs_approval"] and found[0]["readers"] == ["report"]
    text = " ".join(found[0]["reasons"])
    for part in ("email", "types changed: id", "contract was switched off", "narrowed"):
        assert part in text
    # an unrelated private model without readers is ignored
    head2 = manifest()
    head2["nodes"][P + "orders"]["columns"] = {}
    assert governance.breaking_changes(manifest(), head2) == []
    # removing a read public model
    head3 = manifest()
    del head3["nodes"][P + "customers"]
    assert "removed" in governance.breaking_changes(base, head3)[0]["reasons"][0]


def test_ci_approval(project):
    c, pid, _ = project
    from app import ci, store

    base, head = manifest(), manifest()
    head["nodes"][P + "customers"]["columns"] = {}
    gov = governance.ci_check(store.get_project(pid), base, head)
    assert gov["needs_approval"]
    run = store.create_ci_run(pid, pr_number=7, head_ref="x", trigger="test", status="success",
                              impact={"governance": gov})
    assert ci.awaiting_approval(store.get_ci_run(run["id"]))
    res = c.post(f"/api/ci/runs/{run['id']}/approve-breaking")
    assert res.status_code == 200, res.text
    assert not ci.awaiting_approval(store.get_ci_run(run["id"]))
    assert "needs approval" not in ci._summary_line(store.get_ci_run(run["id"]))
    assert c.post(f"/api/ci/runs/{run['id']}/approve-breaking").status_code == 200  # idempotent


def test_tagging_a_suggested_column_removes_it_before_reparse(project):
    c, pid, _ = project
    sugg = c.get(f"/api/projects/{pid}/governance/suggestions").json()["suggestions"]
    if not sugg:
        return
    s0 = sugg[0]
    r = c.put(f"/api/projects/{pid}/catalog/node/governance", params={"uid": s0["unique_id"]},
              json={"columns": {s0["column"]: s0["level"]}})
    assert r.status_code == 200, r.text
    after = c.get(f"/api/projects/{pid}/governance/suggestions").json()["suggestions"]
    assert not any(x["unique_id"] == s0["unique_id"] and x["column"] == s0["column"] for x in after)
