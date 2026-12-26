#!/usr/bin/env python3
"""The Eltmo updater: a small service on the server that installs a new release when an admin asks for one.

It runs as root on the machine that runs Eltmo (Docker Compose or k3s), outside Eltmo itself, because an app
that could replace its own container would also hand that power to anyone who broke into the app. Eltmo
only drops a request into a folder. The updater decides for itself what it installs:

  * only a version tag of the repository named in its own, root-owned settings;
  * only a newer version than the one running;
  * a release marked "breaking" only when the admin confirmed it.

What an upgrade does, and what happens when a step fails:

  1. prepare   fetch the release and build (or pull) its image while Eltmo keeps working      -> nothing changed
  2. wait      no new runs start; running ones finish                                       -> runs start again
  3. back up   Eltmo is read-only; the database and every file are backed up and checked      -> back to normal
  4. switch    start the new version, which updates its database                            -> old version returns
  5. check     it must answer, be the right version and stay up                             -> old version returns
  6. finish    Eltmo is opened again

Nobody can change anything between 3 and 6, so going back loses nothing. If the old version cannot run on
the database the new one changed, the backup from step 3 is restored first.

Standard library only, Python 3.8 or newer. Installed by deploy/updater/install.sh.

  eltmo_updater.py [--config FILE] serve | status | check | upgrade VERSION [--accept-breaking]
"""
from __future__ import annotations

import argparse
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

CONFIG = "/etc/eltmo/updater.json"
DEFAULTS = {
    "method": "compose",                  # compose or k3s
    "checkout": "/opt/eltmo",             # the Eltmo repository this server was installed from
    "dir": "/var/lib/eltmo-updater",      # inbox, outbox, state and logs
    "remote": "origin",
    "image_repo": "",                     # pull IMAGE_REPO:VERSION instead of building
    "wait_minutes": 120,                  # how long to wait for running jobs before giving up
    "start_minutes": 15,                  # how long the new version may take to start (it updates the database)
    "steady_seconds": 20,                 # how long it must then stay up
    "min_free_gb": 6,                     # room to build an image
    "check_minutes": 60,                  # how often to look for a release
    # Docker Compose
    "compose_files": ["docker-compose.yml"],
    "project": "",
    "app_service": "eltmo",
    "runner_services": ["runner"],
    # k3s
    "namespace": "eltmo",
    "release": "eltmo",
}
APP_UID = 10001
TAG = re.compile(r"^v(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")
STEPS = ["prepare", "wait", "backup", "switch", "check", "finish"]


class Failed(Exception):
    """A step failed; the message is shown to the admin."""


class Cancelled(Exception):
    pass


def key(version):
    return tuple(int(x) for x in version.split("."))


def log(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)


# ---- running commands ---------------------------------------------------------------------------

class Shell:
    """Runs commands and keeps their output in this upgrade's log file."""

    def __init__(self):
        self.logfile = None

    def __call__(self, args, timeout=600, cwd=None, stdin=None, check=True, env=None):
        args = [str(a) for a in args]
        started = time.time()
        try:
            res = subprocess.run(args, stdin=stdin or subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 cwd=cwd, timeout=timeout, env={**os.environ, **(env or {})})
        except subprocess.TimeoutExpired:
            self._write(args, "timed out", started)
            raise Failed("'%s' took longer than %d minutes" % (" ".join(args[:4]), max(1, timeout // 60)))
        except OSError as exc:
            raise Failed("could not run %s: %s" % (args[0], exc.strerror))
        out, err = res.stdout.decode("utf-8", "replace"), res.stderr.decode("utf-8", "replace")
        self._write(args, "exit %d\n%s%s" % (res.returncode, out[-20000:], err[-20000:]), started)
        if check and res.returncode != 0:
            raise Failed("'%s' failed: %s" % (" ".join(args[:4]), (err.strip() or out.strip())[-600:]))
        return res.returncode, out, err

    def _write(self, args, text, started):
        if self.logfile:
            with open(self.logfile, "a", encoding="utf-8") as fh:
                fh.write("$ %s\n%s\n(%.1fs)\n\n" % (" ".join(args)[:500], text, time.time() - started))


def last_json(out):
    for line in reversed(out.strip().splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                return None
    return None


# ---- the repository -----------------------------------------------------------------------------

class Repo:
    """The checkout Eltmo was installed from. Git runs as the folder's owner, with that person's access
    to the repository, and never runs the checkout's hooks."""

    def __init__(self, cfg, sh):
        self.path, self.remote, self.sh = Path(cfg["checkout"]), cfg["remote"], sh

    def git(self, *args, **kw):
        cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "advice.detachedHead=false", "-C", str(self.path), *args]
        uid = self.path.stat().st_uid
        if uid != os.geteuid():
            owner = pwd.getpwuid(uid)
            cmd = ["runuser", "-u", owner.pw_name, "--", "env", "HOME=" + owner.pw_dir, "GIT_TERMINAL_PROMPT=0", *cmd]
        return self.sh(cmd, env={"GIT_TERMINAL_PROMPT": "0"}, **kw)[1]

    def versions(self):
        out = self.git("ls-remote", "--tags", "--refs", self.remote, "v*", timeout=60)
        found = [TAG.match(line.rsplit("refs/tags/", 1)[-1].strip()) for line in out.splitlines() if "refs/tags/" in line]
        return sorted((m.group(0)[1:] for m in found if m), key=key)

    def fetch(self, version):
        self.git("fetch", "--force", self.remote, "refs/tags/v%s:refs/tags/v%s" % (version, version), timeout=600)

    def changelog(self, version):
        try:
            return parse_changelog(self.file(version, "CHANGELOG.md"))
        except Failed:
            return []

    def head(self):
        """The branch checked out, or the commit when none is."""
        branch = self.git("rev-parse", "--abbrev-ref", "HEAD").strip()
        return branch if branch != "HEAD" else self.commit("HEAD")

    def file(self, version, path):
        return self.git("show", "v%s:%s" % (version, path))

    def commit(self, ref):
        return self.git("rev-parse", ref + "^{commit}").strip()

    def clashes(self, version):
        """Files changed on this server that the release changes too: git would refuse to replace them."""
        local = set(filter(None, self.git("diff", "--name-only", "HEAD").splitlines()))
        local |= set(filter(None, self.git("ls-files", "--others", "--exclude-standard").splitlines()))
        theirs = set(self.git("diff", "--name-only", "HEAD", "v" + version).splitlines())
        return sorted(local & theirs)

    def switch(self, ref):
        self.git("checkout", "--quiet", ref)

    def export(self, version, dest):
        """The release's files in a folder of their own, so building never touches the checkout."""
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        owner = self.path.stat().st_uid
        tar = dest.parent / ("." + dest.name + ".tar")
        tar.touch(mode=0o600)
        os.chown(tar, owner, -1)
        try:
            # written by the checkout's owner, into a file made for it
            os.chmod(dest.parent, 0o711)
            self.git("archive", "--format=tar", "--output=" + str(tar), "v" + version)
            self.sh(["tar", "--no-same-owner", "-xf", tar, "-C", dest])
        finally:
            tar.unlink()


def parse_changelog(text):
    """Sections of CHANGELOG.md: `## [0.4.0] - 2027-01-10`, an optional `Flags:` line, then the notes."""
    out = []
    for line in text.splitlines():
        m = re.match(r"^##\s+\[?v?(\d+\.\d+\.\d+)\]?(?:\s*[-–]\s*(\S+))?\s*$", line.strip())
        if m:
            out.append({"version": m.group(1), "date": m.group(2), "flags": [], "notes": ""})
        elif line.startswith("## "):
            out.append({"version": None})
        elif out and out[-1]["version"]:
            if line.lower().startswith("flags:"):
                out[-1]["flags"] = [f.strip().lower() for f in line.split(":", 1)[1].split(",") if f.strip()]
            else:
                out[-1]["notes"] += line + "\n"
    return [dict(e, notes=e["notes"].strip()) for e in out if e["version"]]


# ---- Docker Compose -----------------------------------------------------------------------------

class Compose:
    def __init__(self, cfg, sh):
        self.cfg, self.sh = cfg, sh

    def _dc(self, *args, **kw):
        cmd = ["docker", "compose", "--project-directory", self.cfg["checkout"]]
        if self.cfg["project"]:
            cmd += ["-p", self.cfg["project"]]
        for f in self.cfg["compose_files"]:
            cmd += ["-f", str(Path(self.cfg["checkout"]) / f)]
        return self.sh([*cmd, *args], cwd=self.cfg["checkout"], **kw)

    def app(self, *args, timeout=120, check=True):
        """Run one of the app's own commands in its container; returns its JSON."""
        code, out, err = self._dc("exec", "-T", "-u", str(APP_UID), self.cfg["app_service"], "python", "-m", *args,
                                  timeout=timeout, check=False)
        return answer(code, out, err, check)

    def _services(self):
        ours = [self.cfg["app_service"], *self.cfg["runner_services"]]
        out = self._dc("ps", "--services", "--status", "running")[1].split()
        return [s for s in ours if s in out]

    def _image_name(self):
        conf = json.loads(self._dc("config", "--format", "json")[1])
        return conf["services"][self.cfg["app_service"]].get("image") or "eltmo:latest"

    def snapshot(self):
        """What is needed to go back."""
        cid = self._dc("ps", "-q", self.cfg["app_service"])[1].split()
        if not cid:
            raise Failed("the app's container is not running")
        image = self.sh(["docker", "inspect", "--format", "{{.Image}}", cid[0]])[1].strip()
        self.sh(["docker", "tag", image, "eltmo:before-upgrade"])  # a name, so that nothing cleans it up
        services = self._services()
        return {"image": image, "image_name": self._image_name(), "services": services}

    def prepare(self, version, src, commit):
        get_image(self.cfg, self.sh, version, src, commit)

    def switch(self, version, src, snap):
        self.sh(["docker", "tag", "eltmo:" + version, self._image_name()])
        self._up(snap["services"])

    def _up(self, services):
        self._dc("up", "-d", "--no-build", *services, timeout=1800)

    def back(self, snap):
        self.sh(["docker", "tag", snap["image"], snap["image_name"]])
        self._up(snap["services"])

    def restore(self, snap, database):
        self._dc("stop", *snap["services"], timeout=1800)
        self.sh(["docker", "tag", snap["image"], snap["image_name"]])
        self._dc("run", "--rm", "--no-deps", "-T", "-u", str(APP_UID), self.cfg["app_service"],
                 "python", "-m", "app.backup", "restore", database, timeout=3600)
        self._up(snap["services"])

    def crashes(self, version):
        """How often the app's container has died since it was started."""
        cid = self._dc("ps", "-a", "-q", self.cfg["app_service"], check=False)[1].split()
        out = self.sh(["docker", "inspect", "--format", "{{.RestartCount}}", cid[0]], check=False)[1].strip() if cid else ""
        return int(out) if out.isdigit() else 0

    def tidy(self, keep):
        """Remove the images of releases before the last one, or every upgrade would leave one behind."""
        for repo in {"eltmo", self.cfg["image_repo"] or "eltmo"}:
            tags = self.sh(["docker", "images", repo, "--format", "{{.Tag}}"], check=False)[1].split()
            for tag in tags:
                if TAG.match("v" + tag) and tag not in keep:
                    self.sh(["docker", "rmi", "%s:%s" % (repo, tag)], check=False)

    def logs(self):
        return self._dc("logs", "--no-color", "--tail", "40", self.cfg["app_service"], check=False)[1]


# ---- k3s ----------------------------------------------------------------------------------------

class K3s:
    COMPONENT = "app.kubernetes.io/component"

    def __init__(self, cfg, sh):
        self.cfg, self.sh = cfg, sh
        os.environ.setdefault("KUBECONFIG", "/etc/rancher/k3s/k3s.yaml")

    def _k(self, *args, **kw):
        tool = ["kubectl"] if shutil.which("kubectl") else ["k3s", "kubectl"]
        return self.sh([*tool, "-n", self.cfg["namespace"], *args], **kw)

    def _helm(self, *args, **kw):
        return self.sh(["helm", "-n", self.cfg["namespace"], *args], **kw)

    def _deployments(self):
        items = json.loads(self._k("get", "deploy", "-l", "app.kubernetes.io/instance=" + self.cfg["release"], "-o", "json")[1])["items"]
        return [d for d in items if d["metadata"]["labels"].get(self.COMPONENT) != "postgresql"]

    def _app(self):
        for d in self._deployments():
            if d["metadata"]["labels"].get(self.COMPONENT) == "app":
                return d
        raise Failed("the app's Deployment was not found in namespace " + self.cfg["namespace"])

    def app(self, *args, timeout=120, check=True):
        name = self._app()["metadata"]["name"]
        code, out, err = self._k("exec", "deploy/" + name, "-c", "app", "--", "python", "-m", *args, timeout=timeout, check=False)
        return answer(code, out, err, check)

    def snapshot(self):
        revision = json.loads(self._helm("status", self.cfg["release"], "-o", "json")[1])["version"]
        return {"revision": revision, "app": self._app(),
                "replicas": {d["metadata"]["name"]: d["spec"].get("replicas", 1) for d in self._deployments()}}

    def prepare(self, version, src, commit):
        if self.cfg["image_repo"]:
            self.sh(["k3s", "crictl", "pull", "%s:%s" % (self.cfg["image_repo"], version)], timeout=3600)
            return
        get_image(self.cfg, self.sh, version, src, commit)
        tar = Path(self.cfg["dir"]) / "src" / ("image-%s.tar" % version)
        try:
            self.sh(["docker", "save", "-o", tar, "eltmo:" + version], timeout=1800)
            self.sh(["k3s", "ctr", "images", "import", tar], timeout=1800)
        finally:
            if tar.exists():
                tar.unlink()

    def switch(self, version, src, snap):
        values = Path(self.cfg["dir"]) / "values.json"  # the settings this release was installed with
        text = self._helm("get", "values", self.cfg["release"], "-o", "json")[1]
        fd = os.open(str(values), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(text if text.strip() != "null" else "{}")
        try:
            self._helm("upgrade", self.cfg["release"], src / "deploy/helm/eltmo", "-f", values,
                       "--set", "image.repository=" + (self.cfg["image_repo"] or "eltmo"), "--set-string", "image.tag=" + version,
                       "--set", "image.pullPolicy=" + ("IfNotPresent" if self.cfg["image_repo"] else "Never"), timeout=600)
        finally:
            values.unlink()

    def _scale(self, replicas):
        for name, n in replicas.items():
            self._k("scale", "deploy/" + name, "--replicas=%d" % n)

    def back(self, snap):
        self._helm("rollback", self.cfg["release"], snap["revision"], timeout=600)
        self._scale(snap["replicas"])

    def restore(self, snap, database):
        self._scale({name: 0 for name in snap["replicas"]})
        # not the pods of finished runs, which stay for an hour
        selector = "app.kubernetes.io/instance=%s,%s in (app,runner)" % (self.cfg["release"], self.COMPONENT)
        self._k("wait", "--for=delete", "pod", "-l", selector, "--timeout=600s", timeout=660, check=False)
        name = "eltmo-restore-" + uuid.uuid4().hex[:6]
        spec = json.loads(json.dumps(snap["app"]["spec"]["template"]["spec"]))  # the old version's own pod
        box = next(c for c in spec["containers"] if c["name"] == "app")
        for probe in ("startupProbe", "readinessProbe", "livenessProbe", "lifecycle", "ports"):
            box.pop(probe, None)
        box["command"] = ["python", "-m", "app.backup", "restore", database]
        box.pop("args", None)
        spec["restartPolicy"] = "Never"
        pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name}, "spec": spec}
        file = Path(self.cfg["dir"]) / "restore-pod.json"
        fd = os.open(str(file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(pod, fh)
        try:
            self._k("apply", "-f", file)
            for _ in range(1200):
                phase = self._k("get", "pod", name, "-o", "jsonpath={.status.phase}")[1].strip()
                if phase in ("Succeeded", "Failed"):
                    break
                time.sleep(3)
            text = self._k("logs", name, "-c", "app", check=False)[1]
            if phase != "Succeeded":
                raise Failed("the backup could not be restored: " + text.strip()[-400:])
        finally:
            self._k("delete", "pod", name, "--ignore-not-found", "--wait=false", check=False)
            file.unlink()
        self.back(snap)

    def crashes(self, version):
        pods = json.loads(self._k("get", "pod", "-l", self.COMPONENT + "=app", "-o", "json")[1])["items"]
        return max([c["restartCount"] for p in pods for c in p.get("status", {}).get("containerStatuses", [])
                    if c["name"] == "app" and re.search(":%s(-local)?$" % re.escape(version), c["image"])] or [0])

    def tidy(self, keep):
        """Remove the images of releases before the last one, from k3s and from the builder."""
        repo = self.cfg["image_repo"] or "docker.io/library/eltmo"
        for name in self.sh(["k3s", "ctr", "images", "ls", "-q"], check=False)[1].split():
            base, _, tag = name.rpartition(":")
            if base == repo and TAG.match("v" + tag) and tag not in keep:
                self.sh(["k3s", "ctr", "images", "rm", name], check=False)
        if not self.cfg["image_repo"]:
            Compose.tidy(self, keep)

    def logs(self):
        return self._k("logs", "-l", self.COMPONENT + "=app", "--tail=40", check=False)[1]


def answer(code, out, err, check):
    data = last_json(out)
    if data is None:
        data = {"ok": False, "detail": (err.strip() or out.strip())[-400:] or "no answer from the app"}
    if check and not data.get("ok"):
        raise Failed(str(data.get("detail") or "the app did not answer"))
    return data


def get_image(cfg, sh, version, src, commit):
    """The release's image, as eltmo:VERSION: pulled when releases are published, else built here."""
    if cfg["image_repo"]:
        sh(["docker", "pull", "%s:%s" % (cfg["image_repo"], version)], timeout=3600)
        sh(["docker", "tag", "%s:%s" % (cfg["image_repo"], version), "eltmo:" + version])
    else:
        sh(["docker", "build", "--build-arg", "ELTMO_COMMIT=" + commit, "-t", "eltmo:" + version, src], timeout=7200)


# ---- the updater --------------------------------------------------------------------------------

class Updater:
    def __init__(self, cfg, driver=None, repo=None, sh=None):
        self.cfg = {**DEFAULTS, **cfg}
        self.sh = sh or Shell()
        self.dir = Path(self.cfg["dir"])
        self.repo = repo or Repo(self.cfg, self.sh)
        self.driver = driver or (K3s if self.cfg["method"] == "k3s" else Compose)(self.cfg, self.sh)
        self.sleep = time.sleep
        self.state = {"available": None, "checked_at": None, "check_error": None, "job": None, "history": []}
        self.snap = None

    # -- files --

    def setup(self):
        for name, mode in (("", 0o755), ("outbox", 0o755), ("inbox", 0o700), ("src", 0o711), ("logs", 0o700)):
            path = self.dir / name
            path.mkdir(parents=True, exist_ok=True)
            os.chmod(path, mode)
        if os.geteuid() == 0:
            os.chown(self.dir / "inbox", APP_UID, APP_UID)
        try:
            saved = json.loads((self.dir / "state.json").read_text())
            self.snap = saved.pop("snap", None)
            self.state.update(saved)
        except (OSError, ValueError):
            pass

    def _write(self, path, data, mode):
        tmp = path.with_name("." + path.name + ".new")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.chmod(tmp, mode)
        os.replace(tmp, path)

    def publish(self):
        """Tell the app how things stand, and remember it across a restart."""
        self._write(self.dir / "state.json", {**self.state, "snap": self.snap}, 0o600)
        self._write(self.dir / "outbox" / "status.json",
                    {**self.state, "alive_at": time.time(), "method": self.cfg["method"], "steps": STEPS}, 0o644)

    def take(self, name):
        """Read and remove a message from the app. The folder is the app's, so trust nothing in it: no links,
        no pipes, nothing large."""
        path = self.dir / "inbox" / (name + ".json")
        try:
            fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            if path.is_symlink():
                path.unlink()
            return None
        try:
            info = os.fstat(fd)
            raw = os.read(fd, 10000) if stat.S_ISREG(info.st_mode) and info.st_size < 10000 else b""
        finally:
            os.close(fd)
        try:
            path.unlink()
        except OSError:
            pass
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    # -- looking for releases --

    def look(self):
        """Find the newest release and read its notes."""
        self.state["checked_at"] = now()
        try:
            running = self.driver.app("app.upgrading", "version")["version"]
            newer = [v for v in self.repo.versions() if key(v) > key(running)]
            self.state["check_error"] = None
            self.state["available"] = None
            if newer:
                target = newer[-1]
                self.repo.fetch(target)
                notes = [e for e in self.repo.changelog(target) if key(running) < key(e["version"]) <= key(target)]
                self.state["available"] = {
                    "version": target, "notes": [dict(e, notes=e["notes"][:8000]) for e in notes[:10]],
                    "breaking": any("breaking" in e["flags"] for e in notes)}
        except Failed as exc:
            self.state["check_error"] = str(exc)[:400]
        self.publish()

    # -- one upgrade --

    def step(self, name, message, can_cancel=False):
        job = self.state["job"]
        if job["step"] != name:
            log("%s: %s" % (name, message))
        job.update(step=name, message=message, can_cancel=can_cancel, updated_at=now())
        self.publish()

    def _cancelled(self):
        asked = self.take("cancel")
        if asked and asked.get("id") == self.state["job"]["id"]:
            raise Cancelled()

    def refuse(self, request):
        """Why this request is not acted on, or None. The app's word is not enough for any of this."""
        version = request.get("version")
        if not isinstance(version, str) or not TAG.match("v" + version):
            return "that is not a version"
        self.look()
        offer = self.state["available"]
        if self.state["check_error"]:
            return "could not look up the release: " + self.state["check_error"]
        if offer and key(offer["version"]) > key(version):
            return "Version %s came out in the meantime. Read what it changes and press Upgrade again" % offer["version"]
        if not offer or offer["version"] != version:
            return "version %s is not the newest release of Eltmo" % version
        if offer["breaking"] and request.get("accept_breaking") is not True:
            return "this release has breaking changes that were not confirmed"
        return None

    def upgrade(self, request):
        """Returns True when the new version is running."""
        why = self.refuse(request)
        job = {"id": str(request.get("id") or uuid.uuid4().hex)[:32], "by": str(request.get("by") or "")[:100],
               "from": None, "to": str(request.get("version"))[:20], "started_at": now(), "finished_at": None,
               "step": "prepare", "message": "", "can_cancel": False, "result": None, "error": None, "backup": None}
        self.state["job"] = job
        if why:
            return self._finish("refused", why)
        self.sh.logfile = str(self.dir / "logs" / ("upgrade-%s-%s.log" % (time.strftime("%Y%m%d-%H%M%S"), job["to"])))
        paused = switched = False
        try:
            job["from"] = self.driver.app("app.upgrading", "version")["version"]
            src = self._prepare(job)
            self._cancelled()
            paused = True
            self._wait_for_runs(job)
            self.step("backup", "Backing up the database and every file, and checking the backup")
            self.driver.app("app.upgrading", "pause", "locked", "--to", job["to"], "--minutes", "240")
            self.sleep(5)  # every process has noticed by now
            left = self.driver.app("app.upgrading", "active")
            if left["jobs"] + left["runs"]:
                raise Failed("a run started while the upgrade was closing Eltmo; try again")
            job["backup"] = self.driver.app("app.upgrading", "backup", "--to", job["to"], timeout=4 * 3600)
            self.step("switch", "Starting version " + job["to"])
            self.snap = {**self.driver.snapshot(), "ref": self.repo.head(), "from": job["from"], "to": job["to"],
                         "database": job["backup"]["database"]}
            self.publish()  # from here a restart of this service finishes or undoes the upgrade
            switched = True
            self.repo.switch("v" + job["to"])
            self.driver.switch(job["to"], src, self.snap)
            self.step("check", "Waiting for version %s to come up" % job["to"])
            self._healthy(job["to"])
            self.step("finish", "Opening Eltmo again")
            self.driver.app("app.upgrading", "resume")
        except Cancelled:
            self._reopen()
            return self._finish("cancelled", "Nothing was changed.")
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, Eltmo must come back
            reason = str(exc) if isinstance(exc, Failed) else "%s: %s" % (type(exc).__name__, exc)
            log("failed: " + reason)
            if switched:
                return self._go_back(reason)
            if paused:
                self._reopen()
            return self._finish("failed", reason + ". Nothing was changed.")
        return self._finish("done", None)

    def _prepare(self, job):
        self.step("prepare", "Getting version %s ready. Eltmo keeps working." % job["to"], True)
        free = shutil.disk_usage(str(self.dir)).free
        if free < self.cfg["min_free_gb"] << 30:
            raise Failed("not enough disk space: %d GB free, %d GB needed" % (free >> 30, self.cfg["min_free_gb"]))
        space = self.driver.app("app.upgrading", "space", timeout=900)
        if not space["enough"]:
            raise Failed("not enough disk space for the backup: it may need %d MB and %d MB are free"
                         % (space["need"] >> 20, space["free"] >> 20))
        clash = self.repo.clashes(job["to"])
        if clash:
            raise Failed("these files were changed on this server and the release changes them too: %s. Move your changes "
                         "to docker-compose.override.yml or values.local.yaml, or undo them" % ", ".join(clash[:8]))
        src = self.dir / "src" / job["to"]
        self.repo.export(job["to"], src)
        self.driver.prepare(job["to"], src, self.repo.commit("v" + job["to"]))
        return src

    def _wait_for_runs(self, job):
        deadline = time.time() + self.cfg["wait_minutes"] * 60
        while True:
            self.driver.app("app.upgrading", "pause", "draining", "--to", job["to"], "--minutes", "10")
            left = self.driver.app("app.upgrading", "active")
            count = max(left["jobs"], left["runs"])
            if not count:
                return
            self.step("wait", "Waiting for %d running %s to finish. New ones wait until after the upgrade."
                      % (count, "run" if count == 1 else "runs"), True)
            self._cancelled()
            if time.time() > deadline:
                raise Failed("runs were still going after %d minutes" % self.cfg["wait_minutes"])
            self.sleep(5)

    def _healthy(self, version, minutes=None):
        """The version answers, and keeps answering for a while."""
        deadline = time.time() + (minutes or self.cfg["start_minutes"]) * 60
        since, detail = None, "it did not start"
        while time.time() < deadline:
            try:
                data = self.driver.app("app.upgrading", "check", "--version", version, check=False)
            except Failed as exc:
                data = {"ok": False, "detail": str(exc)}
            if data.get("ok"):
                since = since or time.time()
                if time.time() - since >= self.cfg["steady_seconds"]:
                    return
            else:
                since, detail = None, str(data.get("detail"))[-300:]
                if self._crashes(version) >= 4:
                    detail = "it stops right after it starts"
                    break
            self.sleep(3)
        try:
            self.driver.logs()  # for the log file
        except Failed:
            pass
        raise Failed("version %s did not come up properly: %s" % (version, detail))

    def _crashes(self, version):
        try:
            return self.driver.crashes(version)
        except (Failed, KeyError, ValueError):
            return 0

    def _reopen(self):
        for _ in range(20):
            try:
                self.driver.app("app.upgrading", "resume")
                return True
            except Failed:
                self.sleep(3)
        return False  # the pause ends by itself at its end time

    def _go_back(self, reason):
        snap = self.snap
        snap["reason"] = reason
        self.step("switch", "Something went wrong. Going back to version " + snap["from"])
        restored = False
        try:
            self.repo.switch(snap["ref"])
        except Failed as exc:
            log("the checkout could not be put back: %s" % exc)
        try:
            try:
                self.driver.back(snap)
                self._healthy(snap["from"], 5)
            except Failed as exc:
                log("the old version does not run on the changed database (%s); restoring the backup" % exc)
                self.step("switch", "Restoring the backup taken before the upgrade")
                self.driver.restore(snap, snap["database"])
                restored = True
                self._healthy(snap["from"])
        except Exception as exc:  # noqa: BLE001
            return self._finish("broken", "%s. Going back to %s failed too: %s. The backup is %s; see 'If an upgrade goes "
                                "wrong' in docs/install.md" % (reason, snap["from"], exc, snap["database"]))
        self._reopen()
        return self._finish("rolled_back", "%s. Eltmo is back on version %s%s. Nothing was lost."
                            % (reason, snap["from"], ", with the backup restored" if restored else ""))

    def _finish(self, result, error):
        job = self.state["job"]
        job.update(result=result, error=error, finished_at=now(), can_cancel=False, message="")
        self.state["history"] = ([{k: job[k] for k in ("from", "to", "by", "started_at", "finished_at", "result", "error")}]
                                 + self.state["history"])[:20]
        if result != "broken":
            self.snap = None
        self.sh.logfile = None
        shutil.rmtree(self.dir / "src", ignore_errors=True)
        (self.dir / "src").mkdir(mode=0o711)
        self.publish()
        if result == "done":
            try:
                self.driver.tidy({job["from"], job["to"]})
            except Failed as exc:
                log("old images could not be removed: %s" % exc)
        log("upgrade to %s: %s%s" % (job["to"], result, " (%s)" % error if error else ""))
        return result == "done"

    def recover(self):
        """This service stopped in the middle of an upgrade (a reboot): finish it or undo it.
        Returns True when the new version is running."""
        job = self.state["job"]
        if not job or job["finished_at"]:
            return False
        log("an upgrade to %s was interrupted at '%s'" % (job["to"], job["step"]))
        if not self.snap:
            self._reopen()
            return self._finish("failed", "The updater was restarted during the upgrade. Nothing was changed.")
        try:
            if self.snap.get("reason"):  # it was going back already
                return self._go_back(self.snap["reason"])
            if job["step"] == "switch":  # start it again: containers may be half replaced
                self.repo.switch("v" + self.snap["to"])
                self.driver.switch(self.snap["to"], self.dir / "src" / self.snap["to"], self.snap)
            self.step("check", "Waiting for version %s to come up" % self.snap["to"])
            self._healthy(self.snap["to"])
            self.driver.app("app.upgrading", "resume")
            return self._finish("done", None)
        except Failed as exc:
            return self._go_back("The upgrade was interrupted, and " + str(exc))

    # -- the service --

    def serve(self):
        self.setup()
        if self.recover() and self._renew():
            return
        looked = beat = 0.0
        while True:
            if time.time() - looked > self.cfg["check_minutes"] * 60 or self.take("check"):
                self.look()
                looked = beat = time.time()
            request = self.take("request")
            if request:
                self.take("cancel")
                if self.upgrade(request) and self._renew():
                    return  # systemd starts the new updater
                self.look()
                looked = time.time()
            if time.time() - beat > 30:
                self.publish()
                beat = time.time()
            self.sleep(2)

    def _renew(self):
        """Take over the updater that came with the new version. True when this file changed."""
        mine = Path(__file__).resolve()
        try:
            text = self.repo.file(self.state["job"]["to"], "deploy/updater/eltmo_updater.py")
            if text == mine.read_text(encoding="utf-8"):
                return False
            compile(text, "eltmo_updater.py", "exec")
            tmp = mine.with_name(".updater.new")
            tmp.write_text(text, encoding="utf-8")
            os.chmod(tmp, 0o755)
            os.replace(tmp, mine)
            log("the updater itself was updated")
            return True
        except (OSError, SyntaxError, Failed) as exc:
            log("the updater could not be updated: %s" % exc)
            return False


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def main(argv=None):
    p = argparse.ArgumentParser(description="Installs new Eltmo releases when an admin asks for one.")
    p.add_argument("--config", default=CONFIG)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("serve", "status", "check"):
        sub.add_parser(name)
    u = sub.add_parser("upgrade", help="the same as the button in the app")
    u.add_argument("version")
    u.add_argument("--accept-breaking", action="store_true")
    args = p.parse_args(argv)
    updater = Updater(json.loads(Path(args.config).read_text()))
    if args.cmd == "serve":
        updater.serve()
    elif args.cmd == "status":
        print((updater.dir / "outbox" / "status.json").read_text())
    elif args.cmd == "check":
        updater._write(updater.dir / "inbox" / "check.json", {}, 0o600)
        print("asked the updater to look for a release")
    else:
        updater._write(updater.dir / "inbox" / "request.json",
                       {"id": uuid.uuid4().hex, "version": args.version.lstrip("v"), "by": "command line",
                        "accept_breaking": args.accept_breaking}, 0o600)
        print("asked the updater; follow it with: journalctl -fu eltmo-updater")


if __name__ == "__main__":
    sys.exit(main())
