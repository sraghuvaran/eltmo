"""Faults found when every role that builds and runs pipelines walked through a new install."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import failures, git_ops, runner
from test_deploys import client  # noqa: F401
from test_enterprise import H, _setup, repo, sh  # noqa: F401


def _git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _login(client, username, password="password-123"):  # noqa: F811
    c = TestClient(client.app)
    assert c.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200
    return c


@pytest.fixture()
def cloned(client, repo, tmp_path, monkeypatch):  # noqa: F811
    """A project added from a remote whose Staging and Production branches are not its default branch."""
    _setup(client)
    origin = tmp_path / "host" / "shop.git"
    top = _git("rev-parse", "--show-toplevel", cwd=repo / "analytics")
    _git("clone", "--bare", top, str(origin), cwd=tmp_path)
    for branch in ("stage", "prod"):
        _git("branch", branch, cwd=origin)
    config = tmp_path / "gitconfig"
    config.write_text(f'[protocol "file"]\n\tallow = always\n[url "file://{origin.parent}/"]\n\tinsteadOf = https://github.com/acme/\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    res = client.post("/api/projects", headers=H, json={"git_url": "https://github.com/acme/shop.git", "name": "shop", "subdir": "analytics"})
    assert res.status_code in (200, 201), res.text
    return res.json()


def test_a_cloned_project_knows_every_branch(client, cloned):  # noqa: F811
    root = git_ops.repo_root(cloned)
    remote = _git("branch", "-r", "--format=%(refname:short)", cwd=root).split()
    assert {"origin/stage", "origin/prod"} <= set(remote)
    # a project added before: cloned with one branch only, and mended by the next Fetch
    _git("remote", "set-branches", "origin", _git("rev-parse", "--abbrev-ref", "HEAD", cwd=root), cwd=root)
    _git("branch", "-rd", "origin/stage", "origin/prod", cwd=root)
    git_ops.fetch(cloned)
    assert "origin/stage" in _git("branch", "-r", "--format=%(refname:short)", cwd=root).split()


def test_start_branch_never_moves_the_shared_checkout(client, cloned):  # noqa: F811
    """A new developer's first click may be Start branch, before they have a workspace of their own."""
    base = f"/api/projects/{cloned['id']}"
    assert client.post(f"{base}/environments", headers=H, json={"name": "Staging", "kind": "staging", "branch": "stage"}).status_code in (200, 201)
    root = git_ops.repo_root(cloned)
    before = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    dev = _login(client, "dev")
    res = dev.post(f"{base}/deploy/start-branch", headers=H, json={"name": "feature/first"})
    assert res.status_code == 200, res.text
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=root) == before
    assert dev.get(f"{base}/git/status").json()["branch"] == "feature/first"


def test_consumers_manage_their_own_account(client):  # noqa: F811
    _setup(client)
    res = client.post("/api/users", headers=H, json={"username": "biz", "role": "consumer", "password": "password-123"})
    assert res.status_code in (200, 201), res.text
    biz = _login(client, "biz")
    assert biz.get("/api/me/tokens").status_code == 200
    res = biz.put("/api/me/password", headers=H, json={"current": "password-123", "new": "password-456"})
    assert res.status_code in (200, 204), res.text
    _login(client, "biz", "password-456")


def test_only_admins_choose_an_environments_python_packages(client, cloned):  # noqa: F811
    """They are installed and run in that environment's jobs, Production included."""
    env = client.post(f"/api/projects/{cloned['id']}/environments", headers=H,
                      json={"name": "Production", "kind": "production", "branch": "prod"}).json()
    dev = _login(client, "dev")
    url = f"/api/environments/{env['id']}/packages"
    assert dev.put(url, headers=H, json={"packages": "requests==2.32.3"}).status_code == 403
    assert dev.post(f"{url}/install", headers=H, json={}).status_code == 403
    assert dev.get(url).status_code == 200
    assert client.put(url, headers=H, json={"packages": "requests==2.32.3"}).status_code == 200


CONTRACT_LOG = """01:02:03  Compilation Error in model customers (models/marts/customers.sql)
  This model has an enforced contract that failed.
  Please ensure the name, data_type, and number of columns in your contract match the columns in your model's definition.

  | column_name  | definition_type | contract_type | mismatch_reason     |
  | ------------ | --------------- | ------------- | ------------------- |
  | display_name | TEXT            |               | missing in contract |

01:02:04  Finished running
"""


def test_a_broken_contract_says_which_columns():
    assert failures.classify(CONTRACT_LOG)[0] == "contract"
    assert "display_name" in failures.log_error(CONTRACT_LOG)


def test_a_preview_does_not_refuse_a_run(monkeypatch):
    monkeypatch.setitem(runner._busy, "/ws", -1)  # the SQL page is compiling: the run waits for it instead
    runner._check_free("/ws", None)
    monkeypatch.setitem(runner._busy, "/ws", 7)
    with pytest.raises(ValueError, match="Run #7"):
        runner._check_free("/ws", None)
    runner._check_free("/ws", 3)  # jobs queue


def test_timers_are_due_on_a_machine_that_just_started():
    """time.monotonic() counts from boot, so "never" must not be 0."""
    code = "from app import alerts, monitor; assert alerts._last_check[0] < -1e6 and monitor._last_sync < -1e6"
    subprocess.run([sys.executable, "-c", code], check=True, cwd=Path(__file__).parents[1])


def test_a_job_says_that_it_runs_merged_code(tmp_path):
    from app import ingest

    (tmp_path / "dbt_project.yml").write_text("name: x\n")
    view = {"id": 1, "path": str(tmp_path), "workspace": "env:Development", "environment": {"name": "Development"}}
    with pytest.raises(ingest.IngestError, match="main branch"):
        ingest.get(view, "tickets")


def test_a_mistyped_option_is_named():
    log = "$ dbt build --vars '{bad'\nUsage: dbt build [OPTIONS]\nTry 'dbt build --help' for help.\n\nError: Invalid value for '--vars': String '{bad' is not valid YAML\n"
    assert "is not valid YAML" in failures.log_error(log)
