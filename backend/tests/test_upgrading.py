"""One-click upgrades: pausing the app, the full backup, talking to the updater, and the updater itself
(deploy/updater) with the containers replaced by a fake. Real containers: docs/install.md, "The Upgrade button"."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from test_ops import client  # noqa: F401
from test_enterprise import H, _close_clients, _login, _setup  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fresh_pause():
    from app import upgrading

    upgrading._cache.update(at=0.0, value=None)
    yield
    upgrading._cache.update(at=0.0, value=None)


@pytest.fixture()
def box(tmp_path, monkeypatch):
    """The folder shared with the updater."""
    folder = tmp_path / "updater"
    (folder / "inbox").mkdir(parents=True)
    (folder / "outbox").mkdir()
    monkeypatch.setenv("ELTMO_UPDATER_DIR", str(folder))

    def say(**status):
        (folder / "outbox" / "status.json").write_text(json.dumps({"alive_at": time.time(), "job": None, "history": [],
                                                                   "available": None, "steps": [], **status}))
    return folder, say


# ---- the app's half -----------------------------------------------------------------------------

def test_a_locked_app_can_be_read_but_not_changed(client):  # noqa: F811
    from app import upgrading

    _setup(client)
    upgrading.pause("locked", "9.9.9", 5)
    assert client.get("/api/projects").status_code == 200
    res = client.post("/api/projects", json={"name": "x", "path": "/tmp"}, headers=H)
    assert res.status_code == 503 and "being upgraded" in res.json()["detail"]
    assert client.get("/api/health").json()["upgrading"] == "locked"
    upgrading.resume()
    assert client.post("/api/projects", json={"name": "x", "path": "/nope"}, headers=H).status_code != 503
    assert client.get("/api/health").json()["upgrading"] is None


def test_a_pause_ends_by_itself(client):  # noqa: F811
    from app import upgrading

    upgrading.pause("locked", "9.9.9", -1)
    assert upgrading.paused() is None and not upgrading.locked()


def test_no_new_runs_while_draining_but_downstream_jobs_go_on(client, monkeypatch):  # noqa: F811
    from app import jobs, limits, upgrading

    upgrading.pause("draining", "9.9.9", 5)
    with pytest.raises(limits.LimitError, match="no new runs start"):
        limits.check_run({"id": 1}, None, "run")
    with pytest.raises(limits.LimitError, match="no new runs start"):
        asyncio.run(jobs.trigger({"id": 404, "name": "x"}, "manual", "ana"))
    # a job that follows one that is still running is part of what must finish: it gets past the pause
    with pytest.raises(Exception) as got:
        asyncio.run(jobs.trigger({"id": 404, "name": "x"}, "upstream", None))
    assert not isinstance(got.value, limits.LimitError)


def test_only_admins_reach_the_button(client, box):  # noqa: F811
    folder, say = box
    _setup(client)
    client.post("/api/users", json={"username": "devi", "password": "devdevdev1", "role": "developer"}, headers=H)
    say(available={"version": "9.9.9", "notes": [], "breaking": False})
    from app import main

    dev = _login(main.app, "devi", "devdevdev1")
    for path, body in (("start", {"version": "9.9.9"}), ("cancel", {}), ("check", {})):
        assert dev.post(f"/api/upgrade/{path}", json=body, headers=H).status_code == 403
    assert list((folder / "inbox").iterdir()) == []


def test_asking_for_an_upgrade(client, box):  # noqa: F811
    folder, say = box
    _setup(client)

    def start(**body):
        return client.post("/api/upgrade/start", json=body, headers=H)

    res = start(version="9.9.9")
    assert res.status_code == 409 and "no updater" in res.json()["detail"]
    say(alive_at=time.time() - 3600)
    assert "has stopped" in start(version="9.9.9").json()["detail"]
    say(available={"version": "9.9.9", "notes": [], "breaking": True})
    assert "does not offer" in start(version="9.9.8").json()["detail"]
    assert "confirm first" in start(version="9.9.9").json()["detail"]
    assert not (folder / "inbox" / "request.json").exists()
    rid = start(version="9.9.9", accept_breaking=True).json()["id"]
    sent = json.loads((folder / "inbox" / "request.json").read_text())
    assert (sent["id"], sent["version"], sent["accept_breaking"]) == (rid, "9.9.9", True) and sent["by"]
    say(job={"id": rid, "finished_at": None, "can_cancel": True})
    assert "already running" in start(version="9.9.9").json()["detail"]
    assert client.post("/api/upgrade/cancel", headers=H).status_code == 202
    assert json.loads((folder / "inbox" / "cancel.json").read_text()) == {"id": rid}
    say(job={"id": rid, "finished_at": None, "can_cancel": False})
    assert client.post("/api/upgrade/cancel", headers=H).status_code == 409


def test_full_backup_brings_back_uncommitted_work(client):  # noqa: F811
    from app import backup, config, store

    _setup(client)
    data = config.data_dir()
    edit = data / "workspaces" / "1" / "ana" / "models" / "wip.sql"
    edit.parent.mkdir(parents=True)
    edit.write_text("select 1 -- not committed")
    (data / "tmp").mkdir(exist_ok=True)
    (data / "tmp" / "junk").write_text("x")
    out = backup.before_upgrade("1.0.0", "1.1.0")
    assert {b["kind"] for b in store.list_backups(5)} == {"sqlite", "files"}
    assert all(b["verify_status"] == "ok" for b in store.list_backups(5))
    import tarfile

    names = tarfile.open(backup.backup_dir() / out["files"]).getnames()
    assert any(n.endswith("models/wip.sql") for n in names)
    assert not any(n.startswith(("backups", "tmp")) for n in names)
    edit.write_text("broken")
    backup.restore(out["files"])
    assert edit.read_text() == "select 1 -- not committed"
    # what was there is kept, not overwritten
    assert [p for p in data.rglob("wip.sql") if p.read_text() == "broken"]


def test_no_backup_without_room(client, monkeypatch):  # noqa: F811
    from app import backup

    monkeypatch.setattr(backup, "upgrade_space", lambda: {"need": 5 << 20, "free": 1 << 20, "enough": False})
    with pytest.raises(RuntimeError, match="not enough disk space"):
        backup.before_upgrade("1.0.0", "1.1.0")
    assert not backup.files_on_disk()


@pytest.mark.skipif(not os.environ.get("TEST_POSTGRES_URL"), reason="needs TEST_POSTGRES_URL (a server it may create databases on)")
def test_postgres_backup_is_restored_into_a_temporary_database(tmp_path, monkeypatch):
    import psycopg2

    url = os.environ["TEST_POSTGRES_URL"]
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ELTMO_DATABASE_URL", url)
    from app import backup, main

    def databases():
        with psycopg2.connect(url) as conn, conn.cursor() as cur:
            cur.execute("SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY 1")
            return cur.fetchall()

    before = databases()
    with TestClient(main.app):
        out = backup.before_upgrade("1.0.0", "1.1.0")
        assert "temporary database" in out["detail"]
        (backup.backup_dir() / out["database"]).write_bytes(b"PGDMP garbage")
        assert not backup.verify(out["database"], scratch=True)["ok"]
    assert databases() == before  # the temporary database is gone


# ---- the updater --------------------------------------------------------------------------------

def _module():
    spec = importlib.util.spec_from_file_location("eltmo_updater", ROOT / "deploy/updater/eltmo_updater.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


up = _module()


class FakeRepo:
    def __init__(self):
        self.tags, self.notes, self.at, self.clash = ["1.0.0", "1.1.0"], [], "main", []

    def versions(self):
        return sorted(self.tags, key=up.key)

    def fetch(self, version):
        pass

    def changelog(self, version):
        return self.notes

    def head(self):
        return self.at

    def commit(self, ref):
        return "abc"

    def clashes(self, version):
        return self.clash

    def switch(self, ref):
        self.at = ref

    def export(self, version, dest):
        dest.mkdir(parents=True)


class FakeApp:
    """An install: `version` runs on a database at `schema`; a release can be made to misbehave."""

    def __init__(self):
        self.version, self.phase, self.log, self.runs = "1.0.0", None, [], [0]
        self.broken, self.old_needs_restore, self.restored, self.fail = set(), False, None, None
        self.on_wait = lambda: None

    def app(self, *args, timeout=0, check=True):
        cmd = args[1]
        self.log.append(" ".join(args[1:3]) if cmd == "pause" else cmd)
        if self.fail == cmd:
            raise up.Failed(cmd + " failed")
        if cmd == "version":
            return {"ok": True, "version": self.version}
        if cmd == "pause":
            self.phase = args[2]
        if cmd == "resume":
            self.phase = None
        if cmd == "active":
            n = self.runs.pop(0) if len(self.runs) > 1 else self.runs[0]
            self.on_wait()
            return {"ok": True, "jobs": 0, "runs": n}
        if cmd == "space":
            return {"ok": True, "enough": True, "need": 0, "free": 1}
        if cmd == "backup":
            assert self.phase == "locked"
            return {"ok": True, "database": "db.dump", "files": "files.tgz"}
        if cmd == "check":
            good = self.version == args[3] and self.version not in self.broken \
                and not (self.version == "1.0.0" and self.old_needs_restore and not self.restored)
            return {"ok": good, "detail": "it answers nothing"}
        return {"ok": True}

    def prepare(self, version, src, commit):
        self.log.append("prepare")
        if self.fail == "prepare":
            raise up.Failed("the image could not be built")

    def snapshot(self):
        return {"version": self.version}

    def switch(self, version, src, snap):
        assert self.phase == "locked"
        self.log.append("switch")
        self.version = version

    def back(self, snap):
        self.log.append("back")
        self.version = snap["version"]

    def restore(self, snap, database):
        self.restored, self.version = database, snap["version"]

    def crashes(self, version):
        return 9

    def logs(self):
        return ""

    def tidy(self, keep):
        self.kept = keep


@pytest.fixture()
def updater(tmp_path, monkeypatch):
    monkeypatch.setattr(up.os, "chown", lambda *a: None)

    def make(app=None, repo=None):
        u = up.Updater({"dir": str(tmp_path / "u"), "steady_seconds": 0, "min_free_gb": 0},
                       driver=app or FakeApp(), repo=repo or FakeRepo())
        u.sleep = lambda s: None
        u.setup()
        return u
    return make


def _status(u):
    return json.loads((u.dir / "outbox" / "status.json").read_text())


def test_updater_upgrades(updater):
    u = updater()
    assert u.upgrade({"id": "a", "version": "1.1.0", "by": "ana"}) is True
    app, job = u.driver, _status(u)["job"]
    assert (app.version, app.phase, u.repo.at) == ("1.1.0", None, "v1.1.0")
    assert (job["result"], job["from"], job["to"], job["by"]) == ("done", "1.0.0", "1.1.0", "ana")
    order = [app.log.index(x) for x in ("prepare", "pause draining", "pause locked", "backup", "switch", "resume")]
    assert order == sorted(order)  # the image is ready before anybody is held up
    assert app.kept == {"1.0.0", "1.1.0"}
    assert "snap" not in _status(u)


@pytest.mark.parametrize("version, notes, extra, why", [
    ("1.0.0", [], {}, "not the newest"),
    ("0.9.0", [], {}, "in the meantime"),
    ("1.2.0", [], {}, "not the newest"),
    ("../x", [], {}, "not a version"),
    (None, [], {}, "not a version"),
    ("1.1.0", ["breaking"], {"accept_breaking": "yes"}, "not confirmed"),
])
def test_updater_refuses_what_it_did_not_offer(updater, version, notes, extra, why):
    repo = FakeRepo()
    repo.notes = [{"version": "1.1.0", "date": None, "flags": notes, "notes": ""}]
    if version == "1.0.0":
        repo.tags = ["1.0.0"]
    u = updater(repo=repo)
    assert not u.upgrade({"id": "a", "version": version, **extra})
    job = _status(u)["job"]
    assert job["result"] == "refused" and why in job["error"]
    assert u.driver.log == [] or set(u.driver.log) == {"version"}


@pytest.mark.parametrize("step", ["prepare", "backup"])
def test_updater_changes_nothing_when_an_early_step_fails(updater, step):
    u = updater()
    u.driver.fail = step
    assert not u.upgrade({"id": "a", "version": "1.1.0"})
    assert _status(u)["job"]["result"] == "failed"
    assert (u.driver.version, u.driver.phase, u.repo.at) == ("1.0.0", None, "main")


def test_updater_does_not_overwrite_local_changes(updater):
    u = updater()
    u.repo.clash = ["docker-compose.yml"]
    assert not u.upgrade({"id": "a", "version": "1.1.0"})
    assert "docker-compose.yml" in _status(u)["job"]["error"] and u.driver.version == "1.0.0"


def test_updater_goes_back(updater):
    u = updater()
    u.driver.broken = {"1.1.0"}
    assert not u.upgrade({"id": "a", "version": "1.1.0"})
    assert (u.driver.version, u.driver.phase, u.driver.restored, u.repo.at) == ("1.0.0", None, None, "main")
    assert _status(u)["job"]["result"] == "rolled_back"


def test_updater_restores_the_backup_when_the_old_version_needs_it(updater):
    u = updater()
    u.driver.broken, u.driver.old_needs_restore = {"1.1.0"}, True
    assert not u.upgrade({"id": "a", "version": "1.1.0"})
    assert (u.driver.version, u.driver.phase, u.driver.restored) == ("1.0.0", None, "db.dump")
    assert "backup restored" in _status(u)["job"]["error"]


def test_updater_waits_for_runs_and_can_be_cancelled(updater):
    u = updater()
    u.driver.runs = [2, 1, 0, 0]
    assert u.upgrade({"id": "a", "version": "1.1.0"})
    u = updater()
    u.driver.runs = [1]
    (u.dir / "state.json").unlink()
    u.driver.on_wait = lambda: u._write(u.dir / "inbox" / "cancel.json", {"id": "b"}, 0o600)
    assert not u.upgrade({"id": "b", "version": "1.1.0"})
    assert _status(u)["job"]["result"] == "cancelled"
    assert (u.driver.version, u.driver.phase) == ("1.0.0", None) and "backup" not in u.driver.log


@pytest.mark.parametrize("broken, result, version", [(set(), "done", "1.1.0"), ({"1.1.0"}, "rolled_back", "1.0.0")])
def test_updater_picks_up_after_a_reboot(updater, broken, result, version):
    class Reboot(BaseException):
        pass

    u = updater()

    def die(*a):
        raise Reboot
    u.driver.switch = die
    with pytest.raises(Reboot):
        u.upgrade({"id": "a", "version": "1.1.0"})
    app = FakeApp()
    app.phase, app.broken = "locked", broken
    again = updater(app=app)
    assert again.recover() is (result == "done")
    assert (app.version, app.phase, _status(again)["job"]["result"]) == (version, None, result)


def test_updater_reads_only_plain_small_files_from_the_app(updater, tmp_path):
    u = updater()
    inbox = u.dir / "inbox"
    secret = tmp_path / "secret.json"
    secret.write_text('{"version": "1.1.0"}')
    (inbox / "request.json").symlink_to(secret)
    assert u.take("request") is None and secret.exists() and not (inbox / "request.json").is_symlink()
    os.mkfifo(inbox / "request.json")
    assert u.take("request") is None
    (inbox / "request.json").write_text("[" * 20000)
    assert u.take("request") is None
    (inbox / "request.json").write_text('["not an object"]')
    assert u.take("request") is None
    (inbox / "request.json").write_text('{"version": "1.1.0"}')
    assert u.take("request") == {"version": "1.1.0"} and not (inbox / "request.json").exists()


def test_updater_with_a_real_git_repository(tmp_path):
    def git(*args, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True, capture_output=True)

    origin, checkout = tmp_path / "origin", tmp_path / "checkout"
    origin.mkdir()
    git("init", "-b", "main", cwd=origin)
    (origin / "a.txt").write_text("one")
    (origin / "CHANGELOG.md").write_text("## [1.0.0] - 2026-01-01\nfirst\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "1", cwd=origin)
    git("tag", "v1.0.0", cwd=origin)
    git("clone", str(origin), str(checkout), cwd=tmp_path)
    (origin / "a.txt").write_text("two")
    (origin / "CHANGELOG.md").write_text("## [1.10.0] - 2026-02-01\nFlags: breaking\nsecond\n\n## [1.0.0] - 2026-01-01\nfirst\n")
    git("commit", "-am", "2", cwd=origin)
    for tag in ("v1.10.0", "v1.9.0", "v2.0.0-rc1", "vtest"):
        git("tag", tag, cwd=origin)
    repo = up.Repo({"checkout": str(checkout), "remote": "origin"}, up.Shell())
    assert repo.versions() == ["1.0.0", "1.9.0", "1.10.0"]  # by number, and no pre-releases
    repo.fetch("1.10.0")
    assert repo.changelog("1.10.0")[0] == {"version": "1.10.0", "date": "2026-02-01", "flags": ["breaking"], "notes": "second"}
    assert repo.clashes("1.10.0") == []
    (checkout / "a.txt").write_text("mine")
    assert repo.clashes("1.10.0") == ["a.txt"]
    dest = tmp_path / "src" / "1.10.0"
    dest.parent.mkdir()
    repo.export("1.10.0", dest)
    assert (dest / "a.txt").read_text() == "two" and (checkout / "a.txt").read_text() == "mine"


# ---- install files ------------------------------------------------------------------------------

def test_the_app_never_gets_the_docker_socket_and_reads_the_outbox_only():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    mounts = [str(v) for v in compose["services"]["eltmo"]["volumes"]]
    assert not any("docker.sock" in str(s.get("volumes")) for s in compose["services"].values())
    assert any(m.endswith("/outbox:/updater/outbox:ro") for m in mounts)


def test_the_bundled_database_keeps_its_major_version():
    """An upgrade that also moved PostgreSQL to a new major version would not start on the old data."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    values = yaml.safe_load((ROOT / "deploy/helm/eltmo/values.yaml").read_text())
    images = [compose["services"]["appdb"]["image"], compose["services"]["warehouse"]["image"], values["postgresql"]["image"]]
    assert all(re.fullmatch(r"postgres:16(\.\d+)?(-\w+)?", i) for i in images), images


def test_waiting_for_the_bundled_database_works_as_the_app_user():
    """pg_isready without -U asks for the user's name, which uid 10001 does not have in the postgres image,
    and then never succeeds: the app waited forever on every new Kubernetes install."""
    text = (ROOT / "deploy/helm/eltmo/templates/app-deployment.yaml").read_text()
    assert all(" -U " in line for line in text.splitlines() if "pg_isready" in line)
