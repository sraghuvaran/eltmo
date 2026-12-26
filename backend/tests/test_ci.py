"""Slim CI for pull requests: building only what changed (and what it needs) in a schema of its own,
impact analysis, data diff against production, webhooks and cleanup."""
from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest
import yaml
from fastapi.testclient import TestClient

from test_enterprise import H, _login, _setup, _wait_job_run, _why, repo, sh  # noqa: F401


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


def _wait_ci(c, ci_id, timeout=240):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = c.get(f"/api/ci/runs/{ci_id}").json()
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.5)
    raise AssertionError("CI run did not finish")


def _logs(c, run):
    return [c.get(f"/api/runs/{r['id']}").json()["log"][-3000:] for r in run["runs"]]


def _signed(c, event, payload, secret):
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return c.post("/api/github/webhook", content=body,
                  headers={"X-GitHub-Event": event, "X-Hub-Signature-256": sig, "Content-Type": "application/json"})


def test_slim_ci_impact_and_data_diff(client, repo, tmp_path, monkeypatch):
    from app import ci, main

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    dev = _login(main.app, "dev", "password-123")
    assert client.put(f"{base}/connections/prod", headers=H,
                      json={"type": "duckdb", "fields": {"path": "prod.duckdb", "threads": 2}}).status_code == 200
    prod = client.post(f"{base}/environments", headers=H, json={
        "name": "Production", "kind": "production", "branch": "main", "target": "prod"}).json()
    job = client.post(f"{base}/jobs", headers=H, json={
        "name": "Deploy", "environment_id": prod["id"], "steps": [{"command": "seed"}, {"command": "build"}]}).json()
    done = _wait_job_run(client, client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()["id"])
    assert done["status"] == "success", _why(client, done)
    prod_db = tmp_path / "data" / "environments" / str(pid) / str(prod["id"]) / "analytics" / "prod.duckdb"
    assert prod_db.exists()

    # CI builds with a connection that can read production (DuckDB: attach its file)
    prof_file = repo / "analytics" / "profiles.yml"
    prof = yaml.safe_load(prof_file.read_text())
    prof["sample_shop"]["outputs"]["ci"] = {"type": "duckdb", "path": "ci.duckdb", "threads": 2,
                                            "attach": [{"path": str(prod_db), "alias": "prod", "read_only": True}]}
    prof_file.write_text(yaml.safe_dump(prof))

    # settings: admins only, validated
    assert dev.put(f"{base}/ci/settings", headers=H, json={"enabled": True}).status_code == 403
    assert client.put(f"{base}/ci/settings", headers=H, json={"target": "nope"}).status_code == 400
    assert client.put(f"{base}/ci/settings", headers=H, json={"schema_prefix": "bad prefix"}).status_code == 400
    res = client.put(f"{base}/ci/settings", headers=H, json={"enabled": True, "target": "ci", "merge_job_id": job["id"]})
    assert res.status_code == 200, res.text
    info = dev.get(f"{base}/ci").json()
    assert info["settings"]["enabled"] and info["compare_env"]["name"] == "Production" and info["has_state"]
    assert info["webhook"]["url"].endswith("/api/github/webhook") and not info["webhook"]["secret_set"]

    # a pull request branch: one model changed, one added
    sh("git", "checkout", "-b", "feature", cwd=repo)
    models = repo / "analytics" / "models" / "marts"
    sql = (models / "customers.sql").read_text()
    (models / "customers.sql").write_text(sql.replace("coalesce(s.lifetime_value, 0)", "coalesce(s.lifetime_value, 0) * 2"))
    (models / "big_customers.sql").write_text("select * from {{ ref('customers') }} where lifetime_value > 100\n")
    sh("git", "add", "models", cwd=repo / "analytics")
    sh("git", "commit", "-m", "double ltv", cwd=repo)
    sh("git", "push", "origin", "feature", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)

    started = dev.post(f"{base}/ci/runs", headers=H, json={"branch": "feature"})
    assert started.status_code == 200, started.text
    run = _wait_ci(dev, started.json()["id"])
    assert run["status"] == "success", (run["error"], _logs(dev, run))
    assert run["schema_name"] == "dbt_ci_br_feature" and run["compare_env"] == "Production"
    assert [r["command"].split()[1] for r in run["runs"]] == ["parse", "build"]
    build = run["runs"][1]["command"]
    assert "+state:modified+" in build and "--defer" not in build and "--target ci" in build
    assert {r["workspace"] for r in run["runs"]} == {"ci:br-feature"}

    # impact: what changed and what sits downstream, without the seeds or untouched models
    imp = run["impact"]
    changed = {m["name"]: m for m in imp["modified"]}
    assert set(changed) == {"customers", "big_customers"}, imp
    assert changed["customers"]["change"] == "modified" and changed["customers"]["reasons"] == ["code"]
    assert changed["big_customers"]["change"] == "added"
    assert imp["counts"]["added"] == 1 and imp["counts"]["modified"] == 1 and imp["counts"]["tests"] >= 2

    # data diff: same customers, doubled lifetime value
    diff = {d["name"]: d for d in run["data_diff"]}
    d = diff["customers"]
    assert "error" not in d, d
    assert d["base_relation"] == "main.customers" and d["head_relation"] == "dbt_ci_br_feature.customers"
    assert d["key"] == "customer_id" and d["base_rows"] == d["head_rows"] > 0
    assert d["added"] == 0 and d["removed"] == 0 and d["changed"] > 0
    assert set(d["changed_by_column"]) == {"lifetime_value"}
    assert "data diff against production" in run["markdown"].lower() and "`customers`" in run["markdown"]

    # CI runs never count as the project's status, and the main checkout is untouched
    assert not (repo / "analytics" / "ci.duckdb").exists()
    assert "big_customers" not in {n["name"] for n in client.get(f"{base}/catalog").json()["nodes"]}

    # a push to a branch with no model changes builds nothing
    sh("git", "checkout", "-b", "docs-only", cwd=repo)
    (repo / "analytics" / "README.md").write_text("notes\n")
    sh("git", "add", "README.md", cwd=repo / "analytics")
    sh("git", "commit", "-m", "docs", cwd=repo)
    sh("git", "push", "origin", "docs-only", cwd=repo)
    sh("git", "checkout", "main", cwd=repo)
    quiet = _wait_ci(dev, dev.post(f"{base}/ci/runs", headers=H, json={"branch": "docs-only"}).json()["id"])
    assert quiet["status"] == "success" and len(quiet["runs"]) == 1 and "nothing to build" in quiet["impact"]["note"]

    # cleanup drops the CI schemas and the checkout (admins only)
    assert dev.post(f"/api/ci/runs/{run['id']}/cleanup", headers=H).status_code == 403
    dropped = client.post(f"/api/ci/runs/{run['id']}/cleanup", headers=H).json()["dropped"]
    assert "dbt_ci_br_feature" in dropped and all(x.startswith("dbt_ci_br_feature") for x in dropped)
    assert not ci.checkout_root(pid, "br-feature").exists()

    # webhooks need the shared secret
    assert client.post("/api/github/webhook", json={}, headers={"X-GitHub-Event": "ping"}).status_code == 401
    assert dev.post("/api/ci/webhook-secret", headers=H).status_code == 403
    secret = client.post("/api/ci/webhook-secret", headers=H).json()["secret"]
    assert _signed(client, "ping", {"zen": "hi"}, "wrong").status_code == 401
    assert _signed(client, "ping", {"zen": "hi"}, secret).json()["message"] == "pong"
    # a merged pull request cleans up and runs the merge job
    monkeypatch.setattr(ci, "projects_for_repo", lambda name: [main.store.get_project(pid)])
    res = _signed(client, "pull_request", {"action": "closed", "number": 7, "repository": {"full_name": "a/b"},
                                           "pull_request": {"number": 7, "merged": True}}, secret).json()
    assert res["cleaned_projects"] == [pid] and len(res["merge_job_runs"]) == 1
    merged = _wait_job_run(client, res["merge_job_runs"][0])
    assert merged["trigger"] == "merge" and merged["status"] == "success", _why(client, merged)
    # drafts are skipped until they are ready for review
    res = _signed(client, "pull_request", {"action": "opened", "number": 8, "repository": {"full_name": "a/b"},
                                           "pull_request": {"number": 8, "draft": True}}, secret).json()
    assert res["ci_runs"] == []

    # developers see the impact of their own changes before opening a pull request
    imp = dev.post(f"{base}/impact", headers=H).json()
    assert imp["compared_with"] == "Production" and imp["counts"]["modified"] == 0 and imp["modified"] == []
    assert dev.put(f"{base}/files/content", headers=H, json={
        "path": "models/marts/vip.sql", "content": "select * from {{ ref('orders') }}\n"}).status_code == 200
    imp = dev.post(f"{base}/impact", headers=H).json()
    assert [(m["name"], m["change"]) for m in imp["modified"]] == [("vip", "added")]


def test_impact_flags_breaking_changes():
    from app import impact

    def node(name, sql="select 1", cols=(), parents=(), contract=False):
        return {"name": name, "resource_type": "model", "package_name": "shop", "checksum": {"checksum": sql},
                "columns": {c: {"name": c} for c in cols}, "config": {"materialized": "table"},
                "contract": {"enforced": contract}, "depends_on": {"nodes": list(parents)},
                "original_file_path": f"models/{name}.sql"}

    base = {"metadata": {"project_name": "shop"}, "nodes": {
        "model.shop.a": node("a", cols=("id", "email")),
        "model.shop.b": node("b", parents=["model.shop.a"]),
        "model.shop.old": node("old"),
        "model.shop.c": node("c", parents=["model.shop.old"]),
    }}
    head = {"metadata": {"project_name": "shop"}, "nodes": {
        "model.shop.a": node("a", sql="select 2", cols=("id",)),
        "model.shop.b": node("b", parents=["model.shop.a"]),
        "model.shop.c": node("c", parents=[]),
    }, "exposures": {"exposure.shop.dash": {"name": "dash", "resource_type": "exposure", "package_name": "shop",
                                             "depends_on": {"nodes": ["model.shop.b"]}}}}
    base["exposures"] = head["exposures"]
    res = impact.analyze(base, head)
    kinds = {m["name"]: (m["change"], m["reasons"]) for m in res["modified"]}
    assert kinds["a"] == ("modified", ["code", "columns", "docs"])
    assert kinds["old"] == ("removed", []) and "b" not in kinds
    assert {d["name"] for d in res["downstream"]} == {"b", "dash"} and res["counts"]["exposures"] == 1
    reasons = {b["name"]: b["reason"] for b in res["breaking"]}
    assert reasons["a"] == "documented columns removed: email"
    assert reasons["old"] == "removed while others still read it"
    assert impact.analyze(None, head)["note"].startswith("There is no production state")


def test_checks_follow_the_base_branch(client, repo, monkeypatch):
    """A pull request into Production's branch is checked and compared with Production; one into an
    unchecked or unknown branch is ignored. The poller starts checks when there is no webhook."""
    import asyncio

    from app import ci, git_ops, store

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    stage = client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"}).json()
    prod = client.post(f"{base}/environments", headers=H, json={"name": "Production", "kind": "production", "branch": "main"}).json()
    conf = ci.settings(pid)
    assert ci.wants_check(pid, conf, "main") and not ci.wants_check(pid, conf, "stage")
    assert not ci.wants_check(pid, conf, "feature/x") and not ci.wants_check(pid, conf, None)
    assert ci.compare_env(pid, conf, "stage")["id"] == stage["id"]
    assert ci.compare_env(pid, conf, "feature/x")["id"] == prod["id"]  # falls back to Production
    project = store.get_project(pid)
    ci.save_settings(project, {"enabled": True, "check_envs": [stage["id"], prod["id"]]})
    assert ci.wants_check(pid, ci.settings(pid), "stage")
    try:
        ci.save_settings(project, {"check_envs": [999]})
        raise AssertionError("expected CIError")
    except ci.CIError:
        pass

    started = []

    async def fake_trigger(project, **kw):
        started.append(kw)
        store.create_ci_run(pid, pr_number=kw["pr_number"], head_ref=f"pull/{kw['pr_number']}", head_sha=kw["sha"],
                            base_ref=kw["base_ref"], status="success", trigger="poll")
        return {"id": 1}

    pulls = [
        {"number": 7, "draft": False, "title": "Promote", "base": {"ref": "main"}, "head": {"sha": "a" * 40}, "user": {"login": "x"}},
        {"number": 8, "draft": False, "title": "Other", "base": {"ref": "nope"}, "head": {"sha": "b" * 40}},
        {"number": 9, "draft": True, "title": "Draft", "base": {"ref": "main"}, "head": {"sha": "c" * 40}},
    ]
    monkeypatch.setattr(ci, "trigger", fake_trigger)
    monkeypatch.setattr(ci, "_github", lambda p: ("o", "r"))
    monkeypatch.setattr(git_ops, "api_token", lambda repo: "t")
    monkeypatch.setattr(git_ops, "_github", lambda *a, **k: pulls)
    assert asyncio.run(ci.poll_once()) == [1]
    assert [k["pr_number"] for k in started] == [7] and started[0]["base_ref"] == "main"
    assert asyncio.run(ci.poll_once()) == []  # the same commit is not checked twice
    # a pull request that is no longer open is cleaned up (here PR 7 is gone from the open list)
    ci.checkout_root(pid, "pr-7").mkdir(parents=True)
    dropped = []
    monkeypatch.setattr(ci, "cleanup", lambda project, key: dropped.append(key) or [])
    pulls.clear()
    asyncio.run(ci.poll_once())
    assert dropped == ["pr-7"]
    pulls.append({"number": 7, "draft": True, "base": {"ref": "main"}, "head": {"sha": "a" * 40}})
    dropped.clear()
    asyncio.run(ci.poll_once())
    assert dropped == []  # still open (a draft), so left alone

    r = client.get(f"{base}/ci/pulls", headers=H).json()
    assert r["pulls"]["7"]["status"] == "success"
