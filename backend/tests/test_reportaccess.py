"""reports/access.yaml: who may open which report, and that nothing about the others gets out."""
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import reportaccess as ra
from app import reports
from tests.test_reports import fake  # noqa: F401 - the stand-in report server

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"
RULES = """
# who sees what
project:
  grants: {viewers: [$org]}
folders:
  finance:
    inherit: false
    grants: {viewers: [finance-team]}
  finance/board:
    grants: {viewers: [Chair@Example.com]}
pages:
  finance/salaries: {inherit: false, grants: {viewers: [hr]}}
  finance/costs: {grants: {viewers: [ops]}}
"""


@pytest.mark.parametrize("slug, who", [
    ("home", {"$org"}), ("sales/finance", {"$org"}), ("finance", {"$org"}),
    ("finance/revenue", {"finance-team"}), ("Finance/Costs", {"finance-team", "ops"}),
    ("finance/salaries", {"hr"}), ("finance/board/q1", {"finance-team", "chair@example.com"}),
])
def test_audience(slug, who):
    assert ra.audience(ra.parse(RULES), slug) == who


@pytest.mark.parametrize("text, says", [
    ("project: [", "not valid YAML"), ("", "needs a project"), ("pages: {}", "needs a project"),
    ("project: {viewers: [a]}", "needs grants"), ("project: {grants: {viewers: a}}", "needs grants"),
    ("project: {grants: {viewers: [Finance Team]}}", "write the team"),
    ("project: {grants: {viewers: []}}\npage: {}", "page is not known"),
    ("project: {grants: {viewers: []}}\nfolders: {/finance: {grants: {viewers: [a]}}}", "without a slash"),
    ("project: {grants: {viewers: []}}\npages: {Home: {grants: {viewers: [a]}}}", "lower case"),
    ("project: {grants: {viewers: []}}\npages: {home: {grants: {viewers: [$org]}}}", "only be used under project"),
    ("project: {grants: {viewers: []}}\npages: {home: {inherit: 'no', grants: {viewers: [a]}}}", "true or false"),
    ("project: {grants: {viewers: []}}\npages: {home: {inherits: false, grants: {viewers: [a]}}}", "can only have"),
])
def test_mistakes_are_named(text, says):
    with pytest.raises(ra.AccessError, match=says):
        ra.parse(text)


@pytest.fixture()
def shop(tmp_path, monkeypatch, fake):  # noqa: F811
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    from app import auth, main, store

    dest = tmp_path / "shop"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    for page in ("home", "finance/revenue", "finance/salaries"):
        (dest / f"reports/pages/{page}.md").parent.mkdir(parents=True, exist_ok=True)
        (dest / f"reports/pages/{page}.md").write_text(f"Secret of {page}")
    with TestClient(main.app) as c:
        people = {}
        for name, role in (("root", "admin"), ("dev", "developer"), ("ann", "viewer"), ("bob", "viewer"), ("con", "consumer")):
            people[name] = store.create_user(username=name, name=name, role=role, provider="local", email=f"{name}@example.com",
                                             password_hash=auth.hash_password("x" * 12))

        def as_(name):
            c.cookies.set(auth.SESSION_COOKIE, auth.new_session(people[name]["id"]))
            return c
        c.headers["X-Requested-With"] = "eltmo"
        pid = as_("root").post("/api/projects", json={"path": str(dest)}).json()["id"]
        env = c.post(f"/api/projects/{pid}/environments", json={"name": "Production", "kind": "production"}).json()["id"]
        team = c.post("/api/teams", json={"name": "Finance team"}).json()
        store.set_user_teams(people["ann"]["id"], {team["id"]}, {team["id"]})
        yield as_, f"/api/projects/{pid}", dest, env


def listed(client, base, env=None):
    return {p["slug"] for p in client.get(f"{base}/reports", headers={"X-Eltmo-Environment": str(env)} if env else {}).json()["pages"]}


def test_enforced_everywhere(shop):
    as_, base, dest, env = shop
    everything = {"home", "finance/revenue", "finance/salaries"}
    assert listed(as_("bob"), base) == everything  # no file: as before
    (dest / "reports/access.yaml").write_text(RULES.replace("[hr]", "[bob@example.com]"))
    want = {"root": everything, "dev": everything, "ann": {"home", "finance/revenue"}, "bob": {"home", "finance/salaries"}}
    for name, sees in want.items():
        c = as_(name)
        assert listed(c, base) == sees, name
        for page in everything:
            res = c.get(f"{base}/reports/view/0/{page}")
            assert ("Secret of" in res.text) == (page in sees), (name, page)
            text = c.get(f"{base}/files/content", params={"path": f"models/../reports/pages/{page}.md"})
            assert (text.status_code == 200) == (page in sees), (name, page)
            diff = c.get(f"{base}/git/diff", params={"path": f"models/../reports/pages/{page}.md"})
            assert page in sees or diff.status_code == 404, (name, page)
        assert {f["path"] for f in c.get(f"{base}/files").json() if "reports/pages" in f["path"]} == {f"reports/pages/{p}.md" for p in sees}
        assert {f["path"] for f in c.get(f"{base}/ide/tree").json() if f["path"].endswith(".md") and "reports/pages" in f["path"]} == {f"reports/pages/{p}.md" for p in sees}
        found = {r["path"] for r in c.get(f"{base}/ide/search", params={"q": "secret of"}).json()}
        assert found == {f"reports/pages/{p}.md" for p in sees}
    assert listed(as_("con"), base, env) == {"home"}
    # the report server itself does not have the other pages, so it cannot list them
    sites = [{p.relative_to(s.folder / "site/pages").as_posix() for p in (s.folder / "site/pages").rglob("*.md")} for s in reports._sites.values()]
    assert {"home.md", "finance/revenue.md"} in sites and not any((s.folder / "site/access.yaml").exists() for s in reports._sites.values())
    assert as_("ann").get(f"{base}/files/content", params={"path": "reports/access.yaml"}).status_code == 400
    assert as_("dev").get(f"{base}/files/content", params={"path": "reports/access.yaml"}).status_code == 200


def test_git_paths(shop):
    """git takes folders and patterns where it takes a file."""
    as_, base, dest, _ = shop
    from app import store
    (dest / "reports/access.yaml").write_text(RULES)
    ann = next(u for u in store.list_users() if u["username"] == "ann")
    view = ra.View(store.get_project(int(base.split("/")[-1])), ann)
    root = dest.parent  # the project is a folder of the repository
    assert view.sees_in_git(root, "shop/reports/pages/finance/revenue.md") and view.sees_in_git(root, "shop/dbt_project.yml")
    for path in ("shop/reports/pages/finance/salaries.md", "shop/models/../reports/pages/finance/salaries.md", "shop/reports/access.yaml",
                 "shop", ".", "shop/reports/*/finance/*.md", ":(glob)**/salaries.md", "../x"):
        assert not view.sees_in_git(root, path), path


def test_a_mistake_hides_reports_and_says_why(shop):
    as_, base, dest, _ = shop
    (dest / "reports/access.yaml").write_text("project: {grants: {viewers: [Finance Team]}}")
    assert listed(as_("ann"), base) == set()
    seen = as_("dev").get(f"{base}/reports").json()
    assert len(seen["pages"]) == 3 and "write the team 'finance team' as finance-team" in seen["access"]["problem"]
    (dest / "reports/access.yaml").unlink()
    (dest / "reports/access.yml").write_text("project: {grants: {viewers: [finance-team, nobody]}}\npages: {gone: {grants: {viewers: [x@y.z]}}}")
    assert len(listed(as_("ann"), base)) == 3 and listed(as_("bob"), base) == set()
    assert as_("dev").get(f"{base}/reports").json()["access"]["warnings"] == [
        "No team is called nobody.", "No user has the email address x@y.z.", "There is no report gone."]
    (dest / "reports/access.yaml").write_text("project: {grants: {viewers: [$org]}}")
    assert "both" in as_("dev").get(f"{base}/reports").json()["access"]["problem"] and listed(as_("ann"), base) == set()


def test_set_from_the_page(shop):
    as_, base, dest, env = shop
    c = as_("dev")
    assert {"value": "finance-team", "label": "Finance team", "hint": "team, 1 people"} in c.get(f"{base}/reports/access").json()
    put = lambda viewers, page="home", **kw: c.put(f"{base}/reports/access", json={"report": page, "viewers": viewers}, **kw)  # noqa: E731
    assert put(["finance-team"]).status_code == 200
    assert listed(as_("ann"), base) == {"home", "finance/revenue", "finance/salaries"} and "home" not in listed(as_("bob"), base)
    as_("dev")
    path = dest / "reports/access.yaml"
    path.write_text("# keep me\n" + path.read_text())
    assert put(None).status_code == 200 and path.read_text().startswith("# keep me") and "pages" not in path.read_text()
    assert put(["a b"]).status_code == 400 and put(["x"], "../x").status_code == 400
    assert put(["finance-team"], headers={"X-Eltmo-Environment": str(env)}).status_code == 403  # through a pull request
    assert as_("ann").put(f"{base}/reports/access", json={"report": "home", "viewers": None}).status_code == 403
    assert as_("ann").get(f"{base}/reports/access").status_code == 403


def test_an_admin_changes_production_at_once(shop):
    as_, base, dest, env = shop
    prod = {"X-Eltmo-Environment": str(env)}

    def now(name, status=200, **body):
        res = as_(name).put(f"{base}/reports/access/now", json=body, headers=prod)
        assert res.status_code == status, res.text
        return res

    now("dev", 403, kind="page", report="home", viewers=[])
    now("ann", 403, kind="page", report="home", viewers=[])
    assert as_("root").put(f"{base}/reports/access/now", json={"report": "home", "viewers": []}).status_code == 403  # Development: the file
    now("root", 400, kind="page", report="nothing", viewers=[])
    now("root", 400, kind="folder", report="finance", viewers=["$org"])
    (dest / "reports/access.yaml").write_text(RULES)
    assert listed(as_("con"), base, env) == {"home"}
    now("root", kind="folder", report="finance", viewers=["con@example.com"])
    assert listed(as_("con"), base, env) == {"home", "finance/revenue"}
    assert as_("con").get(f"{base}/reports/view/{env}/finance/revenue").text.count("Secret of")
    now("root", kind="project", viewers=["finance-team"])
    assert listed(as_("con"), base, env) == {"finance/revenue"}
    assert "home" in listed(as_("bob"), base), "Development goes by the file alone"
    seen = as_("root").get(f"{base}/reports", headers=prod).json()["access"]
    folder = next(r for r in seen["rules"] if r["path"] == "finance")
    assert folder["set_here"] and folder["by"] == "root" and folder["in_git"] == {"inherit": False, "viewers": ["finance-team"]}
    assert seen["can_set"] and seen["why"]["finance/revenue"] == [{"kind": "folder", "path": "finance"}]
    assert not as_("dev").get(f"{base}/reports", headers=prod).json()["access"]["can_set"]
    assert any("who sees folder finance in Production: con@example.com" in (a["detail"] or "") for a in as_("root").get("/api/audit").json())
    # a report that moves in Development keeps what the admin set when the move reaches Production
    now("root", kind="page", report="home", viewers=["bob@example.com"])
    now("root", kind="page", report="home", viewers=None)
    now("root", kind="project", viewers=None)
    now("root", kind="folder", report="finance", viewers=None)
    assert listed(as_("con"), base, env) == {"home"}


def test_what_another_person_sees(shop):
    as_, base, dest, env = shop
    (dest / "reports/access.yaml").write_text(RULES)

    def seen(who, name="dev"):
        return as_(name).get(f"{base}/reports/access/as", params={"who": who}, headers={"X-Eltmo-Environment": str(env)})

    assert seen("ann@example.com").json()["reports"] == ["home", "finance/revenue"]
    assert seen("finance-team").json()["reports"] == ["home", "finance/revenue"]
    assert seen("con@example.com").json()["reports"] == ["home"]
    assert len(seen("root@example.com").json()["reports"]) == 3
    assert seen("nobody@example.com").status_code == 400
    assert seen("ann@example.com", "ann").status_code == 403


def test_favourites_are_personal(shop):
    as_, base, dest, env = shop
    prod = {"X-Eltmo-Environment": str(env)}
    assert as_("con").put(f"{base}/reports/stars", json={"report": "home", "on": True}, headers=prod).status_code == 200
    assert as_("con").get(f"{base}/reports", headers=prod).json()["stars"] == ["home"]
    assert as_("ann").get(f"{base}/reports").json()["stars"] == []
    (dest / "reports/access.yaml").write_text(RULES)
    assert as_("con").put(f"{base}/reports/stars", json={"report": "finance/salaries", "on": True}, headers=prod).status_code == 400
    as_("con").put(f"{base}/reports/stars", json={"report": "home", "on": False}, headers=prod)
    assert as_("con").get(f"{base}/reports", headers=prod).json()["stars"] == []


def test_folders(shop):
    as_, base, dest, env = shop
    pages = dest / "reports/pages"
    (dest / "reports/access.yaml").write_text(RULES)
    (pages / "home.md").write_text('---\ntitle: Start\n---\n# Start\n[pay](/finance/salaries) [x](/finance/salaries-old)\n{% link_button url="/finance/revenue?a=1" /%}')
    prod = {"X-Eltmo-Environment": str(env)}
    dev = as_("dev")

    def do(status=200, **op):
        res = as_("dev").post(f"{base}/reports/organize", json=op)
        assert res.status_code == status, res.text
        return res.json()

    assert as_("ann").post(f"{base}/reports/organize", json={"action": "new_folder", "title": "X"}).status_code == 403
    assert as_("dev").post(f"{base}/reports/organize", json={"action": "new_folder", "title": "X"}, headers=prod).status_code == 403
    assert do(action="new_folder", title="People & pay") == {"folder": "people-pay"}
    do(400, action="new_folder", title="People pay")
    do(400, action="new_folder", title="!!")
    assert do(action="new_folder", title="Board", parent="people-pay") == {"folder": "people-pay/board"}
    as_("root").put(f"{base}/reports/access/now", json={"kind": "page", "report": "finance/salaries", "viewers": ["bob@example.com"]}, headers=prod)
    assert do(action="move", report="finance/salaries", to="people-pay") == {"report": "people-pay/salaries"}
    text = (pages / "home.md").read_text()
    assert "(/people-pay/salaries)" in text and "/finance/salaries-old" in text
    rules = ra.parse((dest / "reports/access.yaml").read_text())
    assert "people-pay/salaries" in rules["pages"] and "finance/salaries" not in rules["pages"]
    assert "# who sees what" in (dest / "reports/access.yaml").read_text()
    from app import store
    assert {r["path"] for r in store.report_access(env)} == {"finance/salaries", "people-pay/salaries"}
    do(400, action="move", folder="people-pay", to="people-pay/board")
    do(400, action="move", report="home", to="finance")
    do(400, action="move", report="gone", to="finance")
    # a whole folder, with its names, rules and links
    assert do(action="move", folder="finance", to="people-pay") == {"folder": "people-pay/finance"}
    assert (pages / "people-pay/finance/revenue.md").exists() and not (pages / "finance").exists()
    assert "people-pay/finance/board" in ra.parse((dest / "reports/access.yaml").read_text())["folders"]
    assert '"/people-pay/finance/revenue?a=1"' in (pages / "home.md").read_text()
    do(action="rename", folder="people-pay/finance", title="Money")
    do(action="rename", report="home", title='The "start"')
    assert '# The "start"' in (pages / "home.md").read_text()
    seen = dev.get(f"{base}/reports").json()
    assert {f["path"]: f["title"] for f in seen["folders"]} == {"people-pay": "People & pay", "people-pay/board": "Board", "people-pay/finance": "Money"}
    assert next(p for p in seen["pages"] if p["slug"] == "home")["title"] == 'The "start"'
    # order
    do(action="move", report="people-pay/finance/revenue", to="people-pay")
    do(action="order", parent="people-pay", reports=["people-pay/salaries", "people-pay/revenue"], folders=["people-pay/finance", "people-pay/board"])
    seen = as_("dev").get(f"{base}/reports").json()
    assert [p["slug"] for p in seen["pages"]] == ["home", "people-pay/salaries", "people-pay/revenue"]
    assert [f["path"] for f in seen["folders"] if "/" in f["path"]] == ["people-pay/finance", "people-pay/board"]  # kept when it became empty
    # people who may not see a report do not learn the folder's name either
    assert [f["path"] for f in as_("con").get(f"{base}/reports", headers=prod).json()["folders"]] == ["people-pay"]
    # delete
    do(400, action="delete", folder="people-pay")
    do(action="delete", folder="people-pay/board")
    do(action="delete", report="people-pay/salaries")
    assert "people-pay/salaries" not in ra.parse((dest / "reports/access.yaml").read_text())["pages"]
    assert not (pages / "people-pay/salaries.md").exists()
    made = as_("dev").post(f"{base}/reports", json={"title": "Costs", "folder": "people-pay"})
    assert made.json()["slug"] == "people-pay/costs"
    assert as_("dev").post(f"{base}/reports", json={"title": "Costs", "folder": "../../models"}).status_code == 400
