"""The admin view of upgrades: which Eltmo this is, whether a newer one exists, what changed,
and whether the last upgrade left a backup to go back to.

The update check asks GitHub's public releases API for the latest release of
ELTMO_UPDATE_REPO (default sraghuvaran/eltmo), at most once every six hours, and sends nothing
about this install. Turn it off with ELTMO_UPDATE_CHECK=off (air-gapped installs); the rest of the
page works without it. Set ELTMO_UPDATE_TOKEN for a private repository.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from packaging.version import InvalidVersion, Version

from . import backup, config, migrations, store, upgrading, version, worker

_cache: dict[str, Any] = {"at": 0.0, "value": None}
TTL = 6 * 3600


def _ver(text: str | None) -> Version | None:
    try:
        return Version((text or "").lstrip("v"))
    except InvalidVersion:
        return None


def is_newer(candidate: str | None, current: str) -> bool:
    a, b = _ver(candidate), _ver(current)
    return bool(a and b and a > b)


def _fetch_latest() -> dict[str, Any]:
    repo = config.env("ELTMO_UPDATE_REPO", "sraghuvaran/eltmo")
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "eltmo-update-check"})
    token = config.env("ELTMO_UPDATE_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=6) as res:  # noqa: S310 - fixed https URL
            data = json.loads(res.read().decode())
    except urllib.error.HTTPError as exc:
        return {"error": "No published release was found." if exc.code == 404 and token is None
                else f"GitHub answered {exc.code}."}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"Could not reach GitHub ({type(exc).__name__})."}
    tag = data.get("tag_name") or ""
    return {"version": tag.lstrip("v"), "url": data.get("html_url"), "notes": (data.get("body") or "")[:6000],
            "published_at": data.get("published_at")}


def latest_release(refresh: bool = False) -> dict[str, Any]:
    if (config.env("ELTMO_UPDATE_CHECK", "on") or "").lower() in ("off", "false", "0", "no"):
        return {"disabled": True}
    if refresh or _cache["value"] is None or time.time() - _cache["at"] > TTL:
        _cache["value"], _cache["at"] = _fetch_latest(), time.time()
    return _cache["value"]


def record_start() -> None:
    """Remember which version ran before this one, so the page can say 'upgraded from X at T'."""
    seen = store.get_setting("app_version")
    if seen == version.VERSION:
        return
    if seen is None or is_newer(version.VERSION, seen):  # a replica of an older build must not undo this
        if seen:
            store.set_setting("app_version_previous", seen)
        store.set_setting("app_version", version.VERSION)
        store.set_setting("app_upgraded_at", store.now())


def overview(refresh: bool = False) -> dict[str, Any]:
    st = migrations.state()
    latest = latest_release(refresh)
    news = latest.get("version")
    updater = upgrading.updater()
    runners = [{"name": r["name"], "version": r.get("version"), "kind": r.get("kind"),
                "behind": bool(r.get("version")) and r["version"] != version.VERSION}
               for r in store.list_runners()
               # the web app's own runner, left behind by a container that was replaced
               if r.get("kind") != "embedded" or worker.online(r)]
    backups = [b for b in store.list_backups(200) if b["status"] == "success"]
    pre = next((b for b in backups if b.get("started_by") == "upgrade" and b["kind"] != "files"), None)
    last = next((b for b in backups if b.get("started_by") != "upgrade" and b["kind"] != "files"), None)
    entries = version.changelog()
    return {
        "version": version.VERSION, "commit": version.commit(),
        "previous_version": store.get_setting("app_version_previous"),
        "upgraded_at": store.get_setting("app_upgraded_at"),
        "schema": {"current": st["current"], "latest": st["latest"], "pending": len(st["pending"]),
                   "applied": [{"number": r["number"], "name": r["name"], "applied_at": r["applied_at"],
                                "app_version": r["app_version"], "compatible": bool(r["compatible"])}
                               for r in st["applied"]]},
        "latest": latest, "update_available": is_newer(news, version.VERSION)
        or is_newer(((updater or {}).get("available") or {}).get("version"), version.VERSION),
        "changelog": entries[:12],
        "pre_upgrade_backup": {**{k: pre[k] for k in ("file", "created_at", "bytes", "verify_status")
                                  if k in pre}, "available": backup.path_of(pre) is not None} if pre else None,
        "last_backup_at": last["created_at"] if last else None,
        "backup_guard": (config.env("ELTMO_UPGRADE_BACKUP", "on") or "on").lower() not in ("off", "false", "0", "no", "skip"),
        "database": "PostgreSQL" if store.db.get().dialect == "postgres" else "SQLite",
        "locked_environment": config.env("ELTMO_ENVIRONMENT"),
        "updater": updater, "active": upgrading.active() if updater else None,
        "runners": runners, "runners_behind": [r["name"] for r in runners if r["behind"]],
    }
