"""Deploy on merge: staging and production deploy by themselves when their branch moves, with no
job to set up and no approval in the app; jobs that run in several environments; the Deploy page."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from test_enterprise import H, _close_clients, _setup, repo, sh  # noqa: F401


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    from app import auth, main

    auth._failures.clear()
    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def fake_runs(monkeypatch):
    from app import ingest, runner

    started: list[tuple[str, str, str]] = []  # (command, select or pipeline, checkout)

    async def fake_ingest_start(view, name, **kw):
        started.append(("dlt", name, view["path"]))
        return len(started)

    async def fake_runner_start(view, command, **kw):
        started.append((command, kw.get("select", ""), view["path"]))
        return len(started)

    async def fake_wait(run_id, timeout=None):
        return "success"

    monkeypatch.setattr(ingest, "start", fake_ingest_start)
    monkeypatch.setattr(runner, "start", fake_runner_start)
    monkeypatch.setattr(runner, "wait", fake_wait)
    return started


def _done(client, jr_id):
    deadline = time.time() + 30
    while time.time() < deadline:
        jr = client.get(f"/api/job-runs/{jr_id}").json()
        if jr["status"] not in ("queued", "running"):
            return jr
        time.sleep(0.1)
    raise AssertionError("job run did not finish")


def _push_pipeline(repo, branch, name):
    sh("git", "checkout", branch, cwd=repo)
    (repo / "analytics" / "ingest").mkdir(exist_ok=True)
    (repo / "analytics" / "ingest" / f"{name}.py").write_text(
        f"import dlt\n\npipeline = dlt.pipeline(pipeline_name='{name}', dataset_name='raw_{name}')\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-m", f"add {name}", cwd=repo)
    sh("git", "push", "origin", branch, cwd=repo)
    sh("git", "checkout", "main", cwd=repo)


def test_merges_run_nothing_unless_a_job_asks(client, repo, fake_runs, monkeypatch):
    from app import deploys, store

    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H, json={
        "name": "Staging", "kind": "staging", "branch": "stage"}).json()
    client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"})

    # the first look only remembers where each branch is; a merge then starts nothing
    assert client.portal.call(deploys.check_all, True) == []
    _push_pipeline(repo, "stage", "weather")
    assert client.portal.call(deploys.check_all, True) == []
    assert fake_runs == [] and not [j for j in client.get(f"{base}/jobs").json()]

    # a job that asks to run when the branch changes does, building only what changed
    job = client.post(f"{base}/jobs", headers=H, json={
        "name": "Build on merge", "environment_ids": [stage["id"]], "run_on_change": True,
        "steps": [{"command": "deps"}, {"command": "build", "changed_only": True}]}).json()
    assert job["run_on_change"] is True and job["steps"][1]["changed_only"] is True
    _push_pipeline(repo, "stage", "tides")
    started = client.portal.call(deploys.check_all, True)
    assert len(started) == 1
    jr = _done(client, started[0])
    assert jr["status"] == "success" and jr["environment_id"] == stage["id"] and jr["trigger"] == "merge", jr
    assert [s[:2] for s in fake_runs] == [("deps", ""), ("build", ""), ("docs generate", "")]  # no manifest yet: everything
    assert jr["commit_sha"] == store.get_environment(stage["id"])["seen_sha"]

    # the Deploy page: code and jobs, and what Staging has that Production lacks
    lanes = client.get(f"{base}/deploy").json()["lanes"]
    assert [lane["kind"] for lane in lanes] == ["development", "staging", "production"]
    assert [j["name"] for j in lanes[1]["jobs"]] == ["Build on merge"] and lanes[1]["jobs"][0]["last_run"]["id"] == jr["id"]
    assert {c["subject"] for c in lanes[2]["to_promote"]} == {"add weather", "add tides"}
    assert client.post(f"/api/environments/{stage['id']}/deploy", headers=H).status_code in (404, 405)

    # each environment writes to its own database
    monkeypatch.delenv("ELTMO_ALLOW_SHARED_DATABASE")
    res = client.post(f"{base}/environments", headers=H, json={"name": "QA", "kind": "staging", "branch": "stage"})
    assert res.status_code == 400 and "same database" in res.text
    assert lanes[2]["shares_database_with"]  # the existing ones are flagged


def _upgrade_legacy_data():
    # a database from before these changes meets 0.3.0's baseline migration on its first start
    from app import store

    with store.connect() as conn:
        store.apply_baseline(conn)


def test_old_deploy_jobs_become_ordinary_jobs_switched_off(client):
    from app import store

    _setup(client)
    pid = store.create_project(name="p", path="/tmp/nowhere")["id"]
    job = store.create_job(pid, "system", name="Deploy to Staging", kind="deploy", steps=[{"command": "build"}],
                           environment_id=None, environment_ids=[], schedule=None, timezone="UTC", depends_on=[],
                           retries=0, retry_delay=60, notify_on="failure", enabled=True, pull_first=True,
                           alert_channel_ids=[], env_vars=[], next_run_at=None)
    _upgrade_legacy_data()
    after = store.get_job(job["id"])
    assert after["kind"] == "job" and after["name"] == "Build on merge: Staging"
    assert after["enabled"] is False and after["run_on_change"] is True
    assert after["steps"][1] == {"command": "build", "changed_only": True, "full_refresh": False}


def test_job_runs_no_longer_wait_for_approval(client):
    """The review is on the pull request: old approval settings are cleared and a waiting run is closed."""
    from app import store

    _setup(client)
    pid = store.create_project(name="p", path="/tmp/nowhere")["id"]
    env = store.create_environment(pid, name="Production", kind="production", branch="prod", target="prod",
                                   approval="changes", approvers=[{"type": "user", "id": 1}])
    job = store.create_job(pid, "system", name="Nightly", kind="job", steps=[{"command": "build"}],
                           environment_id=env["id"], environment_ids=[env["id"]], schedule=None, timezone="UTC",
                           depends_on=[], retries=0, retry_delay=60, notify_on="failure", enabled=True, pull_first=True,
                           alert_channel_ids=[], env_vars=[], next_run_at=None)
    jr = store.create_job_run(job, "manual", "ada", None, status="awaiting_approval", environment_id=env["id"])
    _upgrade_legacy_data()
    after = store.get_environment(env["id"])
    assert after["approval"] == "none" and after["approvers"] == []
    run = store.get_job_run(jr)
    assert run["status"] == "cancelled" and "no longer wait for approval" in run["error"]


def test_a_job_runs_in_one_environment(client, repo, fake_runs):
    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"}).json()
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    two = client.post(f"{base}/jobs", headers=H, json={
        "name": "Nightly", "steps": [{"command": "build"}], "environment_ids": [stage["id"], prod["id"]]})
    assert two.status_code == 400 and "one environment" in two.json()["detail"]

    job = client.post(f"{base}/jobs", headers=H, json={
        "name": "Nightly", "steps": [{"command": "build"}], "environment_ids": [prod["id"]]}).json()
    assert job["environment_ids"] == [prod["id"]]
    assert client.post(f"/api/jobs/{job['id']}/copy", headers=H, json={"environment_id": stage["id"]}).status_code in (404, 405)
    run = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    assert run["environment_id"] == prod["id"] and _done(client, run["id"])["status"] == "success"


def test_older_jobs_in_several_environments_are_split(client, repo, fake_runs):
    from app import jobs, store
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "main"}).json()
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    old = store.create_job(pid, "admin", name="Nightly", steps=[{"command": "build"}], environment_id=stage["id"],
                           environment_ids=[stage["id"], prod["id"]])
    after = store.create_job(pid, "admin", name="After", steps=[{"command": "test"}], environment_id=prod["id"],
                             environment_ids=[prod["id"]], depends_on=[old["id"]])
    in_stage = store.create_job_run(old, "manual", "admin", environment_id=stage["id"])
    in_prod = store.create_job_run(old, "manual", "admin", environment_id=prod["id"])

    assert jobs.split_multi_env_jobs() == 1
    assert store.get_job(old["id"])["environment_ids"] == [stage["id"]]
    copy = [j for j in store.list_jobs(pid) if j["name"] == "Nightly" and j["id"] != old["id"]][0]
    assert copy["environment_ids"] == [prod["id"]] and copy["steps"] == old["steps"]
    assert store.get_job_run(in_stage)["job_id"] == old["id"] and store.get_job_run(in_prod)["job_id"] == copy["id"]
    assert store.get_job(after["id"])["depends_on"] == [copy["id"]]
    assert jobs.split_multi_env_jobs() == 0  # nothing left to split


def test_your_work_lane_and_new_branches_start_from_staging(client, repo, fake_runs):
    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"})
    client.get(f"{base}/git/status")  # prepares the workspace
    client.post(f"{base}/git/switch", headers=H, json={"name": "stage"})
    mine = client.get(f"{base}/deploy").json()["lanes"][0]
    assert mine["branch"] == "stage" and mine["on_shared_branch"] == "Staging"  # warned: work on your own branch

    # staging moves on after the workspace last fetched: a new branch still starts from the latest stage
    _push_pipeline(repo, "stage", "weather")
    res = client.post(f"{base}/deploy/start-branch", headers=H, json={"name": "feature/x"})
    assert res.status_code == 200, res.text
    assert res.json() == {"branch": "feature/x", "from": "stage"}
    mine = client.get(f"{base}/deploy").json()["lanes"][0]
    assert mine["branch"] == "feature/x" and "on_shared_branch" not in mine and mine["last_subject"] == "add weather"
    assert client.post(f"{base}/deploy/start-branch", headers=H, json={"name": "bad name"}).status_code == 400


def test_dev_runs_install_missing_packages_first(client, repo, fake_runs):
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    path = client.get(f"{base}").json()["path"]
    from pathlib import Path

    (Path(path) / "packages.yml").write_text("packages:\n  - package: dbt-labs/dbt_utils\n    version: 1.3.0\n")
    assert client.post(f"{base}/runs", headers=H, json={"command": "build"}).status_code == 201
    assert [s[0] for s in fake_runs] == ["deps", "build"]
    fake_runs.clear()
    (Path(path) / "dbt_packages" / "dbt_utils").mkdir(parents=True)
    assert client.post(f"{base}/runs", headers=H, json={"command": "build"}).status_code == 201
    assert [s[0] for s in fake_runs] == ["build"]


def test_merge_refusals_say_what_to_do():
    from app.github_flow import _merge_hint

    msg = _merge_hint("GitHub: Repository rule violations found At least 1 approving review is required", "prod")
    assert "teammate" in msg and "prod" in msg
    assert _merge_hint("something else", "prod") == "something else"


def test_a_fresh_branch_has_nothing_to_send(client, repo, fake_runs):
    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"})
    client.get(f"{base}/git/status")
    assert client.post(f"{base}/deploy/start-branch", headers=H, json={"name": "feature/y"}).status_code == 200
    assert client.get(f"{base}/deploy").json()["lanes"][0]["new_commits"] == 0


def test_promote_after_a_squash_does_not_conflict_and_never_undoes_a_hotfix(monkeypatch):
    """prod was last promoted with a squash on GitHub, so stage and prod share an old base. A promote
    then comes from a branch with stage's code and prod recorded as merged, unless prod has its own change."""
    import pytest
    from app import github_flow
    trees = {"base": {"a.sql": "1"}, "stage": {"a.sql": "2", "b.sql": "1"}, "prod": {"a.sql": "2"}}
    calls = []

    def api(project, method, path, body=None, query=None):
        calls.append((method, path, body))
        if path.startswith("/git/ref/heads/"):
            return {"object": {"sha": path.rsplit("/", 1)[1]}}
        if path.startswith("/git/commits/"):
            return {"tree": {"sha": "t-" + path.rsplit("/", 1)[1]}}
        if path.startswith("/git/trees/"):
            return {"tree": [{"path": p, "sha": s, "type": "blob"} for p, s in trees[path.split("t-")[1]].items()]}
        if method == "POST" and path == "/git/commits":
            return {"sha": "synced"}
        if method == "PATCH" and path.startswith("/git/refs/"):
            raise github_flow.GitError("Reference does not exist")
        return {}

    monkeypatch.setattr(github_flow, "_api", api)
    a, b = {"name": "Staging", "branch": "stage"}, {"name": "Production", "branch": "prod"}
    assert github_flow._promote_head({}, a, b, "base") == "promote/stage-to-prod"
    commit = next(c for c in calls if c[:2] == ("POST", "/git/commits"))[2]
    assert commit["tree"] == "t-stage" and commit["parents"] == ["stage", "prod"]
    assert ("POST", "/git/refs", {"ref": "refs/heads/promote/stage-to-prod", "sha": "synced"}) in calls
    # prod only gained merge commits since: a plain pull request from stage merges cleanly
    trees["prod"] = dict(trees["base"])
    assert github_flow._promote_head({}, a, b, "base") == "stage"
    # a hotfix made only on prod would be undone: refused
    trees["prod"] = {"a.sql": "1", "fix.sql": "1"}
    with pytest.raises(github_flow.GitError, match="fix.sql"):
        github_flow._promote_head({}, a, b, "base")


def test_a_team_can_run_with_only_development_and_production(client, repo, fake_runs):
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"})
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"})
    assert prod.status_code in (200, 201), prod.text
    client.get(f"{base}/git/status")
    lanes = client.get(f"{base}/deploy").json()["lanes"]
    assert [lane["kind"] for lane in lanes] == ["development", "production"]
    assert lanes[1]["promote_from"] is None and lanes[1]["branch"] == "main"
    # new work starts from, and its pull request goes straight into, Production's branch
    res = client.post(f"{base}/deploy/start-branch", headers=H, json={"name": "feature/y"})
    assert res.status_code == 200 and res.json() == {"branch": "feature/y", "from": "main"}


def test_environments_can_be_any_chain_and_reordered(client, repo, fake_runs, monkeypatch):
    for b in ("qa", "uat"):
        sh("git", "checkout", "-b", b, cwd=repo)
        sh("git", "push", "origin", b, cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"})
    ids = {}
    for name, branch, kind in (("QA", "qa", "staging"), ("UAT", "uat", "staging"), ("Production", "main", "production")):
        res = client.post(f"{base}/environments", headers=H, json={"name": name, "kind": kind, "branch": branch})
        assert res.status_code == 201, res.text
        ids[name] = res.json()["id"]
    names = lambda: [e["name"] for e in client.get(f"{base}/environments").json()]  # noqa: E731
    assert names() == ["Development", "QA", "UAT", "Production"]
    lanes = client.get(f"{base}/deploy").json()["lanes"]
    assert [lane["name"] for lane in lanes] == ["Development", "QA", "UAT", "Production"]
    assert [(lane.get("promote_from") or {}).get("name") for lane in lanes[1:]] == [None, "QA", "UAT"]
    # one Production only
    assert client.post(f"{base}/environments", headers=H, json={"name": "Prod2", "kind": "production", "branch": "main"}).status_code == 400
    # reorder: UAT before QA, and the chain follows
    assert client.put(f"{base}/environments/order", headers=H, json={"ids": [ids["QA"]]}).status_code == 400
    assert client.put(f"{base}/environments/order", headers=H, json={"ids": [ids["UAT"], ids["QA"]]}).status_code == 200
    assert names() == ["Development", "UAT", "QA", "Production"]
    lanes = client.get(f"{base}/deploy").json()["lanes"]
    assert [(lane.get("promote_from") or {}).get("name") for lane in lanes[1:]] == [None, "UAT", "QA"]
    # an install can be locked to any environment by name
    monkeypatch.setenv("ELTMO_ENVIRONMENT", "uat")
    assert [e["name"] for e in client.get(f"{base}/environments").json()] == ["UAT"]
    monkeypatch.setenv("ELTMO_ENVIRONMENT", "stage")
    assert [e["name"] for e in client.get(f"{base}/environments").json()] == ["UAT"]  # first pre-production one


def test_switching_to_an_environment_pulls_its_latest_code(client, repo, fake_runs):
    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"})
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"}).json()
    url = f"/api/environments/{stage['id']}/refresh"
    assert client.post(url, headers=H).json()["state"] == "current"  # first look: clones the tip
    _push_pipeline(repo, "stage", "weather")  # a merge lands on the branch
    res = client.post(url, headers=H).json()
    assert res["state"] == "updated" and res["subject"] == "add weather" and res["head"] != res["previous"]
    assert client.post(url, headers=H).json()["state"] == "current"
    dev = client.post(f"/api/environments/{client.get(f'{base}/environments').json()[0]['id']}/refresh", headers=H)
    assert dev.json()["state"] == "none"


def test_jobs_install_new_or_changed_packages_first(client, repo, monkeypatch):
    from pathlib import Path

    from app import runner

    started: list[str] = []

    async def fake_start(view, command, **kw):
        started.append(command)
        if command == "deps":  # what dbt deps does: one folder per package
            (Path(view["path"]) / "dbt_packages" / "dbt_utils").mkdir(parents=True, exist_ok=True)
        return len(started)

    async def fake_wait(run_id, timeout=None):
        return "success"

    monkeypatch.setattr(runner, "start", fake_start)
    monkeypatch.setattr(runner, "wait", fake_wait)
    sh("git", "checkout", "-b", "stage", cwd=repo)
    (repo / "analytics" / "packages.yml").write_text("packages:\n  - package: dbt-labs/dbt_utils\n    version: 1.3.0\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-m", "add dbt_utils", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"}).json()
    job = client.post(f"{base}/jobs", headers=H, json={"name": "Build", "environment_ids": [stage["id"]],
                                                       "steps": [{"command": "build"}]}).json()

    def run_job():
        started.clear()
        res = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={})
        assert res.status_code in (200, 201, 202), res.text
        return _done(client, res.json()["id"])

    first = run_job()
    assert first["status"] == "success" and started == ["deps", "build", "docs generate"]  # the package arrived with the merge: installed first
    assert run_job()["status"] == "success" and started == ["build", "docs generate"]  # nothing changed: no second install
    # a version bump on the branch installs again
    sh("git", "checkout", "stage", cwd=repo)
    (repo / "analytics" / "packages.yml").write_text("packages:\n  - package: dbt-labs/dbt_utils\n    version: 1.3.1\n")
    sh("git", "commit", "-am", "bump dbt_utils", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    assert run_job()["status"] == "success" and started == ["deps", "build", "docs generate"]
    # a job that starts with its own deps step is left alone
    own = client.post(f"{base}/jobs", headers=H, json={"name": "Own deps", "environment_ids": [stage["id"]],
                                                       "steps": [{"command": "deps"}, {"command": "build"}]}).json()
    started.clear()
    res = client.post(f"/api/jobs/{own['id']}/trigger", headers=H, json={})
    _done(client, res.json()["id"])
    assert started == ["deps", "build", "docs generate"]
    # "Always run dbt deps first" installs even when nothing changed
    body = {"name": "Build", "environment_ids": [stage["id"]], "steps": [{"command": "build"}], "deps_first": True}
    assert client.put(f"/api/jobs/{job['id']}", headers=H, json=body).json()["deps_first"] is True
    assert run_job()["status"] == "success" and started == ["deps", "build", "docs generate"]


def test_deploy_warns_when_the_change_was_not_built_in_development(client, tmp_path, monkeypatch):
    import os
    import subprocess
    from datetime import datetime, timedelta, timezone

    from app import deploys, store, workspaces

    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "stage", str(origin)], check=True)
    repo = tmp_path / "repo"
    (repo / "proj" / "models").mkdir(parents=True)
    (repo / "proj" / "dbt_project.yml").write_text("name: p\n")
    def g(*a): subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *a], cwd=repo, check=True, capture_output=True)
    g("init", "-q", "-b", "stage"); g("add", "-A"); g("commit", "-qm", "init"); g("remote", "add", "origin", str(origin)); g("push", "-q", "origin", "stage")
    g("checkout", "-qb", "feature/x")
    project = {"id": 1, "path": str(repo / "proj"), "workspace": "w1"}
    monkeypatch.setattr(workspaces, "view", lambda p, u, create=False: p)
    runs: list[dict] = []
    monkeypatch.setattr(store, "list_runs", lambda pid, limit, workspace=None: runs)
    assert deploys._dev_build(project, None, "stage", "feature/x") is None  # nothing dbt-related changed
    (repo / "proj" / "models" / "m.sql").write_text("select 1")
    (repo / "README.md").write_text("docs")
    got = deploys._dev_build(project, None, "stage", "feature/x")
    assert got == {**got, "built": False, "changed": 1, "last_build": None}
    later = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    runs.append({"id": 9, "status": "success", "git_branch": "feature/x", "command": "dbt build --select m", "started_at": later})
    assert deploys._dev_build(project, None, "stage", "feature/x")["built"] is True
    os.utime(repo / "proj" / "models" / "m.sql", (9e9, 9e9))  # edited again after that build
    assert deploys._dev_build(project, None, "stage", "feature/x")["built"] is False


def test_a_squash_merged_branch_is_already_on_staging(client, repo, fake_runs):
    """GitHub's squash leaves the branch's commits 'new' although stage has the same code."""
    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"})
    client.get(f"{base}/git/status")
    assert client.post(f"{base}/deploy/start-branch", headers=H, json={"name": "feature/z"}).status_code == 200
    assert client.put(f"{base}/files/content", headers=H, json={"path": "models/z.sql", "content": "select 1\n"}).status_code == 200
    assert client.post(f"{base}/git/commit", headers=H, json={"message": "z"}).status_code == 200
    assert client.get(f"{base}/deploy").json()["lanes"][0]["new_commits"] == 1
    # the same code lands on stage as an unrelated squash commit
    sh("git", "checkout", "stage", cwd=repo)
    (repo / "analytics" / "models").mkdir(exist_ok=True)
    (repo / "analytics" / "models" / "z.sql").write_text("select 1\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "squash z", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    from app import git_ops
    git_ops.invalidate_fetches()  # pushed from outside the app: the 10 s fetch cache would not know
    lane = client.get(f"{base}/deploy").json()["lanes"][0]
    assert lane["new_commits"] == 0 and lane["already_on"] == "Staging"


def test_one_feature_goes_to_prod_on_its_own(monkeypatch):
    """A feature merged into stage becomes a branch off prod holding only its changes. A file another
    unpromoted feature also changed makes it refuse instead of dragging that feature along."""
    import pytest
    from app import github_flow
    base = {"a.sql": "a0", "shared.sql": "s0"}
    prod = dict(base)
    files = [{"filename": "new.sql", "status": "added", "sha": "n1"}, {"filename": "a.sql", "status": "modified", "sha": "a1"},
             {"filename": "old.sql", "status": "removed", "sha": "o0"}]
    state = {"files": files}
    calls = []

    def api(project, method, path, body=None, query=None):
        calls.append((method, path, body))
        if path == "/pulls/7":
            return {"merged_at": "t", "base": {"ref": "stage", "sha": "sb"}, "head": {"ref": "feature/x", "sha": "sh"}, "title": "Add x"}
        if path == "/pulls" and method == "GET":
            return []
        if path == "/pulls/7/files":
            return state["files"]
        if path.startswith("/git/ref/heads/"):
            return {"object": {"sha": "prod-sha"}}
        if path == "/compare/sb...sh":
            return {"merge_base_commit": {"sha": "mb"}}
        if path.startswith("/git/commits/"):
            return {"tree": {"sha": "t-" + path.rsplit("/", 1)[1]}}
        if path.startswith("/git/trees/t-"):
            sha = path.split("t-")[1]
            return {"tree": [{"path": p, "sha": s, "type": "blob", "mode": "100755" if p == "new.sql" else "100644"}
                             for p, s in {"prod-sha": prod, "mb": {**base, "old.sql": "o0"}, "sh": {}}[sha].items()]}
        if path == "/git/trees":
            return {"sha": "newtree"}
        if path == "/git/commits":
            return {"sha": "newcommit"}
        if method == "PATCH":
            raise github_flow.GitError("Reference does not exist")
        return {}

    monkeypatch.setattr(github_flow, "_api", api)
    monkeypatch.setattr(github_flow, "repo_of", lambda p: ("o", "r"))
    monkeypatch.setattr(github_flow, "_env_pair", lambda p, a, b: ({"name": "Staging", "branch": "stage"}, {"name": "Production", "branch": "prod"}))
    monkeypatch.setattr(github_flow, "create_pr", lambda project, title, body, base, head=None, **kw: {"number": 9, "head": head, "base": base, "body": body})
    prod["old.sql"] = "o0"
    out = github_flow.promote_feature({}, 1, 2, 7, None, None)
    tree = next(c for c in calls if c[1] == "/git/trees" and c[0] == "POST")[2]
    assert tree["base_tree"] == "t-prod-sha"
    assert {(e["path"], e["sha"]) for e in tree["tree"]} == {("new.sql", "n1"), ("a.sql", "a1"), ("old.sql", None)}
    assert next(e for e in tree["tree"] if e["path"] == "new.sql")["mode"] == "100644"  # head tree here has no entries
    assert out["head"] == "release/feature/x" and out["base"] == "prod"
    # another feature already changed a.sql in stage and was promoted differently: refuse
    prod["a.sql"] = "a-other"
    with pytest.raises(github_flow.GitError, match="a.sql"):
        github_flow.promote_feature({}, 1, 2, 7, None, None)
    # everything already there: nothing to send
    prod.update({"a.sql": "a1", "new.sql": "n1"})
    del prod["old.sql"]
    with pytest.raises(github_flow.GitError, match="already has everything"):
        github_flow.promote_feature({}, 1, 2, 7, None, None)


def test_feature_list_shows_only_what_prod_lacks_and_orders_overlaps(monkeypatch):
    from app import github_flow
    github_flow._features_cache.clear()
    prs = [{"number": 1, "title": "one", "merged_at": "2026-01-01", "head": {"ref": "f/one"}, "html_url": "u1", "user": None},
           {"number": 2, "title": "two", "merged_at": "2026-01-02", "head": {"ref": "f/two"}, "html_url": "u2", "user": None},
           {"number": 3, "title": "three", "merged_at": "2026-01-03", "head": {"ref": "f/three"}, "html_url": "u3", "user": None},
           {"number": 4, "title": "promote", "merged_at": "2026-01-04", "head": {"ref": "promote/stage-to-prod"}, "html_url": "u4", "user": None}]
    files = {1: [{"filename": "a.sql", "status": "added", "sha": "a1"}],
             2: [{"filename": "a.sql", "status": "modified", "sha": "a2"}, {"filename": "b.sql", "status": "added", "sha": "b1"}],
             3: [{"filename": "c.sql", "status": "added", "sha": "c1"}],
             5: [{"filename": "d.sql", "status": "added", "sha": "d1"}]}  # later changed again, both branches hold d2
    prs.insert(3, {"number": 5, "title": "five", "merged_at": "2026-01-03T12", "head": {"ref": "f/five"}, "html_url": "u5", "user": None})

    def api(project, method, path, body=None, query=None):
        if path.startswith("/git/ref/heads/"):
            return {"object": {"sha": path.rsplit("/", 1)[1]}}
        if path.startswith("/git/commits/"):
            return {"tree": {"sha": "t-" + path.rsplit("/", 1)[1]}}
        if path.startswith("/git/trees/t-stage"):
            return {"tree": [{"path": "a.sql", "sha": "a2", "type": "blob"}, {"path": "b.sql", "sha": "b1", "type": "blob"},
                             {"path": "c.sql", "sha": "c1", "type": "blob"}, {"path": "d.sql", "sha": "d2", "type": "blob"}]}
        if path.startswith("/git/trees/"):  # prod already has feature 3 and the latest d.sql
            return {"tree": [{"path": "c.sql", "sha": "c1", "type": "blob"}, {"path": "d.sql", "sha": "d2", "type": "blob"}]}
        if path == "/pulls" and query.get("state") == "closed":
            return prs
        if path == "/pulls":
            return []
        return files[int(path.split("/")[2])]

    monkeypatch.setattr(github_flow, "_api", api)
    monkeypatch.setattr(github_flow, "_env_pair", lambda p, a, b: ({"name": "Staging", "branch": "stage"}, {"name": "Production", "branch": "prod"}))
    out = github_flow.promote_features({"id": 1}, 1, 2)
    assert [f["number"] for f in out["features"]] == [1, 2]
    assert out["features"][1]["after"] == [1] and out["already_in"] == 2


def test_jobs_refresh_docs_after_the_steps_without_failing(client, repo, fake_runs, monkeypatch):
    from pathlib import Path

    from app import environments, runner, store

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()

    def run(steps):
        job = client.post(f"{base}/jobs", headers=H, json={
            "name": f"J{len(fake_runs)}{len(steps)}", "steps": steps, "environment_ids": [prod["id"]]}).json()
        fake_runs.clear()
        return _done(client, client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()["id"])

    assert run([{"command": "build"}, {"command": "test"}])["status"] == "success"
    assert [c for c, *_ in fake_runs][-2:] == ["test", "docs generate"]  # not only when build is the last step
    run([{"command": "test"}])
    assert "docs generate" in [c for c, *_ in fake_runs]  # no manifest here yet (these runs are faked), so make one
    target = Path(environments.checkout(store.get_project(pid), store.get_environment(prod["id"]))) / "target"
    target.mkdir(exist_ok=True)
    (target / "manifest.json").write_text("{}")
    run([{"command": "test"}])
    assert "docs generate" not in [c for c, *_ in fake_runs]
    run([{"command": "build"}, {"command": "docs generate"}])
    assert [c for c, *_ in fake_runs].count("docs generate") == 1

    async def broken_wait(run_id, timeout=None):
        return "error" if fake_runs[run_id - 1][0] == "docs generate" else "success"

    monkeypatch.setattr(runner, "wait", broken_wait)
    jr = run([{"command": "build"}])
    assert jr["status"] == "success" and "docs refresh" in (jr["error"] or "")
