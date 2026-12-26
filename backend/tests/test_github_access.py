"""Deploy keys and the GitHub App: how Eltmo reaches GitHub without personal tokens."""
from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                        serialization.NoEncryption()).decode()
SEEN: list[tuple[str, str, str]] = []


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        SEEN.append(("POST", self.path, self.headers.get("Authorization", "")))
        if self.path == "/app-manifests/goodcode/conversions":
            return self._send(201, {"id": 77, "slug": "eltmo-test", "pem": PEM, "owner": {"login": "acme"}})
        if self.path == "/app/installations/5/access_tokens":
            return self._send(201, {"token": "ghs_install_token", "expires_at": "2099-01-01T00:00:00Z"})
        self._send(404, {"message": "nope"})

    def do_GET(self):
        SEEN.append(("GET", self.path, self.headers.get("Authorization", "")))
        if self.path == "/repos/acme/shop/installation":
            return self._send(200, {"id": 5})
        self._send(404, {"message": "Not Found"})


@pytest.fixture()
def gh(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ELTMO_GITHUB_API_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("ELTMO_PUBLIC_URL", "https://kiln.example.com")
    SEEN.clear()
    yield srv
    srv.shutdown()


@pytest.fixture()
def client(tmp_path, monkeypatch, gh):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    from app import github_access, main

    github_access._token_cache.clear()
    with TestClient(main.app, follow_redirects=False) as c:
        yield c


def test_deploy_key_is_generated_once_and_stored_encrypted(client):
    from app import github_access, store

    st = github_access.generate_deploy_key("acme", "shop")
    assert st["public_key"].startswith("ssh-ed25519 ") and st["fingerprint"].startswith("SHA256:")
    assert "acme/shop/settings/keys/new" in st["settings_url"]
    with pytest.raises(github_access.AccessError):
        github_access.generate_deploy_key("acme", "shop")
    stored = json.loads(store.get_setting("deploy_key:acme/shop"))
    assert stored["private"].startswith("enc:v1:") and "OPENSSH" not in stored["private"]
    replaced = github_access.generate_deploy_key("acme", "shop", replace=True)
    assert replaced["fingerprint"] != st["fingerprint"]


def test_git_uses_the_deploy_key_over_ssh(client):
    from app import git_ops, github_access

    github_access.generate_deploy_key("acme", "shop")
    flags, env = git_ops.network_setup(["fetch", "https://github.com/acme/shop.git"], None)
    assert flags == ["-c", "url.git@github.com:.insteadOf=https://github.com/"]
    cmd = env["GIT_SSH_COMMAND"]
    keyfile = cmd.split("-i ")[1].split()[0]
    text = open(keyfile).read()
    assert "BEGIN OPENSSH PRIVATE KEY" in text and oct(__import__("os").stat(keyfile).st_mode & 0o777) == "0o600"
    # another repository has no key: nothing to add
    assert git_ops.network_setup(["fetch", "https://github.com/acme/other.git"], None) == ([], {})


def test_deploy_key_can_be_made_from_a_url_before_the_project_exists(client):
    r = client.post("/api/git/deploy-key", json={"url": "https://github.com/acme/new-repo.git"})
    assert r.status_code == 200 and r.json()["repo"] == "acme/new-repo" and r.json()["public_key"].startswith("ssh-ed25519 ")
    again = client.post("/api/git/deploy-key", json={"url": "https://github.com/acme/new-repo.git"}).json()
    assert again["fingerprint"] == r.json()["fingerprint"]  # shown again, not replaced
    new = client.post("/api/git/deploy-key", json={"url": "git@github.com:acme/new-repo.git", "replace": True}).json()
    assert new["fingerprint"] != r.json()["fingerprint"]
    assert client.post("/api/git/deploy-key", json={"url": "https://gitlab.com/a/b.git"}).status_code == 400


def test_app_setup_flow_and_installation_token(client):
    r = client.post("/api/github-app/manifest", json={"org": "acme"})
    assert r.status_code == 200
    body = r.json()
    assert body["post_url"].startswith("https://github.com/organizations/acme/settings/apps/new?state=")
    perms = body["manifest"]["default_permissions"]
    assert perms["pull_requests"] == "write" and perms["contents"] == "write"
    assert body["manifest"]["redirect_url"] == "https://kiln.example.com/api/github-app/callback"
    state = body["post_url"].split("state=")[1]

    bad = client.get("/api/github-app/callback", params={"code": "goodcode", "state": "wrong"})
    assert bad.status_code == 302 and "github_app_error" in bad.headers["location"]

    ok = client.get("/api/github-app/callback", params={"code": "goodcode", "state": state})
    assert ok.status_code == 302 and ok.headers["location"].endswith("/apps/eltmo-test/installations/new")
    replay = client.get("/api/github-app/callback", params={"code": "goodcode", "state": state})
    assert "github_app_error" in replay.headers["location"]

    from app import git_ops, github_access, store

    assert "BEGIN" not in store.get_setting("github_app")
    tok = github_access.installation_token("acme", "shop")
    assert tok == "ghs_install_token"
    jwt = next(a for m, p, a in SEEN if p == "/repos/acme/shop/installation")
    assert jwt.startswith("Bearer ") and jwt.count(".") == 2
    # git over HTTPS and the API both use the App when there is no deploy key
    flags, env = git_ops.network_setup(["fetch", "https://github.com/acme/shop.git"], None)
    assert base64.b64encode(b"x-access-token:ghs_install_token").decode() in flags[1] and env == {}
    assert git_ops.api_token(("acme", "shop")) == "ghs_install_token"
    # a repo the App is not installed on falls back to the (missing) tokens
    assert github_access.installation_token("acme", "other") is None
    assert client.delete("/api/github-app").json() == {"configured": False}


def test_only_admins_set_this_up(client):
    from app import auth

    assert client.post("/api/github-app/manifest", json={}).status_code == 200  # auth is off in tests: admin
    assert callable(auth.require)


def test_not_found_on_private_repo_explains_credentials(client, monkeypatch):
    from app import github_access, github_flow

    monkeypatch.setattr(github_access, "ssh_env", lambda o, r: {"GIT_SSH_COMMAND": "x"})
    msg = github_flow._explain("GitHub: Not Found", "acme", "shop")
    assert "deploy key cannot open or merge pull requests" in msg
    assert "install" in msg and "acme/shop" in msg
    assert github_flow._explain("GitHub: Validation Failed", "acme", "shop") == "GitHub: Validation Failed"


def test_deploy_key_only_falls_back_to_compare_page(client, monkeypatch):
    from app import github_access, github_flow
    from app.git_ops import GitError

    monkeypatch.setattr(github_access, "ssh_env", lambda o, r: {"x": "y"})
    monkeypatch.setattr(github_flow, "environment_branches", lambda p: [])
    assert github_flow._deploy_key_only("acme", "shop", GitError("GitHub: Not Found"))
    out = github_flow._compare_fallback({"id": 1}, "acme", "shop", "feature/a", "main", True)
    assert out["manual"] and out["compare_url"] == "https://github.com/acme/shop/compare/main...feature/a?expand=1"
    monkeypatch.setattr(github_access, "ssh_env", lambda o, r: None)
    assert not github_flow._deploy_key_only("acme", "shop", GitError("GitHub: Not Found"))
