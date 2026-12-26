"""Admin version management: dlt pins per environment with rollback, and dbt package upgrades."""
from __future__ import annotations

import pytest

pytest.importorskip("dlt")

from test_ingest import client, project  # noqa: E402,F401  (fixtures)

from app import versions  # noqa: E402


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(versions, "latest", lambda name, ttl=3600: "9.9.9" if name == "dlt" else None)


def test_pin_dlt_and_roll_back(client, project):
    pid, _ = project
    env_id = client.post(f"/api/projects/{pid}/environments", json={"name": "Dev", "kind": "development"}).json()["id"]
    client.put(f"/api/environments/{env_id}/packages", json={"packages": "requests==2.0.0"})

    out = client.put(f"/api/versions/environments/{env_id}/pin/dlt", json={"version": "1.5.0"}).json()
    assert out["dlt_pinned"] == "1.5.0"
    assert client.get(f"/api/environments/{env_id}/packages").json()["packages"] == "requests==2.0.0\ndlt==1.5.0"

    out = client.put(f"/api/versions/environments/{env_id}/pin/dlt", json={"version": "1.6.0"}).json()
    assert out["dlt_pinned"] == "1.6.0" and len(out["history"]) == 3
    assert next(p for p in out["packages"] if p["name"] == "dlt")["outdated"] is True

    back = client.post(f"/api/versions/environments/{env_id}/rollback", json={"index": 0}).json()
    assert back["dlt_pinned"] == "1.5.0"
    out = client.put(f"/api/versions/environments/{env_id}/pin/dlt", json={"version": ""}).json()
    assert out["dlt_spec"] is None
    assert client.put(f"/api/versions/environments/{env_id}/pin/dlt", json={"version": "nope"}).status_code == 400
    assert client.post(f"/api/versions/environments/{env_id}/rollback", json={"index": 99}).status_code == 400

    overview = client.get("/api/versions").json()
    assert any(t["name"] == "dlt" for t in overview["tools"])
    assert any(e["id"] == env_id for e in overview["environments"])


def test_upgrade_dbt_package(client, project, monkeypatch):
    pid, dest = project
    (dest / "packages.yml").write_text("packages:\n  - package: dbt-labs/dbt_utils\n    version: [\">=1.0.0\", \"<2.0.0\"]\n")
    monkeypatch.setattr(versions.packages, "_get", lambda path, ttl=3600: {"latest": "1.3.2"})
    got = client.get(f"/api/versions/projects/{pid}/dbt-packages").json()["packages"]
    assert got[0]["name"] == "dbt-labs/dbt_utils" and got[0]["latest"] == "1.3.2"
    client.post(f"/api/versions/projects/{pid}/dbt-packages", json={"package": "dbt-labs/dbt_utils"})
    assert ">=1.3.2" in (dest / "packages.yml").read_text()
    assert client.post(f"/api/versions/projects/{pid}/dbt-packages", json={"package": "x/y"}).status_code == 400


def test_dbt_packages_per_environment(client, project, monkeypatch):
    pid, dest = project
    (dest / "packages.yml").write_text("packages:\n  - package: dbt-labs/dbt_utils\n    version: [\">=1.0.0\", \"<2.0.0\"]\n")
    monkeypatch.setattr(versions.packages, "_get", lambda path, ttl=3600: {"latest": "1.3.2"})
    dev = client.post(f"/api/projects/{pid}/environments", json={"name": "Dev", "kind": "development"}).json()["id"]
    got = client.get(f"/api/versions/environments/{dev}/dbt-packages").json()
    assert got["checkout"] and got["packages"][0]["latest"] == "1.3.2"
    client.post(f"/api/versions/environments/{dev}/dbt-packages", json={"package": "dbt-labs/dbt_utils"})
    assert ">=1.3.2" in (dest / "packages.yml").read_text()
