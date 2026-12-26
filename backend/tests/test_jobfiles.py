"""Jobs as files: Staging and Production jobs are .eltmo/jobs/*.yml on their branch."""
from __future__ import annotations

import pytest

from test_deploys import _done, client, fake_runs  # noqa: F401
from test_enterprise import H, _setup, repo, sh  # noqa: F401

BUILD = """name: Nightly build
schedule: "0 6 * * *"
retries: 1
run_on_change: true
steps:
  - command: deps
  - command: build
    select: tag:daily
"""
REPORT = """name: Report
run_after: [Nightly build]
steps:
  - command: run
    select: reports
"""


def _push_files(repo, branch, files, remove=()):
    sh("git", "checkout", branch, cwd=repo)
    d = repo / "analytics" / ".eltmo" / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (d / name).write_text(text)
    for name in remove:
        (d / name).unlink()
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-m", "jobs", cwd=repo)
    sh("git", "push", "origin", branch, cwd=repo)
    sh("git", "checkout", "main", cwd=repo)


@pytest.fixture()
def on(monkeypatch):
    monkeypatch.setenv("ELTMO_JOBS_FROM_FILES", "on")


def test_staging_jobs_follow_the_files_on_its_branch(client, repo, fake_runs, on):  # noqa: F811
    from app import deploys, store

    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"}).json()
    body = {"name": "By hand", "environment_ids": [stage["id"]], "steps": [{"command": "build"}]}

    # the app does not edit Staging's jobs: the repo does
    res = client.post(f"{base}/jobs", headers=H, json=body)
    assert res.status_code == 409 and "pull request" in res.text

    client.portal.call(deploys.check_all, True)  # first look remembers the branch
    _push_files(repo, "stage", {"build.yml": BUILD, "report.yml": REPORT, "broken.yml": "name: Broken\nsteps: nope\n"})
    client.portal.call(deploys.check_all, True)
    jobs = {j["name"]: j for j in client.get(f"{base}/jobs").json()}
    assert set(jobs) == {"Nightly build", "Report"}
    build = jobs["Nightly build"]
    assert build["environment_ids"] == [stage["id"]] and build["schedule"] == "0 6 * * *" and build["retries"] == 1
    assert build["source"] == "repo" and build["source_file"].endswith("build.yml") and build["run_on_change"] is True
    assert [s["command"] for s in build["steps"]] == ["deps", "build"] and build["next_run_at"]
    assert jobs["Report"]["depends_on"] == [build["id"]]

    for r in client.get(f"/api/jobs/{build['id']}").json()["runs"]:  # started by the merge
        _done(client, r["id"])

    # a bad file is reported and leaves the others alone; the repo's job cannot be edited or deleted in the app
    res = client.post(f"{base}/environments/{stage['id']}/jobs/sync", headers=H).json()
    assert [e["file"].split("/")[-1] for e in res["errors"]] == ["broken.yml"]
    assert client.put(f"/api/jobs/{build['id']}", headers=H, json={**body, "name": "Nightly build"}).status_code == 409
    assert client.delete(f"/api/jobs/{jobs['Report']['id']}", headers=H).status_code == 409

    # the next merge changes the job, and removing a file pauses it (history is kept)
    _push_files(repo, "stage", {"build.yml": BUILD.replace("retries: 1", "retries: 2")}, remove=["report.yml"])
    started = client.portal.call(deploys.check_all, True)
    assert len(started) == 1 and _done(client, started[0])["status"] == "success"
    jobs = {j["name"]: j for j in client.get(f"{base}/jobs").json()}
    assert jobs["Nightly build"]["retries"] == 2
    assert jobs["Report"]["enabled"] is False and jobs["Report"]["source"] == "repo-removed"
    # a job no file defines may be paused or resumed here; a file's job may not
    assert client.post(f"/api/jobs/{build['id']}/enabled", headers=H, json={"enabled": False}).status_code == 409
    res = client.post(f"/api/jobs/{jobs['Report']['id']}/enabled", headers=H, json={"enabled": True})
    assert res.status_code == 200 and res.json()["enabled"] is True
    paused = client.post(f"/api/jobs/{jobs['Report']['id']}/enabled", headers=H, json={"enabled": False}).json()
    assert paused["enabled"] is False and paused["next_run_at"] is None
    assert client.delete(f"/api/jobs/{jobs['Report']['id']}", headers=H).status_code == 204
    assert store.get_job(jobs["Report"]["id"]) is None


def test_save_a_development_job_as_a_file(client, repo, on):  # noqa: F811
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    dev = client.post(f"{base}/environments", headers=H, json={"name": "Dev", "kind": "development", "branch": "main"}).json()
    job = client.post(f"{base}/jobs", headers=H, json={
        "name": "Nightly build", "environment_ids": [dev["id"]], "schedule": "0 6 * * *", "retries": 1,
        "steps": [{"command": "deps"}, {"command": "build", "select": "tag:daily"}]})
    assert job.status_code == 201, job.text
    saved = client.post(f"/api/jobs/{job.json()['id']}/save-as-file", headers=H).json()
    assert saved["path"] == ".eltmo/jobs/nightly-build.yml"
    from app import jobfiles
    data = jobfiles.parse(saved["yaml"])
    assert data["name"] == "Nightly build" and data["schedule"] == "0 6 * * *" and data["retries"] == 1
    assert data["steps"][1] == {"command": "build", "select": "tag:daily"}
    assert "env_vars" not in data and "notify_url" not in data


def test_saving_a_staging_job_opens_a_pull_request_with_its_file(client, repo, fake_runs, on, monkeypatch):  # noqa: F811
    from app import git_ops, github_flow

    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"}).json()
    opened = {}
    monkeypatch.setattr(github_flow, "repo_of", lambda project: ("o", "r"))
    monkeypatch.setattr(git_ops, "has_git_access", lambda repo_: True)
    monkeypatch.setattr(github_flow, "create_pr", lambda project, title, body, base, head=None, **kw: opened.update(title=title, base=base, head=head, body=body) or {"url": "https://example/pr/1", "number": 1, "created": True, "base": base, "head": head})
    form = {"name": "Nightly build", "environment_ids": [stage["id"]], "schedule": "0 6 * * *", "steps": [{"command": "build", "select": "tag:daily"}]}

    res = client.post(f"{base}/jobs/propose", headers=H, json=form)
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["number"] == 1 and out["file"] == ".eltmo/jobs/nightly-build.yml" and "tag:daily" in out["yaml"]
    assert opened["base"] == "stage" and opened["head"].startswith("jobs/stage-nightly-build-")
    # the branch holds the file, nothing was created in the app, and stage itself is untouched
    sh("git", "fetch", "origin", opened["head"], cwd=repo)
    import subprocess
    shown = subprocess.run(["git", "show", f"FETCH_HEAD:analytics/{out['file']}"], cwd=repo, capture_output=True, text=True, check=True).stdout
    assert "name: Nightly build" in shown
    assert client.get(f"{base}/jobs").json() == []
    # Development jobs do not take this path
    dev = [e for e in client.get(f"{base}/environments").json() if e["kind"] == "development"]
    if dev:
        assert client.post(f"{base}/jobs/propose", headers=H, json={**form, "environment_ids": [dev[0]["id"]]}).status_code == 400


def _staging(client, repo):  # noqa: F811
    from app import deploys

    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"}).json()
    client.portal.call(deploys.check_all, True)
    _push_files(repo, "stage", {"build.yml": BUILD})
    client.portal.call(deploys.check_all, True)
    return base, stage, client.get(f"{base}/jobs").json()[0]


def test_a_file_job_keeps_its_variables_and_history_when_renamed(client, repo, fake_runs, on):  # noqa: F811
    from app import deploys

    base, _, job = _staging(client, repo)
    # secrets and the webhook are never in the file, so they are set in the app
    res = client.put(f"/api/jobs/{job['id']}/app-settings", headers=H, json={
        "env_vars": [{"name": "API_KEY", "value": "s3cret-value", "secret": True}], "notify_url": "https://hooks.example.com/x"})
    assert res.status_code == 200 and res.json()["env_vars"][0]["value"] == "********"
    assert client.put(f"/api/jobs/{job['id']}/app-settings", headers=H, json={"notify_url": "http://x"}).status_code == 400
    _push_files(repo, "stage", {"build.yml": BUILD.replace("Nightly build", "Daily build")})
    client.portal.call(deploys.check_all, True)
    after = client.get(f"{base}/jobs").json()
    assert [(j["id"], j["name"], j["source"], j["enabled"]) for j in after] == [(job["id"], "Daily build", "repo", True)]
    assert after[0]["env_vars"][0]["name"] == "API_KEY" and after[0]["notify_url"] == "https://hooks.example.com/x"


def test_deleting_a_file_job_opens_a_pull_request(client, repo, fake_runs, on, monkeypatch):  # noqa: F811
    from app import git_ops, github_flow

    _, _, job = _staging(client, repo)
    assert client.delete(f"/api/jobs/{job['id']}", headers=H).status_code == 409
    opened = {}

    def create_pr(project, title, body, base, head=None, **_):
        opened.update(title=title, body=body, base=base, head=head)
        return {"number": 7, "url": "https://github.com/o/r/pull/7"}
    monkeypatch.setattr(github_flow, "create_pr", create_pr)
    monkeypatch.setattr(github_flow, "repo_of", lambda project: "o/r")
    monkeypatch.setattr(git_ops, "has_git_access", lambda *a: True)
    res = client.post(f"/api/jobs/{job['id']}/propose-removal", headers=H)
    assert res.status_code == 200, res.text
    assert opened["base"] == "stage" and opened["title"] == "Remove job Nightly build from Staging"
    sh("git", "fetch", "origin", cwd=repo)
    import subprocess
    listed = subprocess.run(["git", "ls-tree", "-r", "--name-only", f"origin/{opened['head']}"], cwd=repo, capture_output=True, text=True).stdout
    assert "build.yml" not in listed and "dbt_project.yml" in listed


def test_an_environment_with_file_jobs_can_be_deleted(client, repo, fake_runs, on):  # noqa: F811
    base, stage, job = _staging(client, repo)
    for r in client.get(f"/api/jobs/{job['id']}").json()["runs"]:  # the merge started it
        _done(client, r["id"])
    assert client.delete(f"/api/environments/{stage['id']}", headers=H).status_code == 204
    assert client.get(f"{base}/jobs").json() == []


def test_the_first_job_of_an_environment_leaves_a_manifest_even_with_only_dlt_loads(client, repo, fake_runs, on):  # noqa: F811
    from app import store

    _, _, job = _staging(client, repo)
    for r in client.get(f"/api/jobs/{job['id']}").json()["runs"]:
        _done(client, r["id"])
    store.update_job(job["id"], steps=[{"command": "dlt", "pipeline": "weather"}])
    fake_runs.clear()
    assert _done(client, client.post(f"/api/jobs/{job['id']}/trigger", headers=H).json()["id"])["status"] == "success"
    assert [c for c, _, _ in fake_runs] == ["dlt", "docs generate"]


def test_a_merge_during_a_run_is_picked_up_when_the_run_ends(client, repo, fake_runs, on, monkeypatch):  # noqa: F811
    import asyncio

    from app import deploys, runner

    base, stage, job = _staging(client, repo)
    for r in client.get(f"/api/jobs/{job['id']}").json()["runs"]:
        _done(client, r["id"])
    hold = {"on": True}

    async def slow_wait(run_id, timeout=None):
        while hold["on"]:
            await asyncio.sleep(0.05)
        return "success"
    monkeypatch.setattr(runner, "wait", slow_wait)
    first = client.post(f"/api/jobs/{job['id']}/trigger", headers=H).json()
    _push_files(repo, "stage", {"build.yml": BUILD.replace("retries: 1", "retries: 3")})
    assert client.portal.call(deploys.check_all, True) == []  # busy: neither the files nor the run are lost
    assert client.post(f"{base}/environments/{stage['id']}/jobs/sync", headers=H).status_code == 409
    hold["on"] = False
    _done(client, first["id"])
    started = client.portal.call(deploys.check_all, True)
    assert len(started) == 1 and client.get(f"/api/jobs/{job['id']}").json()["retries"] == 3
