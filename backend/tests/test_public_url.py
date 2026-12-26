"""The app's address can be set in the app and wins over ELTMO_PUBLIC_URL."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    from app import main

    with TestClient(main.app, follow_redirects=False) as c:
        yield c


def test_set_change_and_reset_public_url(client):
    from app import config
    base = client.get("/api/settings").json()["public_url"]
    assert base["value"] == config.public_url()

    r = client.put("/api/settings", json={"public_url": "https://kiln.acme.io/"})
    assert r.status_code == 200
    body = r.json()
    assert body["public_url"] == {"value": "https://kiln.acme.io", "source": "app", "env_value": base["env_value"]}
    assert any("webhook" in n.lower() for n in body["public_url_notes"])
    assert config.public_url() == "https://kiln.acme.io"

    # the GitHub App manifest follows it
    m = client.post("/api/github-app/manifest", json={}).json()
    assert m["manifest"]["redirect_url"] == "https://kiln.acme.io/api/github-app/callback"

    same = client.put("/api/settings", json={"public_url": "https://kiln.acme.io"}).json()
    assert same["public_url_notes"] == []

    for bad in ("kiln.acme.io", "ftp://x.io", "https://x.io/app"):
        assert client.put("/api/settings", json={"public_url": bad}).status_code == 400

    back = client.put("/api/settings", json={"public_url": ""}).json()
    assert back["public_url"]["source"] in ("env", "default")
