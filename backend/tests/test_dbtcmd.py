"""The command bar's parser: what a typed dbt command may contain."""
from __future__ import annotations

import pytest

from app import dbtcmd, runner


def test_basic_commands():
    assert dbtcmd.parse("dbt seed") == {"command": "seed"}
    assert dbtcmd.parse("build --select +orders tag:daily --full-refresh -x --threads 8") == {
        "command": "build", "select": "+orders tag:daily", "full_refresh": True, "fail_fast": True, "threads": 8}
    assert dbtcmd.parse("dbt docs generate")["command"] == "docs generate"
    assert dbtcmd.parse("source freshness --select source:raw")["command"] == "source freshness"
    assert dbtcmd.parse("list -s stg_orders")["command"] == "ls"
    assert dbtcmd.parse("run --select=orders --target=dev")["target"] == "dev"


def test_run_operation_and_show():
    r = dbtcmd.parse("run-operation grant_select --args '{role: analyst}'")
    assert r == {"command": "run-operation", "macro": "grant_select", "macro_args": "{role: analyst}"}
    s = dbtcmd.parse('show --inline "select 1 as x; rm -rf /" --limit 5')
    assert s["inline"] == "select 1 as x; rm -rf /" and s["limit"] == 5


@pytest.mark.parametrize("text", [
    "init", "docs serve", "docs", "rm -rf /", "build; rm -rf /", "build --project-dir /etc", "build --profiles-dir /x",
    "seed --empty", "deps --select x", "build orders", "--select x", "", "build --select", "run --threads abc",
    "build\nseed", "show", "run-operation", "build --log-path /tmp",
])
def test_rejected(text):
    with pytest.raises(dbtcmd.CommandError):
        dbtcmd.parse(text)


def test_shell_text_is_just_arguments():
    # `;`, `&&` and `$()` are plain characters, and the selector check refuses them later
    out = dbtcmd.parse("build --select 'a;b' ")
    assert out["select"] == "a;b"
    with pytest.raises(ValueError):
        runner.build_args({"path": ".", "id": 0}, "build", select=out["select"])


def test_spec_lists_every_command():
    names = {c["name"] for c in dbtcmd.spec()["commands"]}
    assert names == set(runner.COMMANDS)


def test_endpoint(tmp_path, monkeypatch):
    import shutil
    from pathlib import Path

    from fastapi.testclient import TestClient

    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    from app import main

    dest = tmp_path / "shop"
    shutil.copytree(Path(__file__).resolve().parents[2] / "examples" / "sample_shop", dest,
                    ignore=shutil.ignore_patterns("target*", "*.duckdb", "logs"))
    with TestClient(main.app) as c:
        pid = c.post("/api/projects", json={"path": str(dest)}).json()["id"]
        assert c.get(f"/api/projects/{pid}/runs/command-spec").json()["commands"]
        bad = c.post(f"/api/projects/{pid}/runs/command", json={"text": "build --project-dir /etc"})
        assert bad.status_code == 400 and "isn't supported" in bad.json()["detail"]
        ok = c.post(f"/api/projects/{pid}/runs/command", json={"text": "dbt seed --select raw_customers"})
        assert ok.status_code == 201 and ok.json()["command"] == "seed"
        run = c.get(f"/api/runs/{ok.json()['id']}").json()
        assert "seed --select raw_customers" in run["command"]


@pytest.mark.parametrize("text", ["pip install dbt-x", "build && ls", "build | tee x", "seed > out", "build; ls", "run $(id)", "bash -c ls"])
def test_shell_and_other_programs_refused(text):
    with pytest.raises(dbtcmd.CommandError):
        dbtcmd.parse(text)
