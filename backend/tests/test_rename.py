"""The app was called DataKiln and is now Eltmo. An install and a repository that only use the older names keep working, and the new names work too."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import alerts, auth, backup, ci, config, connections, contracts, dataquality, db, dbtver, dlt_launch, environments, github_flow, ingest_health, jobfiles, k8s_executor, main, packages, releases, repofiles, runner, secrets_store, store, telemetry, usage, varsets, vault

ENTRYPOINT = Path(__file__).resolve().parents[1] / "entrypoint.sh"


@pytest.mark.parametrize("prefix", config.PREFIXES)
def test_a_setting_is_read_under_every_name(monkeypatch, prefix):
    for name in config.names("DATAKILN_BACKUP_KEEP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(prefix + "BACKUP_KEEP", "3")
    assert config.env("DATAKILN_BACKUP_KEEP") == config.env("ELTMO_BACKUP_KEEP") == "3"
    assert backup._keep() == 3


def test_the_newest_name_wins_and_empty_counts_as_unset(monkeypatch):
    monkeypatch.setenv("DBT_STUDIO_BACKUP_KEEP", "1")
    monkeypatch.setenv("DATAKILN_BACKUP_KEEP", "2")
    monkeypatch.setenv("ELTMO_BACKUP_KEEP", "")
    assert config.env("ELTMO_BACKUP_KEEP") == "2"
    monkeypatch.setenv("ELTMO_BACKUP_KEEP", "3")
    assert config.env("DATAKILN_BACKUP_KEEP") == "3"
    assert config.names("PGHOST") == ["PGHOST"]


@pytest.mark.parametrize("folder", [".eltmo", ".datakiln", ".dbt-studio"])
def test_an_existing_data_folder_is_kept(tmp_path, monkeypatch, folder):
    for name in config.names("DATAKILN_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / folder).mkdir()
    assert config.data_dir() == tmp_path / folder


def test_dbt_gets_no_app_secret_under_any_name(monkeypatch):
    for secret in runner.APP_SECRETS:
        for name in config.names("DATAKILN_" + secret):
            monkeypatch.setenv(name, "app-secret-value")
    env = runner.dbt_env({"id": 1, "workspace": "ana", "_secrets": {}}, {"username": "ana"})
    assert "app-secret-value" not in env.values()
    # and what profiles in customers' repositories use is there under every name
    assert {env[p + "WORKSPACE"] for p in config.PREFIXES} == {env[p + "USER"] for p in config.PREFIXES} == {"ana"}


def test_trying_a_profile_passes_no_app_setting(tmp_path, monkeypatch):
    seen: dict[str, str] = {}

    def run(cmd, env, **_):
        seen.update(env)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    for prefix in config.PREFIXES:
        monkeypatch.setenv(prefix + "SECRET_KEY", "app-secret-value")
    monkeypatch.setattr(dbtver, "executable", lambda project: "dbt")
    monkeypatch.setattr(subprocess, "run", run)
    assert connections.dbt_debug({"id": 1, "path": str(tmp_path), "_secrets": {}}, {}, "dev")["ok"]
    assert seen and "app-secret-value" not in seen.values()


def test_run_output_hides_secrets_under_every_name():
    env = {"ELTMO_SECRET_A": "one", "DATAKILN_SECRET_A": "two", "DATAKILN_DEV_PASSWORD": "three", "OTHER": "four",
           "ELTMO_DEV_PASSWORD": "five", "ELTMO_ENVCRED_PASSWORD": "six"}
    assert sorted(runner.secret_values({}, env)) == ["five", "one", "six", "three", "two"]


@pytest.mark.parametrize("name", ["ELTMO_X", "eltmo_x", "DATAKILN_X", "DBT_STUDIO_X"])
def test_a_project_variable_cannot_take_an_app_name(name):
    with pytest.raises(varsets.VarsError):
        varsets.clean_env_vars([{"name": name, "value": "1"}])


def test_pool_keys_never_change(monkeypatch):
    """Runners hold this key: a different value would lock them out of their runs."""
    for name in config.names("DATAKILN_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATAKILN_SECRET_KEY", "fixed-master-key")
    before = vault.pool_key("prod")
    assert before == "dkp1_4929b89296f6ba3f6ac18c8257f167203a05f511140eaf5b6b2a4bd39529540f"
    monkeypatch.delenv("DATAKILN_SECRET_KEY")
    monkeypatch.setenv("ELTMO_SECRET_KEY", "fixed-master-key")
    assert vault.pool_key("prod") == before


def test_a_kubernetes_run_never_starts_another_job():
    tpl = {"spec": {"template": {"spec": {"containers": [{"env": [{"name": "ELTMO_RUNNER_EXECUTOR", "value": "kubernetes"},
                                                                  {"name": "PGHOST", "value": "db"}]}]}}}}
    env = k8s_executor.job_for(1, "prod", tpl)["spec"]["template"]["spec"]["containers"][0]["env"]
    assert env == [{"name": "PGHOST", "value": "db"}, *({"name": p + "RUNNER_EXECUTOR", "value": "local"} for p in config.PREFIXES)]


# ---- the app's folder in a repository -----------------------------------------------------------------

def _file(root: Path, rel: str, text: str = "x") -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)


@pytest.mark.parametrize("folder", repofiles.FOLDERS)
def test_files_are_read_and_updated_where_they_are(tmp_path, folder):
    _file(tmp_path, f"{folder}/versions.txt", "dbt-core==1.10.1\n")
    assert dbtver.dbt_pins(tmp_path) == ["dbt-core==1.10.1"]
    dbtver.write(tmp_path, "dbt-core==1.10.2")
    assert (tmp_path / folder / "versions.txt").read_text() == "dbt-core==1.10.2\n"
    assert repofiles.locate(tmp_path, "quality-targets.yml") == f"{folder}/quality-targets.yml"  # a new file joins them
    assert [p.name for p in tmp_path.iterdir()] == [folder]


def test_with_both_folders_no_job_is_lost(tmp_path):
    _file(tmp_path, ".datakiln/jobs/daily.yml")
    _file(tmp_path, ".datakiln/jobs/weekly.yml")
    _file(tmp_path, ".eltmo/jobs/daily.yml")
    _file(tmp_path, ".datakiln/versions.txt", "dlt==1.0.0\n")
    assert jobfiles.files_in(tmp_path) == [".eltmo/jobs/daily.yml", ".datakiln/jobs/weekly.yml"]
    assert dbtver.python_pins(tmp_path) == ["dlt==1.0.0"]  # only in the old folder: still used
    assert jobfiles.files_in(tmp_path / "nothing") == []


def test_release_notes_know_job_files_in_both_folders():
    out = releases.classify_files([{"path": ".eltmo/jobs/a.yml", "status": "A"}, {"path": "shop/.datakiln/jobs/b.yml", "status": "A"}])
    assert out["job"]["added"] == ["a", "b"]


# ---- contracts, requests, backups -----------------------------------------------------------------------

@pytest.mark.parametrize("prefix", ["eltmo", "datakiln"])
def test_contract_properties(prefix):
    doc = {"customProperties": [{"property": f"{prefix}.direction", "value": "inbound"}, {"property": f"{prefix}.target", "value": "dlt:x"},
                                {"property": f"{prefix}.team", "value": "Sales"}]}
    assert (contracts.direction(doc), contracts.target(doc), contracts.team_of(doc)) == ("inbound", "dlt:x", "Sales")


def test_pull_requests_opened_under_both_names():
    for name in ("Eltmo", "DataKiln"):
        assert github_flow._OPENED_BY.search(f"Text\n\n_Opened in {name} by ana (GitHub: ana-gh)._").group(1) == "ana"


def test_backups_under_both_names_newest_first(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_BACKUP_DIR", str(tmp_path))
    for name in ("datakiln-20260101-1.pgdump", "eltmo-20260201-1.pgdump", "datakiln-20260301-1.pgdump", "other-20260401.pgdump"):
        (tmp_path / name).write_text("x")
    assert [f.name for f in backup.files_on_disk()] == ["datakiln-20260301-1.pgdump", "eltmo-20260201-1.pgdump", "datakiln-20260101-1.pgdump"]


@pytest.mark.parametrize("header", ["X-Eltmo-Environment", "X-DataKiln-Environment"])
def test_the_environment_header(tmp_path, monkeypatch, header):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ELTMO_AUTH", "none")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    db._db = None
    app = main.app
    before = list(app.router.routes)
    app.add_api_route("/api/health/seen", lambda: {"env": environments.selected.get()}, methods=["GET"])
    app.router.routes.insert(0, app.router.routes.pop())  # ahead of the page fallback
    try:
        with TestClient(app) as c:
            assert c.get("/api/health/seen", headers={header: "7"}).json() == {"env": 7}
    finally:
        app.router.routes[:] = before


@pytest.mark.parametrize("name", ["ELTMO_FORWARDED_ALLOW_IPS", "DATAKILN_FORWARDED_ALLOW_IPS"])
def test_the_image_start_script_reads_both_names(name):
    # as an ordinary user: started as root, the script changes the data folder's owner
    out = subprocess.run(["sh", "-c", ENTRYPOINT.read_text(), "entrypoint", "sh", "-c", "echo $FORWARDED_ALLOW_IPS"], capture_output=True,
                         text=True, env={"PATH": "/usr/bin:/bin", name: "10.9.8.7"}, cwd="/", user=65534 if os.getuid() == 0 else None)
    assert out.stdout.strip() == "10.9.8.7", out.stderr


def test_metrics_take_the_prefix_an_install_asks_for(monkeypatch):
    telemetry.reset()
    telemetry.count("eltmo.sla.breaches", 1, {"kind": "x"})
    monkeypatch.delenv("ELTMO_METRICS_PREFIX", raising=False)
    old = telemetry.prometheus_text()
    assert "datakiln_sla_breaches_total" in old and "datakiln_queue_depth" in old
    monkeypatch.setenv("ELTMO_METRICS_PREFIX", "eltmo")
    new = telemetry.prometheus_text()
    assert "eltmo_sla_breaches_total" in new and "eltmo_queue_depth" in new and "datakiln_" not in new
    telemetry.reset()


def test_the_check_is_reported_under_both_names_and_shown_once(monkeypatch):
    sent = []
    monkeypatch.setattr(ci.store, "get_ci_run", lambda _id: {"id": 1, "project_id": 1, "head_sha": "abc", "pr_number": None})
    monkeypatch.setattr(ci, "settings", lambda _pid: {"status_check": True, "comment": False})
    monkeypatch.setattr(ci, "_github", lambda _p: ("acme", "shop"))
    monkeypatch.setattr(ci.git_ops, "api_token", lambda _r: "t")
    monkeypatch.setattr(ci.git_ops, "_github", lambda _t, _m, _u, body: sent.append(body))
    ci._report({"id": 1, "name": "shop"}, 1, "success", "ok")
    assert [b["context"] for b in sent] == ["Eltmo CI (shop)", "DataKiln CI (shop)"]

    monkeypatch.setattr(github_flow, "_api", lambda _p, _m, path, **_k: {"statuses": sent} if path.endswith("/status") else {})
    assert [i["name"] for i in github_flow._checks({"id": 1}, "abc")["items"]] == ["Eltmo CI (shop)"]


def test_a_comment_from_before_the_rename_is_updated_not_repeated(monkeypatch):
    calls = []

    def github(_token, method, _url, body=None):
        calls.append((method, body))
        return [{"id": 8, "body": "<!-- datakiln-ci --><!-- project:2 -->"}, {"id": 9, "body": "<!-- datakiln-ci --><!-- project:1 -->"}]

    monkeypatch.setattr(ci.store, "get_ci_run", lambda _id: {"id": 1, "project_id": 1, "head_sha": "abc", "pr_number": 4})
    monkeypatch.setattr(ci, "settings", lambda _pid: {"status_check": False, "comment": True})
    monkeypatch.setattr(ci, "_github", lambda _p: ("acme", "shop"))
    monkeypatch.setattr(ci, "report_markdown", lambda _p, _c: "report")
    monkeypatch.setattr(ci.git_ops, "api_token", lambda _r: "t")
    monkeypatch.setattr(ci.git_ops, "_github", github)
    ci._report({"id": 1, "name": "shop"}, 1, "success", "ok")
    assert calls[1:] == [("PATCH", {"body": "<!-- eltmo-ci --><!-- project:1 -->\nreport"})]


# ---- what an install saved before the rename ---------------------------------------------------------------

@pytest.fixture
def data(tmp_path, monkeypatch):
    for name in ("DATA_DIR", "DATABASE_URL", "SECRET_KEY"):
        for full in config.names("ELTMO_" + name):
            monkeypatch.delenv(full, raising=False)
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    db._db = None
    store.init()
    yield tmp_path
    db._db = None


def _project(tmp_path: Path) -> int:
    (tmp_path / "shop").mkdir()
    return store.create_project(name="shop", path=str(tmp_path / "shop"))["id"]


def test_the_images_defaults_never_beat_a_setting(monkeypatch):
    for name in config.names("ELTMO_AUTH"):
        monkeypatch.delenv(name, raising=False)
    assert not config.auth_enabled()
    monkeypatch.setenv("ELTMO_IMAGE_AUTH", "on")
    assert config.auth_enabled()
    monkeypatch.setenv("DATAKILN_AUTH", "none")  # an install's own setting, under the older name
    assert not config.auth_enabled()


def test_people_stay_signed_in(data, monkeypatch):
    monkeypatch.setenv("ELTMO_AUTH", "on")
    monkeypatch.setenv("ELTMO_ALLOW_OPEN_SETUP", "true")
    headers = {"X-Requested-With": "eltmo"}
    with TestClient(main.app) as c:
        assert c.post("/api/auth/setup", headers=headers, json={"username": "ana", "password": "password-123"}).status_code == 200
        token = c.cookies[auth.SESSION_COOKIE]
        c.cookies.clear()
        assert c.get("/api/projects").status_code == 401
        c.cookies.set("datakiln_session", token)
        assert c.get("/api/projects").status_code == 200
        c.post("/api/auth/logout", headers=headers)  # signing out ends the old session too
        c.cookies.clear()
        c.cookies.set("datakiln_session", token)
        assert c.get("/api/projects").status_code == 401


def test_stored_passwords_work_under_both_names(data):
    pid = _project(data)
    secrets_store.put(f"DATAKILN_SECRET_P{pid}_DEV_PASSWORD", "saved-before")
    both = {f"{p}P{pid}_DEV_PASSWORD" for p in ("ELTMO_SECRET_", "DATAKILN_SECRET_")}
    assert secrets_store.env_for(pid) == dict.fromkeys(both, "saved-before")
    # a new password is saved under the new name, and a profiles.yml on another branch still names the old one
    assert secrets_store.var_name(pid, "dev", "password") == f"ELTMO_SECRET_P{pid}_DEV_PASSWORD"
    secrets_store.put(secrets_store.var_name(pid, "dev", "password"), "saved-after")
    assert secrets_store.env_for(pid) == dict.fromkeys(both, "saved-after")


@pytest.mark.parametrize("prefix", ["ELTMO", "DATAKILN"])
def test_a_dev_run_never_carries_the_production_password(data, monkeypatch, prefix):
    pid = _project(data)
    for target in ("DEV", "PROD"):
        secrets_store.put(f"{prefix}_SECRET_P{pid}_{target}_PASSWORD", f"{target}-password")
    monkeypatch.setattr(connections, "_read_profiles", lambda _d: {"shop": {"target": "dev", "outputs": {"dev": {}, "prod": {}}}})
    monkeypatch.setattr(connections, "profile_name", lambda _p: "shop")
    out = connections.secrets_for_target({"id": pid, "path": str(data / "shop")}, "dev")
    assert set(out.values()) == {"DEV-password"} and len(out) == 2


def test_an_open_page_is_closed_under_the_key_it_was_opened_with(data, monkeypatch):
    pid = _project(data)
    ch = store.save_channel(pid, None, name="pager", kind="webhook", cfg={"url": "https://example.com", "events": []})
    sent = []
    monkeypatch.setattr(alerts, "send", lambda _ch, alert: sent.append((alert["action"], alert["key"])))
    store.add_alert_event(project_id=pid, channel_id=ch["id"], alert_key="datakiln-job-7", kind="trigger", status="sent", detail="")
    job = {"id": 7, "project_id": pid, "name": "daily", "alert_channel_ids": [ch["id"]]}
    alerts.job_finished(job, 1, "error", "still failing")
    alerts.job_finished(job, 2, "success", None)
    alerts.job_finished(job, 3, "success", None)
    alerts.job_finished(job, 4, "error", "again")
    alerts.job_finished(job, 5, "success", None)
    assert sent == [("trigger", "datakiln-job-7"), ("resolve", "datakiln-job-7"), ("trigger", "eltmo-job-7"), ("resolve", "eltmo-job-7")]


def test_usage_from_before_the_rename_adds_up(data):
    pid = _project(data)
    project = {"id": pid, "path": str(data / "shop")}
    usage.record_uids(project, {"model.shop.orders"}, "ana", "datakiln")
    usage.record_uids(project, {"model.shop.orders"}, "ana")
    assert usage.totals(project, 30)["model.shop.orders"]["sources"] == {"eltmo": 2}
    assert usage.for_node(project, "model.shop.orders")["sources"] == {"eltmo": 2}


@pytest.mark.parametrize("name", ["eltmo", "datakiln"])
def test_load_summaries_in_run_logs(name):
    log = f'[{name}-sync] {{"rows": {{"orders": 3}}, "schema": {{}}}}\n'
    assert ingest_health.parse_log(log)["rows"] == {"orders": 3}


@pytest.mark.parametrize("prefix", ["ELTMO_", "DATAKILN_"])
def test_a_load_queued_by_another_version_keeps_its_options(tmp_path, prefix):
    code = ("import sys; from app import dlt_shim as s; s._patch = lambda *a: print(a); s.runpy.run_path = lambda *a, **k: None;"
            "sys.argv = ['x', 'p.py']; s.main()")
    env = {k: v for k, v in os.environ.items() if not k.startswith(config.PREFIXES)}
    env |= {prefix + "RESOURCES": "orders,items", prefix + "ROW_LIMIT": "5", prefix + "REFRESH": "drop_data"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=Path(__file__).parents[1])
    assert out.stdout.strip() == "(['orders', 'items'], 5, 'drop_data')", out.stderr


def test_installed_packages_are_not_installed_again(tmp_path):
    for name in ("eltmo", "datakiln"):
        (tmp_path / name).mkdir()
        assert not dlt_launch.is_ready(tmp_path / name)
        (tmp_path / name / f".{name}-ready").write_text("")
        assert dlt_launch.is_ready(tmp_path / name)

    project = {"path": str(tmp_path)}
    (tmp_path / "packages.yml").write_text("packages:\n  - package: dbt-labs/dbt_utils\n    version: 1.3.0\n")
    _file(tmp_path, "dbt_packages/dbt_utils/dbt_project.yml", "name: dbt_utils\nversion: 1.3.0\n")
    assert packages.deps_stale(project)
    _file(tmp_path, "dbt_packages/.datakiln-deps", packages.fingerprint(project))
    assert not packages.deps_stale(project)
    (tmp_path / "packages.yml").write_text("packages:\n  - package: dbt-labs/dbt_utils\n    version: 1.3.1\n")
    assert packages.deps_stale(project)
    packages.mark_installed(project)  # the new mark wins over the old one
    assert not packages.deps_stale(project)


def test_added_tests_go_to_the_file_that_is_there(tmp_path):
    manifest = {"nodes": {"model.shop.orders": {"name": "orders", "resource_type": "model", "original_file_path": "models/orders.sql"}}}
    where = lambda: dataquality._find_file({"path": str(tmp_path)}, "model.shop.orders", manifest)[0].name  # noqa: E731
    assert where() == "_orders__eltmo.yml"
    _file(tmp_path, "models/_orders__datakiln.yml")
    assert where() == "_orders__datakiln.yml"
