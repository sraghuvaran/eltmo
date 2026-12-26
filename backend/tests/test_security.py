"""Fixes from the security review: account linking, the SQL page's limits, outbound URL checks,
masking, option injection and response headers. None of this needs dbt or a warehouse."""
from __future__ import annotations

import pytest

from test_enterprise import H, _setup  # noqa: F401
from test_ops import _oidc_login, client  # noqa: F401


def test_sso_email_cannot_take_over_an_existing_account(client, monkeypatch):
    _setup(client)  # ada@example.com is the admin, with a password
    intruder = _oidc_login(monkeypatch, "evil-subject", "ada@example.com", [])
    assert intruder["username"] != "ada" and intruder["role"] != "admin"
    me = client.get("/api/users").json()
    ada = next(u for u in me if u["username"] == "ada")
    assert ada["provider"] == "local"


def test_sso_email_claims_only_an_unused_account_an_admin_made(client, monkeypatch):
    _setup(client)
    res = client.post("/api/users", headers=H, json={"username": "bob", "email": "bob@example.com", "role": "developer"})
    assert res.status_code == 201
    user = _oidc_login(monkeypatch, "bob-sub", "bob@example.com", [])
    assert user["username"] == "bob" and user["role"] == "developer"


def test_unverified_oidc_email_is_ignored(client, monkeypatch):
    from app import auth

    monkeypatch.setattr(auth, "_oidc_config", lambda: {"token_endpoint": "t", "userinfo_endpoint": "u"})
    answers = iter([{"access_token": "x"}, {"sub": "s", "email": "a@b.c"}])  # no email_verified claim
    monkeypatch.setattr(auth, "_http_json", lambda *a, **k: next(answers))
    assert auth._oidc_identity("code", "v")["email"] is None


def test_login_is_throttled_per_name_even_when_the_address_changes(client):
    from app import auth

    _setup(client)
    auth._failures.clear()
    for i in range(20):
        auth.record_failure(f"10.0.0.{i}:ada")
    with pytest.raises(Exception):
        auth.throttle("10.9.9.9:ada")


def test_api_token_cannot_change_the_password(client):
    _setup(client)
    token = client.post("/api/me/tokens", headers=H, json={"name": "ci"}).json()["token"]
    res = client.put("/api/me/password", headers={"Authorization": f"Bearer {token}"},
                     json={"current": "correct horse 1", "new": "another long password"})
    assert res.status_code == 403


def test_password_change_ends_other_sessions(client):
    from fastapi.testclient import TestClient
    from app import main

    _setup(client)
    other = TestClient(main.app)
    assert other.post("/api/auth/login", json={"username": "ada", "password": "correct horse 1"}).status_code == 200
    assert other.get("/api/projects").status_code == 200
    res = client.put("/api/me/password", headers=H, json={"current": "correct horse 1", "new": "a brand new password"})
    assert res.status_code == 200
    assert other.get("/api/projects").status_code == 401
    assert client.get("/api/projects").status_code == 200


def test_security_headers(client):
    res = client.get("/api/health")
    assert res.headers["x-frame-options"] == "DENY" and res.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in res.headers["content-security-policy"]


def test_select_words_cannot_become_dbt_options():
    from app import runner

    project = {"target": None, "id": 1, "path": "/tmp/x"}
    runner.build_args(project, "build", select="stg_orders+ tag:daily")
    with pytest.raises(ValueError):
        runner.build_args(project, "build", select="a --project-dir /data/repos/other")
    with pytest.raises(ValueError):
        runner.build_args(project, "build", exclude="-x")


def test_dbt_does_not_see_the_app_secrets(client, monkeypatch):
    from app import runner

    for name in ("ELTMO_SECRET_KEY", "ELTMO_METRICS_TOKEN", "DATABASE_URL", "ELTMO_SMTP_PASSWORD"):
        monkeypatch.setenv(name, "hunter2")
    env = runner.dbt_env({"id": 1, "path": "/tmp/x"}, None)
    assert not {"ELTMO_SECRET_KEY", "ELTMO_METRICS_TOKEN", "DATABASE_URL", "ELTMO_SMTP_PASSWORD"} & set(env)


def test_sql_page_refuses_templates_that_run_statements():
    from app import sqlquery

    sqlquery.check_template("select * from {{ ref('orders') }} where d > '{{ var(\"d\") }}'")
    for bad in ("{{ run_query('drop table x') }} select 1", "select '{{ env_var(\"ELTMO_SECRET_KEY\") }}'",
                "{% do adapter.execute('x') %}select 1"):
        with pytest.raises(sqlquery.QueryError):
            sqlquery.check_template(bad)


def test_duckdb_sql_page_cannot_read_server_files(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    from app.warehouses.duck import DuckDBAdapter

    db = tmp_path / "w.duckdb"
    conn = duckdb.connect(str(db))
    conn.execute("create table t as select 1 as x")
    conn.close()
    conn = duckdb.connect(str(db), read_only=True)
    DuckDBAdapter().harden(conn, 30)
    assert conn.execute("select x from t").fetchall() == [(1,)]
    secret = tmp_path / "secret.txt"
    secret.write_text("topsecret")
    for sql in (f"select * from read_text('{secret}')", "select * from glob('/*')"):
        with pytest.raises(Exception):
            conn.execute(sql)
    with pytest.raises(Exception):
        conn.execute("set enable_external_access = true")


def test_masking_covers_expressions_built_from_a_sensitive_column(monkeypatch):
    from app import governance

    monkeypatch.setattr(governance, "can_see_sensitive", lambda u, p: False)
    monkeypatch.setattr(governance, "masked_names", lambda p, uids=None: {"email"})
    monkeypatch.setattr(governance.artifacts, "manifest", lambda p: {"nodes": {}})
    result = {"columns": ["a", "b", "c", "n"], "rows": [["x@y.z", "X@Y.Z", "x@y.zx", 3]]}
    out = governance.apply_mask({}, None, result,
                                "select email as a, upper(email) as b, email || 'x' as c, count(email) as n from t",
                                "postgres")
    assert out["rows"][0][:3] == [governance.MASK] * 3 and out["rows"][0][3] == 3


def test_outbound_urls_block_metadata_and_private_addresses(monkeypatch):
    from app import netguard

    with pytest.raises(netguard.BlockedURL):
        netguard.check("http://169.254.169.254/latest/meta-data/", allow_private=True)
    with pytest.raises(netguard.BlockedURL):
        netguard.check("https://127.0.0.1/hook")
    with pytest.raises(netguard.BlockedURL):
        netguard.check("file:///etc/passwd")
    netguard.check("https://127.0.0.1/hook", allow_private=True)


def test_metric_filter_values_cannot_open_a_template():
    from app import metrics

    assert metrics.where_clause([{"dimension": "order__status", "op": "=", "value": "shipped"}])
    with pytest.raises(metrics.MetricError):
        metrics.where_clause([{"dimension": "order__status", "op": "=", "value": "{{ 7*7 }}"}])


def test_remote_branch_lookup_refuses_the_metadata_address(client):
    _setup(client)
    res = client.post("/api/git/remote-branches", headers=H, json={"url": "https://169.254.169.254/x.git"})
    assert res.status_code == 400


def test_app_page_is_revalidated_and_assets_are_cached(client, tmp_path, monkeypatch):
    from app import main

    if not main._dist.exists():
        pytest.skip("frontend not built")
    res = client.get("/p/1/catalog")
    assert res.headers.get("cache-control") == "no-cache"


def test_pick_lists_offer_people_and_hide_connections_from_viewers(client, tmp_path):
    from test_access import _login  # noqa: F401
    from app import main

    _setup(client)
    import subprocess
    proj = tmp_path / "pp"
    proj.mkdir()
    (proj / "dbt_project.yml").write_text("name: pp\nprofile: pp\n")
    pid = client.post("/api/projects", headers=H, json={"path": str(proj)}).json()["id"]
    got = client.get(f"/api/projects/{pid}/pick-lists", headers=H).json()
    assert {"people", "teams", "owners", "domains", "models", "sources", "columns", "connections"} <= set(got)
    assert any(p["hint"] == "ada" for p in got["people"])
    client.post("/api/users", headers=H, json={"username": "vee", "role": "viewer", "password": "password-123"})
    vee = _login(main.app, "vee", "password-123")
    assert vee.get(f"/api/projects/{pid}/pick-lists", headers=H).json()["connections"] == []


def test_connection_goes_to_the_address_that_was_checked(monkeypatch):
    """DNS rebinding: a name that is public at check time and loopback at connect time is refused."""
    import http.server
    import socket
    import threading
    import urllib.error

    from app import netguard

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200); self.end_headers(); self.wfile.write(b"secret")

        def log_message(self, *a):  # noqa: ANN002
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
    answers = iter([[(2, 1, 6, "", ("93.184.216.34", port))], [(2, 1, 6, "", ("127.0.0.1", port))]] * 5)
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: next(answers) if host == "rebind.example" else real(host, *a, **k))
    try:
        with pytest.raises(urllib.error.URLError):
            netguard.urlopen(f"http://rebind.example:{port}/", timeout=3)
        # a private address is reached only when allowed, and then through the checked address
        monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: [(2, 1, 6, "", ("127.0.0.1", port))])
        assert netguard.urlopen(f"http://anything.example:{port}/", timeout=3, allow_private=True).read() == b"secret"
        with pytest.raises(urllib.error.URLError):
            netguard.urlopen(f"http://anything.example:{port}/", timeout=3, allow_private=False)
    finally:
        srv.shutdown()


def test_public_servers_have_no_open_setup_or_open_github_signup(client, monkeypatch):
    from app import auth

    monkeypatch.setenv("ELTMO_ALLOW_OPEN_SETUP", "")
    monkeypatch.setenv("ELTMO_PUBLIC_URL", "https://eltmo.example.com")
    me = client.get("/api/auth/me").json()
    assert me["needs_setup"] is True and me["setup_code_needed"] is True
    assert client.post("/api/auth/setup", json={"username": "ada", "password": "correct horse 1"}).status_code == 403
    monkeypatch.setenv("ELTMO_PUBLIC_URL", "http://localhost:8000")
    assert auth.open_first_admin_allowed("localhost:8000") and not auth.open_first_admin_allowed("10.0.0.5:8000")
    # GitHub sign-in without an organization: no new accounts unless signup is switched on
    monkeypatch.delenv("ELTMO_ALLOW_SIGNUP", raising=False)
    monkeypatch.delenv("ELTMO_GITHUB_ORG", raising=False)
    assert not auth.signup_allowed("github") and auth.signup_allowed("oidc")
    monkeypatch.setenv("ELTMO_GITHUB_ORG", "acme")
    assert auth.signup_allowed("github")
    monkeypatch.setenv("ELTMO_ALLOW_SIGNUP", "false")
    assert not auth.signup_allowed("github")
    monkeypatch.setenv("ELTMO_ALLOW_SIGNUP", "true")
    monkeypatch.delenv("ELTMO_GITHUB_ORG", raising=False)
    assert auth.signup_allowed("github")


def test_script_policy_is_enforced_by_default(client, monkeypatch):
    monkeypatch.delenv("ELTMO_CSP", raising=False)
    res = client.get("/")
    if "text/html" in res.headers.get("content-type", ""):
        assert "script-src 'self'" in res.headers["content-security-policy"]
        assert "content-security-policy-report-only" not in res.headers


def test_profiles_yml_cannot_reach_the_servers_own_secrets(monkeypatch):
    """The web server renders profiles.yml, which developers write."""
    from app import connections

    monkeypatch.setenv("PGHOST", "db.internal")
    for name in ("ELTMO_SECRET_KEY", "DATAKILN_SECRET_KEY", "ELTMO_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.setenv(name, "only-for-the-app")
        assert connections._render("{{ env_var('" + name + "') }}") == ""
    assert connections._render("{{ env_var('PGHOST') }}") == "db.internal"
    assert connections._render("{{ env_var('NOT_SET', '5432') | as_number }}") == 5432
    for attack in ("{{ ''.__class__.__mro__[1].__subclasses__() }}", "{{ env_var.__globals__ }}",
                   "{{ env_var.__globals__['os'].environ }}"):
        try:
            out = str(connections._render(attack))
        except connections.ConnectionError_:
            continue
        assert "only-for-the-app" not in out and "class" not in out
