"""Roles per project and per environment, teams, restricted projects, who runs production jobs
and each environment's deployment history."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from test_enterprise import H, _close_clients, _login, _setup, _wait_job_run, _why, repo, sh  # noqa: F401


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


def test_roles_per_environment_approvals_and_history(client, repo):
    from app import main

    _setup(client)  # ada (admin), dev (developer), val (viewer)
    for name, role in (("rae", "developer"), ("lead", "viewer")):
        assert client.post("/api/users", headers=H, json={"username": name, "role": role,
                                                          "password": "password-123"}).status_code == 201
    users = {u["username"]: u["id"] for u in client.get("/api/users").json()}
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    assert client.put(f"{base}/connections/prod", headers=H,
                      json={"type": "duckdb", "fields": {"path": "prod.duckdb", "threads": 2}}).status_code == 200
    devenv = client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"}).json()
    prod = client.post(f"{base}/environments", headers=H, json={
        "name": "Production", "kind": "production", "branch": "main", "target": "prod"}).json()
    dev, val, rae, lead = (_login(main.app, n, "password-123") for n in ("dev", "val", "rae", "lead"))

    # teams are managed by admins only
    assert dev.post("/api/teams", headers=H, json={"name": "x"}).status_code == 403
    team = client.post("/api/teams", headers=H, json={"name": "Release managers",
                                                      "member_ids": [users["lead"]]}).json()
    assert [m["username"] for m in team["members"]] == ["lead"]
    assert client.post("/api/teams", headers=H, json={"name": "release managers"}).status_code == 400

    # developer in development, viewer in production
    res = client.post(f"{base}/grants", headers=H, json={"principal": "user", "principal_id": users["dev"],
                                                         "role": "viewer", "environment_id": prod["id"]})
    assert res.status_code == 201, res.text
    job = client.post(f"{base}/jobs", headers=H, json={"name": "Deploy prod", "environment_id": prod["id"],
                                                       "steps": [{"command": "seed"}, {"command": "build"}]}).json()
    ph = {**H, "X-Eltmo-Environment": str(prod["id"])}
    me = dev.get(base).json()
    assert me["my_role"] == "developer" and me["my_roles"]["environments"][str(prod["id"])] == "viewer"
    assert dev.get(base, headers=ph).json()["my_role"] == "viewer"
    denied = dev.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={})
    assert denied.status_code == 403 and "in Production" in denied.json()["detail"]
    assert [j["my_role"] for j in dev.get(f"{base}/jobs").json()] == ["viewer"]
    # rae (a developer) may still run production jobs; the viewer gets developer rights in dev only
    client.post(f"{base}/grants", headers=H, json={"principal": "user", "principal_id": users["val"],
                                                   "role": "developer", "environment_id": devenv["id"]})
    assert val.get(base).json()["my_role"] == "developer"
    assert val.get(base, headers=ph).json()["my_role"] == "viewer"

    # a project admin grant: manages this project's access, not global settings or projects
    client.post(f"{base}/grants", headers=H, json={"principal": "team", "principal_id": team["id"], "role": "admin"})
    assert lead.get(f"{base}/access").status_code == 200
    assert lead.patch(base, headers=H, json={"name": "x"}).status_code == 403
    assert lead.put("/api/settings", headers=H, json={}).status_code == 403
    assert dev.get(f"{base}/access").status_code == 403

    # restricted projects are hidden from people without a grant
    assert client.put(f"{base}/access", headers=H, json={"restricted": True}).json()["restricted"]
    assert rae.get("/api/projects").json() == [] and rae.get(base).status_code == 404
    assert [p["id"] for p in dev.get("/api/projects").json()] == [pid]  # has an environment grant
    client.put(f"{base}/access", headers=H, json={"restricted": False})

    # production runs need no sign-off (the review is on the pull request), but only admins run them by hand
    prod_cfg = {k: prod[k] for k in ("name", "kind", "branch", "target")}
    res = client.put(f"/api/environments/{prod['id']}", headers=H, json={
        **prod_cfg, "approval": "changes", "approvers": [{"type": "team", "id": team["id"]}], "approvals_needed": 1})
    assert res.status_code == 200 and res.json()["approval"] == "none" and res.json()["approvers"] == []
    assert rae.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).status_code == 403
    first = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    assert first["status"] in ("queued", "running") and first["commit_sha"]
    assert _wait_job_run(client, first["id"])["status"] == "success"
    again = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    assert _wait_job_run(client, again["id"])["status"] == "success"
    (repo / "analytics" / "models" / "new_model.sql").write_text("select 1 as id\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-m", "Add new_model", cwd=repo)
    sh("git", "push", "origin", "main", cwd=repo)
    latest_run = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    assert latest_run["status"] in ("queued", "running") and latest_run["commit_message"] == "Add new_model"
    assert _wait_job_run(client, latest_run["id"])["status"] == "success"

    # history: what was deployed, when and by whom
    deadline = time.time() + 10  # the entry is written just after the run itself is marked finished
    while True:
        hist = val.get(f"/api/environments/{prod['id']}/history").json()
        deps = hist["deployments"]
        if len(deps) == 3 or time.time() > deadline:
            break
        time.sleep(0.1)
    assert len(deps) == 3 and all(d["status"] == "success" for d in deps)
    latest = deps[0]
    assert latest["triggered_by"] == "ada"
    assert [c["subject"] for c in latest["commits"]] == ["Add new_model"]
    assert {"status": "A", "path": "analytics/models/new_model.sql"} in latest["files"]
    assert deps[1]["commits"] == [] and deps[2]["previous_sha"] is None
    assert any(c["path"] == f"/api/environments/{prod['id']}" for c in hist["settings_changes"])
    changes = val.get(f"{base}/deployments", params={"changes_only": True}).json()
    assert [d["id"] for d in changes] == [deps[0]["id"], deps[2]["id"]]

    # removing a grant restores the global role
    gid = next(g["id"] for g in client.get(f"{base}/access").json()["grants"]
               if g["principal_name"] == "dev" and g["environment_id"] == prod["id"])
    client.delete(f"/api/grants/{gid}", headers=H)
    assert dev.get(base, headers=ph).json()["my_role"] == "developer"


def test_assign_projects_to_people_teams_and_sso_groups(client, repo):
    from app import main, sso, store

    _setup(client)
    users = {u["username"]: u["id"] for u in client.get("/api/users").json()}
    a = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    team = client.post("/api/teams", headers=H, json={"name": "Finance", "member_ids": [users["val"]]}).json()
    dev, val = (_login(main.app, n, "password-123") for n in ("dev", "val"))

    # only admins use the assignment view
    assert dev.get("/api/assignments").status_code == 403
    data = client.get("/api/assignments").json()
    assert [p["id"] for p in data["projects"]] == [a] and data["grants"] == []

    # new projects can be hidden from everyone who is not assigned
    assert client.put("/api/assignments/defaults", headers=H, json={"restricted_by_default": True}).json()["restricted_by_default"]
    b = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics"), "name": "second"}).json()["id"]
    assert [p["id"] for p in dev.get("/api/projects").json()] == [a]

    # assign a person and a team, in bulk
    res = client.put("/api/assignments", headers=H, json={"principal": "user", "principal_id": users["dev"],
                                                          "projects": {str(b): "developer", str(a): "viewer"}})
    assert res.status_code == 200, res.text
    assert {p["id"] for p in dev.get("/api/projects").json()} == {a, b}
    assert dev.get(f"/api/projects/{b}").json()["my_role"] == "developer"
    assert client.put("/api/assignments", headers=H, json={"principal": "team", "principal_id": team["id"],
                                                           "projects": {str(b): "viewer"}}).status_code == 200
    assert b in [p["id"] for p in val.get("/api/projects").json()]
    assert client.put("/api/assignments", headers=H, json={"principal": "user", "principal_id": users["dev"],
                                                           "projects": {str(b): "owner"}}).status_code == 400
    # removing access
    client.put("/api/assignments", headers=H, json={"principal": "user", "principal_id": users["dev"],
                                                    "projects": {str(b): None}})
    assert [p["id"] for p in dev.get("/api/projects").json()] == [a]

    # changes are in the audit log in words
    details = [r["detail"] for r in client.get("/api/audit").json() if r["path"].startswith("/api/assignments")]
    assert any("assigned dev" in (d or "") and "developer in second" in d for d in details)
    assert any("removed from second" in (d or "") for d in details)

    # SSO group -> project role
    cfg = {"project_groups": [{"group": "analytics-eng", "project_id": b, "role": "developer"},
                              {"group": "everyone", "project_id": b, "role": "viewer"}]}
    assert client.put("/api/sso", headers=H, json=cfg).status_code == 200
    assert client.put("/api/sso", headers=H, json={"project_groups": [{"group": "x", "project_id": 999, "role": "admin"}]}).status_code == 400
    user = store.get_user(users["dev"])
    sso.sync(user, ["Analytics-Eng", "everyone"])
    assert dev.get(f"/api/projects/{b}").json()["my_role"] == "developer"
    grants = [g for g in store.list_grants(b) if g["principal_id"] == users["dev"]]
    assert [(g["role"], g["source"]) for g in grants] == [("developer", "sso")]
    sso.sync(store.get_user(users["dev"]), [])  # leaves the group: access goes
    assert [p["id"] for p in dev.get("/api/projects").json()] == [a]
    # a grant made by hand is never replaced by a group rule
    client.put("/api/assignments", headers=H, json={"principal": "user", "principal_id": users["dev"], "projects": {str(b): "viewer"}})
    sso.sync(store.get_user(users["dev"]), ["analytics-eng"])
    assert dev.get(f"/api/projects/{b}").json()["my_role"] == "viewer"


def test_developers_schedule_jobs_in_development_only(client, repo):
    from app import main

    _setup(client)  # ada (admin), dev (developer), val (viewer)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    devenv = client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"}).json()
    prod = client.post(f"{base}/environments", headers=H, json={
        "name": "Production", "kind": "production", "branch": "main"}).json()
    dev, val = (_login(main.app, n, "password-123") for n in ("dev", "val"))
    body = {"name": "Nightly dev", "environment_id": devenv["id"], "schedule": "0 3 * * *",
            "steps": [{"command": "build"}]}

    made = dev.post(f"{base}/jobs", headers=H, json=body)
    assert made.status_code == 201, made.text
    job_id = made.json()["id"]
    assert made.json()["schedule"] == "0 3 * * *"
    # stage and production stay with admins; a job with no environment is not allowed at all
    res = dev.post(f"{base}/jobs", headers=H, json={**body, "name": "x", "environment_id": prod["id"]})
    assert res.status_code == 403, res.text
    assert "development environment" in res.json()["detail"]
    assert dev.post(f"{base}/jobs", headers=H, json={**body, "name": "x", "environment_id": None}).status_code == 400
    # a viewer cannot schedule anything
    assert val.post(f"{base}/jobs", headers=H, json={**body, "name": "v"}).status_code == 403
    # a developer can change and delete a dev job, but not move it to production
    assert dev.put(f"/api/jobs/{job_id}", headers=H, json={**body, "schedule": "0 4 * * *"}).status_code == 200
    assert dev.put(f"/api/jobs/{job_id}", headers=H, json={**body, "environment_id": prod["id"]}).status_code == 403
    # and cannot touch an admin's production job
    prod_job = client.post(f"{base}/jobs", headers=H, json={**body, "name": "Prod", "environment_id": prod["id"]}).json()
    assert dev.put(f"/api/jobs/{prod_job['id']}", headers=H, json={**body, "environment_id": devenv["id"]}).status_code == 403
    assert dev.delete(f"/api/jobs/{prod_job['id']}", headers=H).status_code == 403
    assert val.delete(f"/api/jobs/{job_id}", headers=H).status_code == 403
    assert dev.delete(f"/api/jobs/{job_id}", headers=H).status_code == 204


def test_consumer_reads_production_only(client, repo):
    from app import main

    _setup(client)
    assert client.post("/api/users", headers=H, json={"username": "biz", "role": "consumer",
                                                      "password": "password-123"}).status_code == 201
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"})
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "main"}).json()
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    biz = _login(main.app, "biz", "password-123")
    ph = {**H, "X-Eltmo-Environment": str(prod["id"])}
    # sees the project and only Production
    assert [p["id"] for p in biz.get("/api/projects").json()] == [pid]
    envs = biz.get(f"{base}/environments").json()
    assert [e["name"] for e in envs] == ["Production"] and "env_vars" not in envs[0]
    # may browse and query Production
    assert biz.get(f"{base}/catalog", headers=ph).status_code != 403
    assert biz.get(f"{base}/lineage", headers=ph).status_code != 403
    # but not Development or Staging, and nothing that writes or administers
    assert biz.get(f"{base}/catalog").status_code == 403
    assert biz.get(f"{base}/catalog", headers={**H, "X-Eltmo-Environment": str(stage["id"])}).status_code == 403
    for method, path in (("get", f"{base}/jobs"), ("get", f"{base}/runs"), ("get", f"{base}/git/status"),
                         ("get", f"{base}/deploy"), ("get", "/api/users")):
        assert getattr(biz, method)(path, headers=ph).status_code == 403, path
    assert biz.get(f"{base}/monitor", headers=ph).status_code != 403
    assert biz.get(f"{base}/governance", headers=ph).status_code != 403
    assert biz.post(f"{base}/monitor/action", headers=ph, json={"key": "x", "action": "acknowledge"}).status_code == 403
    assert biz.put(f"{base}/files/content", headers=ph, json={"path": "x.sql", "content": ""}).status_code == 403
    assert biz.post(f"{base}/sql/run", headers=ph, json={"sql": "select 1"}).status_code != 403
    assert biz.get(f"{base}/ide/completions", headers=ph).status_code != 403  # the SQL page autocompletes from it
    assert biz.post(f"{base}/sql/saved", headers=ph, json={"name": "q", "sql": "select 1"}).status_code == 403
    # a viewer runs SQL wherever they can look, and saves and removes only their own queries
    client.post("/api/users", headers=H, json={"username": "looker", "password": "password-123", "role": "viewer"})
    looker = _login(main.app, "looker", "password-123")
    for head in (H, ph, {**H, "X-Eltmo-Environment": str(stage["id"])}):
        assert looker.post(f"{base}/sql/run", headers=head, json={"sql": "select 1"}).status_code != 403
    assert looker.post(f"{base}/sql/run", headers=ph, json={"sql": "delete from x"}).status_code == 400
    mine = looker.post(f"{base}/sql/saved", headers=H, json={"name": "mine", "sql": "select 1"}).json()["id"]
    theirs = client.post(f"{base}/sql/saved", headers=H, json={"name": "t", "sql": "select 2", "shared": True}).json()["id"]
    assert looker.delete(f"/api/sql/saved/{theirs}", headers=H).status_code == 403
    assert looker.delete(f"/api/sql/saved/{mine}", headers=H).status_code == 204
    # a project with no Production environment has nothing for a Consumer: it is not listed
    empty = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics"), "name": "Empty"})
    if empty.status_code == 201:
        assert empty.json()["id"] not in [p["id"] for p in biz.get("/api/projects").json()]


def test_locked_install_serves_one_environment(client, repo, monkeypatch):
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"})
    client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "main"})
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    assert len(client.get(f"{base}/environments").json()) == 3
    assert client.get("/api/auth/me").json()["locked_environment"] is None
    monkeypatch.setenv("ELTMO_ENVIRONMENT", "prod")
    assert client.get("/api/auth/me").json()["locked_environment"] == "production"
    assert [e["name"] for e in client.get(f"{base}/environments").json()] == ["Production"]
    # whatever the browser asks for, requests are about Production and code is read-only
    got = client.get(base, headers={**H, "X-Eltmo-Environment": "0"}).json()
    assert got["environment"]["id"] == prod["id"]
    res = client.put(f"{base}/files/content", headers=H, json={"path": "x.sql", "content": ""})
    assert res.status_code == 403 and "read-only" in res.json()["detail"]
    # only this environment's jobs are listed
    monkeypatch.delenv("ELTMO_ENVIRONMENT")
    stage = next(e for e in client.get(f"{base}/environments").json() if e["kind"] == "staging")
    for name, env in (("Staging job", stage["id"]), ("Prod job", prod["id"])):
        assert client.post(f"{base}/jobs", headers=H, json={"name": name, "environment_id": env,
                                                           "steps": [{"command": "build"}]}).status_code == 201
    assert len(client.get(f"{base}/jobs").json()) == 2
    monkeypatch.setenv("ELTMO_ENVIRONMENT", "prod")
    assert [j["name"] for j in client.get(f"{base}/jobs").json()] == ["Prod job"]


def test_sidebar_pages_per_role_and_environment(client, repo):
    from app import main

    _setup(client)
    assert client.post("/api/users", headers=H, json={"username": "viewer9", "role": "viewer",
                                                      "password": "password-123"}).status_code == 201
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    dev = client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"}).json()
    qa = client.post(f"{base}/environments", headers=H, json={"name": "QA", "kind": "staging", "branch": "main"}).json()
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    url = f"{base}/page-access"
    got = client.get(url, headers=H).json()
    assert [e["name"] for e in got["environments"]] == ["Development", "QA", "Production"]
    # defaults: nothing hidden; pages that ignore the picker (Develop, Git, Deploy, Jobs...) follow Development's row
    assert got["hidden"][str(prod["id"])]["viewer"] == [] and got["hidden"][str(prod["id"])]["admin"] == []
    assert "git" in got["own_work"] and "jobs" not in got["own_work"]
    assert got["hidden"][str(dev["id"])]["developer"] == [] and not got["customized"]
    # an admin changes it for one environment: developers keep Git in QA
    saved = client.put(url, headers=H, json={"hidden": {str(qa["id"]): {"developer": ["develop"]}}}).json()
    assert saved["hidden"][str(qa["id"])]["developer"] == ["develop"] and saved["customized"]
    assert saved["hidden"][str(prod["id"])]["viewer"] == got["hidden"][str(prod["id"])]["viewer"]
    # bad input is refused, and admins cannot hide Access from themselves
    assert client.put(url, headers=H, json={"hidden": {str(qa["id"]): {"viewer": ["nope"]}}}).status_code == 400
    assert client.put(url, headers=H, json={"hidden": {"999": {"viewer": []}}}).status_code == 400
    assert client.put(url, headers=H, json={"hidden": {str(qa["id"]): {"admin": ["access"]}}}).status_code == 400
    # a viewer may read the matrix but not change it
    viewer = _login(main.app, "viewer9", "password-123")
    assert viewer.get(url).status_code == 200
    assert viewer.put(url, headers=H, json={"reset": True}).status_code == 403
    assert client.put(url, headers=H, json={"reset": True}).json()["customized"] is False


def test_project_settings_ignore_the_picked_environment(client, repo):
    from app import main

    _setup(client)
    uid = client.post("/api/users", headers=H, json={"username": "lead", "role": "viewer",
                                                     "password": "password-123"}).json()["id"]
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"})
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    # admin of the project, but only a viewer in Production
    client.post(f"{base}/grants", headers=H, json={"principal": "user", "principal_id": uid, "role": "admin"})
    client.post(f"{base}/grants", headers=H, json={"principal": "user", "principal_id": uid, "role": "viewer",
                                                   "environment_id": prod["id"]})
    lead = _login(main.app, "lead", "password-123")
    ph = {**H, "X-Eltmo-Environment": str(prod["id"])}
    # settings answer to the project role, in any environment, and are not read-only there
    assert lead.get(f"{base}/access", headers=ph).status_code == 200
    assert lead.put(f"{base}/page-access", headers=ph, json={"reset": True}).status_code == 200
    assert client.put(f"{base}/page-access", headers=ph, json={"reset": True}).status_code == 200
    res = lead.put(f"{base}/governance/settings", headers=ph, json={})
    assert "read-only" not in res.text and res.status_code != 403
    # data and code still follow the environment: only a viewer in Production
    assert lead.put(f"{base}/files/content", headers=ph, json={"path": "x.sql", "content": ""}).status_code == 403
    assert client.put(f"{base}/files/content", headers=ph, json={"path": "x.sql", "content": ""}).status_code == 403


def test_consumer_sees_granted_environments_besides_production(client, repo):
    from app import main

    _setup(client)
    uid = client.post("/api/users", headers=H, json={"username": "biz2", "role": "consumer",
                                                     "password": "password-123"}).json()["id"]
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"})
    qa = client.post(f"{base}/environments", headers=H, json={"name": "QA", "kind": "staging", "branch": "main"}).json()
    client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"})
    biz = _login(main.app, "biz2", "password-123")
    qh = {**H, "X-Eltmo-Environment": str(qa["id"])}
    assert [e["name"] for e in biz.get(f"{base}/environments").json()] == ["Production"]
    assert biz.get(f"{base}/catalog", headers=qh).status_code == 403
    client.post(f"{base}/grants", headers=H, json={"principal": "user", "principal_id": uid, "role": "consumer",
                                                   "environment_id": qa["id"]})
    assert [e["name"] for e in biz.get(f"{base}/environments").json()] == ["QA", "Production"]
    assert biz.get(f"{base}/catalog", headers=qh).status_code != 403
    assert biz.get(f"{base}/jobs", headers=qh).status_code == 403


def test_every_project_route_is_either_project_wide_or_per_environment():
    """A new endpoint must be put in one group in auth.py, so a settings page cannot start depending on
    the environment picker (deploy keys did once)."""
    from app import auth, main

    seen = {}
    for route in main.app.routes:
        path = getattr(route, "path", "")
        if path.startswith("/api/projects/{project_id}/"):
            seen[path.split("/")[4]] = path
    unknown = {seg: path for seg, path in seen.items()
               if seg not in auth.PROJECT_WIDE_SEGMENTS and seg not in auth.PER_ENV_SEGMENTS}
    assert not unknown, f"Decide whether {sorted(unknown.values())} follows the environment picker: add its first path " \
                        "segment to PROJECT_WIDE_SEGMENTS (a setting) or PER_ENV_SEGMENTS (code or data) in auth.py"
    # every admin write under a per-environment segment still ignores the picker only if listed; settings never follow it
    for method, path in (("PUT", "/api/projects/{project_id}/governance/settings"),
                         ("POST", "/api/projects/{project_id}/deploy-key"),
                         ("PUT", "/api/projects/{project_id}/limits"),
                         ("PATCH", "/api/projects/{project_id}"),
                         ("POST", "/api/projects/{project_id}/github-access/test")):
        assert auth.follows_project_not_env(method, path), (method, path)
    for method, path in (("GET", "/api/projects/{project_id}/catalog"), ("PUT", "/api/projects/{project_id}/files/content"),
                         ("GET", "/api/projects/{project_id}/environments"), ("GET", "/api/projects/{project_id}/page-access")):
        assert not auth.follows_project_not_env(method, path), (method, path)


def test_deploy_keys_and_github_setup_answer_to_the_project_role(client, repo):
    from app import main

    _setup(client)
    uid = client.post("/api/users", headers=H, json={"username": "keeper", "role": "viewer",
                                                     "password": "password-123"}).json()["id"]
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"})
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    client.post(f"{base}/grants", headers=H, json={"principal": "user", "principal_id": uid, "role": "admin"})
    client.post(f"{base}/grants", headers=H, json={"principal": "user", "principal_id": uid, "role": "viewer",
                                                   "environment_id": prod["id"]})
    keeper = _login(main.app, "keeper", "password-123")
    ph = {**H, "X-Eltmo-Environment": str(prod["id"])}
    for method, path in (("get", f"{base}/github-access"), ("post", f"{base}/github-access/test"), ("post", f"{base}/deploy-key"),
                         ("delete", f"{base}/deploy-key"), ("put", f"{base}/governance/settings"),
                         ("put", f"{base}/limits")):
        res = getattr(keeper, method)(path, headers=ph, **({"json": {}} if method == "put" else {}))
        # a project admin who is a viewer in Production: never refused for the role or as read-only
        assert res.status_code != 403 or "read-only" not in res.text and "needs the" not in res.text, (method, path, res.text)
    # while code in that environment is still off limits
    assert keeper.put(f"{base}/files/content", headers=ph, json={"path": "x.sql", "content": ""}).status_code == 403


def test_who_may_merge_into_each_environment(client, repo):
    from app import auth, environments, main, store

    _setup(client)
    assert client.post("/api/users", headers=H, json={"username": "dev7", "role": "developer",
                                                      "password": "password-123"}).status_code == 201
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"})
    qa = client.post(f"{base}/environments", headers=H, json={"name": "QA", "kind": "staging", "branch": "main"}).json()
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    # defaults: developers merge into the environments before Production, admins into Production
    assert qa["merge_role"] == "developer" and prod["merge_role"] == "admin"
    body = {k: qa[k] for k in ("name", "kind", "branch")}
    assert client.put(f"/api/environments/{qa['id']}", headers=H, json={**body, "merge_role": "boss"}).status_code == 400
    assert client.put(f"/api/environments/{qa['id']}", headers=H, json={**body, "merge_role": "admin"}).json()["merge_role"] == "admin"
    dev = store.get_user_by_username("dev7") if hasattr(store, "get_user_by_username") else None
    user = dev or next(u for u in store.list_users() if u["username"] == "dev7")
    auth.set_current(user)
    try:
        can = main._can_admin_env(pid)
        assert not can(store.get_environment(qa["id"])) and not can(store.get_environment(prod["id"]))
        store.update_environment(qa["id"], merge_role=None)
        assert can(store.get_environment(qa["id"])) and environments.merge_role(store.get_environment(qa["id"])) == "developer"
    finally:
        auth.set_current(None)
