"""dbt packages: read and edit packages.yml (or dependencies.yml), see what is installed, and
search dbt Hub. Installing is a normal `dbt deps` run."""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path
from typing import Any

import yaml

HUB = "https://hub.getdbt.com/api/v1"
_cache: dict[str, tuple[float, Any]] = {}
NAME_OK = re.compile(r"^[\w.-]+/[\w.-]+$")

# shown when dbt Hub cannot be reached from the server
POPULAR = [
    {"package": "dbt-labs/dbt_utils", "version": [">=1.3.0", "<2.0.0"], "description": "Macros and generic tests every project uses"},
    {"package": "metaplane/dbt_expectations", "version": [">=0.10.0", "<0.11.0"], "description": "Great Expectations style data tests"},
    {"package": "elementary-data/elementary", "version": [">=0.18.0", "<0.19.0"], "description": "Data observability: test results, anomalies, run history"},
    {"package": "dbt-labs/codegen", "version": [">=0.13.0", "<0.14.0"], "description": "Generate sources, base models and YAML"},
    {"package": "dbt-labs/audit_helper", "version": [">=0.12.0", "<0.13.0"], "description": "Compare relations while refactoring"},
    {"package": "dbt-labs/dbt_project_evaluator", "version": [">=1.0.0", "<2.0.0"], "description": "Best-practice checks for your DAG"},
    {"package": "godatadriven/dbt_date", "version": [">=0.14.0", "<0.15.0"], "description": "Date dimensions and date macros"},
    {"package": "calogica/dbt_date", "version": [">=0.10.0", "<0.11.0"], "description": "Date macros (older package)"},
    {"package": "dbt-labs/dbt_external_tables", "version": [">=0.11.0", "<0.12.0"], "description": "External tables as sources"},
]


class PackageError(ValueError):
    pass


def _file(project: dict[str, Any]) -> Path:
    root = Path(project["path"])
    for name in ("packages.yml", "dependencies.yml"):
        if (root / name).exists():
            return root / name
    return root / "packages.yml"


def _installed(project: dict[str, Any]) -> dict[str, str]:
    """name -> version from package-lock.yml, else from dbt_packages/*/dbt_project.yml."""
    root = Path(project["path"])
    out: dict[str, str] = {}
    lock = root / "package-lock.yml"
    if lock.exists():
        try:
            for p in (yaml.safe_load(lock.read_text()) or {}).get("packages") or []:
                key = p.get("package") or p.get("git") or p.get("local") or p.get("name")
                if key:
                    out[str(key)] = str(p.get("version") or p.get("revision") or "")
        except yaml.YAMLError:
            pass
    folder = root / "dbt_packages"
    if folder.is_dir():
        for proj in folder.glob("*/dbt_project.yml"):
            try:
                data = yaml.safe_load(proj.read_text()) or {}
            except yaml.YAMLError:
                continue
            out.setdefault(f"folder:{proj.parent.name}", str(data.get("version") or ""))
    return out


def fingerprint(project: dict[str, Any]) -> str | None:
    """A hash of the declared packages (packages.yml or dependencies.yml), or None when the project has none."""
    import hashlib

    file = _file(project)
    return hashlib.sha1(file.read_bytes()).hexdigest() if file.exists() else None


def _marker(project: dict[str, Any], name: str = ".eltmo-deps") -> Path:
    return Path(project["path"]) / "dbt_packages" / name


def deps_stale(project: dict[str, Any]) -> bool:
    """True when the installed packages are not the ones declared now: missing, a different count, or the
    packages file changed since Eltmo last installed them (a version bump, a swapped package)."""
    fp = fingerprint(project)
    if fp is None:
        return False
    installed_for = ""
    for marker in (_marker(project), _marker(project, ".datakiln-deps")):  # the second is from before the rename
        try:
            installed_for = marker.read_text().strip()
            break
        except OSError:
            continue
    return needs_deps(project) or installed_for != fp


def mark_installed(project: dict[str, Any]) -> None:
    """Remember which packages file the installed packages were made from, after a successful dbt deps."""
    fp = fingerprint(project)
    if fp is None:
        return
    marker = _marker(project)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(fp)
    except OSError:
        pass


def needs_deps(project: dict[str, Any]) -> bool:
    """True when dbt would refuse to run because the installed packages do not match the declared
    ones (it compares how many there are), e.g. right after switching to a branch that changed
    packages.yml. Then `dbt deps` must run first."""
    file = _file(project)
    if not file.exists():
        return False
    try:
        declared = (yaml.safe_load(file.read_text()) or {}).get("packages") or []
    except (yaml.YAMLError, AttributeError):
        return False
    if not declared:
        return False
    folder = Path(project["path"]) / "dbt_packages"
    installed = [p for p in folder.iterdir() if p.is_dir()] if folder.is_dir() else []
    return len(installed) != len(declared)


def read(project: dict[str, Any]) -> dict[str, Any]:
    file = _file(project)
    data: dict[str, Any] = {}
    if file.exists():
        try:
            data = yaml.safe_load(file.read_text()) or {}
        except yaml.YAMLError as exc:
            raise PackageError(f"{file.name} is not valid YAML: {exc}") from exc
    installed = _installed(project)
    entries = []
    for p in data.get("packages") or []:
        if not isinstance(p, dict):
            continue
        kind = "hub" if "package" in p else "git" if "git" in p else "local" if "local" in p else "other"
        key = p.get("package") or p.get("git") or p.get("local")
        version = p.get("version") if kind == "hub" else p.get("revision")
        entries.append({"kind": kind, "name": key, "version": version, "subdirectory": p.get("subdirectory"),
                        "installed": installed.get(str(key)), "raw": p})
    return {"file": file.name, "exists": file.exists(), "packages": entries,
            "installed_folders": sorted(k.split(":", 1)[1] for k in installed if k.startswith("folder:")),
            "lock": (Path(project["path"]) / "package-lock.yml").exists()}


def _version(value: Any) -> Any:
    if isinstance(value, list):
        out = [str(v).strip() for v in value if str(v).strip()]
        return out if len(out) != 1 else out[0]
    text = str(value or "").strip()
    if "," in text:
        return [v.strip() for v in text.split(",") if v.strip()]
    return text


def write(project: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Save the package list, keeping any other keys of the file."""
    file = _file(project)
    data: dict[str, Any] = {}
    if file.exists():
        data = yaml.safe_load(file.read_text()) or {}
    out = []
    for e in entries:
        kind = e.get("kind") or "hub"
        name = str(e.get("name") or "").strip()
        if not name:
            continue
        if kind == "hub":
            if not NAME_OK.match(name):
                raise PackageError(f"{name!r} is not a dbt Hub package name like dbt-labs/dbt_utils")
            version = _version(e.get("version"))
            if not version:
                raise PackageError(f"Give a version or range for {name}, e.g. >=1.0.0, <2.0.0")
            out.append({"package": name, "version": version})
        elif kind == "git":
            if not re.match(r"^(https://|git@)[\w.@:/~-]+$", name):
                raise PackageError(f"{name!r} is not an https:// or git@ URL")
            item: dict[str, Any] = {"git": name}
            if e.get("version"):
                item["revision"] = str(e["version"]).strip()
            if e.get("subdirectory"):
                item["subdirectory"] = str(e["subdirectory"]).strip()
            out.append(item)
        elif kind == "local":
            if Path(name).is_absolute():
                raise PackageError("Local packages are paths relative to the project")
            out.append({"local": name})
        else:
            raise PackageError(f"Unknown package kind {kind!r}")
    data["packages"] = out
    file.write_text(yaml.safe_dump(data, sort_keys=False))
    return read(project)


def _get(path: str, ttl: int = 3600) -> Any:
    hit = _cache.get(path)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    req = urllib.request.Request(HUB + path, headers={"User-Agent": "eltmo"})
    with urllib.request.urlopen(req, timeout=8) as res:
        data = json.loads(res.read())
    _cache[path] = (time.time(), data)
    return data


def search(text: str) -> dict[str, Any]:
    """Search dbt Hub by name. Falls back to a list of popular packages when the Hub is unreachable."""
    text = text.strip().lower()
    try:
        names = _get("/index.json")
        hits = [n for n in names if text in n.lower()][:25] if text else names[:25]
        out = []
        for name in hits[:10]:
            try:
                info = _get(f"/{name}.json")
                latest = info.get("latest")
                out.append({"package": name, "latest": latest, "description": info.get("description"),
                            "version": [f">={latest}", f"<{_next_major(latest)}"] if latest else None})
            except Exception:  # noqa: BLE001
                out.append({"package": name})
        out += [{"package": n} for n in hits[10:]]
        return {"source": "hub", "results": out}
    except Exception:  # noqa: BLE001 - offline or blocked
        hits = [p for p in POPULAR if not text or text in p["package"].lower() or text in p["description"].lower()]
        return {"source": "offline", "results": hits,
                "note": "dbt Hub cannot be reached from the server; showing popular packages with known ranges."}


def _next_major(version: str) -> str:
    parts = [int(x) if x.isdigit() else 0 for x in re.split(r"[.-]", version)[:3]] + [0, 0, 0]
    if parts[0] == 0:
        return f"0.{parts[1] + 1}.0"
    return f"{parts[0] + 1}.0.0"
