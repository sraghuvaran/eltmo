"""Edit, delete and run rights found missing in the walk through the whole team workflow."""
from __future__ import annotations

from fastapi.testclient import TestClient

from test_deploys import _done, client, fake_runs  # noqa: F401
from test_enterprise import H, _setup, repo, sh  # noqa: F401


def _project(client, repo):  # noqa: F811
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    return pid, f"/api/projects/{pid}"


def test_only_admins_rerun_or_cancel_production_runs(client, repo, fake_runs):  # noqa: F811
    from app import store

    pid, base = _project(client, repo)
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    job = client.post(f"{base}/jobs", headers=H, json={"name": "Daily", "environment_ids": [prod["id"]], "steps": [{"command": "build"}]}).json()
    jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H).json()
    _done(client, jr["id"])
    store.update_job_run(jr["id"], status="error")
    step = store.create_run(pid, "dbt build", source="job", job_run_id=jr["id"])
    with TestClient(client.app) as dev:
        assert dev.post("/api/auth/login", json={"username": "dev", "password": "password-123"}).status_code == 200
        for url in (f"/api/jobs/{job['id']}/trigger", f"/api/job-runs/{jr['id']}/rerun", f"/api/job-runs/{jr['id']}/cancel",
                    f"/api/runs/{step}/cancel"):
            res = dev.post(url, headers=H, json={})
            assert res.status_code == 403 and "Only an admin" in res.text, url
        assert dev.put(f"/api/jobs/{job['id']}/app-settings", headers=H, json={}).status_code == 403
    assert client.post(f"/api/job-runs/{jr['id']}/cancel", headers=H).status_code == 200


def test_a_connection_in_use_cannot_be_deleted(client, repo):  # noqa: F811
    _, base = _project(client, repo)
    names = [c["name"] for c in client.get(f"{base}/connections").json()["connections"]]
    default = client.get(f"{base}/connections").json()["default_target"]
    path = str(repo / "stage.duckdb")
    for name in ("stage", "spare"):
        res = client.put(f"{base}/connections/{name}", headers=H, json={"type": "duckdb", "fields": {"path": path}})
        assert res.status_code == 200, res.text
    client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "main", "target": "stage"})
    res = client.delete(f"{base}/connections/stage", headers=H)
    assert res.status_code == 400 and "environment Staging" in res.text
    res = client.delete(f"{base}/connections/{default}", headers=H)
    assert res.status_code == 400 and "default" in res.text
    assert client.delete(f"{base}/connections/spare", headers=H).status_code == 200
    assert {c["name"] for c in client.get(f"{base}/connections").json()["connections"]} == {*names, "stage"}


def test_deleting_an_alert_channel_lets_its_jobs_be_saved_again(client, repo):  # noqa: F811
    _, base = _project(client, repo)
    ch = client.post(f"{base}/alert-channels", headers=H, json={"name": "Team", "kind": "slack", "config": {"webhook_url": "https://hooks.slack.com/x"}})
    assert ch.status_code in (200, 201), ch.text
    dev = client.post(f"{base}/environments", headers=H, json={"name": "Development", "kind": "development"}).json()
    body = {"name": "Load", "environment_ids": [dev["id"]], "steps": [{"command": "build"}], "alert_channel_ids": [ch.json()["id"]]}
    job = client.post(f"{base}/jobs", headers=H, json=body).json()
    assert client.delete(f"/api/alert-channels/{ch.json()['id']}", headers=H).status_code in (200, 204)
    now = client.get(f"/api/jobs/{job['id']}").json()
    assert now["alert_channel_ids"] == []
    assert client.put(f"/api/jobs/{job['id']}", headers=H, json={**body, "alert_channel_ids": now["alert_channel_ids"]}).status_code == 200


def test_admins_edit_a_users_name_and_email(client):  # noqa: F811
    _setup(client)
    users = {u["username"]: u for u in client.get("/api/users").json()}
    url = f"/api/users/{users['dev']['id']}"
    res = client.patch(url, headers=H, json={"name": "Dev Person", "email": "new@example.com"})
    assert res.status_code == 200 and (res.json()["name"], res.json()["email"]) == ("Dev Person", "new@example.com")
    assert client.patch(url, headers=H, json={"email": "VAL@example.com"}).status_code == 400
    assert client.patch(url, headers=H, json={"email": ""}).json()["email"] is None
