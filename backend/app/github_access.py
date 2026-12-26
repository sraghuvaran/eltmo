"""How Eltmo itself talks to GitHub, so people do not each need a personal token.

Two optional pieces, modelled on how Looker connects to Git:

* **Deploy key** (one SSH key pair per repository). Eltmo generates it, shows the public half, and an
  admin adds it once under the repository's Settings > Deploy keys with write access. All git push, pull
  and fetch for that repository then go over SSH with that key. Commits still carry the signed-in
  person's name and email as author.
* **GitHub App** (one per Eltmo install). Created with GitHub's "app manifest" flow in two clicks.
  Eltmo signs in as the App's installation on the repository to open, merge and read pull requests and
  checks. Approvals are the exception: GitHub counts them only from a real person's account.

Both private keys are encrypted at rest with the same key as the other stored secrets. Personal and shared
tokens keep working as the fallback when neither is set up.
"""
from __future__ import annotations

import base64
import calendar
import hashlib
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding

from . import config, store, vault


class AccessError(ValueError):
    pass


def web_url() -> str:
    """GitHub's website (ELTMO_GITHUB_WEB_URL for GitHub Enterprise Server or a test stand-in)."""
    return (config.env("ELTMO_GITHUB_WEB_URL") or "https://github.com").rstrip("/")


def api_url() -> str:
    return (config.env("ELTMO_GITHUB_API_URL") or "https://api.github.com").rstrip("/")


def repo_key(owner: str, repo: str) -> str:
    return f"{owner}/{repo}".lower()


# ---- deploy keys -----------------------------------------------------------------

def _dk(owner: str, repo: str) -> str:
    return f"deploy_key:{repo_key(owner, repo)}"


def _fingerprint(public_blob: bytes) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(public_blob).digest()).decode().rstrip("=")


def deploy_key_status(owner: str, repo: str) -> dict[str, Any]:
    raw = store.get_setting(_dk(owner, repo))
    if not raw:
        return {"configured": False, "public_key": None, "fingerprint": None, "settings_url": _deploy_keys_page(owner, repo)}
    data = json.loads(raw)
    return {"configured": True, "public_key": data["public"], "fingerprint": data["fingerprint"],
            "created_at": data.get("created_at"), "settings_url": _deploy_keys_page(owner, repo)}


def _deploy_keys_page(owner: str, repo: str) -> str:
    return f"{web_url()}/{owner}/{repo}/settings/keys/new"


def generate_deploy_key(owner: str, repo: str, replace: bool = False) -> dict[str, Any]:
    if store.get_setting(_dk(owner, repo)) and not replace:
        raise AccessError("This repository already has a deploy key. Replace it to make a new one.")
    key = ed25519.Ed25519PrivateKey.generate()
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                                serialization.NoEncryption()).decode()
    public_line = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
    blob = base64.b64decode(public_line.split()[1])
    public = f"{public_line} eltmo-{owner}-{repo}"
    store.set_setting(_dk(owner, repo), json.dumps({
        "private": vault.encrypt(private), "public": public, "fingerprint": _fingerprint(blob),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }))
    return deploy_key_status(owner, repo)


def delete_deploy_key(owner: str, repo: str) -> None:
    store.set_setting(_dk(owner, repo), None)
    path = _key_file(owner, repo)
    if path.exists():
        path.unlink()


def _ssh_dir() -> Path:
    path = config.data_dir() / "ssh"
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _key_file(owner: str, repo: str) -> Path:
    return _ssh_dir() / (hashlib.sha256(repo_key(owner, repo).encode()).hexdigest()[:24] + ".key")


def ssh_env(owner: str, repo: str) -> dict[str, str] | None:
    """Environment that makes git use this repository's deploy key, or None when it has none."""
    raw = store.get_setting(_dk(owner, repo))
    if not raw:
        return None
    private = vault.decrypt(json.loads(raw)["private"])
    if not private:
        return None
    path = _key_file(owner, repo)
    if not path.exists() or path.read_text() != private:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(private if private.endswith("\n") else private + "\n")
    known = _ssh_dir() / "known_hosts"
    return {"GIT_SSH_COMMAND": f"ssh -i {path} -o IdentitiesOnly=yes -o BatchMode=yes "
                               f"-o StrictHostKeyChecking=accept-new -o UserKnownHostsFile={known}"}


# ---- GitHub App ------------------------------------------------------------------

APP_KEY = "github_app"
STATE_KEY = "github_app_state"
_token_cache: dict[str, tuple[str, float]] = {}


def _app() -> dict[str, Any] | None:
    raw = store.get_setting(APP_KEY)
    return json.loads(raw) if raw else None


def app_status() -> dict[str, Any]:
    app = _app()
    if not app:
        return {"configured": False}
    return {"configured": True, "slug": app["slug"], "app_id": app["id"], "owner": app.get("owner"),
            "html_url": app.get("html_url") or f"{web_url()}/apps/{app['slug']}",
            "install_url": f"{web_url()}/apps/{app['slug']}/installations/new"}


def manifest(org: str | None = None) -> dict[str, Any]:
    """Start the two-click setup: the page auto-posts `manifest` to `post_url`, GitHub asks the admin to
    confirm, then sends the browser back to the callback URL with a one-time code."""
    if _app():
        raise AccessError("A GitHub App is already connected. Disconnect it first to create another.")
    org = (org or "").strip() or None
    if org and not re.fullmatch(r"[\w.-]+", org):
        raise AccessError("Enter a GitHub organization name, or leave it empty to create the App on your own account")
    state = secrets.token_urlsafe(24)
    store.set_setting(STATE_KEY, json.dumps({"state": state, "expires": time.time() + 3600}))
    base = config.public_url().rstrip("/")
    name = f"Eltmo {secrets.token_hex(2)}"
    body = {
        "name": name,
        "url": base or "https://github.com/sraghuvaran/eltmo",
        "redirect_url": f"{base}/api/github-app/callback",
        "setup_url": f"{base}/api/github-app/installed",
        "public": False,
        "hook_attributes": {"url": f"{base}/api/github/webhook", "active": False},
        "default_permissions": {
            "contents": "write", "pull_requests": "write", "checks": "read", "statuses": "write",
            "metadata": "read", "workflows": "write", "administration": "read",
        },
        "default_events": [],
    }
    path = f"/organizations/{org}/settings/apps/new" if org else "/settings/apps/new"
    return {"post_url": f"{web_url()}{path}?state={state}", "manifest": body}


def finish_manifest(code: str, state: str) -> dict[str, Any]:
    raw = store.get_setting(STATE_KEY)
    saved = json.loads(raw) if raw else {}
    if not saved or not secrets.compare_digest(saved.get("state", ""), state or "") or saved.get("expires", 0) < time.time():
        raise AccessError("This GitHub setup link expired or was not started here. Start again from Settings.")
    store.set_setting(STATE_KEY, None)
    data = _request("POST", f"/app-manifests/{urllib.parse.quote(code, safe='')}/conversions", None, None)
    store.set_setting(APP_KEY, json.dumps({
        "id": data["id"], "slug": data["slug"], "html_url": data.get("html_url"),
        "owner": (data.get("owner") or {}).get("login"),
        "pem": vault.encrypt(data["pem"]),
    }))
    return app_status()


def disconnect_app() -> None:
    store.set_setting(APP_KEY, None)
    _token_cache.clear()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _jwt(app: dict[str, Any]) -> str:
    pem = vault.decrypt(app["pem"])
    key = serialization.load_pem_private_key((pem or "").encode(), None)
    now = int(time.time())
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    payload = _b64(json.dumps({"iat": now - 30, "exp": now + 540, "iss": str(app["id"])}).encode())
    sig = key.sign(f"{head}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())  # type: ignore[union-attr]
    return f"{head}.{payload}.{_b64(sig)}"


def _request(method: str, path: str, body: dict | None, bearer: str | None) -> dict[str, Any]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "eltmo", "Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(api_url() + path, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            raw = res.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode(errors="replace")).get("message", str(exc))
        except ValueError:
            detail = str(exc)
        raise AccessError(f"GitHub: {detail}") from exc
    except urllib.error.URLError as exc:
        raise AccessError(f"Could not reach GitHub: {exc.reason}") from exc


def installation_token(owner: str, repo: str) -> str | None:
    """A short-lived token for the App's installation on this repository, or None when the App is not
    set up or not installed there."""
    app = _app()
    if not app:
        return None
    key = repo_key(owner, repo)
    cached = _token_cache.get(key)
    if cached and cached[1] > time.time() + 120:
        return cached[0]
    try:
        jwt = _jwt(app)
        inst = _request("GET", f"/repos/{owner}/{repo}/installation", None, jwt)
        tok = _request("POST", f"/app/installations/{inst['id']}/access_tokens",
                       {"repositories": [repo]}, jwt)
    except (AccessError, KeyError, ValueError):
        return None
    expires = calendar.timegm(time.strptime(tok["expires_at"], "%Y-%m-%dT%H:%M:%SZ")) if tok.get("expires_at") else time.time() + 3000
    _token_cache[key] = (tok["token"], expires)
    return tok["token"]


def app_installed_on(owner: str, repo: str) -> bool:
    return bool(installation_token(owner, repo))


def summary(owner: str | None, repo: str | None) -> dict[str, Any]:
    """What the Git page and Settings need to say about how Eltmo reaches this repository."""
    app = app_status()
    out: dict[str, Any] = {"app": app, "deploy_key": None, "app_installed": None}
    if owner and repo:
        out["deploy_key"] = deploy_key_status(owner, repo)
        if app["configured"]:
            out["app_installed"] = app_installed_on(owner, repo)
    return out
