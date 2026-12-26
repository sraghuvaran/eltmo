"""Sign-in, email, backup and limit settings an admin changes in the app (serversettings.py)."""
from __future__ import annotations

import json
import re
import urllib.parse

import pytest
from fastapi.testclient import TestClient

H = {"X-Requested-With": "eltmo"}
URL = "/api/server-settings"
OIDC = {"ELTMO_OIDC_ISSUER": "https://login.acme.io", "ELTMO_OIDC_CLIENT_ID": "eltmo", "ELTMO_OIDC_CLIENT_SECRET": "s3cret-value"}


@pytest.fixture()
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ELTMO_DEMO_PROJECT", "off")
    from app import serversettings

    serversettings.forget()
    yield monkeypatch
    serversettings.forget()


@pytest.fixture()
def client(server):
    server.setenv("ELTMO_AUTH", "on")
    from app import main

    with TestClient(main.app, follow_redirects=False) as c:
        assert c.post("/api/auth/setup", json={"username": "ada", "password": "correct horse 1"}).status_code == 200
        yield c


def put(client, **values):
    return client.put(URL, headers=H, json={"values": values})


def fields(client, section):
    return {f["name"]: f for f in client.get(URL).json()["sections"][section]["fields"]}


def provider(monkeypatch, **info):
    """A stand-in identity provider."""
    from app import auth

    monkeypatch.setattr(auth, "_oidc_config", lambda: {"authorization_endpoint": "https://login.acme.io/auth", "token_endpoint": "token",
                                                       "userinfo_endpoint": "info"})
    who = {"sub": "1", "preferred_username": "ada.l", "email": "ada@acme.io", "email_verified": True, **info}
    monkeypatch.setattr(auth, "_http_json", lambda url, *a, **k: {"access_token": "x"} if url == "token" else who)


def go_through(client, start):
    res = client.get(start)
    assert res.status_code == 302, res.text
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(res.headers["location"]).query)["state"][0]
    return client.get("/api/auth/oauth/oidc/callback", params={"code": "c", "state": state})


def test_saved_values_win_over_variables_and_can_be_given_back(client, server):
    from app import config, serversettings

    server.setenv("DATAKILN_SQL_MAX_ROWS", "500")
    shown = fields(client, "queries")["ELTMO_SQL_MAX_ROWS"]
    assert shown["value"] == "500" and shown["source"] == "server"
    assert put(client, ELTMO_SQL_MAX_ROWS=2000).status_code == 200
    assert config.env("ELTMO_SQL_MAX_ROWS") == config.env("DATAKILN_SQL_MAX_ROWS") == "2000"
    shown = fields(client, "queries")["ELTMO_SQL_MAX_ROWS"]
    assert shown["source"] == "app" and shown["on_server"]
    # emptied in the app: not the variable again, but the default
    server.setenv("ELTMO_GITHUB_ORG", "acme")
    put(client, ELTMO_GITHUB_ORG="")
    assert config.env("ELTMO_GITHUB_ORG") is None
    server.setenv("ELTMO_IGNORE_SAVED_SETTINGS", "true")
    assert config.env("ELTMO_SQL_MAX_ROWS") == "500" and client.get(URL).json()["ignored"] is True
    server.delenv("ELTMO_IGNORE_SAVED_SETTINGS")
    put(client, ELTMO_SQL_MAX_ROWS=None, ELTMO_GITHUB_ORG=None)
    assert config.env("ELTMO_SQL_MAX_ROWS") == "500" and config.env("ELTMO_GITHUB_ORG") == "acme"
    put(client, ELTMO_SQL_MAX_ROWS=3000)
    assert serversettings.main(["clear", "ELTMO_SQL_MAX_ROWS"]) == 0 and config.env("ELTMO_SQL_MAX_ROWS") == "500"


@pytest.mark.parametrize("name, value", [
    ("ELTMO_SQL_MAX_ROWS", "many"), ("ELTMO_SQL_MAX_ROWS", 1), ("ELTMO_BACKUP_SCHEDULE", "at noon"), ("ELTMO_OIDC_ISSUER", "http://login.acme.io"),
    ("ELTMO_OIDC_ISSUER", "login.acme.io"), ("ELTMO_DEFAULT_ROLE", "admin"), ("ELTMO_ADMIN_EMAILS", "ada"), ("ELTMO_SMTP_FROM", "a@b.c\nBcc: x@y.z"),
    # what stays with the person who runs the server
    ("ELTMO_BACKUP_UPLOAD_COMMAND", "rm -rf /"), ("ELTMO_SECRET_KEY", "x"), ("ELTMO_ALLOW_PRIVATE_URLS", "true"), ("ELTMO_AUTH", "none")])
def test_refuses_bad_values_and_server_only_settings(client, name, value):
    before = client.get(URL).json()
    assert put(client, **{name: value, "ELTMO_SQL_TIMEOUT": 99}).status_code == 400
    assert client.get(URL).json() == before  # all or nothing


def test_secrets_are_encrypted_never_shown_and_bound_to_their_place(client):
    from app import config, store

    res = put(client, **OIDC)
    assert res.status_code == 200 and "s3cret-value" not in res.text
    assert fields(client, "oidc")["ELTMO_OIDC_CLIENT_SECRET"] | {"is_set": True, "value": ""} == fields(client, "oidc")["ELTMO_OIDC_CLIENT_SECRET"]
    assert "s3cret-value" not in json.dumps(store.settings_like("server:"))
    assert config.env("ELTMO_OIDC_CLIENT_SECRET") == "s3cret-value"
    assert "s3cret-value" not in json.dumps(client.get("/api/audit").json())
    moved = put(client, ELTMO_OIDC_ISSUER="https://evil.example")
    assert moved.status_code == 400 and "client secret again" in moved.json()["detail"]
    assert put(client, ELTMO_OIDC_ISSUER="https://sso.acme.io", ELTMO_OIDC_CLIENT_SECRET="new").status_code == 200
    put(client, ELTMO_SMTP_HOST="mail.acme.io", ELTMO_SMTP_PASSWORD="pw")
    assert put(client, ELTMO_SMTP_HOST="evil.example").status_code == 400


def test_only_admins(client):
    client.post("/api/users", headers=H, json={"username": "dev", "password": "correct horse 2", "role": "developer"})
    client.post("/api/auth/login", json={"username": "dev", "password": "correct horse 2"})
    assert client.get(URL).status_code == 403 and put(client, ELTMO_SQL_TIMEOUT=5).status_code == 403
    assert client.get(URL + "/test-sign-in/oidc").status_code == 403
    client.cookies.clear()
    assert client.get(URL).status_code == 401


def test_sign_in_set_up_in_the_app_and_password_off_only_after_it_worked(client, server):
    from app import store

    assert client.get("/api/auth/me").json()["providers"] == []
    put(client, **OIDC, ELTMO_OIDC_NAME="Okta")
    assert client.get("/api/auth/me").json()["providers"] == [{"id": "oidc", "label": "Okta"}]
    assert "test sign-in" in put(client, ELTMO_PASSWORD_LOGIN=False).json()["detail"]

    provider(server)
    res = go_through(client, URL + "/test-sign-in/oidc")
    assert res.headers["location"] == "/sso?tested=oidc"
    last = client.get(URL).json()["sign_in"]["oidc"]["last_test"]
    assert last["ok"] and last["role"] == "viewer" and last["username"] == "ada.l" and last["current"]
    assert store.count_users() == 1 and client.get("/api/auth/me").json()["user"]["username"] == "ada"  # nobody signed in or was made
    assert put(client, ELTMO_PASSWORD_LOGIN=False).status_code == 400  # it worked, but not as an admin

    put(client, ELTMO_ADMIN_EMAILS="ada@acme.io")
    assert client.get(URL).json()["sign_in"]["oidc"]["last_test"]["current"] is False
    go_through(client, URL + "/test-sign-in/oidc")
    assert put(client, ELTMO_PASSWORD_LOGIN=False).status_code == 200
    assert client.get("/api/auth/me").json()["password_login"] is False
    assert client.post("/api/auth/login", json={"username": "ada", "password": "correct horse 1"}).status_code == 403
    # the way in cannot be broken while it is the only one
    assert put(client, ELTMO_OIDC_ISSUER="https://typo.acme.io", ELTMO_OIDC_CLIENT_SECRET="x").status_code == 400
    assert put(client, ELTMO_OIDC_CLIENT_ID=None).status_code == 400
    assert put(client, ELTMO_SQL_TIMEOUT=5).status_code == 200
    # and the person who runs the server can always open the password form again
    server.setenv("ELTMO_IGNORE_SAVED_SETTINGS", "true")
    assert client.post("/api/auth/login", json={"username": "ada", "password": "correct horse 1"}).status_code == 200


def test_a_real_admin_sign_in_counts_as_the_test(client, server):
    put(client, **OIDC, ELTMO_ADMIN_EMAILS="ada@acme.io")
    provider(server)
    assert go_through(client, "/api/auth/oauth/oidc/start").headers["location"] == "/"
    assert put(client, ELTMO_PASSWORD_LOGIN=False).status_code == 200
    # that admin stops being one: the proof is gone
    from app import store

    store.update_user(store.find_user(username="ada.l")["id"], role="viewer")
    client.post("/api/auth/logout")
    from app import serversettings

    with pytest.raises(serversettings.SettingError):
        serversettings.save({"ELTMO_PASSWORD_LOGIN": False})


def test_a_failed_test_says_why(client, server):
    put(client, **OIDC, ELTMO_OIDC_ALLOWED_DOMAINS="other.io")
    provider(server)
    go_through(client, URL + "/test-sign-in/oidc")
    last = client.get(URL).json()["sign_in"]["oidc"]["last_test"]
    assert not last["ok"] and "domain" in last["detail"]


def test_test_sign_in_needs_the_admin_in_the_same_browser(client, server):
    from app import auth

    put(client, **OIDC)
    provider(server)
    res = client.get(URL + "/test-sign-in/oidc")
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(res.headers["location"]).query)["state"][0]
    client.cookies.delete(auth.SESSION_COOKIE)
    res = client.get("/api/auth/oauth/oidc/callback", params={"code": "c", "state": state})
    assert res.headers["location"].startswith("/login?error=")
    from app import serversettings

    assert serversettings.last_test("oidc") is None


def test_issuer_check_never_calls_the_metadata_service(client):
    res = client.post(URL + "/check-issuer", headers=H, json={"issuer": "https://169.254.169.254"})
    assert res.status_code == 400 and "not allowed" in res.json()["detail"]


def test_email_set_up_in_the_app(client, server):
    from app import alerts

    sent = []

    class Smtp:
        def __init__(self, host, port, timeout):
            sent.append((host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, user, password):
            sent.append((user, password))

        def send_message(self, msg):
            sent.append((msg["From"], msg["To"]))

    server.setattr(alerts.smtplib, "SMTP", Smtp)
    assert client.post(URL + "/test-email", headers=H, json={"to": "li@acme.io"}).status_code == 400  # not set up yet
    put(client, ELTMO_SMTP_HOST="mail.acme.io", ELTMO_SMTP_PORT=2525, ELTMO_SMTP_STARTTLS=False, ELTMO_SMTP_USER="u", ELTMO_SMTP_PASSWORD="pw",
        ELTMO_SMTP_FROM="eltmo@acme.io")
    assert client.post(URL + "/test-email", headers=H, json={"to": "li@acme.io"}).status_code == 200
    assert sent == [("mail.acme.io", 2525), ("u", "pw"), ("eltmo@acme.io", "li@acme.io")]


def test_first_admin_with_the_setup_code_from_the_log(server, capfd):
    server.setenv("ELTMO_AUTH", "on")
    server.setenv("ELTMO_ALLOW_OPEN_SETUP", "false")
    server.setenv("ELTMO_PUBLIC_URL", "https://eltmo.acme.io")
    from app import auth, main

    with TestClient(main.app) as c:
        code = re.search(r"setup code: (\S+)", capfd.readouterr().err).group(1)
        me = c.get("/api/auth/me").json()
        assert me["needs_setup"] and me["setup_code_needed"] and code not in json.dumps(me)
        body = {"username": "ada", "password": "correct horse 1"}
        assert c.post("/api/auth/setup", json=body).status_code == 403
        assert c.post("/api/auth/setup", json={**body, "code": "AAAAA-AAAAA-AAAAA-AAAAA"}).status_code == 403
        assert c.post("/api/auth/setup", json={**body, "code": code.lower().replace("-", " ")}).status_code == 200
        assert auth.setup_code() is None
        assert c.post("/api/auth/setup", json={**body, "code": code}).status_code == 403
    auth._failures.clear()


def test_turning_sign_in_on_from_single_user_mode(server):
    from app import config, main, serversettings

    with TestClient(main.app) as c:
        assert c.get("/api/auth/me").json()["auth_enabled"] is False
        assert c.post(URL + "/turn-on-sign-in", json={"username": "ada", "password": "short"}).status_code == 400
        assert config.auth_enabled() is False
        assert c.post(URL + "/turn-on-sign-in", json={"username": "ada", "password": "correct horse 1"}).status_code == 200
        assert c.get("/api/auth/me").json()["user"]["username"] == "ada"
        c.cookies.clear()
        assert c.get("/api/projects").status_code == 401
        server.setenv("ELTMO_IGNORE_SAVED_SETTINGS", "true")
        assert config.auth_enabled() is True  # ignoring saved settings never opens the app to everyone
        assert serversettings.main(["clear", "ELTMO_AUTH"]) == 0 and config.auth_enabled() is False
