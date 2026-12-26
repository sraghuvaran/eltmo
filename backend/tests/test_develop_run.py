"""Run dbt from Develop against Staging or Production: each environment says who may, and which code runs."""
from __future__ import annotations

from test_enterprise import H, _login, _setup, repo, sh, _close_clients  # noqa: F401
from test_environments import _run, client  # noqa: F401


def test_run_from_develop_setting(client, repo):
    from app import main

    sh("git", "checkout", "-b", "stage", cwd=repo)
    (repo / "analytics" / "models" / "stage_only.sql").write_text("select 1 as one\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-m", "stage model", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    dev = _login(main.app, "dev", "password-123")
    for target in ("staging", "prod"):
        assert client.put(f"{base}/connections/{target}", headers=H,
                          json={"type": "duckdb", "fields": {"path": f"{target}.duckdb", "threads": 2}}).status_code == 200
    envs = f"{base}/environments"
    client.post(envs, headers=H, json={"name": "Development", "kind": "development", "target": "dev"})
    stage = client.post(envs, headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage",
                                               "target": "staging"}).json()
    prod = client.post(envs, headers=H, json={"name": "Production", "kind": "production", "branch": "main",
                                              "target": "prod"}).json()
    assert stage["develop_run"] == "admin" and prod["develop_run"] == "off"

    def edit(env, **fields):
        body = {k: env[k] for k in ("name", "kind", "branch", "target")}
        res = client.put(f"/api/environments/{env['id']}", headers=H, json={**body, **fields})
        assert res.status_code == 200, res.text
        return res.json()

    def switch(c, branch):
        res = c.post(f"{base}/git/switch", headers=H, json={"name": branch})
        assert res.status_code == 200, res.text

    # on a feature branch (not an environment's branch) everything goes to Development
    assert dev.get(f"{base}/runs/destination").json()["environment"] is None
    # a hand-typed --target cannot pick Staging's connection
    res = dev.post(f"{base}/runs", headers=H, json={"command": "build", "target": "staging", "select": "orders"})
    assert res.status_code == 403 and "follow the branch" in res.json()["detail"]
    res = client.post(f"{base}/runs", headers=H, json={"command": "build", "target": "prod"})
    assert res.status_code == 403

    # on stage, Staging admits only admins by default: a developer's runs still go to Development
    switch(dev, "stage")
    d = dev.get(f"{base}/runs/destination").json()
    assert d["environment"] is None and "only admins" in d["note"]
    run = _run(dev, pid, command="compile")
    assert "--target staging" not in run["command"]

    # an admin on stage runs against Staging, with the code of that branch, and it is audited
    switch(client, "stage")
    assert client.get(f"{base}/runs/destination").json()["environment"] == "Staging"
    run = _run(client, pid, command="build", select="stage_only")
    assert run["status"] == "success", run["log"][-2000:]
    assert "--target staging" in run["command"] and run["git_branch"] == "stage"
    audit = client.get("/api/audit", headers=H).json()
    rows = audit["rows"] if isinstance(audit, dict) else audit
    assert any(r["method"] == "RUN" and "on Staging (branch stage" in (r.get("detail") or "") for r in rows)

    # the team lets developers in, with their own login (own schema)
    edit(stage, develop_run="developer")
    assert dev.get(f"{base}/runs/destination").json()["environment"] == "Staging"
    assert dev.put(f"{base}/env-credentials/{stage['id']}", headers=H, json={"schema": "bad schema"}).status_code == 400
    assert dev.put(f"{base}/env-credentials/{stage['id']}", headers=H,
                   json={"schema": "dbt_dev_stage"}).json()["fields"] == {"schema": "dbt_dev_stage"}
    run = _run(dev, pid, command="seed")
    assert run["status"] == "success", run["log"][-2000:]
    assert "--target staging" in run["command"] and "dbt_dev_stage." in run["log"], run["log"][-2000:]
    assert dev.delete(f"{base}/env-credentials/{stage['id']}", headers=H).status_code == 204

    # Production stays off even for admins, until a team opens it
    switch(client, "main")
    d = client.get(f"{base}/runs/destination").json()
    assert d["environment"] is None and "turned off for Production" in d["note"]
    assert "--target prod" not in _run(client, pid, command="compile")["command"]
    edit(prod, develop_run="admin")
    assert client.get(f"{base}/runs/destination").json()["environment"] == "Production"
    switch(dev, "main")
    d = dev.get(f"{base}/runs/destination").json()
    assert d["environment"] is None and "only admins" in d["note"]  # Production lets admins only
    bad = client.put(f"/api/environments/{stage['id']}", headers=H,
                     json={**{k: stage[k] for k in ("name", "kind", "branch", "target")}, "develop_run": "everyone"})
    assert bad.status_code == 400


def test_run_never_uses_another_environments_connection(client, repo, monkeypatch):
    from app import main

    sh("git", "checkout", "-b", "stage", cwd=repo)
    sh("git", "push", "origin", "stage", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)

    monkeypatch.delenv("ELTMO_ALLOW_SHARED_DATABASE")

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    for target, path in (("staging", "staging.duckdb"), ("prod", "prod.duckdb")):
        client.put(f"{base}/connections/{target}", headers=H,
                   json={"type": "duckdb", "fields": {"path": path, "threads": 2}})
    envs = f"{base}/environments"
    client.post(envs, headers=H, json={"name": "Development", "kind": "development", "target": "dev"})
    stage = client.post(envs, headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage",
                                               "target": "staging", "develop_run": "developer"}).json()
    client.post(envs, headers=H, json={"name": "Production", "kind": "production", "branch": "main",
                                       "target": "prod"})
    res = client.post(f"{base}/git/switch", headers=H, json={"name": "main"})
    assert res.status_code == 200, res.text
    client.put(f"/api/environments/{stage['id']}", headers=H,
               json={"name": "Staging", "kind": "staging", "branch": "main", "target": "staging", "develop_run": "admin"})
    client.put(f"/api/environments/{stage['id']}", headers=H,
               json={"name": "Staging", "kind": "staging", "branch": "stage", "target": "staging", "develop_run": "admin"})
    client.post(f"{base}/git/switch", headers=H, json={"name": "stage"})
    # extra environment variables could repoint the connection: refused on a run against Staging
    res = client.post(f"{base}/runs", headers=H, json={"command": "compile",
                                                       "env_vars": [{"name": "PGHOST", "value": "prod"}]})
    assert res.status_code == 400 and "Extra environment variables" in res.json()["detail"]
    # Staging pointed at Production's database (after the fact): refused, whatever the connection is called
    client.put(f"{base}/connections/staging", headers=H,
               json={"type": "duckdb", "fields": {"path": "prod.duckdb", "threads": 2}})
    res = client.post(f"{base}/runs", headers=H, json={"command": "compile"})
    assert res.status_code == 403 and "same database as Production" in res.json()["detail"]
    client.put(f"{base}/connections/staging", headers=H,
               json={"type": "duckdb", "fields": {"path": "staging.duckdb", "threads": 2}})
    run = _run(client, pid, command="compile")
    assert run["status"] == "success" and "--target staging" in run["command"]
