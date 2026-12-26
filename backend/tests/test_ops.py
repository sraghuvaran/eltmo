"""Ops hardening: SSO group mapping, scoped API tokens and service accounts, usage limits,
and backup verification, off-site copy and restore. None of this needs dbt or a warehouse."""
from __future__ import annotations

import gzip
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_enterprise import H, _close_clients, _login, _setup, repo, sh  # noqa: F401


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    for name in ("ELTMO_OIDC_ADMIN_GROUPS", "ELTMO_OIDC_DEVELOPER_GROUPS", "ELTMO_OIDC_VIEWER_GROUPS",
                 "ELTMO_API_RATE_PER_MIN", "ELTMO_TOKEN_RATE_PER_MIN", "ELTMO_TOKEN_MAX_DAYS",
                 "ELTMO_BACKUP_UPLOAD_COMMAND", "ELTMO_BACKUP_INCLUDE_WORKSPACES"):
        monkeypatch.delenv(name, raising=False)
    from app import auth, limits, main

    auth._failures.clear()
    limits.reset()
    with TestClient(main.app) as c:
        yield c


def _oidc_login(monkeypatch, subject: str, email: str, groups: list[str]):
    """Sign someone in through the OIDC code path with the provider's answer faked."""
    from app import auth

    monkeypatch.setattr(auth, "_oidc_identity", lambda code, verifier: {
        "subject": subject, "username": email.split("@")[0], "name": subject, "email": email, "groups": groups})
    cookie = json.dumps({"state": "s", "verifier": "v", "link": False, "provider": "oidc"})
    return auth.finish_oauth("oidc", "code", "s", cookie)[0]


# ---- single sign-on groups ---------------------------------------------------------------------

def test_group_claims_and_decisions(client):
    from app import sso

    assert sso.claim_groups({"groups": ["a", "b"]}, "groups") == ["a", "b"]
    assert sso.claim_groups({"realm_access": {"roles": ["x"]}}, "realm_access.roles") == ["x"]
    assert sso.claim_groups({"roles": "a, b c"}, "roles") == ["a", "b", "c"]
    assert sso.claim_groups({"groups": [{"displayName": "Eng"}]}, "groups") == ["Eng"]
    assert sso.claim_groups({}, "groups") == []
    cfg = {"role_groups": {"admin": ["Platform"], "developer": ["Eng"], "viewer": ["All"]},
           "team_groups": {"Finance": ["fin-data"]}, "deny_unmapped": True, "unmapped_role": None}
    assert sso.decide(["all", "eng"], cfg)["role"] == "developer"  # highest wins, names are not case sensitive
    assert sso.decide(["platform", "eng"], cfg)["role"] == "admin"
    assert sso.decide(["fin-data"], cfg) == {"role": None, "teams": ["Finance"], "projects": {}, "matched": True}
    assert sso.decide(["other"], cfg)["matched"] is False


def test_sso_mapping_sets_roles_teams_and_pins(client, monkeypatch):
    from app import sso, store

    _setup(client)  # ada is the admin
    client.post("/api/teams", headers=H, json={"name": "Finance"})
    saved = client.put("/api/sso", headers=H, json={
        "groups_claim": "groups", "role_groups": {"admin": ["platform"], "developer": ["eng"], "viewer": ["everyone"]},
        "team_groups": {"Finance": ["fin"]}, "deny_unmapped": True}).json()
    assert saved["source"] == "app" and saved["role_groups"]["developer"] == ["eng"]
    assert client.put("/api/sso", headers=H, json={"team_groups": {"Nope": ["x"]}}).status_code == 400
    assert client.put("/api/sso", headers=H, json={"unmapped_role": "admin"}).status_code == 400

    # a new person gets the role of their group, and joins the mapped team
    user = _oidc_login(monkeypatch, "u1", "uma@example.com", ["eng", "fin"])
    assert user["role"] == "developer" and user["role_source"] == "sso"
    assert [t["name"] for t in store.list_teams() if user["id"] in [m["id"] for m in t["members"]]] == ["Finance"]
    # promoted, and out of the team, at the next sign-in
    user = _oidc_login(monkeypatch, "u1", "uma@example.com", ["platform"])
    assert user["role"] == "admin"
    assert not [t for t in store.list_teams() if t["members"]]
    # nobody in a mapped group: refused
    with pytest.raises(Exception) as err:
        _oidc_login(monkeypatch, "u2", "stranger@example.com", ["marketing"])
    assert getattr(err.value, "status_code", None) == 403
    # an admin's manual choice is pinned; handing it back lets the groups manage it again
    assert client.patch(f"/api/users/{user['id']}", headers=H, json={"role": "viewer"}).json()["role_source"] == "manual"
    assert _oidc_login(monkeypatch, "u1", "uma@example.com", ["platform"])["role"] == "viewer"
    assert client.patch(f"/api/users/{user['id']}", headers=H, json={"role_source": "sso"}).json()["role_source"] == "sso"
    assert _oidc_login(monkeypatch, "u1", "uma@example.com", ["platform"])["role"] == "admin"
    # the groups are shown to admins, and the preview needs no sign-in
    shown = {u["username"]: u for u in client.get("/api/users").json()}["uma"]
    assert shown["sso_groups"] == ["platform"]
    prev = client.post("/api/sso/preview", headers=H, json={"groups": ["everyone"]}).json()
    assert prev["role"] == "viewer" and not prev["denied"]
    assert client.post("/api/sso/preview", headers=H, json={"groups": ["zzz"]}).json()["denied"]
    # the last admin is never demoted by a group change
    client.patch(f"/api/users/{user['id']}", headers=H, json={"disabled": True})
    sso.save({"role_groups": {"admin": ["nobody"], "developer": ["eng"], "viewer": []}, "team_groups": {}})
    ada = store.find_user(username="ada")
    store.update_user(ada["id"], role_source="sso", provider="oidc", subject="ada")
    assert _oidc_login(monkeypatch, "ada", "ada@example.com", ["eng"])["role"] == "admin"


def test_sso_from_environment_and_first_admin_stays(client, monkeypatch):
    from app import sso

    monkeypatch.setenv("ELTMO_OIDC_ADMIN_GROUPS", "platform, security")
    monkeypatch.setenv("ELTMO_OIDC_VIEWER_GROUPS", "everyone")
    cfg = sso.settings()
    assert cfg["source"] == "environment" and cfg["role_groups"]["admin"] == ["platform", "security"]
    first = _oidc_login(monkeypatch, "f", "first@example.com", ["everyone"])
    assert first["role"] == "admin"  # the first person to sign in is the admin, whatever their groups say
    second = _oidc_login(monkeypatch, "s", "second@example.com", ["security"])
    assert second["role"] == "admin"
    third = _oidc_login(monkeypatch, "t", "third@example.com", ["everyone"])
    assert third["role"] == "viewer"


# ---- API tokens ---------------------------------------------------------------------------------

def test_scoped_tokens_service_accounts_and_rotation(client, repo):
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    other = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics"), "name": "other"}).json()["id"]

    # a token can be capped below its owner and limited to some projects
    assert client.post("/api/me/tokens", headers=H, json={"name": "x", "role": "bogus"}).status_code == 400
    assert client.post("/api/me/tokens", headers=H, json={"name": "x", "project_ids": [9999]}).status_code == 400
    ro = client.post("/api/me/tokens", headers=H, json={"name": "reader", "role": "viewer", "project_ids": [pid]}).json()
    assert ro["token"].startswith("dkln_") and ro["role_cap"] == "viewer" and ro["project_ids"] == [pid]
    bearer = {"Authorization": f"Bearer {ro['token']}"}
    anon = TestClient(client.app)
    assert [p["id"] for p in anon.get("/api/projects", headers=bearer).json()] == [pid]
    assert anon.get(f"/api/projects/{pid}", headers=bearer).json()["my_role"] == "viewer"
    assert anon.get(f"/api/projects/{other}", headers=bearer).status_code == 404
    assert anon.get("/api/users", headers=bearer).status_code == 403  # admin routes are out of reach
    assert anon.post(f"/api/projects/{pid}/jobs", headers=bearer, json={"name": "j", "steps": [{"command": "build"}]}).status_code == 403
    assert anon.post("/api/me/tokens", headers=bearer, json={"name": "child"}).status_code == 403
    # the audit log says which token acted
    client.post("/api/me/tokens", headers=H, json={"name": "writer", "role": "developer"})
    audit = client.get("/api/audit", params={"limit": 10}).json()
    assert any("API token" in (a.get("detail") or "") for a in audit)

    # service accounts cannot sign in and cannot hold a token above their role
    assert client.post("/api/service-accounts", headers=H, json={"name": "bad name!", "role": "viewer"}).status_code == 400
    svc = client.post("/api/service-accounts", headers=H, json={"name": "airflow", "role": "developer"}).json()
    assert svc["username"] == "svc-airflow" and svc["service"] and svc["provider"] == "service"
    assert client.post("/api/auth/login", json={"username": "svc-airflow", "password": "anything-1234"}).status_code == 401
    assert client.post(f"/api/service-accounts/{svc['id']}/tokens", headers=H,
                       json={"name": "ci", "role": "admin"}).status_code == 400
    tok = client.post(f"/api/service-accounts/{svc['id']}/tokens", headers=H, json={"name": "ci", "days": 30}).json()
    me = anon.get("/api/auth/me", headers={"Authorization": f"Bearer {tok['token']}"}).json()
    assert me["user"]["username"] == "svc-airflow"

    # admins see every token and can revoke or rotate any of them
    listing = client.get("/api/tokens").json()
    assert {t["owner"] for t in listing} >= {"ada", "svc-airflow"}
    new = client.post(f"/api/tokens/{tok['id']}/rotate", headers=H, json={}).json()
    assert new["token"] != tok["token"] and new["name"] == "ci"
    assert anon.get("/api/projects", headers={"Authorization": f"Bearer {tok['token']}"}).status_code == 401
    assert anon.get("/api/projects", headers={"Authorization": f"Bearer {new['token']}"}).status_code == 200
    graced = client.post(f"/api/tokens/{new['id']}/rotate", headers=H, json={"grace_hours": 2}).json()
    assert anon.get("/api/projects", headers={"Authorization": f"Bearer {new['token']}"}).status_code == 200  # still in grace
    assert client.delete(f"/api/tokens/{graced['id']}", headers=H).status_code == 204
    assert anon.get("/api/projects", headers={"Authorization": f"Bearer {graced['token']}"}).status_code == 401
    dev = _login(client.app, "dev", "password-123")
    assert dev.get("/api/tokens").status_code == 403 and dev.post("/api/service-accounts", headers=H,
                                                                  json={"name": "x"}).status_code == 403


def test_token_lifetime_cap_and_rate_limits(client, monkeypatch):
    from app import limits

    _setup(client)
    monkeypatch.setenv("ELTMO_TOKEN_MAX_DAYS", "7")
    tok = client.post("/api/me/tokens", headers=H, json={"name": "forever", "days": 0}).json()
    assert tok["expires_at"]  # never-expiring tokens are not allowed
    monkeypatch.delenv("ELTMO_TOKEN_MAX_DAYS")

    assert client.put("/api/limits", headers=H, json={"token_rate_per_min": 3, "rate_per_min": 0}).status_code == 200
    limits.reset()
    anon = TestClient(client.app)
    bearer = {"Authorization": f"Bearer {tok['token']}"}
    codes = [anon.get("/api/projects", headers=bearer).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    res = anon.get("/api/projects", headers=bearer)
    assert int(res.headers["Retry-After"]) >= 1 and "Rate limit" in res.json()["detail"]
    assert client.get("/api/projects").status_code == 200  # people in the browser are not counted here
    assert client.put("/api/limits", headers=H, json={"token_rate_per_min": -1}).status_code == 400


# ---- usage limits ---------------------------------------------------------------------------------

def test_run_limits_and_budget(client, tmp_path):
    from app import limits, store

    project = store.create_project(name="shop", path=str(tmp_path))
    user = {"id": 1, "username": "dev"}
    limits.check_run(project, user, "build")  # no limits: fine
    limits.save_global({"max_runs_per_user_per_day": 2, "max_concurrent_runs": 0})
    for _ in range(2):
        store.finish_run(store.create_run(project["id"], "dbt run", user=user), "success", 0, 1.0)
    with pytest.raises(limits.LimitError, match="2 runs"):
        limits.check_run(project, user, "build")
    limits.check_run(project, {"id": 2, "username": "other"}, "build")  # someone else may still run
    limits.check_run(project, user, "compile")  # commands that spend nothing are never counted
    limits.check_run(project, user, "build", job=True)  # scheduled jobs are not refused by counts

    # a project's own limit wins over the global one
    limits.save_project(project["id"], {"max_runs_per_user_per_day": 5, "max_concurrent_runs": 1})
    limits.check_run(project, user, "build")
    store.create_run(project["id"], "dbt run", user=user)  # left running
    with pytest.raises(limits.LimitError, match="in progress"):
        limits.check_run(project, user, "build")

    # the budget blocks only when asked to, and not production jobs unless asked
    limits.save_project(project["id"], {"monthly_budget": 10, "budget_action": "warn"})
    store.set_setting(f"cost:{project['id']}", json.dumps({"per_hour": 3600.0}))
    rid = store.create_run(project["id"], "dbt build", user=user)
    with store.connect() as conn:
        conn.execute("INSERT INTO run_nodes (run_id, unique_id, resource_type, status, execution_time, completed_at)"
                     " VALUES (?, 'model.shop.a', 'model', 'success', 20, ?)", (rid, store.now()))
    limits._spend_cache.clear()
    assert limits.usage(project)["budget_state"] == "over" and limits.usage(project)["month_spend"] == 20.0
    limits.save_project(project["id"], {"max_concurrent_runs": 0, "max_runs_per_user_per_day": 0,
                                        "monthly_budget": 10, "budget_action": "block"})
    with pytest.raises(limits.LimitError, match="monthly budget"):
        limits.check_run(project, user, "run")
    limits.check_run(project, user, "run", job=True)
    limits.save_project(project["id"], {"monthly_budget": 10, "budget_action": "block", "budget_applies_to_jobs": True})
    with pytest.raises(limits.LimitError):
        limits.check_run(project, user, "run", job=True)
    with pytest.raises(ValueError):
        limits.save_project(project["id"], {"budget_action": "explode"})


def test_limits_api_and_run_refusal(client, repo):
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    res = client.put(f"/api/projects/{pid}/limits", headers=H, json={"max_runs_per_day": 1, "monthly_budget": 50})
    assert res.status_code == 200 and res.json()["limits"]["max_runs_per_day"] == 1
    assert res.json()["budget_state"] == "ok" and res.json()["month_spend"] == 0
    assert client.get("/api/limits").json()["projects"][0]["project"]
    assert client.get("/api/usage").json()["runs_24h"] == 0
    dev = _login(client.app, "dev", "password-123")
    assert dev.get(f"/api/projects/{pid}/limits").status_code == 403  # settings of admins
    assert dev.put(f"/api/projects/{pid}/limits", headers=H, json={"max_runs_per_day": 99}).status_code == 403
    assert dev.get("/api/limits").status_code == 403
    from app import store

    store.create_run(pid, "dbt run", user={"id": 2, "username": "dev"})
    # the daily limit now refuses a run, with 429
    res = dev.post(f"/api/projects/{pid}/runs", headers=H, json={"command": "run"})
    assert res.status_code == 429 and "24 hours" in res.json()["detail"]


# ---- backups and disaster recovery -----------------------------------------------------------------

def _make_backup(client):
    from app import backup

    return backup.create("test")


def test_backup_is_verified_shipped_and_restores(client, tmp_path, monkeypatch):
    from app import backup, config, store

    _setup(client)
    dest = tmp_path / "offsite"
    dest.mkdir()
    monkeypatch.setenv("ELTMO_BACKUP_UPLOAD_COMMAND", f"cp {{file}} {dest}/{{name}}")
    row = _make_backup(client)
    assert row["status"] == "success" and len(row["sha256"]) == 64
    assert row["verify_status"] == "ok" and row["upload_status"] == "ok"
    assert (dest / row["file"]).exists()
    result = backup.verify(row["file"])
    assert result["ok"] and result["counts"]["users"] == 3 and "integrity" in result["detail"]
    assert backup.status()["healthy"] and not backup.status()["stale"]

    # the page's API: status inside /api/runners, verify on demand
    info = client.get("/api/runners").json()["backups"]
    assert info["status"]["last_verify"] == "ok" and info["status"]["upload_command"]
    assert client.post(f"/api/backups/{row['id']}/verify", headers=H).json()["ok"]

    # a broken upload command is reported, not hidden
    monkeypatch.setenv("ELTMO_BACKUP_UPLOAD_COMMAND", "false {file}")
    bad = backup.create("test")
    assert bad["status"] == "success" and bad["upload_status"].startswith("failed")
    assert any("copied off" in w for w in backup.status()["warnings"])

    # restore: lose a user, put the backup back
    users_before = store.count_users()
    store.delete_user(store.find_user(username="val")["id"])
    assert store.count_users() == users_before - 1
    backup.restore(row["file"])
    with sqlite3.connect(str(config.db_path())) as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == users_before
    assert config.db_path().with_name(config.db_path().name + ".before-restore").exists()
    # with the database gone, the files on disk are still listed, and "latest" finds the newest
    assert backup.files_on_disk()[0].name == bad["file"]
    store.delete_user(store.find_user(username="dev")["id"])
    backup.restore("latest")
    with sqlite3.connect(str(config.db_path())) as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == users_before


def test_corrupt_backup_fails_verification_and_is_not_restored(client, tmp_path):
    from app import backup

    _setup(client)
    row = _make_backup(client)
    path = backup.backup_dir() / row["file"]
    raw = gzip.decompress(path.read_bytes())
    path.write_bytes(gzip.compress(raw[: len(raw) // 2]))  # a truncated database
    result = backup.verify(path)
    assert not result["ok"]
    with pytest.raises(SystemExit, match="did not pass"):
        backup.restore(str(path))
    path.write_bytes(b"not gzip at all")
    assert not backup.verify(path)["ok"]
    assert not backup.verify("missing.sqlite3.gz")["ok"]


def test_backup_status_warns_when_stale_or_missing(client, monkeypatch):
    from app import backup, store

    _setup(client)
    st = backup.status()
    assert st["stale"] and "no successful backup" in " ".join(st["warnings"]).lower() and not st["healthy"]
    row = _make_backup(client)
    old = store.ago(days=3)
    store.update_backup(row["id"], created_at=old)
    st = backup.status()
    assert st["stale"] and any("hours old" in w for w in st["warnings"])
    monkeypatch.setenv("ELTMO_BACKUP_MAX_AGE_HOURS", "100")
    assert not backup.status()["stale"]
    from app import telemetry

    monkeypatch.setenv("ELTMO_METRICS_PREFIX", "eltmo")
    assert "eltmo_backup_healthy" in telemetry.prometheus_text()


def test_workspace_archive_and_prune_per_kind(client, tmp_path, monkeypatch):
    from app import backup, config, store

    _setup(client)
    ws = config.workspaces_dir() / "dev" / "proj"
    ws.mkdir(parents=True)
    (ws / "models.sql").write_text("select 1")
    (ws / "target").mkdir()
    (ws / "target" / "big.json").write_text("{}")
    monkeypatch.setenv("ELTMO_BACKUP_INCLUDE_WORKSPACES", "true")
    monkeypatch.setenv("ELTMO_BACKUP_KEEP", "2")
    for _ in range(3):
        backup.create("test")
    rows = [b for b in store.list_backups() if b["status"] == "success"]
    assert sorted(b["kind"] for b in rows) == ["files", "files", "sqlite", "sqlite"]  # newest 2 of each kind
    files = next(b for b in rows if b["kind"] == "files")
    assert files["verify_status"] == "ok"
    import tarfile

    with tarfile.open(backup.backup_dir() / files["file"]) as tar:
        names = tar.getnames()
    assert any(n.endswith("models.sql") for n in names) and not any("big.json" in n for n in names)
    # restore the working folders
    import shutil

    shutil.rmtree(config.workspaces_dir())
    config.workspaces_dir()
    backup.restore(files["file"])
    assert (config.workspaces_dir() / "dev" / "proj" / "models.sql").read_text() == "select 1"
