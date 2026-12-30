"""Release notes: written when an environment's branch moves; list, edit, regenerate, changelog."""
from __future__ import annotations

from test_deploys import _push_pipeline, client, fake_runs  # noqa: F401
from test_enterprise import H, _setup, repo, sh  # noqa: F401


def test_entries_group_prs_and_expand_promotions():
    from app import releases

    commits = [
        {"sha": "a" * 40, "author": "ada", "at": "2026-12-16T10:00:00+00:00", "subject": "Promote Staging to Production (#9)",
         "body": "Promotes 2 commits from `stage` (Staging) to `prod` (Production).\n\n"
                 "- Add weather model (#5) (abc1234, ada)\n- Fix tides join (#6) (def5678, grace)"},
        {"sha": "b" * 40, "author": "eve", "at": "2026-12-16T11:00:00+00:00", "subject": "Add a README (#7)",
         "body": "Explains the project.\n\nCo-Authored-By: Claude <x>"},
    ]
    entries = releases.entries_from(commits)
    assert [(e["title"], e["pr"], e["author"]) for e in entries] == [
        ("Add weather model", 5, "ada"), ("Fix tides join", 6, "grace"), ("Add a README", 7, "eve")]
    assert entries[0]["via"] == "Promote Staging to Production" and entries[2]["body"] == "Explains the project."
    assert releases.label_kind(entries[0]) == "New" and releases.label_kind(entries[1]) == "Fixes"


def test_files_are_classified_and_rendered():
    from app import releases

    files = [{"status": "A", "path": "analytics/models/staging/stg_weather.sql"},
             {"status": "M", "path": "analytics/models/marts/orders.sql"},
             {"status": "D", "path": "analytics/models/marts/old.sql"},
             {"status": "A", "path": "analytics/ingest/weather.py"},
             {"status": "M", "path": "analytics/models/marts/schema.yml"},
             {"status": "A", "path": ".eltmo/jobs/nightly.yml"}, {"status": "M", "path": "README.md"}]
    got = releases.classify_files(files)
    assert got["model"] == {"added": ["stg_weather"], "changed": ["orders"], "removed": ["old"]}
    assert got["pipeline"]["added"] == ["weather"] and got["job"]["added"] == ["nightly"] and "README" not in str(got)
    data = {"entries": [{"title": "Add weather", "pr": 5, "author": "ada", "labels": []}], "files": got}
    title, text = releases.render("p", {"name": "Production"}, "2026-12-16T10:00:00+00:00", data)
    assert title == "Production release, 2026-12-16"
    assert "1 change, 1 new model, 1 model removed" in text and "**Add weather** (#5) by ada" in text
    assert "`stg_weather`" in text and "Heads up" in text and "dlt pipelines" in text


def test_branch_move_writes_a_release_and_the_api_serves_it(client, repo, fake_runs):
    from app import deploys

    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"}).json()
    client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"})

    client.portal.call(deploys.check_all, True)  # the first look only remembers the branch
    assert client.get(f"{base}/releases").json() == []
    _push_pipeline(repo, "stage", "weather")
    client.portal.call(deploys.check_all, True)
    rels = client.get(f"{base}/releases").json()
    assert len(rels) == 1 and rels[0]["environment"]["name"] == "Staging"
    rel = rels[0]
    assert "add weather" in rel["notes"] and "`weather`" in rel["notes"] and rel["data"]["entries"][0]["title"] == "add weather"
    assert client.portal.call(deploys.check_all, True) == [] and len(client.get(f"{base}/releases").json()) == 1  # once per commit

    # edit, then write again from the commits
    res = client.put(f"/api/releases/{rel['id']}", headers=H, json={"title": "Weather goes live", "notes": "Hand-written\n"})
    assert res.status_code == 200 and res.json()["edited"] is True and res.json()["title"] == "Weather goes live"
    again = client.post(f"/api/releases/{rel['id']}/regenerate", headers=H).json()
    assert again["edited"] is False and "add weather" in again["notes"]
    assert client.put(f"/api/releases/{rel['id']}", headers=H, json={"title": " ", "notes": "x"}).status_code == 400

    # filters and the changelog file
    assert client.get(f"{base}/releases", params={"environment_id": stage["id"] + 1}).json() == []
    assert client.get(f"{base}/releases", params={"since": "2999-01-01"}).json() == []
    log = client.get(f"{base}/releases/changelog")
    assert log.status_code == 200 and log.text.startswith("# ") and "add weather" in log.text and "attachment" in log.headers["content-disposition"]

    # history from before the feature: one release per earlier commit on the branch
    _push_pipeline(repo, "stage", "tides")
    client.portal.call(deploys.check_all, True)
    assert len(client.get(f"{base}/releases").json()) == 2
    from app import store

    with store.connect() as conn:
        conn.execute("DELETE FROM releases")
    made = client.post(f"{base}/releases/backfill", headers=H, json={"environment_id": stage["id"], "count": 10}).json()
    assert made["created"] == 2 and len(client.get(f"{base}/releases").json()) == 2
    assert client.post(f"{base}/releases/backfill", headers=H, json={"environment_id": stage["id"], "count": 10}).json()["created"] == 0


def test_titles_drop_coauthor_trailers():
    from app import releases

    got = releases.entries_from([{"sha": "c" * 40, "author": "bot", "at": "", "body": "",
                                  "subject": "new commits (#1) Co-authored-by: dev <d@x.com> Co-authored-by: ana <a@x.com>"}])
    assert got[0]["title"] == "new commits"


def test_a_ci_marker_is_not_part_of_the_title():
    from app import releases

    got = releases.entries_from([{"sha": "e" * 40, "author": "ada", "at": "", "body": "", "subject": s}
                                 for s in ("Fix totals (#12) [skip ci]", "Fix totals (#12)", "Tidy up [skip ci]")])
    assert [(e["title"], e["pr"]) for e in got] == [("Fix totals", 12), ("Tidy up", None)]


def test_bodies_drop_trailers_in_any_case():
    from app import releases

    got = releases.entries_from([{"sha": "d" * 40, "author": "bot", "at": "", "subject": "Add x (#2)",
                                  "body": "Does x.\nCo-authored-by: dev <d@x.com>\nSigned-off-by: a <a@x.com>"}])
    assert got[0]["body"] == "Does x."
