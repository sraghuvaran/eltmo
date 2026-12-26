"""How governance connects: terms with terms, sensitive columns with what they reach, domains, sources, contracts as a form."""
from __future__ import annotations

import json

import pytest

from app import artifacts, contractform, contracts, domains, glossary, governance, lineage, reach, stewardship, store
from test_governance import P, _col, _model, manifest, project  # noqa: F401

SRC = "source.shop.crm.raw_people"


@pytest.fixture()
def shop(project, monkeypatch):  # noqa: F811
    c, pid, folder = project
    stewardship._cache.clear()  # every test has a project 1 of its own
    m = manifest()
    m["sources"] = {SRC: {"unique_id": SRC, "resource_type": "source", "package_name": "shop", "source_name": "crm", "name": "raw_people",
                          "original_file_path": "models/sources.yml", "columns": {"email": _col("email")}, "meta": {"domain": "People"},
                          "relation_name": '"db"."raw"."raw_people"'}}
    m["nodes"][P + "customers"]["columns"]["email"] = _col("email")
    m["nodes"][P + "customers"]["meta"] = {**(m["nodes"][P + "customers"].get("meta") or {}), "domain": "people", "owner": "ana"}
    m["nodes"][P + "report"]["meta"] = {"domain": "Finance", "owner": "bo"}
    m["metrics"] = {"metric.shop.revenue": {"unique_id": "metric.shop.revenue", "resource_type": "metric", "name": "revenue"}}
    m["semantic_models"] = {"semantic_model.shop.c": {"name": "c", "resource_type": "semantic_model", "depends_on": {"nodes": [P + "customers"]},
                                                      "entities": [{"name": "customer", "type": "primary"}],
                                                      "dimensions": [{"name": "mail", "expr": "email"}]}}
    m.setdefault("parent_map", {}).update({P + "customers": [SRC], P + "report": [P + "customers"]})
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    (folder / "models" / "sources.yml").write_text(
        "sources:\n  - name: crm  # the CRM export\n    tables:\n      - name: raw_people\n        columns:\n          - name: email\n")
    edges = [{"source": SRC, "source_column": "email", "target": P + "customers", "target_column": "email", "transformation": "passthrough"},
             {"source": P + "customers", "source_column": "email", "target": P + "report", "target_column": "has_email", "transformation": "derived"}]
    monkeypatch.setattr(lineage, "column_graph", lambda p: {"edges": edges})
    return c, pid, store.get_project(pid), folder


# ---- terms -----------------------------------------------------------------------------------------------

def _term(c, pid, name, **more):
    r = c.post(f"/api/projects/{pid}/glossary", json={"name": name, "definition": f"What {name} is", **more})
    assert r.status_code == 201, r.text
    return r.json()


def test_terms_belong_together_and_both_sides_say_so(shop):
    c, pid, proj, _ = shop
    rev = _term(c, pid, "Revenue", links=[{"unique_id": "metric.shop.revenue"}])
    net = _term(c, pid, "Net revenue", related=[{"id": rev["id"], "kind": "part_of"}], links=[{"unique_id": P + "customers", "column": "email"}])
    assert [(r["name"], r["how"]) for r in net["related"]] == [("Revenue", "part of")]
    terms = {t["name"]: t for t in c.get(f"/api/projects/{pid}/glossary").json()["terms"]}
    assert [(r["name"], r["how"], r["mine"]) for r in terms["Revenue"]["related"]] == [("Net revenue", "includes", False)]

    # saving the page as it was shown does not store the other side's relation twice, and leaving it out keeps it
    r = c.put(f"/api/glossary/{rev['id']}", json={**terms["Revenue"], "links": rev["links"]})
    assert r.status_code == 200 and store.get_term(rev["id"])["related"] == []
    c.put(f"/api/glossary/{net['id']}", json={"name": "Net revenue", "definition": "x", "links": []})
    assert store.get_term(net["id"])["related"] == [{"id": rev["id"], "kind": "part_of"}]

    circle = c.put(f"/api/glossary/{rev['id']}", json={"name": "Revenue", "definition": "x", "related": [{"id": net["id"], "kind": "part_of"}]})
    assert circle.status_code == 400 and "circle" in circle.json()["detail"]
    assert c.put(f"/api/glossary/{rev['id']}", json={"name": "Revenue", "definition": "x", "related": [{"id": rev["id"]}]}).status_code == 400

    # a deleted term leaves nothing behind that breaks
    c.delete(f"/api/glossary/{rev['id']}")
    assert c.get(f"/api/projects/{pid}/glossary").json()["terms"][0]["related"] == []


def test_relations_survive_the_yaml_file(shop):
    c, pid, proj, _ = shop
    text = ("glossary:\n  - name: Net revenue\n    definition: a\n    related:\n      - {term: Revenue, kind: part_of}\n"
            "  - name: Revenue\n    definition: b\n")
    assert glossary.import_yaml(proj, text, "ana", True) == {"created": 2, "updated": 0}
    out = glossary.export_yaml(pid)
    assert "term: Revenue" in out and "kind: part_of" in out
    assert glossary.import_yaml(proj, out, "ana", True) == {"created": 0, "updated": 2}
    with pytest.raises(glossary.GlossaryError, match="Nothing like it"):
        glossary.import_yaml(proj, "glossary:\n  - {name: New one, definition: a, related: [{term: Nothing like it, kind: part_of}]}\n", "ana", True)
    assert len(store.list_terms(pid)) == 2  # checked before anything was written


def test_explore_gets_the_terms_of_metrics_and_fields(shop):
    c, pid, proj, _ = shop
    _term(c, pid, "Revenue", links=[{"unique_id": "metric.shop.revenue"}])
    _term(c, pid, "Contact", links=[{"unique_id": P + "customers", "column": "email"}])
    found = c.get(f"/api/projects/{pid}/metrics/explore").json()["terms"]
    assert {k: [t["name"] for t in v] for k, v in found.items()} == {"revenue": ["Revenue"], "customer__mail": ["Contact"]}


# ---- sources and where sensitive data goes ------------------------------------------------------------------

def test_a_source_is_tagged_in_its_file(shop):
    c, pid, proj, folder = shop
    r = c.put(f"/api/projects/{pid}/catalog/node/governance?uid={SRC}", json={"owner": "crm-team", "columns": {"email": "pii"}})
    assert r.status_code == 200, r.text
    text = (folder / "models" / "sources.yml").read_text()
    assert "# the CRM export" in text and "sensitivity: pii" in text and "owner: crm-team" in text
    assert not any(s["unique_id"] == SRC for s in governance.suggest(proj)["suggestions"])  # at once, before dbt reads it again
    assert c.put(f"/api/projects/{pid}/catalog/node/governance?uid={SRC}", json={"certification": "certified"}).status_code == 400


def test_a_source_is_tagged_in_the_app_and_masked(shop, monkeypatch):
    c, pid, proj, _ = shop
    assert any(s["unique_id"] == SRC and s["type"] == "source" for s in governance.suggest(proj)["suggestions"])
    monkeypatch.setattr(artifacts, "node_columns", lambda m, cat, uid: [{"name": "email"}, {"name": "Phone"}])
    r = c.put(f"/api/projects/{pid}/metadata/node", json={"uid": SRC, "columns": {"email": "pii", "phone": "restricted"}})
    assert r.status_code == 200, r.text
    cols = artifacts.manifest(proj)["sources"][SRC]["columns"]
    assert governance.column_level(cols["email"]) == "pii" and governance.column_level(cols["Phone"]) == "restricted"  # never documented
    assert governance.masked_names(proj, {SRC}) == {"email", "phone"}
    c.post(f"/api/projects/{pid}/metadata/clear", json={"kind": "column", "key": f"{SRC}::Phone"})
    assert "Phone" not in artifacts.manifest(proj)["sources"][SRC]["columns"]


def test_where_a_sensitive_column_goes(shop, monkeypatch):
    from app import bi, reportlineage, usage

    c, pid, proj, _ = shop
    stewardship.set_node(proj, None, SRC, {}, {"email": "pii"}, None)
    monkeypatch.setattr(reportlineage, "resolved", lambda p, everyone=False: [
        {"title": "Mailing", "url": "/r", "upstream": [{"unique_id": P + "customers", "name": "customers", "columns": ["email"]}], "through": []},
        {"title": "Other", "url": "/o", "upstream": [{"unique_id": P + "customers", "name": "customers", "columns": ["id"]}], "through": []}])
    monkeypatch.setattr(bi, "resolved", lambda p, main=None: [
        {"name": "Board", "url": "https://bi", "upstream": [{"unique_id": P + "report", "name": "report", "columns": [{"name": "has_email"}]}]}])
    monkeypatch.setattr(usage, "totals", lambda p, d: {P + "customers": {"users": {"zed"}}})
    [col] = c.get(f"/api/projects/{pid}/usage/sensitive").json()["columns"]
    assert (col["table"], col["column"], col["level"]) == ("raw_people", "email", "pii")
    assert [(m["name"], m["untagged"]) for m in col["models"]] == [("customers", ["email"]), ("report", [])]  # report only calculates from it
    assert [r["name"] for r in col["reports"]] == ["Mailing"] and [d["name"] for d in col["dashboards"]] == ["Board"]
    assert col["people"] == [{"name": "zed", "sees_values": False}]

    # tagged further down as well: still one way, not two. Tagged public: the way ends there
    stewardship.set_node(proj, None, P + "customers", {}, {"email": "pii"}, None)
    assert len(reach.sensitive(proj, pid)["columns"]) == 1
    stewardship.set_node(proj, None, P + "customers", {}, {"email": "public"}, None)
    [col] = reach.sensitive(proj, pid)["columns"]
    assert col["models"] == [] and col["reports"] == []


# ---- domains ---------------------------------------------------------------------------------------------

def test_domains_connect_through_tables_that_name_none():
    parents = {"c": ["b"], "b": ["a", "x"], "x": ["b"]}
    assert domains._nearest(parents, {"a": "sales", "c": "finance"}, "c") == ["a"]


def test_a_domain_shows_what_is_in_it_and_what_it_feeds(shop):
    c, pid, proj, folder = shop
    _term(c, pid, "Customer", domain="People", owner="ana")
    (folder / "contracts").mkdir()
    (folder / "contracts" / "customers.yaml").write_text(CONTRACT)
    stewardship.set_node(proj, None, SRC, {"steward": "sam"}, None, None)
    rows = {d["name"].lower(): d for d in c.get(f"/api/projects/{pid}/governance/domains").json()}
    assert (rows["people"]["models"], rows["people"]["sources"], rows["people"]["terms"], rows["people"]["contracts"]) == (1, 1, 1, 1)
    d = c.get(f"/api/projects/{pid}/governance/domains/PEOPLE").json()
    assert d["name"] == "People" and [m["name"] for m in d["models"]] == ["customers"]
    assert [x["domain"] for x in d["feeds"]] == ["Finance"] and d["reads"] == []
    assert d["feeds"][0]["through"][0]["to"] == "report"
    assert {p["name"]: (p["owns"], p["looks_after"]) for p in d["people"]}["sam"] == (0, 1)
    assert any(p["name"] == "Customer" and p["text"] == "Not approved yet" for p in d["problems"])
    assert c.get(f"/api/projects/{pid}/governance/domains/finance").json()["reads"][0]["domain"] == "People"
    assert c.get(f"/api/projects/{pid}/governance/domains/nope").status_code == 404
    assert domains.detail(proj, "nope", {}) is None


# ---- a contract as a form ----------------------------------------------------------------------------------

CONTRACT = """\
apiVersion: v3.0.2
kind: DataContract
id: urn:eltmo:shop:customers
name: customers
version: 1.0.0
status: active
domain: People
# who to ask
team:
- username: ana@example.com
  role: owner
- username: bo@example.com
  role: reviewer
description:
  purpose: One row per customer
  authoritativeDefinitions: keep me
schema:
- name: customers
  physicalName: customers
  properties:
  - name: id
    logicalType: integer
    physicalType: bigint
    required: true
    unique: true
  - name: segment
    logicalType: string
    tags: [marketing]
    quality:
    - type: library
      metric: invalidValues
      mustBe: 0
      unit: rows
      arguments:
        validValues: [a, 1]
    - type: sql
      query: select 1
      mustBe: 1
      description: Our own check
  quality:
  - metric: rowCount
    mustBeGreaterThan: 0
slaProperties:
- property: retention
  value: 1
  unit: y
customProperties:
- property: eltmo.target
  value: model.shop.customers
"""


def test_the_form_reads_and_changes_nothing_by_itself():
    form = contractform.read(CONTRACT)
    assert form["owner"] == "ana@example.com" and form["freshness"] is None
    seg = form["tables"][0]["columns"][1]
    assert seg["rules"][0]["valid"] == ["a", "1"] and seg["rules"][1] == {"at": 1, "locked": True, "text": "Our own check"}
    assert contractform.apply(CONTRACT, json.loads(json.dumps(form))) == CONTRACT


def test_the_form_changes_only_what_it_changed():
    form = contractform.read(CONTRACT)
    form.update(owner="cy@example.com", team="growth", freshness={"value": "6", "unit": "h"}, version="1.1.0",
                support=[{"channel": "#data", "url": ""}])
    t = form["tables"][0]
    t["rules"][0]["value"] = "10"
    t["columns"][1]["rules"] = [t["columns"][1]["rules"][0]]  # the locked one left out: kept anyway
    t["columns"][1]["rules"].append({"metric": "nullValues", "operator": "mustBeLessThan", "value": "5", "unit": "percent"})
    t["columns"].append({"name": "country", "type": "string", "required": True})
    out = contractform.apply(CONTRACT, form)
    doc = contracts.parse(out)
    assert not [p for p in contracts.validate(doc) if p["level"] == "error"]
    assert "# who to ask" in out and "authoritativeDefinitions: keep me" in out and "- username: bo@example.com" in out
    assert contracts.owner_of(doc) == "cy@example.com" and contracts.team_of(doc) == "growth" and doc["version"] == "1.1.0"
    assert [s["property"] for s in doc["slaProperties"]] == ["retention", "freshness"] and doc["slaProperties"][1]["value"] == 6
    table = doc["schema"][0]
    assert table["quality"] == [{"metric": "rowCount", "mustBeGreaterThan": 10}]
    seg = table["properties"][1]
    assert seg["tags"] == ["marketing"] and [r.get("metric") for r in seg["quality"]] == ["invalidValues", "nullValues", None]
    assert seg["quality"][0]["arguments"]["validValues"] == ["a", 1]
    assert table["properties"][2] == {"name": "country", "logicalType": "string", "required": True}


def test_the_form_removes_and_refuses():
    form = contractform.read(CONTRACT)
    form.update(owner="", domain="")
    del form["tables"][0]["columns"][0]
    form["tables"][0]["rules"] = []
    doc = contracts.parse(contractform.apply(CONTRACT, form))
    assert "domain" not in doc and [p["name"] for p in doc["schema"][0]["properties"]] == ["segment"] and "quality" not in doc["schema"][0]
    form["tables"][0]["rules"] = [{"metric": "rowCount", "operator": "mustBe", "value": "many"}]
    with pytest.raises(contracts.ContractError, match="not a number"):
        contractform.apply(CONTRACT, form)


def test_the_form_over_the_api(shop):
    c, pid, _, _ = shop
    r = c.post(f"/api/projects/{pid}/contracts/form", json={"yaml": CONTRACT}).json()
    r["form"]["status"] = "draft"
    out = c.post(f"/api/projects/{pid}/contracts/form", json={"yaml": CONTRACT, "form": r["form"]}).json()
    assert out["yaml"] == CONTRACT.replace("status: active", "status: draft") and out["form"]["status"] == "draft"
    assert c.post(f"/api/projects/{pid}/contracts/form", json={"yaml": "a: ["}).status_code == 400
