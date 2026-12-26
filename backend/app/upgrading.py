"""One-click upgrades: the app's half of the work.

The web app cannot replace its own container and is never given the means to (no Docker socket, no
cluster rights). A small service on the server, the updater (deploy/updater), does that. They talk
through two folders the server owns, mounted at ELTMO_UPDATER_DIR (default /updater):

  outbox/status.json   written by the updater, read-only here: it is alive, which release it can
                       install, and how far an upgrade has got
  inbox/*.json         written here: "install release X", "check again", "cancel"

The request names a version and nothing else. The updater decides by itself whether that version is
a newer release of Eltmo, so somebody who takes over the web app can at most upgrade it.

During an upgrade the updater runs `python -m app.upgrading ...` in the app's container:

  pause draining       no new runs start; what is running, and jobs that follow from it, finish
  active               what is still running
  pause locked         nobody can change anything (requests that write answer 503)
  space, backup        a checked backup of the database and of every file in the data folder
  check                in the new version: it is up, it is the right version, the database is ready
  resume               back to normal

Each pause has an end time, so an updater that dies cannot leave the app closed for good.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config, store, version

SETTING = "upgrade_pause"
PHASES = ("draining", "locked")
ALIVE_SECONDS = 300
_CACHE_SECONDS = 2.0
_cache: dict[str, Any] = {"at": 0.0, "value": None}
_VERSION = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}")


class UpgradeError(ValueError):
    """An upgrade cannot be asked for now. The message says why."""


# ---- pausing the app ----------------------------------------------------------------------------

def pause(phase: str, to_version: str | None = None, minutes: float = 120) -> None:
    if phase not in PHASES:
        raise ValueError(f"unknown phase {phase}")
    until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    store.set_setting(SETTING, json.dumps({"phase": phase, "to": to_version,
                                           "until": until.isoformat(timespec="seconds")}))
    _cache["at"] = 0.0


def resume() -> None:
    store.set_setting(SETTING, None)
    _cache["at"] = 0.0


def paused() -> dict[str, Any] | None:
    """The pause in force ({phase, to, until}), or None. Cheap: read at most every two seconds."""
    if time.monotonic() - _cache["at"] > _CACHE_SECONDS or not _cache["at"]:
        try:
            _cache["value"] = json.loads(store.get_setting(SETTING) or "null")
        except ValueError:
            _cache["value"] = None
        _cache["at"] = time.monotonic()
    value = _cache["value"]
    if not value or value.get("phase") not in PHASES or value["until"] <= store.now():
        return None
    return value


def locked() -> bool:
    return (paused() or {}).get("phase") == "locked"


NO_NEW_RUNS = "Eltmo is about to be upgraded, so no new runs start. Try again in a few minutes."
READ_ONLY = "Eltmo is being upgraded. You can look around, but nothing can be changed for a few minutes."


def active() -> dict[str, int]:
    """Runs and job runs that have not finished."""
    with store.connect() as conn:
        jobs = conn.execute("SELECT COUNT(*) AS n FROM job_runs WHERE status IN ('queued', 'running')").fetchone()["n"]
        runs = conn.execute("SELECT COUNT(*) AS n FROM runs WHERE status IN ('queued', 'running')").fetchone()["n"]
    return {"jobs": int(jobs), "runs": int(runs)}


# ---- talking to the updater ---------------------------------------------------------------------

def _dir() -> Path:
    return Path(config.env("ELTMO_UPDATER_DIR", "/updater") or "/updater")


def updater() -> dict[str, Any] | None:
    """What the updater last said, or None when this install has none (or it stopped)."""
    try:
        data = json.loads((_dir() / "outbox" / "status.json").read_text(encoding="utf-8"))
        alive = time.time() - float(data["alive_at"]) < ALIVE_SECONDS
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {**data, "alive": alive}


def _send(name: str, body: dict[str, Any]) -> None:
    box = _dir() / "inbox"
    tmp = box / f".{name}.{secrets.token_hex(4)}"
    try:
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, box / f"{name}.json")
    except OSError as exc:
        raise UpgradeError(f"The request could not be handed to the updater ({exc.strerror}). "
                           "Run deploy/updater/install.sh again on the server.") from exc


def _ready() -> dict[str, Any]:
    up = updater()
    if up is None:
        raise UpgradeError("This install has no updater. See 'The Upgrade button' in docs/install.md.")
    if not up["alive"]:
        raise UpgradeError("The updater on the server has stopped. Start it with: sudo systemctl restart eltmo-updater")
    return up


def _running(up: dict[str, Any]) -> bool:
    return bool(up.get("job")) and not up["job"].get("finished_at")


def request(to_version: str, by: str | None, accept_breaking: bool = False) -> str:
    """Ask the updater to install a release. Returns the request's id."""
    up = _ready()
    if _running(up):
        raise UpgradeError("An upgrade is already running.")
    offer = up.get("available") or {}
    if not _VERSION.fullmatch(to_version) or offer.get("version") != to_version:
        raise UpgradeError(f"The updater does not offer version {to_version[:20]}. Use Check again and look at what is offered.")
    if offer.get("breaking") and not accept_breaking:
        raise UpgradeError("This release changes something you may rely on. Read its notes and confirm first.")
    rid = secrets.token_hex(8)
    _send("request", {"id": rid, "version": to_version, "by": by, "accept_breaking": accept_breaking, "at": store.now()})
    return rid


def cancel() -> None:
    up = _ready()
    if not _running(up) or not up["job"].get("can_cancel"):
        raise UpgradeError("There is no upgrade that can still be cancelled.")
    _send("cancel", {"id": up["job"]["id"]})


def check_again() -> None:
    _ready()
    _send("check", {"at": store.now()})


# ---- commands the updater runs in the container ------------------------------------------------

def _self_check(expected: str) -> dict[str, Any]:
    """Run in the new version's container: is this server really up and usable?"""
    import urllib.request

    from . import migrations

    out: dict[str, Any] = {"ok": False, "version": version.VERSION}
    port = config.env("PORT") or os.environ.get("PORT") or "8000"
    try:
        for path in ("/api/health", "/api/ready"):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as res:  # noqa: S310 - this server
                if res.status != 200:
                    return {**out, "detail": f"{path} answered {res.status}"}
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as res:  # noqa: S310
            if b"<html" not in res.read(4096).lower():
                return {**out, "detail": "the web pages are missing"}
    except Exception as exc:  # noqa: BLE001
        return {**out, "detail": f"the server does not answer yet ({exc})"}
    if version.VERSION != expected:
        return {**out, "detail": f"version {version.VERSION} is running, not {expected}"}
    pending = migrations.state()["pending"]
    if pending:
        return {**out, "detail": f"{len(pending)} database changes are still to be made"}
    return {**out, "ok": True, "detail": "up"}


def main(argv: list[str] | None = None) -> None:
    """Prints one line of JSON, the last line of the output."""
    import argparse

    p = argparse.ArgumentParser(prog="python -m app.upgrading")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("pause")
    s.add_argument("phase", choices=PHASES)
    s.add_argument("--to")
    s.add_argument("--minutes", type=float, default=120)
    sub.add_parser("resume")
    sub.add_parser("active")
    sub.add_parser("version")
    sub.add_parser("space")
    s = sub.add_parser("backup")
    s.add_argument("--to", required=True)
    s = sub.add_parser("check")
    s.add_argument("--version", required=True)
    args = p.parse_args(argv)
    out: dict[str, Any] = {"ok": True}
    try:
        if args.cmd == "pause":
            pause(args.phase, args.to, args.minutes)
        elif args.cmd == "resume":
            resume()
        elif args.cmd == "active":
            out.update(active())
        elif args.cmd == "version":
            out["version"] = version.VERSION
        elif args.cmd == "space":
            from . import backup

            out.update(backup.upgrade_space())
        elif args.cmd == "backup":
            from . import backup

            out.update(backup.before_upgrade(version.VERSION, args.to))
        elif args.cmd == "check":
            out = _self_check(args.version)
    except Exception as exc:  # noqa: BLE001 - the updater reads the reason from the JSON
        out = {"ok": False, "detail": str(exc) or type(exc).__name__}
    print(json.dumps(out))
    raise SystemExit(0 if out["ok"] else 1)


if __name__ == "__main__":
    main()
