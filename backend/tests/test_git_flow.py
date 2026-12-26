"""Pull requests, syncing, conflicts, stash, promotion and branch clean-up."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"
ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x",
       "PATH": "/usr/bin:/bin:/usr/local/bin"}
FILE = "analytics/models/staging/stg_note.sql"


def sh(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, env={**ENV, "HOME": str(cwd or "/tmp")})


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    from app import main

    with TestClient(main.app) as c:
        c.put("/api/settings", json={"git_author_name": "Dev", "git_author_email": "dev@example.com"})
        yield c


@pytest.fixture()
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    sh("git", "init", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    shutil.copytree(SAMPLE, seed / "analytics", ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    (seed / FILE).write_text("select 1 as id\nunion all\nselect 2 as id\n")
    sh("git", "init", "-b", "main", cwd=seed)
    sh("git", "add", "-A", cwd=seed)
    sh("git", "commit", "-m", "initial", cwd=seed)
    sh("git", "remote", "add", "origin", str(origin), cwd=seed)
    sh("git", "push", "origin", "main", cwd=seed)
    work = tmp_path / "work"
    sh("git", "clone", str(origin), str(work))
    return {"work": work, "seed": seed}


@pytest.fixture()
def pid(client, repo):
    return client.post("/api/projects", json={"path": str(repo["work"] / "analytics")}).json()["id"]


def _advance_main(repo, text):
    """Someone else commits to main on origin."""
    seed = repo["seed"]
    (seed / FILE).write_text(text)
    sh("git", "commit", "-am", "upstream change", cwd=seed)
    sh("git", "push", "origin", "main", cwd=seed)


def _write(client, pid, text):
    assert client.put(f"/api/projects/{pid}/files/content",
                      json={"path": "models/staging/stg_note.sql", "content": text}).status_code == 200


def test_parse_conflicts():
    from app import git_ops

    text = "a\n<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> origin/main\nb\n"
    segs = git_ops.parse_conflicts(text)
    assert [s["type"] for s in segs] == ["text", "conflict", "text"]
    assert segs[1]["ours"] == "mine\n" and segs[1]["theirs"] == "theirs\n" and segs[1]["theirs_label"] == "origin/main"
    diff3 = "<<<<<<< a\nx\n||||||| base\nw\n=======\ny\n>>>>>>> b\n"
    assert git_ops.parse_conflicts(diff3)[0]["base"] == "w\n"
    assert not git_ops.has_markers("a = b\n=======\n")  # a lone separator is not a conflict


def test_sync_merge_with_conflict_then_resolve(client, repo, pid):
    base = f"/api/projects/{pid}/git"
    assert client.post(f"{base}/branch", json={"name": "feature/x"}).status_code == 200
    _write(client, pid, "select 1 as id\nunion all\nselect 3 as id\n")
    assert client.post(f"{base}/commit", json={"message": "mine"}).status_code == 200
    _advance_main(repo, "select 1 as id\nunion all\nselect 4 as id\n")

    cmp = client.post(f"{base}/sync", json={"base": "nope"})
    assert cmp.status_code == 400
    res = client.post(f"{base}/sync", json={"base": "main", "strategy": "merge"}).json()
    assert res["ok"] is False and res["operation"] == "merge" and res["conflicts"] == [FILE]
    st = client.get(f"{base}/status").json()
    assert st["operation"] == "merge" and st["conflicts"] == [FILE]
    assert client.post(f"{base}/continue").status_code == 400  # unresolved

    c = client.get(f"{base}/conflict", params={"path": FILE}).json()
    block = next(s for s in c["segments"] if s["type"] == "conflict")
    assert "select 3" in block["ours"] and "select 4" in block["theirs"]
    bad = client.post(f"{base}/conflict/resolve", json={"path": FILE, "content": "<<<<<<< x\na\n=======\nb\n>>>>>>> y\n"})
    assert bad.status_code == 400
    ok = client.post(f"{base}/conflict/resolve", json={"path": FILE, "content": "select 1 as id\nunion all\nselect 3 as id\nunion all\nselect 4 as id\n"})
    assert ok.json()["remaining"] == []
    done = client.post(f"{base}/continue").json()
    assert done["ok"] is True
    st = client.get(f"{base}/status").json()
    assert st["operation"] is None and st["conflicts"] == []
    assert client.get(f"{base}/compare", params={"base": "main"}).json() == {"base": "main", "ahead": 2, "behind": 0}


def test_sync_rebase_abort_and_force_push(client, repo, pid):
    base = f"/api/projects/{pid}/git"
    client.post(f"{base}/branch", json={"name": "feature/r"})
    _write(client, pid, "select 9 as id\n")
    client.post(f"{base}/commit", json={"message": "mine"})
    assert client.post(f"{base}/push").status_code == 200
    _advance_main(repo, "select 8 as id\n")
    res = client.post(f"{base}/sync", json={"base": "main", "strategy": "rebase"}).json()
    assert res["ok"] is False and res["operation"] == "rebase"
    assert "Cancelled" in client.post(f"{base}/abort").json()["output"]
    assert client.get(f"{base}/status").json()["operation"] is None

    # take their side whole, finish the rebase, then the branch has diverged from origin: force push
    client.post(f"{base}/sync", json={"base": "main", "strategy": "rebase"})
    client.post(f"{base}/conflict/resolve", json={"path": FILE, "side": "ours"})
    assert client.post(f"{base}/continue").json()["ok"] is True
    assert client.post(f"{base}/push").status_code == 400
    assert client.post(f"{base}/push", json={"force": True}).status_code == 200


def test_sync_refuses_dirty_tree(client, repo, pid):
    base = f"/api/projects/{pid}/git"
    client.post(f"{base}/branch", json={"name": "feature/d"})
    _advance_main(repo, "select 7 as id\n")
    _write(client, pid, "select 5 as id\n")
    res = client.post(f"{base}/sync", json={"base": "main", "strategy": "merge"})
    assert res.status_code == 400 and "uncommitted" in res.json()["detail"]


def test_stash_and_discard_all(client, repo, pid):
    base = f"/api/projects/{pid}/git"
    assert client.post(f"{base}/stash", json={}).status_code == 400  # nothing to stash
    _write(client, pid, "select 6 as id\n")
    client.put(f"/api/projects/{pid}/files/content", json={"path": "models/staging/new_one.sql", "content": "select 1\n"})
    assert client.post(f"{base}/stash", json={"message": "wip"}).status_code == 200
    assert client.get(f"{base}/status").json()["files"] == []
    stash = client.get(f"{base}/stash").json()
    assert len(stash) == 1 and "wip" in stash[0]["message"]
    assert client.get(f"{base}/status").json()["stash_count"] == 1
    assert client.post(f"{base}/stash/apply", json={"index": 0, "drop": True}).status_code == 200
    assert len(client.get(f"{base}/status").json()["files"]) == 2
    assert client.get(f"{base}/stash").json() == []
    assert client.post(f"{base}/discard-all").status_code == 200
    assert client.get(f"{base}/status").json()["files"] == []
    assert (repo["work"] / FILE).read_text().startswith("select 1 as id")


def test_branch_details_and_delete(client, repo, pid):
    base = f"/api/projects/{pid}/git"
    client.post(f"{base}/branch", json={"name": "feature/old"})
    client.post(f"{base}/push")
    client.post(f"{base}/switch", json={"name": "main"})
    rows = {r["name"]: r for r in client.get(f"{base}/branch-details").json()}
    assert rows["main"]["protected"] and rows["feature/old"]["merged"] and rows["feature/old"]["remote"]
    assert client.post(f"{base}/branch/delete", json={"name": "main"}).status_code == 400
    assert client.post(f"{base}/branch/delete", json={"name": "feature/old", "local": True, "remote": True}).status_code == 200
    assert "feature/old" not in {r["name"] for r in client.get(f"{base}/branch-details").json()}
    # an unmerged branch needs force
    client.post(f"{base}/branch", json={"name": "feature/wip"})
    _write(client, pid, "select 2 as id\n")
    client.post(f"{base}/commit", json={"message": "wip"})
    client.post(f"{base}/switch", json={"name": "main"})
    assert client.post(f"{base}/branch/delete", json={"name": "feature/wip"}).status_code == 400
    assert client.post(f"{base}/branch/delete", json={"name": "feature/wip", "force": True}).status_code == 200


class FakeGitHub:
    """Stands in for api.github.com: records calls, answers from a dict."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.pr_state = "open"

    def __call__(self, token, method, path, body=None):
        self.calls.append((method, path, body))
        base = "/repos/acme/analytics"
        if path == base:
            return {"name": "analytics", "owner": {"login": "acme"}, "default_branch": "main", "html_url": "https://github.com/acme/analytics",
                    "allow_squash_merge": True, "allow_merge_commit": False, "allow_rebase_merge": True,
                    "delete_branch_on_merge": False, "permissions": {"push": True}}
        if path.startswith(f"{base}/pulls?"):
            if "head=" in path:
                return []
            return [{"number": 7, "title": "Add note", "state": "open", "draft": False, "user": {"login": "ana"},
                     "head": {"ref": "feature/x"}, "base": {"ref": "main"}, "created_at": "2026-12-10T10:00:00Z",
                     "updated_at": "2026-12-10T11:00:00Z", "html_url": "https://github.com/acme/analytics/pull/7",
                     "requested_reviewers": [{"login": "bo"}], "labels": []}]
        if path == f"{base}/pulls" and method == "POST":
            return {"number": 9, "html_url": "https://github.com/acme/analytics/pull/9"}
        if path == f"{base}/pulls/7" and method == "GET":
            return {"number": 7, "title": "Add note", "body": "b", "state": self.pr_state, "draft": False, "merged": False,
                    "user": {"login": "ana"}, "head": {"ref": "feature/x", "sha": "abc", "repo": {"full_name": "acme/analytics"}},
                    "base": {"ref": "main"}, "created_at": "2026-12-10T10:00:00Z", "updated_at": "2026-12-10T11:00:00Z",
                    "html_url": "https://github.com/acme/analytics/pull/7", "mergeable": True, "mergeable_state": "blocked",
                    "requested_reviewers": [], "labels": [], "commits": 1, "additions": 2, "deletions": 0, "changed_files": 1}
        if path.startswith(f"{base}/pulls/7/files"):
            return [{"filename": "a.sql", "status": "added", "additions": 2, "deletions": 0, "patch": "@@ +1"}]
        if path.startswith(f"{base}/pulls/7/reviews") and method == "GET":
            return [{"user": {"login": "bo", "avatar_url": ""}, "state": "APPROVED", "body": "", "submitted_at": "2026-12-10T12:00:00Z"}]
        if path.startswith(f"{base}/commits/abc/check-runs"):
            return {"check_runs": [{"name": "dbt build", "status": "completed", "conclusion": "failure",
                                    "app": {"name": "GitHub Actions"}, "html_url": "https://x/run/1"}]}
        if path == f"{base}/commits/abc/status":
            return {"statuses": [{"context": "Eltmo CI", "state": "success", "description": "ok"}]}
        if method == "POST" and path == f"{base}/issues/7/comments":
            return {"id": 5, "html_url": "https://x/c/5"}
        if path.startswith(f"{base}/issues/7/comments") or path.startswith(f"{base}/pulls/7/comments"):
            return []
        if path == f"{base}/pulls/7/merge":
            if method == "PUT" and not body.get("sha"):
                raise AssertionError("merge must pin the head sha")
            return {"merged": True, "sha": "def", "message": "Pull Request successfully merged"}
        if path.startswith(f"{base}/git/refs/heads/"):
            return {}
        if path.startswith(f"{base}/compare/"):
            return {"ahead_by": 2, "behind_by": 0, "html_url": "https://x/compare", "files": [{}, {}],
                    "commits": [{"sha": "1234567890", "commit": {"message": "Add note\n\nbody", "author": {"name": "Ana", "date": "2026-12-10"}},
                                 "author": {"login": "ana"}}]}
        if path.startswith(f"{base}/assignees"):
            return [{"login": "bo"}, {"login": "ana"}]
        if path.endswith("/requested_reviewers"):
            return {}
        return {}


@pytest.fixture()
def gh(monkeypatch, client):
    from app import git_ops

    fake = FakeGitHub()
    monkeypatch.setattr(git_ops, "_github", fake)
    monkeypatch.setattr(git_ops, "github_token", lambda: "tok")
    monkeypatch.setattr(git_ops, "github_repo", lambda remote: ("acme", "analytics"))
    return fake


def test_pull_request_flow(client, repo, pid, gh, monkeypatch):
    base = f"/api/projects/{pid}/git"
    envs = f"/api/projects/{pid}/environments"
    client.post(envs, json={"name": "Development", "kind": "development", "branch": "dev"})
    client.post(envs, json={"name": "Production", "kind": "production", "branch": "main"})

    listing = client.get(f"{base}/pulls").json()
    assert listing["pulls"][0]["number"] == 7 and listing["pulls"][0]["reviewers"] == ["bo"]

    pr = client.get(f"{base}/pulls/7").json()
    assert pr["merge_kind"] == "blocked" and pr["review_decision"] == "approved"
    assert pr["checks"]["verdict"] == "failing" and {c["source"] for c in pr["checks"]["items"]} == {"GitHub Actions", "status"}
    assert pr["environment"]["name"] == "Production" and pr["merge_methods"] == ["squash", "rebase"]
    assert pr["files"][0]["filename"] == "a.sql"

    assert client.post(f"{base}/pulls/7/merge", json={"method": "merge"}).status_code == 400  # not allowed here
    res = client.post(f"{base}/pulls/7/merge", json={"method": "squash", "delete_branch": True}).json()
    assert res["merged"] and res["branch_deleted"] and res["environment"] == "Production"
    assert ("DELETE", "/repos/acme/analytics/git/refs/heads/feature/x", None) in gh.calls

    assert client.post(f"{base}/pulls/7/review", json={"event": "request_changes", "body": ""}).status_code == 400
    # an approval is never sent with the shared token: the person needs their own GitHub account connected
    r = client.post(f"{base}/pulls/7/review", json={"event": "approve"})
    assert r.status_code == 400 and "connect your own GitHub account" in r.text
    from app import auth
    monkeypatch.setattr(auth, "user_github_token", lambda user: "own")
    assert client.post(f"{base}/pulls/7/review", json={"event": "approve"}).status_code == 200
    assert client.post(f"{base}/pulls/7/comment", json={"body": "lgtm"}).status_code == 200
    assert client.post(f"{base}/pulls/7/reviewers", json={"reviewers": ["@bo"]}).status_code == 200
    assert ("POST", "/repos/acme/analytics/pulls/7/requested_reviewers", {"reviewers": ["bo"]}) in gh.calls
    assert client.post(f"{base}/pulls/7/state", json={"state": "closed"}).status_code == 200
    assert client.post(f"{base}/pulls/7/update-branch").status_code == 200


def test_create_pull_request_defaults_to_environment_branch(client, repo, pid, gh):
    base = f"/api/projects/{pid}/git"
    envs = f"/api/projects/{pid}/environments"
    client.post(envs, json={"name": "Development", "kind": "development", "branch": "dev"})
    client.post(f"{base}/branch", json={"name": "feature/x"})
    opts = client.get(f"{base}/pr-options").json()
    assert opts["default_base"] == "dev" and "main" in opts["bases"] and opts["reviewers"] == ["bo", "ana"]
    _write(client, pid, "select 4 as id\n")
    client.post(f"{base}/commit", json={"message": "c"})
    res = client.post(f"{base}/pull-request", json={"title": "Add note", "reviewers": ["bo"], "draft": True}).json()
    assert res["created"] and res["number"] == 9 and res["base"] == "dev" and res["pushed"]
    post = next(c for c in gh.calls if c[0] == "POST" and c[1].endswith("/pulls"))
    assert post[2]["base"] == "dev" and post[2]["head"] == "feature/x" and post[2]["draft"] is True
    assert client.post(f"{base}/pull-request", json={"base": "feature/x"}).status_code == 400  # base == head


def test_promote_between_environments(client, repo, pid, gh):
    base = f"/api/projects/{pid}/git"
    envs = f"/api/projects/{pid}/environments"
    ids = {}
    for name, kind, branch in (("Development", "development", "dev"), ("Staging", "staging", "stage"),
                               ("Production", "production", "main")):
        ids[kind] = client.post(envs, json={"name": name, "kind": kind, "branch": branch}).json()["id"]
    paths = client.get(f"{base}/promote/paths").json()
    assert [(p["from"]["branch"], p["to"]["branch"]) for p in paths] == [("dev", "stage"), ("stage", "main")]
    prev = client.get(f"{base}/promote/preview", params={"from_env": ids["staging"], "to_env": ids["production"]}).json()
    assert prev["ahead"] == 2 and prev["commits"][0]["subject"] == "Add note" and prev["existing"] is None
    res = client.post(f"{base}/promote", json={"from_env": ids["staging"], "to_env": ids["production"]}).json()
    assert res["created"] and res["number"] == 9
    post = next(c for c in gh.calls if c[0] == "POST" and c[1].endswith("/pulls"))
    assert post[2]["head"] == "stage" and post[2]["base"] == "main" and "Promote Staging to Production" == post[2]["title"]
    assert client.post(f"{base}/promote", json={"from_env": ids["staging"], "to_env": ids["staging"]}).status_code == 400


def test_workflow_template(client, repo, pid):
    base = f"/api/projects/{pid}/git"
    client.post(f"/api/projects/{pid}/environments", json={"name": "Production", "kind": "production", "branch": "main"})
    t = client.get(f"{base}/workflow-template").json()
    assert "name: dbt CI" in t["yaml"] and "refs/heads/main" in t["yaml"] and "${{ github.workspace }}" in t["yaml"]
    assert client.post(f"{base}/workflow-template/install").json()["path"] == ".github/workflows/dbt-ci.yml"
    assert (repo["work"] / ".github/workflows/dbt-ci.yml").exists()
    assert client.post(f"{base}/workflow-template/install").status_code == 400


def test_merge_waits_for_required_approvals_even_with_an_admin_token(client, repo, pid, gh, monkeypatch):
    """The shared token may bypass GitHub's ruleset, so the app enforces the review count itself."""
    base = f"/api/projects/{pid}/git"
    client.post(f"/api/projects/{pid}/environments", json={"name": "Production", "kind": "production", "branch": "main"})
    orig = gh.__call__

    def with_rules(token, method, path, body=None):
        if path == "/repos/acme/analytics/rules/branches/main":
            return [{"type": "pull_request", "parameters": {"required_approving_review_count": 2}}]
        return orig(token, method, path, body)

    monkeypatch.setattr(gh.__class__, "__call__", lambda self, *a, **k: with_rules(*a, **k))
    r = client.post(f"{base}/pulls/7/merge", json={"method": "squash"})
    assert r.status_code == 400 and "needs 2 approving reviews" in r.text and "has 1" in r.text
    assert client.get(f"{base}/pulls/7").json()["required_approvals"] == 2
