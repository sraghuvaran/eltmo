"""Versions admins can upgrade: dbt Core and its adapters (installed in the image), dlt and other
Python packages (pinned per environment in its central packages list), and dbt packages from
packages.yml. Latest versions come from PyPI and dbt Hub; when they cannot be reached the page still
shows what is installed."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
import urllib.request
from importlib import metadata
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.version import InvalidVersion, Version

from . import dbtver, environments, packages, repofiles, store

PYPI = "https://pypi.org/pypi"
# the tools the app itself runs; dbt ones change with the image, dlt can also be pinned per environment
TOOLS = [
    ("dbt-core", "dbt"), ("dbt-postgres", "dbt"), ("dbt-duckdb", "dbt"), ("dbt-redshift", "dbt"),
    ("dbt-bigquery", "dbt"), ("dbt-snowflake", "dbt"), ("dbt-databricks", "dbt"), ("dbt-metricflow", "dbt"), ("dlt", "dlt"),
]
_cache: dict[str, tuple[float, str | None]] = {}
HISTORY_KEY = "env_pkg_history:{}"
HISTORY_MAX = 20


class VersionError(ValueError):
    pass


def installed(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def latest(name: str, ttl: int = 3600) -> str | None:
    """Newest stable release on PyPI (None when PyPI cannot be reached)."""
    hit = _cache.get(name)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    value: str | None = None
    try:
        req = urllib.request.Request(f"{PYPI}/{name}/json", headers={"User-Agent": "eltmo"})
        with urllib.request.urlopen(req, timeout=6) as res:
            info = json.loads(res.read())
        best: Version | None = None
        for v, files in (info.get("releases") or {}).items():
            try:
                ver = Version(v)
            except InvalidVersion:
                continue
            if ver.is_prerelease or ver.is_devrelease or not files or all(f.get("yanked") for f in files):
                continue
            if best is None or ver > best:
                best = ver
        value = str(best) if best else info["info"]["version"]
    except Exception:  # noqa: BLE001 - offline or blocked
        value = None
    _cache[name] = (time.time(), value)
    return value


def newer(current: str | None, candidate: str | None) -> bool:
    try:
        return bool(current and candidate and Version(candidate) > Version(current))
    except InvalidVersion:
        return False


def tools() -> list[dict[str, Any]]:
    out = []
    for name, kind in TOOLS:
        cur, new = installed(name), latest(name)
        if cur is None and kind == "dbt":
            continue  # adapter not in this image
        out.append({"name": name, "kind": kind, "installed": cur, "latest": new, "outdated": newer(cur, new)})
    return out


# ---- per-environment Python packages ---------------------------------------------------------------

def _parse(line: str) -> Requirement | None:
    try:
        return Requirement(line.split(";")[0].strip())
    except InvalidRequirement:
        return None


def env_packages(env_id: int) -> list[dict[str, Any]]:
    rows = []
    for line in environments.packages(env_id).splitlines():
        req = _parse(line)
        if not req:
            continue
        spec = str(req.specifier)
        pinned = spec[2:] if spec.startswith("==") and "," not in spec else None
        new = latest(req.name)
        rows.append({"name": req.name, "line": line, "spec": spec, "pinned": pinned, "latest": new,
                     "outdated": newer(pinned, new) if pinned else False})
    return rows


def _history(env_id: int) -> list[dict[str, Any]]:
    try:
        return json.loads(store.get_setting(HISTORY_KEY.format(env_id)) or "[]")
    except ValueError:
        return []


def history(env_id: int) -> list[dict[str, Any]]:
    return [{"index": i, **h, "lines": len(h["text"].splitlines())} for i, h in enumerate(_history(env_id))]


def save_packages(env_id: int, text: str, by: str | None) -> str:
    """Set the environment's packages, remembering the previous list so it can be rolled back to."""
    before = environments.packages(env_id)
    cleaned = environments.clean_packages(text)
    if cleaned == before:
        return cleaned
    hist = _history(env_id)
    hist.insert(0, {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "by": by, "text": before})
    store.set_setting(HISTORY_KEY.format(env_id), json.dumps(hist[:HISTORY_MAX]))
    environments.set_packages(env_id, cleaned)
    return cleaned


def set_pin(env_id: int, name: str, version: str | None, by: str | None) -> str:
    """Pin one package to an exact version (or remove its line when version is empty)."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        raise VersionError(f"{name!r} is not a package name")
    if version:
        try:
            Version(version)
        except InvalidVersion as exc:
            raise VersionError(f"{version!r} is not a version") from exc
    out, done = [], False
    for line in environments.packages(env_id).splitlines():
        req = _parse(line)
        if req and req.name.lower().replace("_", "-") == name.lower().replace("_", "-"):
            if not done and version:
                extras = f"[{','.join(sorted(req.extras))}]" if req.extras else ""
                out.append(f"{req.name}{extras}=={version}")
            done = True
            continue
        out.append(line)
    if not done and version:
        out.append(f"{name}=={version}")
    return save_packages(env_id, "\n".join(out), by)


def rollback(env_id: int, index: int, by: str | None) -> str:
    hist = _history(env_id)
    if not 0 <= index < len(hist):
        raise VersionError("That earlier version no longer exists")
    return save_packages(env_id, hist[index]["text"], by)


def _env_view(env: dict[str, Any], user: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The environment's code folder (its branch checkout), without cloning anything."""
    try:
        project = store.get_project(env["project_id"])
        if not project:
            return None
        if env["kind"] == "development":
            view = environments.dev_view(project, user, create=False)
            return view if Path(view["path"]).exists() else None
        view = environments.deploy_view(project, env, create=False)
        return view if Path(view["path"]).exists() else None
    except Exception:  # noqa: BLE001
        return None


def env_pins(env: dict[str, Any], user: dict[str, Any] | None = None) -> dict[str, Any]:
    """What the repo's pin file sets for this environment, and the dbt Core it will run."""
    view = _env_view(env, user)
    if not view:
        return {"file": "", "path": f"{repofiles.DEFAULT}/{dbtver.FILE}", "dbt": installed("dbt-core"), "pinned": False, "checkout": False, "branch": env.get("branch")}
    text = dbtver.read(view["path"])
    pinned = bool(dbtver.dbt_pins(view["path"]))
    built = (not pinned) or dbtver.executable(view) is not None
    if not pinned:
        dbt = installed("dbt-core")
    elif built:
        dbt = dbtver.installed_version(view)
    else:  # not installed yet: show what the next run will install
        core = next((p for p in dbtver.dbt_pins(view["path"]) if p.lower().startswith("dbt-core")), None)
        dbt = core[len("dbt-core"):].lstrip("=") if core else installed("dbt-core")
    return {"file": text, "path": repofiles.locate(view["path"], dbtver.FILE), "pinned": pinned, "checkout": True, "branch": env.get("branch"), "dbt": dbt, "built": built}


def set_pin_file(env: dict[str, Any], text: str, user: dict[str, Any] | None = None) -> str:
    """Write the pin file in the development workspace (other environments get it by merging)."""
    if env["kind"] != "development":
        raise VersionError("Versions are changed in Development and reach this environment when its branch is merged.")
    project = store.get_project(env["project_id"])
    view = environments.dev_view(project, user)  # type: ignore[arg-type]
    return dbtver.write(view["path"], text)


def env_overview(env: dict[str, Any], project_name: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    pkgs = env_packages(env["id"])
    dlt = next((p for p in pkgs if p["name"].lower() == "dlt"), None)
    return {"id": env["id"], "project": project_name, "name": env["name"], "kind": env["kind"],
            "dlt_spec": dlt["spec"] if dlt else None, "dlt_pinned": dlt["pinned"] if dlt else None,
            "packages": pkgs, "history": history(env["id"]), "pins": env_pins(env, user)}


# ---- dbt packages (packages.yml) -----------------------------------------------------------------

def dbt_packages(project: dict[str, Any]) -> list[dict[str, Any]]:
    info = packages.read(project)
    out = []
    for p in info["packages"]:
        if p["kind"] != "hub":
            continue
        new = None
        try:
            new = packages._get(f"/{p['name']}.json").get("latest")  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass
        cur = p.get("installed")
        out.append({"name": p["name"], "range": p["version"], "installed": cur, "latest": new,
                    "outdated": newer(cur, new) if cur else False})
    return out


def upgrade_dbt_package(project: dict[str, Any], name: str, version: str | None = None) -> dict[str, Any]:
    """Move one Hub package's range to the given (or latest) release in packages.yml."""
    info = packages.read(project)
    entries, found = [], False
    for p in info["packages"]:
        e = {"kind": p["kind"], "name": p["name"], "version": p["version"], "subdirectory": p.get("subdirectory")}
        if p["kind"] == "hub" and p["name"] == name:
            target = version or packages._get(f"/{name}.json").get("latest")  # noqa: SLF001
            if not target:
                raise VersionError(f"Could not find the latest version of {name} on dbt Hub")
            e["version"] = [f">={target}", f"<{packages._next_major(target)}"]  # noqa: SLF001
            found = True
        entries.append(e)
    if not found:
        raise VersionError(f"{name} is not a dbt Hub package in packages.yml")
    return packages.write(project, entries)
