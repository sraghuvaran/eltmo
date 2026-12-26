"""First-run onboarding: status, dismissing, the sample project and the admin-only gates."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    from app import main

    with TestClient(main.app) as c:
        yield c


def test_fresh_install_then_sample(client, monkeypatch):
    from app import main

    async def no_build(project):  # building needs dbt; the status call is what we check
        return None

    monkeypatch.setattr(main.demo, "_build", no_build)
    st = client.get("/api/onboarding").json()
    assert st["fresh"] and st["projects"] == [] and st["dismissed"] is False
    assert st["sample_available"] and st["github"]["shared_token"] is False

    res = client.post("/api/onboarding/sample")
    assert res.status_code == 201, res.text
    st = client.get("/api/onboarding").json()
    assert not st["fresh"] and not st["sample_available"]
    assert st["projects"][0]["name"] == "Retail sample" and st["projects"][0]["default_target"] == "dev"
    assert client.post("/api/onboarding/sample").status_code == 400  # only once

    assert client.post("/api/onboarding/dismiss", json={"dismissed": True}).json()["dismissed"] is True
    assert client.post("/api/onboarding/dismiss", json={"dismissed": False}).json()["dismissed"] is False


def test_github_check_needs_a_token(client):
    assert client.post("/api/onboarding/github/check", json={}).status_code == 400


def test_only_admins_change_setup(tmp_path, monkeypatch):
    from app import auth

    for route in ("/api/onboarding/dismiss", "/api/onboarding/github/check", "/api/onboarding/sample"):
        assert auth.required_role("POST", route) == "admin"
    assert auth.required_role("GET", "/api/onboarding") == "viewer"


@pytest.mark.parametrize("packages", [False, True])
def test_the_sample_is_built_without_elementary(tmp_path, monkeypatch, packages):
    """Elementary does not build on DuckDB: with it, the first build a new person sees would fail."""
    import asyncio

    from app import demo, elementary

    ran = []

    async def start(project, command, **kw):
        ran.append(f"{command} {kw['select']}".strip())
        return len(ran)

    async def wait(run_id):
        return "success"

    monkeypatch.setattr(demo.runner, "start", start)
    monkeypatch.setattr(demo.runner, "wait", wait)
    (tmp_path / "dbt_project.yml").write_text((demo.SOURCE / "dbt_project.yml").read_text())
    assert not (demo.SOURCE / "packages.yml").exists()
    if packages:  # the PostgreSQL demo gets Elementary when it is installed
        elementary.configure({"path": str(tmp_path)})
    asyncio.run(demo._build({"id": 1, "path": str(tmp_path)}))
    assert ran == (["deps", "seed", "run elementary", "build"] if packages else ["seed", "build"])
