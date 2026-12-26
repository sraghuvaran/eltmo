"""Masking that knows which table a column is in and never fails open, and people who are really told."""
from __future__ import annotations

import json

import pytest

from app import access, alerts, contract_checks, governance, people, store
from test_governance import P, _col, _model, manifest, project  # noqa: F401


@pytest.fixture()
def shop(project, monkeypatch):  # noqa: F811
    c, pid, folder = project
    m = manifest()
    name = _col("name", meta={"sensitivity": "pii"})
    m["nodes"][P + "customers"]["columns"]["name"] = name
    m["nodes"][P + "products"] = _model("products", {"name": _col("name")})
    m["nodes"][P + "report"]["columns"] = {"name": _col("name")}
    for uid, n in m["nodes"].items():
        n["schema"], n["alias"] = "main", n["name"]
        n["relation_name"] = f'"db"."main"."{n["name"]}"'
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    monkeypatch.setattr(access, "project_role", lambda *a, **k: "developer")
    return c, store.get_project(pid), folder


def _masked(proj, sql, columns, **kw):
    return governance.apply_mask(proj, {"id": 5}, {"columns": columns, "rows": [["x"] * len(columns)]}, sql, "duckdb", **kw)["masked"]


def test_only_the_tables_a_query_reads_count(shop):
    _, proj, _ = shop
    assert _masked(proj, "select name from customers", ["name"]) == ["name"]
    assert _masked(proj, "select name from main.products", ["name"]) == []
    # built from customers: hidden although nobody tagged it and lineage says nothing
    assert _masked(proj, "select name from report", ["name"]) == ["name"]
    # one of the two tables has it: hidden
    assert _masked(proj, "select p.name from products p join customers c on true", ["name"]) == ["name"]
    # a CTE named like a table does not hide that table
    assert _masked(proj, "with customers as (select * from customers) select name from customers", ["name"]) == ["name"]
    # a table nobody knows: every sensitive name counts
    assert _masked(proj, "select name from elsewhere.people", ["name"]) == ["name"]
    assert _masked(proj, "select name from products union all select name from elsewhere.people", ["name"]) == ["name"]
    assert _masked(proj, None, ["name"], uids={P + "products"}) == []


def test_tagging_a_column_public_ends_what_it_got_from_upstream(shop):
    _, proj, folder = shop
    m = json.loads((folder / "target" / "manifest.json").read_text())
    m["nodes"][P + "report"]["columns"]["name"]["meta"] = {"sensitivity": "public"}
    (folder / "target" / "manifest.json").write_text(json.dumps(m) + " ")
    assert _masked(proj, "select name from report", ["name"]) == []


def test_masking_does_not_fail_open(shop, monkeypatch):
    _, proj, folder = shop
    (folder / "target" / "manifest.json").unlink()
    (folder / "models" / "people.yml").write_text(
        "models:\n  - name: customers\n    columns:\n      - name: nickname\n        meta: {sensitivity: pii}\n")
    # not built: the tags in the files count, and names that look sensitive
    assert _masked(proj, "select nickname as n, phone, id from customers", ["n", "phone", "id"]) == ["n", "phone"]

    def broken(*a, **k):
        raise RuntimeError("no")

    monkeypatch.setattr(governance, "masked_names", broken)
    assert _masked(proj, "select id from customers", ["id"]) == ["id"]


def test_a_test_load_is_masked_by_its_source(shop):
    _, proj, folder = shop
    path = folder / "target" / "manifest.json"
    m = json.loads(path.read_text())
    m["sources"] = {"source.shop.raw.items": {"resource_type": "source", "name": "items", "source_name": "raw", "package_name": "shop",
                                              "columns": {"code": _col("code", meta={"sensitivity": "restricted"})}}}
    path.write_text(json.dumps(m) + "  ")
    load = {"table": "items", "columns": ["code", "name"], "rows": [["a", "b"]]}
    assert governance.mask_load(proj, {"id": 5}, dict(load))["masked"] == ["code"]
    assert governance.mask_load(proj, {"id": 5}, {**load, "table": "new"})["masked"] == ["code", "name"]


# ---- telling people ------------------------------------------------------------------------------------

@pytest.fixture()
def mail(shop, monkeypatch):
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setenv("ELTMO_SMTP_HOST", "mail.example")
    monkeypatch.setattr(alerts, "_email", lambda to, subject, body: sent.append((to[0], subject, body)))
    for name, email in (("ana", "ana@acme.com"), ("bo", None), ("cy", "cy@acme.com"), ("g", "g@gmail.com")):
        store.create_user(username=name, name=name.title(), email=email, role="viewer", provider="local")
    return sent


def test_every_person_has_an_outcome(shop, mail):
    _, proj, _ = shop
    out = people.tell(proj["id"], [{"who": "ana"}, {"who": "bo"}, {"who": "data@acme.com"}, {"who": "x@other.com"},
                                   {"who": "x@gmail.com"}, {"who": "#channel"}, {"who": "ANA@acme.com"}], "Subject", "Body", "https://e/x")
    assert [p["told"] for p in out] == [True, False, True, False, False, False, True]
    assert sorted(m[0] for m in mail) == ["ana@acme.com", "data@acme.com"]  # once each
    assert "no email" in out[1]["reason"] and "outside" in out[3]["reason"] and "outside" in out[4]["reason"]
    governance.save_settings(proj, {"email_people": False})
    assert "turned off" in people.tell(proj["id"], [{"who": "ana"}], "S", "B")[0]["reason"]


def test_a_dbt_group_is_written_to_at_its_own_address(shop, mail):
    _, proj, _ = shop
    node = _model("x", group="fin")
    groups = {"group.shop.fin": {"owner": {"name": "Finance", "email": "fin@acme.com"}}}
    assert governance.owner_email(node, groups) == "fin@acme.com"
    assert people.tell(proj["id"], [{"who": "Finance", "email": "fin@acme.com"}], "S", "B")[0]["told"]
    assert mail[0][0] == "fin@acme.com"


def test_without_a_mail_server_nobody_is_told(shop, monkeypatch):
    _, proj, _ = shop
    monkeypatch.delenv("ELTMO_SMTP_HOST", raising=False)
    assert people.tell(proj["id"], [{"who": "ana"}], "S", "B") == [{"who": "ana", "told": False, "reason": "email is not set up"}]


def test_a_deprecation_says_who_was_reached_and_can_try_again(shop, mail, monkeypatch):
    c, proj, folder = shop
    (folder / "models" / "schema.yml").write_text("version: 2\nmodels:\n  - name: customers\n    description: x\n")
    monkeypatch.setattr(access, "project_role", lambda *a, **k: "admin")
    base = f"/api/projects/{proj['id']}/deprecations"
    res = c.post(base, json={"uid": P + "customers", "remove_after": "2099-01-01"})
    assert res.status_code in (200, 201), res.text
    told = {p["who"]: p for p in res.json()["notified"]}
    assert told["ana"]["told"] and not told["bo"]["told"] and "no email" in told["bo"]["reason"]
    assert [m[0] for m in mail] == ["ana@acme.com"] and "2099-01-01" in mail[0][2]
    with store.connect() as conn:
        conn.execute("UPDATE users SET email = 'bo@acme.com' WHERE username = 'bo'")
    again = {p["who"]: p for p in c.post(f"{base}/{res.json()['id']}/tell").json()["notified"]}
    assert again["ana"]["told"] and again["bo"]["told"] and [m[0] for m in mail] == ["ana@acme.com", "bo@acme.com"]


def test_contract_consumers_are_mailed_without_any_alert_channel(shop, mail):
    _, proj, _ = shop
    for who, contact in (("Finance", "cy@acme.com"), ("Outside", "a@b.org")):
        store.save_consumer(proj["id"], "orders", None, contract_checks.clean_consumer({"consumer": who, "contact": contact}), "ana")
    doc = {"name": "orders", "version": "2.0.0", "status": "active"}
    out = contract_checks.notify_change(proj, doc, {"old_version": "1.0.0", "new_version": "2.0.0", "breaking": ["column x removed"],
                                                    "additive": [], "changes": []}, "ana")
    assert out["channels"] == 0 and {p["consumer"]: p["told"] for p in out["consumers"]} == {"Finance": True, "Outside": False}
    assert mail[0][0] == "cy@acme.com" and "column x removed" in mail[0][2]


def test_reading_data_is_in_the_report_wherever_it_happens(shop, monkeypatch):
    from app import compliance, connections

    c, proj, _ = shop
    monkeypatch.setattr(connections, "query", lambda *a, **k: {"columns": ["name"], "rows": [["x"]]})
    assert c.get(f"/api/projects/{proj['id']}/catalog/preview", params={"uid": P + "customers"}).json()["masked"] == ["name"]
    row = compliance.data_access("2000", "2999")["rows"][0]
    assert row["where"] == "Data preview" and "customers" in row["query"] and row["rows"] == "1" and row["masked"] == "name"
