"""The to-do list: whose an item is, bulk changes, waved-away suggestions, review dates, reminders and progress."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from app import access, alerts, governance, reviews, stewardship, store, todo
from test_governance import P, _col, _model, manifest, project  # noqa: F401


@pytest.fixture()
def shop(project, monkeypatch):  # noqa: F811
    c, pid, folder = project
    stewardship._cache.clear()  # every test has a project 1 of its own
    m = manifest()
    m["nodes"][P + "people"] = _model("people", {"phone": _col("phone"), "zip": _col("zip")}, meta={"owner": "ana@example.com", "team": "crm", "domain": "sales"})
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    return c, pid, store.get_project(pid)


def _user(name, **kw):
    return store.create_user(username=name, email=f"{name}@example.com", password_hash="x", role="viewer", **kw)


def _list(c, pid):
    return c.get(f"/api/projects/{pid}/todo").json()


def _ago(days):
    return (date.today() - timedelta(days=days)).isoformat() + "T00:00:00+00:00"


def _mark(pid, kind, key, days):
    store.set_mark(pid, kind, key, "ana")
    with store.connect() as conn:
        conn.execute("UPDATE governance_marks SET at = ? WHERE kind = ? AND key = ?", (_ago(days), kind, key))


def test_whose_an_item_is(shop, monkeypatch):
    c, pid, proj = shop
    items = {i["id"]: i for i in todo.items(proj)}
    phone = items[f"suggestion:{P}people"]
    assert phone["columns"] == {"phone": "pii", "zip": "pii"} and phone["owner"] == "ana@example.com"
    lost = next(i for i in items.values() if i["name"] == "orders" and i["kind"] == "ownership")
    assert lost["text"] == "No owner, team or domain"
    assert todo.nobodys(lost) and not todo.nobodys(phone)

    ana, zed, sam = _user("ana"), _user("zed"), _user("sam")
    monkeypatch.setattr(access, "project_role", lambda u, *a, **k: {"sam": "steward", "boss": "admin"}.get((u or {}).get("username"), "viewer"))
    assert todo.Me(proj, ana).has(phone) and not todo.Me(proj, zed).has(phone)
    # by team, and by the domain a steward was given
    store.update_team(store.create_team("crm", None)["id"], "crm", None, [zed["id"]])
    assert todo.Me(proj, zed).has(phone)
    assert not todo.Me(proj, sam).has(phone)
    stewardship.save_assignments(pid, {"sam": {"domains": ["Sales"], "teams": []}})
    assert todo.Me(proj, sam).has(phone)
    # approving is a steward's work, in their own domains
    term = todo._item("term", "1", "x", "Waits", ("term", "1"), {"domain": "finance"}, for_role="steward")
    assert not todo.Me(proj, sam).has(term) and not todo.Me(proj, ana).has(term) and todo.Me(proj, {"username": "boss"}).has(term)


def test_waving_a_suggestion_away(shop):
    c, pid, proj = shop
    url = f"/api/projects/{pid}/todo/not-sensitive"
    assert c.post(url, json={"columns": [{"unique_id": P + "people", "column": "zip"}]}).status_code == 200
    s = c.get(f"/api/projects/{pid}/governance/suggestions").json()
    assert [x["column"] for x in s["suggestions"] if x["model"] == "people"] == ["phone"]
    assert [x["column"] for x in s["dismissed"]] == ["zip"]
    c.post(url, json={"columns": [{"unique_id": P + "people", "column": "zip"}], "dismissed": False})
    assert len([x for x in governance.suggest(proj)["suggestions"] if x["model"] == "people"]) == 2
    assert c.post(url, json={"columns": [{"unique_id": "model.shop.nope", "column": "zip"}]}).status_code == 400


def test_many_at_once_in_the_app_and_in_the_files(shop):
    c, pid, proj = shop
    items = [{"uid": P + "orders"}, {"uid": P + "people", "columns": {"phone": "pii"}}, {"uid": "model.shop.gone"}]
    r = c.post(f"/api/projects/{pid}/metadata/bulk", json={"items": items, "team": "ops"}).json()
    assert r["done"] == [P + "orders", P + "people"] and [f["name"] for f in r["failed"]] == ["gone"]
    rows = {m["name"]: m for m in governance.overview(proj)["models"]}
    assert rows["orders"]["team"] == rows["people"]["team"] == "ops" and rows["people"]["sensitive_columns"][0]["column"] == "phone"

    r = c.post(f"/api/projects/{pid}/catalog/node/governance/bulk", json={"items": items[:2], "owner": "bo", "steward": "sam"}).json()
    assert len(r["done"]) == 2 and r["files"] == ["models/schema.yml"] and not r["failed"]
    text = open(f"{proj['path']}/models/schema.yml").read()
    assert text.count("owner: bo") == 2 and text.count("steward: sam") == 2 and "# keep this comment" in text

    # one that is not ready is refused with the reason, the others go through
    r = c.post(f"/api/projects/{pid}/metadata/bulk", json={"items": [{"uid": P + "customers"}, {"uid": P + "orders"}], "certification": "certified"}).json()
    assert r["done"] == [P + "customers"] and "no description" in r["failed"][0]["error"]
    assert set(reviews.marks(pid, "node")) == {P + "customers"}


def test_a_certified_model_is_looked_at_again(shop):
    c, pid, proj = shop
    due = lambda: [i for i in _list(c, pid)["items"] if i["kind"] == "review"]  # noqa: E731
    assert due() == []  # the clock starts when the app first sees it: an upgrade makes nothing overdue
    reviews.start_clocks(pid, [proj])
    assert due() == [] and reviews.marks(pid, "node")[P + "customers"]["by_user"] is None
    _mark(pid, "review:node", P + "customers", 170)
    [item] = due()
    assert item["level"] == "warn" and item["due"] == (date.today() + timedelta(days=10)).isoformat()
    _mark(pid, "review:node", P + "customers", 200)
    [item] = due()
    assert item["level"] == "bad" and item["review"] == {"what": "node", "key": P + "customers"}
    assert next(m for m in governance.overview(proj)["models"] if m["name"] == "customers")["review"]["overdue"]
    assert c.post(f"/api/projects/{pid}/todo/review", json=item["review"] | {"keys": [item["review"]["key"]]}).status_code == 200
    assert due() == []
    assert c.post(f"/api/projects/{pid}/todo/review", json={"what": "node", "keys": [P + "orders"]}).status_code == 400
    # turned off, and no longer certified
    _mark(pid, "review:node", P + "customers", 200)
    c.put(f"/api/projects/{pid}/governance/settings", json={"review_days": 0})
    assert due() == []
    stewardship.set_node(proj, None, P + "customers", {"certification": "draft"}, None, None)
    reviews.start_clocks(pid, [proj])
    assert reviews.marks(pid, "node") == {}


def test_who_has_access_is_looked_at_again(shop):
    c, pid, proj = shop
    ana = _user("ana")
    with store.connect() as conn:
        conn.execute("UPDATE users SET created_at = ? WHERE id = ?", (_ago(400), ana["id"]))
    who = {p["username"]: p for p in c.get(f"/api/projects/{pid}/access/review").json()}
    if "ana" not in who:
        store.create_grant(pid, None, "user", ana["id"], "viewer", None)
        who = {p["username"]: p for p in c.get(f"/api/projects/{pid}/access/review").json()}
    assert who["ana"]["overdue"]
    assert any(i["kind"] == "access" for i in _list(c, pid)["items"])
    assert c.post(f"/api/projects/{pid}/todo/review", json={"what": "user", "keys": ["ana"]}).status_code == 200
    assert not any(i["kind"] == "access" for i in _list(c, pid)["items"])


def test_the_reminder_goes_to_each_with_their_own_list(shop, monkeypatch):
    c, pid, proj = shop
    _user("ana"), _user("zed")
    monkeypatch.setattr(access, "project_role", lambda *a, **k: "viewer")
    monkeypatch.setenv("ELTMO_SMTP_HOST", "mail")
    sent = []
    monkeypatch.setattr(alerts, "_email", lambda to, subject, text: sent.append((to, subject, text)))
    out = todo.remind(proj, proj)
    assert [p["who"] for p in out] == ["ana"] and out[0]["told"]
    [(to, subject, text)] = sent
    assert to == ["ana@example.com"] and "to do" in subject and "people: May hold sensitive data (phone, zip)" in text and "orders" not in text


def test_the_daily_round(shop, monkeypatch):
    c, pid, proj = shop
    calls = []
    monkeypatch.setattr(todo, "remind", lambda p, v: calls.append(p["id"]))
    today = date.today().isoformat()
    todo.daily(proj, today)
    todo.daily(proj, today)
    page = _list(c, pid)
    [day] = page["progress"]
    assert day["day"] == today and day["models"] == 5 and day["owned"] == 4 and day["certified"] == 1 and day["todo"] == len(page["items"])
    assert calls == []  # reminders are off until an admin turns them on
    c.put(f"/api/projects/{pid}/governance/settings", json={"remind_weekly": True})
    todo.daily(proj, today)
    store.set_setting(f"governance_reminded:{pid}", today)
    todo.daily(proj, today)
    assert calls == [pid]
