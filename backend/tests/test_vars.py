"""dbt vars and environment variables: layering (environment < personal < job / run), secrets
encrypted, masked in the API and hidden in run logs. Uses a stand-in `dbt` that prints what it got."""
from __future__ import annotations

import json
import stat
import time

import pytest
import yaml
from fastapi.testclient import TestClient

from app import varsets
from test_enterprise import H, _close_clients, _login, _setup, _wait_job_run, repo, sh  # noqa: F401

FAKE = """#!/bin/sh
echo "ARGS: $@"
echo "LAYER=$LAYER"
echo "TOKEN=$TOKEN"
echo "ONEOFF=$ONEOFF"
echo "WARNING: connecting with $TOKEN failed"
exit 0
"""


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    fake = tmp_path / "fakedbt"
    fake.write_text(FAKE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    from app import auth, main, runner

    monkeypatch.setattr(runner, "find_executable", lambda name: str(fake))
    auth._failures.clear()
    with TestClient(main.app) as c:
        yield c


def _log(c, run_id):
    deadline = time.time() + 60
    while time.time() < deadline:
        run = c.get(f"/api/runs/{run_id}").json()
        if run["status"] not in ("running", "queued"):
            return run["log"]
        time.sleep(0.3)
    raise AssertionError("run did not finish")


def _vars_arg(log):
    line = next(l for l in log.splitlines() if l.startswith("ARGS:"))
    return yaml.safe_load(line.split("--vars ", 1)[1].split(" --profiles-dir")[0])


def test_varsets_helpers():
    assert varsets.merge_dbt_vars(None, "") is None
    assert varsets.merge_dbt_vars("{a: 1}") == "{a: 1}"
    assert json.loads(varsets.merge_dbt_vars("{a: 1, b: 2}", None, "a: 3")) == {"a": 3, "b": 2}
    with pytest.raises(varsets.VarsError):
        varsets.merge_dbt_vars("{a: 1}", "[1, 2]")
    with pytest.raises(varsets.VarsError):
        varsets.clean_env_vars([{"name": "PATH", "value": "/x"}])
    with pytest.raises(varsets.VarsError):
        varsets.clean_env_vars([{"name": "ELTMO_SECRET_KEY", "value": "x"}])
    kept = varsets.clean_env_vars([{"name": "DBT_ENV_SECRET_X", "value": "hunter22"}])
    assert kept[0]["secret"] and kept[0]["value"] != "hunter22"
    scrub = varsets.scrubber(["hunter22", "ab", "line one is long\nline two is long"])
    assert scrub("pw=hunter22 ab") == "pw=******** ab"
    assert scrub("x line two is long") == "x ********"


def test_layers_secrets_and_log_masking(client, repo):
    from app import main

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    dev = _login(main.app, "dev", "password-123")
    viewer = _login(main.app, "val", "password-123")

    # development environment: LAYER=env plus its own dbt vars
    envs = f"{base}/environments"
    client.post(envs, headers=H, json={"name": "Development", "kind": "development",
                                       "dbt_vars": "{region: eu, mode: env}",
                                       "env_vars": [{"name": "LAYER", "value": "env"}]})
    stage = client.post(envs, headers=H, json={
        "name": "Staging", "kind": "staging", "branch": "main", "dbt_vars": "{region: eu}",
        "env_vars": [{"name": "LAYER", "value": "env"}, {"name": "TOKEN", "value": "env-token-1234", "secret": True}],
    }).json()

    # --- personal vars: only for the developer's own IDE runs
    assert viewer.put(f"{base}/my-vars", headers=H, json={"dbt_vars": "[1]"}).status_code in (400, 403)
    res = dev.put(f"{base}/my-vars", headers=H, json={
        "dbt_vars": "{region: us}",
        "env_vars": [{"name": "LAYER", "value": "me"}, {"name": "TOKEN", "value": "my-secret-9876", "secret": True}]})
    assert res.status_code == 200, res.text
    mine = dev.get(f"{base}/my-vars").json()
    assert mine["dbt_vars"] == "{region: us}" and "my-secret-9876" not in str(mine)
    assert mine["env_vars"][1]["value"] == "********" and mine["environment_dbt_vars"] == "{region: eu, mode: env}"
    # saving the masked form keeps the secret
    assert dev.put(f"{base}/my-vars", headers=H, json={"dbt_vars": "{region: us}", "env_vars": mine["env_vars"]}
                   ).status_code == 200
    assert dev.put(f"{base}/my-vars", headers=H, json={"dbt_vars": "not: [valid"}).status_code == 400

    run = dev.post(f"{base}/runs", headers=H, json={"command": "build", "refresh_catalog": False}).json()
    log = _log(dev, run["id"])
    assert _vars_arg(log) == {"region": "us", "mode": "env"}  # personal over environment, key by key
    assert "LAYER=me" in log
    assert "my-secret-9876" not in log and "TOKEN=********" in log and "WARNING: connecting with ********" in log

    # --- ad hoc run: vars override personal ones, one-off env vars are hidden in the log
    run = dev.post(f"{base}/runs", headers=H, json={
        "command": "build", "refresh_catalog": False, "vars": "{region: ap}",
        "env_vars": [{"name": "ONEOFF", "value": "pw-oneoff-55"}]}).json()
    log = _log(dev, run["id"])
    assert _vars_arg(log) == {"region": "ap", "mode": "env"}
    assert "ONEOFF=********" in log and "pw-oneoff-55" not in log
    assert dev.post(f"{base}/runs", headers=H, json={
        "command": "build", "env_vars": [{"name": "PATH", "value": "/tmp"}]}).status_code == 400

    # a teammate's runs do not see personal values
    other = client.post(f"{base}/runs", headers=H, json={"command": "build", "refresh_catalog": False}).json()
    log = _log(client, other["id"])
    assert _vars_arg(log) == {"region": "eu", "mode": "env"} and "LAYER=env" in log and "LAYER=me" not in log

    # --- job variables: override the environment's, are stored encrypted and masked
    job = client.post(f"{base}/jobs", headers=H, json={
        "name": "Nightly", "environment_id": stage["id"],
        "steps": [{"command": "build", "vars": "{region: jp}"}],
        "env_vars": [{"name": "LAYER", "value": "job"}, {"name": "TOKEN", "value": "job-token-5555", "secret": True}],
    }).json()
    assert job["env_vars"][1]["value"] == "********" and "job-token-5555" not in json.dumps(job)
    assert "job-token-5555" not in json.dumps(client.get(f"{base}/jobs").json())
    from app import store

    assert store.get_job(job["id"])["env_vars"][1]["value"] != "job-token-5555"  # encrypted at rest
    assert client.put(f"/api/jobs/{job['id']}", headers=H, json={
        "name": "Nightly", "environment_id": stage["id"], "steps": [{"command": "build", "vars": "{region: jp}"}],
        "env_vars": job["env_vars"]}).status_code == 200
    jr = client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()
    done = _wait_job_run(client, jr["id"])
    assert done["status"] == "success"
    log = client.get(f"/api/runs/{done['steps'][0]['id']}").json()["log"]
    assert _vars_arg(log) == {"region": "jp"}
    assert "LAYER=job" in log and "TOKEN=********" in log and "job-token-5555" not in log
    assert "env-token-1234" not in log
