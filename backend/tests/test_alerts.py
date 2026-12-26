"""Secrets out of profiles.yml and in external vaults, paging alerts with SLAs, and telemetry."""
from __future__ import annotations

import json
import logging
import sys
import threading
import types
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml
from fastapi.testclient import TestClient

from test_enterprise import H, _setup, _wait_job_run, _why, repo, sh  # noqa: F401


class _Mock(BaseHTTPRequestHandler):
    """Answers like Vault (GET /v1/...) and records alert POSTs."""
    calls: list[dict] = []
    vault: dict[str, dict] = {}

    def log_message(self, *args):  # quiet
        pass

    def do_GET(self):
        if self.headers.get("X-Vault-Token") != "root-token":
            self.send_response(403)
            self.end_headers()
            return
        doc = self.vault.get(self.path)
        self.send_response(200 if doc else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(doc or {"errors": []}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        self.calls.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        self.send_response(202)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status": "success"}')


@pytest.fixture()
def mock_server():
    _Mock.calls = []
    _Mock.vault = {"/v1/secret/data/dbt/prod": {"data": {"data": {"password": "from-vault"}, "metadata": {"version": 3}}},
                   "/v1/kv1/warehouse": {"data": {"value": "kv1-value"}}}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture()
def client(tmp_path, monkeypatch, mock_server):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    monkeypatch.setenv("ELTMO_SLA_CHECK_SECONDS", "100000")
    monkeypatch.setenv("ELTMO_ALLOW_PRIVATE_URLS", "true")  # the stand-in services answer on loopback
    monkeypatch.setenv("VAULT_ADDR", mock_server)
    monkeypatch.setenv("VAULT_TOKEN", "root-token")
    monkeypatch.setenv("ELTMO_PAGERDUTY_URL", mock_server + "/pd")
    monkeypatch.setenv("ELTMO_OPSGENIE_URL", mock_server + "/og")
    from app import auth, main, secrets_store, telemetry

    secrets_store.clear_cache()
    telemetry.reset()
    auth._failures.clear()
    with TestClient(main.app) as c:
        yield c


PG = {"host": "db.internal", "port": 5432, "user": "dbt", "dbname": "shop", "schema": "analytics"}


def test_connection_secrets_live_in_the_encrypted_store_or_a_vault(client, repo, monkeypatch):
    from app import connections, runner, secrets_store, store

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    res = client.put(f"{base}/connections/prod", headers=H,
                     json={"type": "postgres", "fields": {**PG, "password": "typed-in-pass"}})
    assert res.status_code == 200, res.text
    text = (repo / "analytics" / "profiles.yml").read_text()
    assert "typed-in-pass" not in text
    var = secrets_store.var_name(pid, "prod", "password")
    assert var == f"ELTMO_SECRET_P{pid}_PROD_PASSWORD"
    assert yaml.safe_load(text)["sample_shop"]["outputs"]["prod"]["password"] == "{{ env_var('" + var + "') }}"
    conn = next(c for c in res.json()["connections"] if c["name"] == "prod")
    assert conn["fields"]["password"] == connections.MASK and conn["plaintext_secrets"] == []
    raw = store.secrets_with_prefix(var)[var]
    assert "typed-in-pass" not in raw  # encrypted at rest

    project = store.get_project(pid)
    assert connections.resolve(project, "prod")["password"] == "typed-in-pass"
    assert runner.dbt_env({**project, "target": "prod"}, None)[var] == "typed-in-pass"  # only the target's own secrets are passed

    # leaving the password blank keeps it
    client.put(f"{base}/connections/prod", headers=H, json={"type": "postgres", "fields": {**PG, "password": ""}})
    assert connections.resolve(project, "prod")["password"] == "typed-in-pass"

    # a HashiCorp Vault reference (KV v2) is read when needed
    ref = "${vault:secret/data/dbt/prod#password}"
    res = client.put(f"{base}/connections/prod", headers=H, json={"type": "postgres", "fields": {**PG, "password": ref}})
    assert res.status_code == 200, res.text
    assert next(c for c in res.json()["connections"] if c["name"] == "prod")["vault_refs"] == []  # stored, not in file
    assert store.secrets_with_prefix(var)[var] == ref
    assert connections.resolve(project, "prod")["password"] == "from-vault"
    assert secrets_store.resolve("${vault:kv1/warehouse}") == "kv1-value"  # KV v1, default key "value"
    bad = client.put(f"{base}/connections/prod", headers=H,
                     json={"type": "postgres", "fields": {**PG, "password": "${vault:secret/data/missing#password}"}})
    assert bad.status_code == 400 and "404" in bad.json()["detail"]

    # an environment's secret variable can be a vault reference too
    view = {**project, "target": "prod", "_env_vars": {"WAREHOUSE_TOKEN": "${vault:secret/data/dbt/prod#password}", "PLAIN": "x"}}
    env = connections.env_vars(view)
    assert env["WAREHOUSE_TOKEN"] == "from-vault" and env["PLAIN"] == "x" and env[var] == "from-vault"

    # a BigQuery service account key keeps its shape; only the private key leaves the file
    out = {"type": "bigquery", "keyfile_json": {"type": "service_account", "client_email": "a@b.iam",
                                                "private_key": "-----BEGIN PRIVATE KEY-----", "private_key_id": "ab12"}}
    assert connections._secure(project, "bq", out) == ["keyfile_json"]
    assert out["keyfile_json"]["client_email"] == "a@b.iam" and "{{ env_var(" in out["keyfile_json"]["private_key"]
    rendered = connections._render(out["keyfile_json"], connections.env_vars(project))
    assert rendered["private_key"] == "-----BEGIN PRIVATE KEY-----" and rendered["private_key_id"] == "ab12"

    # passwords typed into profiles.yml by hand are moved into the store on request
    data = yaml.safe_load((repo / "analytics" / "profiles.yml").read_text())
    data["sample_shop"]["outputs"]["legacy"] = {"type": "postgres", **PG, "password": "hand-typed"}
    (repo / "analytics" / "profiles.yml").write_text(yaml.safe_dump(data))
    listed = client.get(f"{base}/connections").json()
    assert next(c for c in listed["connections"] if c["name"] == "legacy")["plaintext_secrets"] == ["password"]
    sam = client.post(f"{base}/connections/secure", headers=H)
    assert sam.status_code == 200 and sam.json()["moved"] == {"legacy": ["password"]}
    assert "hand-typed" not in (repo / "analytics" / "profiles.yml").read_text()
    assert connections.resolve(project, "legacy")["password"] == "hand-typed"


def test_aws_and_azure_references(monkeypatch):
    from app import secrets_store

    secrets_store.clear_cache()
    calls = []

    class _SM:
        def get_secret_value(self, SecretId):  # noqa: N803
            calls.append(SecretId)
            return {"SecretString": json.dumps({"password": "aws-pass"})}

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: _SM()))
    assert secrets_store.resolve("${aws-sm:prod/warehouse#password}") == "aws-pass"
    assert secrets_store.resolve("${aws-sm:prod/warehouse#password}") == "aws-pass"
    assert calls == ["prod/warehouse"]  # cached
    assert secrets_store.resolve("${aws-sm:prod/warehouse}") == json.dumps({"password": "aws-pass"})
    with pytest.raises(secrets_store.SecretError):
        secrets_store.resolve("${aws-sm:prod/other#nope}")

    identity = types.ModuleType("azure.identity")
    identity.DefaultAzureCredential = lambda: "cred"
    kv = types.ModuleType("azure.keyvault.secrets")

    class _Client:
        def __init__(self, vault_url, credential):
            assert vault_url == "https://my-vault.vault.azure.net" and credential == "cred"

        def get_secret(self, name):
            return types.SimpleNamespace(value=f"azure-{name}")

    kv.SecretClient = _Client
    monkeypatch.setitem(sys.modules, "azure", types.ModuleType("azure"))
    monkeypatch.setitem(sys.modules, "azure.identity", identity)
    monkeypatch.setitem(sys.modules, "azure.keyvault", types.ModuleType("azure.keyvault"))
    monkeypatch.setitem(sys.modules, "azure.keyvault.secrets", kv)
    assert secrets_store.resolve("${azure-kv:my-vault/wh-password}") == "azure-wh-password"
    assert secrets_store.resolve("not a reference") == "not a reference"


def _calls(path_start):
    return [c for c in _Mock.calls if c["path"].startswith(path_start)]


def test_channels_job_pages_and_slas(client, repo, tmp_path):
    from app import alerts, environments, store

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    client.put(f"{base}/connections/prod", headers=H, json={"type": "duckdb", "fields": {"path": "prod.duckdb"}})
    prod = client.post(f"{base}/environments", headers=H, json={
        "name": "Production", "kind": "production", "branch": "main", "target": "prod"}).json()

    # channels: secrets are masked, bad ones refused, developers can't add them
    assert client.post(f"{base}/alert-channels", headers=H, json={
        "name": "hook", "kind": "webhook", "config": {"url": "http://insecure"}}).status_code == 400
    assert client.post(f"{base}/alert-channels", headers=H, json={
        "name": "mail", "kind": "email", "config": {"to": "oncall@example.com"}}).status_code == 400  # no SMTP
    pd = client.post(f"{base}/alert-channels", headers=H, json={
        "name": "Data on-call", "kind": "pagerduty", "config": {"routing_key": "R0UTING"}}).json()
    og = client.post(f"{base}/alert-channels", headers=H, json={
        "name": "Opsgenie", "kind": "opsgenie", "config": {"api_key": "G3NIE", "priority": "P1"}}).json()
    assert pd["config"]["routing_key"] == alerts.MASK and og["config"]["api_key"] == alerts.MASK
    assert "R0UTING" not in json.dumps(store.get_channel(pd["id"])["config"])  # encrypted at rest
    upd = client.put(f"/api/alert-channels/{pd['id']}", headers=H, json={
        "name": "Data on-call", "kind": "pagerduty", "config": {"routing_key": alerts.MASK, "severity": "error"}})
    assert upd.status_code == 200 and upd.json()["config"]["severity"] == "error"

    test = client.post(f"/api/alert-channels/{pd['id']}/test", headers=H).json()
    assert test == {"ok": True}
    sent = _calls("/pd")
    assert [c["body"]["event_action"] for c in sent] == ["trigger", "resolve"]
    assert sent[0]["body"]["routing_key"] == "R0UTING" and sent[0]["body"]["payload"]["source"] == "eltmo"
    _Mock.calls.clear()

    # a freshness SLA on a model that has never built pages right away
    sla = client.post(f"{base}/slas", headers=H, json={
        "kind": "model_freshness", "target": "customers", "environment_id": prod["id"], "max_age_minutes": 60,
        "channel_ids": [pd["id"], og["id"]]})
    assert sla.status_code == 201, sla.text
    sla = sla.json()
    assert sla["state"] == "breached" and "never built" in sla["detail"] and sla["environment"] == "Production"
    pd_trigger = _calls("/pd")[0]["body"]
    assert pd_trigger["event_action"] == "trigger" and pd_trigger["dedup_key"] == f"eltmo-sla-{sla['id']}"
    assert pd_trigger["payload"]["severity"] == "error"
    og_create = _calls("/og/v2/alerts")[0]
    assert og_create["auth"] == "GenieKey G3NIE" and og_create["body"]["alias"] == f"eltmo-sla-{sla['id']}"
    assert og_create["body"]["priority"] == "P1"
    # checking again doesn't page twice
    client.post(f"/api/slas/{sla['id']}/check", headers=H)
    assert len(_calls("/pd")) == 1

    # the production job builds it: the SLA recovers and both pages resolve
    job = client.post(f"{base}/jobs", headers=H, json={
        "name": "Nightly", "environment_id": prod["id"], "steps": [{"command": "seed"}, {"command": "build"}],
        "alert_channel_ids": [pd["id"]]}).json()
    assert job["alert_channel_ids"] == [pd["id"]]
    jr = _wait_job_run(client, client.post(f"/api/jobs/{job['id']}/trigger", headers=H, json={}).json()["id"])
    assert jr["status"] == "success", _why(client, jr)
    checked = client.post(f"/api/slas/{sla['id']}/check", headers=H).json()
    assert checked["state"] == "ok" and "last built" in checked["detail"]
    assert [c["body"]["event_action"] for c in _calls("/pd")] == ["trigger", "resolve"]
    assert _calls(f"/og/v2/alerts/eltmo-sla-{sla['id']}/close?identifierType=alias")

    # a tighter limit breaches; check_all is what the leader runs every minute
    store.save_sla(pid, sla["id"], max_age_minutes=5)
    later = datetime.now(timezone.utc) + timedelta(minutes=30)
    assert alerts.evaluate(store.get_sla(sla["id"]), later)[0] == "breached"
    assert alerts.check_all(force=True) == 1

    # job failure pages its channels; the next success resolves the page once
    _Mock.calls.clear()
    full = store.get_job(job["id"])
    alerts.job_finished(full, jr["id"], "error", "Step 'build' failed")
    alerts.job_finished(full, jr["id"], "success", None)
    alerts.job_finished(full, jr["id"], "success", None)
    acts = [(c["body"]["event_action"], c["body"]["dedup_key"]) for c in _calls("/pd")]
    assert acts == [("trigger", f"eltmo-job-{job['id']}"), ("resolve", f"eltmo-job-{job['id']}")]
    assert "failed" in _calls("/pd")[0]["body"]["payload"]["summary"]

    # job deadline SLA
    other = client.post(f"{base}/jobs", headers=H, json={
        "name": "Late job", "environment_id": prod["id"], "steps": [{"command": "seed"}]}).json()
    assert client.post(f"{base}/slas", headers=H, json={
        "kind": "job_finish", "target": str(other["id"]), "deadline": "7am"}).status_code == 400
    dl = client.post(f"{base}/slas", headers=H, json={
        "kind": "job_finish", "target": str(job["id"]), "deadline": "23:59", "timezone": "UTC",
        "channel_ids": []}).json()
    assert dl["state"] == "ok" and dl["target_label"] == "Nightly"
    late = store.save_sla(pid, None, kind="job_finish", target=str(other["id"]), deadline="06:00",
                          timezone="Europe/Berlin", channel_ids=[])
    berlin = ZoneInfo("Europe/Berlin")
    before = datetime.now(berlin).replace(hour=5, minute=0).astimezone(timezone.utc)
    after = datetime.now(berlin).replace(hour=6, minute=30).astimezone(timezone.utc)
    assert alerts.evaluate(late, before)[0] == "pending"
    state, detail = alerts.evaluate(late, after)
    assert state == "breached" and "Late job had not finished by 06:00" in detail

    # source freshness reads the environment's latest `dbt source freshness` results
    src = store.save_sla(pid, None, kind="source_freshness", target="shop.orders", environment_id=prod["id"],
                         max_age_minutes=120, channel_ids=[])
    assert alerts.evaluate(src)[0] == "pending"
    view = environments.deploy_view(store.get_project(pid), store.get_environment(prod["id"]), create=False)
    target = Path(view["path"]) / "target"
    target.mkdir(exist_ok=True)
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    (target / "sources.json").write_text(json.dumps({"results": [
        {"unique_id": "source.sample_shop.shop.orders", "max_loaded_at": old, "status": "pass"}]}))
    state, detail = alerts.evaluate(src)
    assert state == "breached" and "5 h old" in detail

    # the page lists everything, and developers can't change channels or SLAs
    page = client.get(f"{base}/alerts", headers={"X-Eltmo-Environment": str(prod["id"])}).json()
    assert {c["name"] for c in page["channels"]} == {"Data on-call", "Opsgenie"}
    assert page["slas"] and page["events"] and page["events"][0]["channel"]
    client.post("/api/auth/logout", headers=H)
    client.post("/api/auth/login", json={"username": "dev", "password": "password-123"})
    assert client.get(f"{base}/alerts").status_code == 200
    assert client.post(f"{base}/alert-channels", headers=H, json={
        "name": "x", "kind": "pagerduty", "config": {"routing_key": "k"}}).status_code == 403
    assert client.delete(f"/api/slas/{sla['id']}", headers=H).status_code == 403


def test_metrics_endpoint_and_otlp(client, monkeypatch):
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    from app import telemetry

    monkeypatch.setenv("ELTMO_METRICS_PREFIX", "eltmo")
    _setup(client)
    client.get("/api/projects")
    text = client.get("/api/metrics").text  # a signed-in admin
    assert 'eltmo_http_requests_total{method="GET",route="/api/projects",status="200"}' in text
    assert "eltmo_http_duration_seconds_bucket" in text and "# TYPE eltmo_queue_depth gauge" in text
    client.post("/api/auth/logout", headers=H)
    assert client.get("/api/metrics").status_code == 401
    monkeypatch.setenv("ELTMO_METRICS_TOKEN", "scrape-me")
    assert client.get("/api/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/metrics", headers={"Authorization": "Bearer scrape-me"}).status_code == 200

    reader = InMemoryMetricReader()
    try:
        assert telemetry.setup(reader=reader)
        telemetry.run_finished({"name": "shop"}, "build", "success", 12.5, "job")
        telemetry.count("eltmo.sla.breaches", 1, {"kind": "model_freshness"})
        names = {m.name for rm in reader.get_metrics_data().resource_metrics for sm in rm.scope_metrics
                 for m in sm.metrics}
        assert {"eltmo.dbt.runs", "eltmo.dbt.run.duration", "eltmo.sla.breaches",
                "eltmo.queue.depth"} <= names
    finally:
        telemetry.shutdown()

    rec = logging.LogRecord("eltmo.events", logging.INFO, __file__, 1, "job run finished", None, None)
    rec.attrs = {"job": "Nightly", "job_status": "success"}
    line = json.loads(telemetry.JsonFormatter().format(rec))
    assert line["message"] == "job run finished" and line["job"] == "Nightly" and line["level"] == "info"


def test_slack_teams_email_notifications_by_event(client, repo, tmp_path, monkeypatch):
    """Channels subscribe to events; Slack and Teams get native cards; failures, tests and contracts notify."""
    from app import alerts, store

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(alerts, "_http", lambda url, body, headers=None: sent.append((url, body)) or 200)

    # validation: https only, known events only, the URL is a secret
    bad = client.post(f"{base}/alert-channels", headers=H, json={"name": "s", "kind": "slack", "config": {"webhook_url": "http://x"}})
    assert bad.status_code == 400
    bad = client.post(f"{base}/alert-channels", headers=H, json={
        "name": "s", "kind": "slack", "config": {"webhook_url": "https://hooks.slack.test/T/B/x", "events": ["nope"]}})
    assert bad.status_code == 400 and "Unknown event" in bad.text
    slack = client.post(f"{base}/alert-channels", headers=H, json={
        "name": "Slack #data", "kind": "slack",
        "config": {"webhook_url": "https://hooks.slack.test/T/B/x", "events": ["job_failed", "dq_failed", "approval_needed"]}}).json()
    teams = client.post(f"{base}/alert-channels", headers=H, json={
        "name": "Teams", "kind": "teams",
        "config": {"webhook_url": "https://teams.test/workflows/abc", "events": "contract_breached, sla_breached"}}).json()
    assert slack["config"]["webhook_url"] == alerts.MASK and "hooks.slack.test" not in json.dumps(store.get_channel(slack["id"])["config"])
    assert teams["config"]["events"] == ["contract_breached", "sla_breached"]
    assert slack["config"]["events"] == ["job_failed", "dq_failed"]
    listing = client.get(f"{base}/alerts", headers=H).json()
    assert "approval_needed" not in listing["event_types"] and "job_failed" in listing["event_types"] and "slack" in listing["kinds"] and "teams" in listing["kinds"]

    # the test button reaches each in its own format
    assert client.post(f"/api/alert-channels/{slack['id']}/test", headers=H).json() == {"ok": True}
    assert client.post(f"/api/alert-channels/{teams['id']}/test", headers=H).json() == {"ok": True}
    s_url, s_body = sent[0]
    assert s_url == "https://hooks.slack.test/T/B/x" and s_body["blocks"][0]["type"] == "section"
    t_body = sent[1][1]
    card = t_body["attachments"][0]["content"]
    assert t_body["type"] == "message" and card["type"] == "AdaptiveCard" and card["actions"][0]["type"] == "Action.OpenUrl"
    sent.clear()

    # routing: only subscribed channels hear an event
    job = {"id": 7, "project_id": pid, "name": "Nightly", "alert_channel_ids": []}
    alerts.job_finished(job, 1, "error", "boom")
    assert [u for u, _ in sent] == ["https://hooks.slack.test/T/B/x"]
    assert "Nightly failed: boom" in sent[0][1]["text"]
    sent.clear()
    alerts.job_finished(job, 2, "success", None)  # resolves the open page
    assert len(sent) == 1 and "succeeded again" in sent[0][1]["text"]
    sent.clear()

    # data quality: failing tests notify with their names, and a clean run resolves
    view = {"path": str(tmp_path / "dq")}
    (tmp_path / "dq" / "target").mkdir(parents=True)
    rr = tmp_path / "dq" / "target" / "run_results.json"
    rr.write_text(json.dumps({"results": [
        {"unique_id": "model.p.orders", "status": "success"},
        {"unique_id": "test.p.not_null_orders_id.abc", "status": "fail", "failures": 4},
        {"unique_id": "test.p.unique_orders_id.def", "status": "pass"}]}))
    alerts.dq_failed(job, 9, view)
    assert len(sent) == 1 and "1 data quality test failed" in sent[0][1]["text"]
    assert "not_null_orders_id" in json.dumps(sent[0][1])
    sent.clear()
    rr.write_text(json.dumps({"results": [{"unique_id": "model.p.orders", "status": "success"}]}))
    alerts.dq_failed(job, 10, view)  # no tests ran: nothing to conclude
    assert not sent
    rr.write_text(json.dumps({"results": [{"unique_id": "test.p.unique_orders_id.def", "status": "pass"}]}))
    alerts.dq_failed(job, 11, view)
    assert len(sent) == 1 and "pass again" in sent[0][1]["text"]

    # every delivery is in the log with its event
    log_events = {e["event"] for e in client.get(f"{base}/alerts", headers=H).json()["events"]}
    assert {"job_failed", "dq_failed"} <= log_events
