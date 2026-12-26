"""Rolling a release back, keeping it from coming back, and the notes a team writes for a sprint."""
from __future__ import annotations

import pytest
from test_deploys import client, fake_runs  # noqa: F401
from test_enterprise import H, _close_clients, _login, _setup, repo, sh  # noqa: F401

DAY = "2026-12-10"


def _write(repo, branch, files, message):
    """Commit files (None deletes) straight onto a branch, as a squash merge on GitHub would, and push."""
    from app import git_ops

    sh("git", "checkout", "-q", branch, cwd=repo)
    for rel, text in files.items():
        path = repo / "analytics" / rel
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-q", "-m", message, cwd=repo)
    sh("git", "push", "-q", "origin", branch, cwd=repo)
    sh("git", "checkout", "-q", "main", cwd=repo)
    git_ops.invalidate_fetches()


def _merge(repo, head, base, message, squash=True):
    from app import git_ops

    sh("git", "fetch", "-q", "origin", cwd=repo)
    sh("git", "checkout", "-q", "-B", base, f"origin/{base}", cwd=repo)
    if squash:
        sh("git", "merge", "-q", "--squash", f"origin/{head}", cwd=repo)
        sh("git", "commit", "-q", "-m", message, cwd=repo)
    else:
        sh("git", "merge", "-q", "--no-ff", "-m", message, f"origin/{head}", cwd=repo)
    sh("git", "push", "-q", "origin", base, cwd=repo)
    sh("git", "checkout", "-q", "main", cwd=repo)
    git_ops.invalidate_fetches()


def _at(repo, branch, rel):
    import subprocess

    sh("git", "fetch", "-q", "origin", cwd=repo)
    res = subprocess.run(["git", "show", f"origin/{branch}:analytics/{rel}"], cwd=repo, capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else None


@pytest.fixture()
def setup(client, repo, fake_runs, monkeypatch):  # noqa: F811
    from app import deploys, git_ops, github_flow

    _write(repo, "main", {"models/orders.sql": "select 1 as id\n", "models/log.sql": "{{ config(materialized='incremental') }}\nselect 1 as id\n"}, "base")
    for branch in ("stage", "prod"):
        sh("git", "branch", branch, cwd=repo)
        sh("git", "push", "-q", "origin", branch, cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    envs = {}
    for name, kind, branch in (("Staging", "staging", "stage"), ("Production", "production", "prod")):
        envs[name] = client.post(f"{base}/environments", headers=H, json={"name": name, "kind": kind, "branch": branch}).json()
    pulls = []

    def create_pr(project, title, body, base, head=None, **kw):
        pulls.append({"number": 100 + len(pulls), "title": title, "body": body, "base": base, "head": head, "url": f"https://x/{100 + len(pulls)}"})
        return {**pulls[-1], "created": True}

    monkeypatch.setattr(github_flow, "create_pr", create_pr)
    monkeypatch.setattr(github_flow, "repo_of", lambda p: ("o", "r"))
    monkeypatch.setattr(github_flow, "list_prs", lambda p, state="open", page=1: {"pulls": [x for x in pulls if not x.get("closed")]})
    monkeypatch.setattr(git_ops, "has_git_access", lambda r: True)

    def look():
        client.portal.call(deploys.check_all, True)

    look()

    def releases(env="Production"):
        return client.get(f"{base}/releases", params={"environment_id": envs[env]["id"]}).json()

    class S:
        pass

    s = S()
    s.client, s.repo, s.base, s.envs, s.pulls, s.look, s.releases, s.pid = client, repo, base, envs, pulls, look, releases, pid
    return s


def _ship(s, files, message):
    """The same change to Staging and then, squashed, to Production."""
    _write(s.repo, "stage", files, message)
    _write(s.repo, "prod", files, message)
    s.look()


def _roll_back(s, rel, **body):
    return s.client.post(f"{s.base}/releases/{rel['id']}/rollback", headers=H, json=body)


def test_roll_back_opens_pull_requests_and_says_what_stays(setup):
    s = setup
    _ship(s, {"models/orders.sql": "select 2 as id\n", "models/extra.sql": "select 3 as id\n",
              "models/log.sql": "{{ config(materialized='incremental') }}\nselect 2 as id\n"}, "Change orders (#1)")
    rel = s.releases()[0]
    plan = s.client.get(f"{s.base}/releases/{rel['id']}/rollback").json()
    assert plan["only"]["ok"] and plan["only"]["paths"] == 3 and plan["since"] is None and plan["later"] == []
    assert plan["below"] == [{"id": s.envs["Staging"]["id"], "name": "Staging", "state": "there", "conflicts": []}]
    notes = " ".join(plan["only"]["notes"])
    assert "orders: today's rows stay" in notes and "log: incremental" in notes and "extra: no longer built" in notes

    out = _roll_back(s, rel, reason="Totals were wrong")
    assert out.status_code == 201, out.text
    prod, stage = s.pulls
    assert (prod["base"], stage["base"]) == ("prod", "stage") and prod["head"].startswith("rollback/prod-release-")
    assert "code back, not the data" in prod["body"] and "Totals were wrong" in prod["body"] and "Change orders" in prod["body"]
    # nothing moved yet, and a second one is refused while the first is open
    assert _at(s.repo, "prod", "models/orders.sql") == "select 2 as id\n"
    assert _at(s.repo, prod["head"], "models/orders.sql") == "select 1 as id\n" and _at(s.repo, prod["head"], "models/extra.sql") is None
    assert s.releases()[0]["rollback"]["state"] == "open"
    assert "already rolls this release back" in _roll_back(s, rel).json()["detail"]

    _merge(s.repo, prod["head"], "prod", f"{prod['title']} (#100)")
    s.look()
    rels = s.releases()
    assert rels[1]["rollback"]["state"] == "done" and "## Rolled back" in rels[0]["notes"]
    prod["closed"] = True
    assert "no longer has this change" in _roll_back(s, rel).json()["detail"]

    # rolling the rollback back brings the change in again
    again = _roll_back(s, rels[0], below=False)
    assert again.status_code == 201, again.text
    _merge(s.repo, s.pulls[-1]["head"], "prod", "Roll back the roll back")
    s.look()
    assert _at(s.repo, "prod", "models/extra.sql") == "select 3 as id\n"
    assert next(r for r in s.releases() if r["id"] == rel["id"])["rollback"]["state"] == "returned"


def test_a_new_model_like_the_removed_one_is_no_rename(setup):
    s = setup
    _ship(s, {"models/one.sql": "select 1 as id\n"}, "Add one (#1)")
    rel = s.releases()[0]
    _write(s.repo, "stage", {"models/two.sql": "select 1 as id\n"}, "Add two (#2)")
    assert _roll_back(s, rel, below=False).status_code == 201
    _merge(s.repo, s.pulls[0]["head"], "prod", "Roll back (#100)")
    _write(s.repo, "prod", {"models/two.sql": "select 1 as id\n"}, "Add two (#3)")
    s.look()
    assert next(r for r in s.releases() if r["id"] == rel["id"])["rollback"]["state"] == "done"
    res = s.client.post(f"{s.base}/git/promote", headers=H, json={"from_env": s.envs["Staging"]["id"], "to_env": s.envs["Production"]["id"]})
    assert res.status_code == 409 and "one.sql" in res.json()["detail"]


def test_later_changes_in_the_way_offer_everything_since(setup):
    s = setup
    _ship(s, {"models/orders.sql": "select 2 as id\n"}, "Two (#1)")
    _ship(s, {"models/other.sql": "select 1 as id\n"}, "Unrelated (#2)")
    _ship(s, {"models/orders.sql": "select 3 as id\n"}, "Three (#3)")
    _, _, first = s.releases()
    plan = s.client.get(f"{s.base}/releases/{first['id']}/rollback").json()
    assert not plan["only"]["ok"] and plan["only"]["conflicts"] == ["analytics/models/orders.sql"]
    assert len(plan["only"]["in_the_way"]) == 1 and len(plan["later"]) == 2 and plan["since"]["ok"]
    assert "Later changes touch the same lines" in _roll_back(s, first).json()["detail"]
    assert _roll_back(s, first, scope="since").status_code == 201
    head = s.pulls[0]["head"]
    assert _at(s.repo, head, "models/orders.sql") == "select 1 as id\n" and _at(s.repo, head, "models/other.sql") is None
    # the one in the middle can go on its own, and leaves the later change alone
    middle = s.releases()[1]
    s.pulls[0]["closed"] = True
    assert _roll_back(s, middle).status_code == 201
    assert _at(s.repo, s.pulls[2]["head"], "models/orders.sql") == "select 3 as id\n"


@pytest.mark.parametrize("squash", [True, False])
def test_a_rolled_back_change_does_not_return_by_accident(setup, squash):
    from app import github_flow, rollbacks, store

    s = setup
    _write(s.repo, "stage", {"models/orders.sql": "select 2 as id\n"}, "Two (#1)")
    _merge(s.repo, "stage", "prod", "Promote Staging to Production (#2)", squash)
    s.look()
    rel = s.releases()[0]
    assert _roll_back(s, rel, below=False).status_code == 201
    _merge(s.repo, s.pulls[0]["head"], "prod", s.pulls[0]["title"], squash)
    s.look()
    # an unrelated change goes to Staging; promoting it would take the undone one along
    _write(s.repo, "stage", {"models/new.sql": "select 1 as id\n"}, "New (#3)")
    s.look()
    project = store.get_project(s.pid)
    stage, prod = (store.get_environment(s.envs[n]["id"]) for n in ("Staging", "Production"))
    res = s.client.post(f"{s.base}/git/promote", headers=H, json={"from_env": stage["id"], "to_env": prod["id"]})
    assert res.status_code == 409 and "bring back what was rolled back from Production" in res.json()["detail"] and "orders.sql" in res.json()["detail"]
    lane = next(ln for ln in s.client.get(f"{s.base}/deploy").json()["lanes"] if ln["name"] == "Production")
    assert [r["release_id"] for r in lane["rolled_back"]] == [rel["id"]]
    # merging Staging's branch by its pull request: the squash would return it, a real merge keeps the rollback
    if squash:
        with pytest.raises(rollbacks.BringsBack):
            rollbacks.check_merge(project, prod, 9, "stage", allow=False)
    else:
        rollbacks.check_merge(project, prod, 9, "stage", allow=False)
    # once it is undone in Staging too, promoting is open again
    _write(s.repo, "stage", {"models/orders.sql": "select 1 as id\n"}, "Undo in Staging (#4)")
    assert rollbacks.check_promotion(project, stage, prod, allow=False) == set()
    # a fix on top of it in Staging: asks, and goes along once the person says so
    _write(s.repo, "stage", {"models/orders.sql": "select 2 as id, 'fixed' as note\n"}, "Fixed (#5)")
    with pytest.raises(rollbacks.BringsBack):
        rollbacks.check_promotion(project, stage, prod, allow=False)
    assert rollbacks.check_promotion(project, stage, prod, allow=True) == {"analytics/models/orders.sql"}
    _write(s.repo, "prod", {"models/orders.sql": "select 2 as id, 'fixed' as note\n", "models/new.sql": "select 1 as id\n"}, "Promote again (#6)")
    s.look()
    assert next(r for r in s.releases() if r["id"] == rel["id"])["rollback"]["state"] == "returned"
    assert github_flow.rollbacks.check_promotion(project, stage, prod, allow=False) == set()


def test_only_developers_roll_back_and_write(setup):
    from app import main

    s = setup
    _ship(s, {"models/orders.sql": "select 2 as id\n"}, "Two (#1)")
    rel = s.releases()[0]
    prod = s.envs["Production"]["id"]
    viewer = _login(main.app, "val", "password-123")
    assert viewer.get(f"{s.base}/releases/sprints").status_code == 200
    assert viewer.post(f"{s.base}/releases/{rel['id']}/rollback", headers=H, json={}).status_code == 403
    form = {"name": "S", "environment_id": prod, "starts_on": DAY, "ends_on": DAY}
    assert viewer.post(f"{s.base}/releases/sprints", headers=H, json=form).status_code == 403
    dev = _login(main.app, "dev", "password-123")
    # also while looking at Production, which is read-only for code
    assert dev.post(f"{s.base}/releases/sprints", headers={**H, "X-Eltmo-Environment": str(prod)}, json=form).status_code == 201


def _date(s, days):
    """Put each Production release, oldest first, on a day of its own."""
    from app import store

    rels = s.releases()
    with store.connect() as conn:
        for rel, day in zip(reversed(rels), days, strict=True):
            conn.execute("UPDATE releases SET released_at = ? WHERE id = ?", (f"{day}T23:30:00+00:00", rel["id"]))


def test_a_sprint_joins_its_releases(setup, monkeypatch):
    from app import alerts, store

    s = setup
    metric = "metrics:\n  - name: revenue\n    label: Revenue\n    description: Money in.\n    type: simple\n    type_params: {measure: %s}\n"
    _ship(s, {"models/metrics.yml": metric % "amount"}, "Before the sprint (#1)")
    _ship(s, {"models/customers_daily.sql": "select 1 as id\n",
              "models/customers_daily.yml": "models:\n  - name: customers_daily\n    description: One row per customer and day. More text.\n"}, "Add daily customers (#2)")
    _ship(s, {"models/metrics.yml": metric % "net_amount"}, "Fix revenue (#3)")
    _ship(s, {"models/old.yml": "models:\n  - name: orders\n    deprecation_date: 2027-02-01\n    meta: {replaced_by: orders_v2}\n"}, "Retire orders (#4)")
    _date(s, ["2026-12-01", "2026-12-07", "2026-12-10", "2026-12-14"])
    prod = s.envs["Production"]["id"]
    form = {"name": " Sprint 14 ", "environment_id": prod, "starts_on": "2026-12-07", "ends_on": "2026-12-14"}
    found = s.client.get(f"{s.base}/releases/sprints/changes", params={k: v for k, v in form.items() if k != "name"}).json()
    assert [c["key"] for c in found["changes"]] == ["pr2", "pr3", "pr4"] and found["releases"] == 3

    sprint = s.client.post(f"{s.base}/releases/sprints", headers=H, json=form).json()
    text = sprint["notes"]
    assert sprint["name"] == "Sprint 14" and "3 changes reached Production from 7 Dec 2026 to 14 Dec 2026." in text
    assert "- **customers_daily**: One row per customer and day.\n" in text and "Before the sprint" not in text
    assert "## Metrics that are calculated differently\n\n- **Revenue**: Money in." in text
    assert "- **orders** is deprecated and will be removed on 2027-02-01. Use orders_v2 instead." in text

    # leaving a change out also drops the model only it touched
    url = f"{s.base}/releases/sprints/{sprint['id']}"
    less = s.client.put(url, headers=H, json={"rewrite": True, "leave_out": ["pr2"]}).json()
    assert "customers_daily" not in less["notes"] and "Revenue" in less["notes"] and "2 changes" in less["notes"] and less["data"]["left_out"] == ["pr2"]

    # edited wording stays; it says what is missing
    edited = s.client.put(url, headers=H, json={"notes": "Our **words**\n\n## New\n\n- Things"}).json()
    assert edited["edited"] and edited["edited_by"] == "ada" and edited["missing"] == 0
    today = store.now()[:10]
    s.client.put(url, headers=H, json={"rewrite": True, "ends_on": today})
    s.client.put(url, headers=H, json={"notes": "Our **words**\n\n## New\n\n- Things"})
    live = s.client.post(f"{s.base}/releases/sprints", headers=H, json={**form, "name": "Now", "ends_on": today}).json()
    _ship(s, {"models/late.sql": "select 1 as id\n"}, "Add late (#5)")
    rows = {r["name"]: r for r in s.client.get(f"{s.base}/releases/sprints").json()}
    assert "Add late" in rows["Now"]["notes"] and rows["Now"]["missing"] == 0
    assert rows["Sprint 14"]["notes"].startswith("Our **words**") and rows["Sprint 14"]["missing"] == 1

    # still in Staging
    _write(s.repo, "stage", {"models/soon.sql": "select 1 as id\n"}, "Add soon (#6)")
    waiting = s.client.get(f"{s.base}/releases/waiting", params={"environment_id": prod}).json()
    assert waiting == {"environment": "Staging", "changes": [{"title": "Add soon", "pr": 6, "author": "t"}]}
    assert s.client.get(f"{s.base}/releases/waiting", params={"environment_id": s.envs["Staging"]["id"]}).json()["environment"] is None

    # what is rolled back within the sprint is not announced as new
    late = s.releases()[0]
    assert _roll_back(s, late, below=False).status_code == 201
    _merge(s.repo, s.pulls[-1]["head"], "prod", f"{s.pulls[-1]['title']} (#{s.pulls[-1]['number']})")
    s.look()
    now = next(r for r in s.client.get(f"{s.base}/releases/sprints").json() if r["name"] == "Now")["notes"]
    assert "## Rolled back\n\n- Add late (#5)\n" in now and now.count("oll back") == 0 and "**late**" not in now

    # shared as news, in Slack's own markup, never to a pager
    sent = []
    monkeypatch.setattr(alerts, "_http", lambda url, body, headers=None: sent.append(body) or 200)
    slack = store.save_channel(s.pid, None, "news", "slack", {"webhook_url": "x"})["id"]
    pager = store.save_channel(s.pid, None, "pager", "pagerduty", {"routing_key": "x"})["id"]
    assert s.client.post(f"{url}/share", headers=H, json={"channel_ids": [pager]}).status_code == 400
    out = s.client.post(f"{url}/share", headers=H, json={"channel_ids": [slack, pager]}).json()
    assert out["results"] == [{"channel": "news", "ok": True, "error": None}] and len(sent) == 1
    assert sent[0]["blocks"][1]["text"]["text"] == "Our *words*\n\n*New*\n\n• Things" and "Alert" not in sent[0]["text"]
    md = s.client.get(f"{url}/notes.md")
    assert "sprint-14.md" in md.headers["content-disposition"] and "Sprint 14" in md.text

    for bad in ({"ends_on": "2026-12-01"}, {"starts_on": "soon"}, {"name": " "}):
        assert s.client.post(f"{s.base}/releases/sprints", headers=H, json={**form, **bad}).status_code == 400
    assert s.client.delete(f"{s.base}/releases/sprints/{live['id']}", headers=H).status_code == 204
    assert len(s.client.get(f"{s.base}/releases/sprints").json()) == 1


def test_a_merged_promotion_lists_what_it_carried(setup):
    s = setup
    _write(s.repo, "stage", {"models/a.sql": "select 1 as id\n"}, "Add a (#1)")
    _write(s.repo, "stage", {"models/b.sql": "select 1 as id\n"}, "Fix b (#2)")
    _merge(s.repo, "stage", "prod", "Merge pull request #3 from o/stage\n\nPromote Staging to Production", squash=False)
    s.look()
    assert {e["title"] for e in s.releases()[0]["data"]["entries"]} == {"Add a", "Fix b"}
    from app import releases

    one = releases.entries_from([{"sha": "e" * 40, "author": "ada", "at": "", "subject": "Merge pull request #7 from o/feature/x", "body": "Add x\n\nIt does x."}])[0]
    assert (one["title"], one["pr"], one["body"]) == ("Add x", 7, "It does x.")
