"""Git workflow tests against a local bare repository acting as 'origin'."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_shop"


def sh(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@x", "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(cwd or "/tmp")})


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    from app import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    sh("git", "init", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    shutil.copytree(SAMPLE, seed / "analytics", ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    sh("git", "init", "-b", "main", cwd=seed)
    sh("git", "add", "-A", cwd=seed)
    sh("git", "commit", "-m", "initial", cwd=seed)
    sh("git", "remote", "add", "origin", str(origin), cwd=seed)
    sh("git", "push", "origin", "main", cwd=seed)
    sh("git", "push", "origin", "main:feature/existing", cwd=seed)
    work = tmp_path / "work"
    sh("git", "clone", str(origin), str(work))
    return work


def test_git_workflow(client, repo):
    pid = client.post("/api/projects", json={"path": str(repo / "analytics")}).json()["id"]
    st = client.get(f"/api/projects/{pid}/git/status").json()
    assert st["is_repo"] and st["branch"] == "main" and st["files"] == []

    br = client.get(f"/api/projects/{pid}/git/branches").json()
    assert br["current"] == "main" and "feature/existing" in br["remote_only"]

    assert client.post(f"/api/projects/{pid}/git/branch", json={"name": "bad name"}).status_code == 400
    assert client.post(f"/api/projects/{pid}/git/branch", json={"name": "feature/new-model"}).status_code == 200

    # edit through the app's file API, then inspect the change
    client.put(f"/api/projects/{pid}/files/content",
               json={"path": "models/staging/stg_new.sql", "content": "select 1 as id\n"})
    st = client.get(f"/api/projects/{pid}/git/status").json()
    assert st["branch"] == "feature/new-model"
    assert st["files"][0]["path"] == "analytics/models/staging/stg_new.sql" and st["files"][0]["status"] == "added"
    diff = client.get(f"/api/projects/{pid}/git/diff", params={"path": st["files"][0]["path"]}).json()
    assert "+select 1 as id" in diff["diff"]

    client.put("/api/settings", json={"git_author_name": "Dev", "git_author_email": "dev@example.com"})
    assert client.post(f"/api/projects/{pid}/git/commit", json={"message": ""}).status_code == 400
    res = client.post(f"/api/projects/{pid}/git/commit", json={"message": "Add stg_new"})
    assert res.status_code == 200, res.text
    st = client.get(f"/api/projects/{pid}/git/status").json()
    assert st["files"] == [] and st["log"][0]["subject"] == "Add stg_new" and st["log"][0]["author"] == "Dev"
    assert client.post(f"/api/projects/{pid}/git/commit", json={"message": "again"}).json()["detail"] == "Nothing to commit"

    res = client.post(f"/api/projects/{pid}/git/push")
    assert res.status_code == 200, res.text
    st = client.get(f"/api/projects/{pid}/git/status").json()
    assert st["upstream"] == "origin/feature/new-model" and st["ahead"] == 0

    # discard an unwanted edit
    client.put(f"/api/projects/{pid}/files/content", json={"path": "models/staging/stg_new.sql", "content": "oops\n"})
    client.post(f"/api/projects/{pid}/git/discard", json={"path": "analytics/models/staging/stg_new.sql"})
    assert (repo / "analytics/models/staging/stg_new.sql").read_text() == "select 1 as id\n"

    assert client.post(f"/api/projects/{pid}/git/switch", json={"name": "feature/existing"}).status_code == 200
    assert client.get(f"/api/projects/{pid}/git/status").json()["branch"] == "feature/existing"
    assert not (repo / "analytics/models/staging/stg_new.sql").exists()
    assert client.post(f"/api/projects/{pid}/git/pull").status_code == 200

    # not a GitHub remote, so no pull request
    assert client.post(f"/api/projects/{pid}/git/pull-request", json={}).status_code == 400
    assert client.get("/api/settings").json()["git_author_name"] == "Dev"


def test_not_a_repo(client, tmp_path):
    dest = tmp_path / "plain"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("target*", "*.duckdb"))
    pid = client.post("/api/projects", json={"path": str(dest)}).json()["id"]
    assert client.get(f"/api/projects/{pid}/git/status").json() == {"is_repo": False}


def test_github_helpers():
    from app import git_ops

    assert git_ops.github_repo("https://github.com/acme/analytics.git") == ("acme", "analytics")
    assert git_ops.github_repo("git@github.com:acme/analytics.git") == ("acme", "analytics")
    assert git_ops.github_repo("https://gitlab.com/acme/x.git") is None
    assert "***" in git_ops._scrub("AUTHORIZATION: basic eC1hY2Nlc3MtdG9rZW46c2VjcmV0dG9rZW4=")


def test_missing_github_credentials_explain_the_fix():
    from app import git_ops

    msg = git_ops._friendly("fatal: could not read Username for 'https://github.com': terminal prompts disabled")
    assert "Connect your GitHub account under Account" in msg
    assert git_ops._friendly("fatal: not a git repository") == "fatal: not a git repository"
