"""Per-environment dbt and dlt versions, pinned in a file in the dbt repo.

`versions.txt` in the app's folder (repofiles.py; requirements syntax) lives on each branch, so an upgrade is a normal code
change: bump it in Dev, fix any breaking models, and the bump travels to Staging and Production in the
same merge as the fixes. Lines named dbt-* choose the dbt Core and adapter versions: the run uses a
private virtualenv built from them (on top of the image's packages). Other lines (dlt, ...) are added
to the environment's central Python packages and win over a same-named line there. With no file, or no
dbt-* lines, the image's dbt is used.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement

from . import config, repofiles

FILE = "versions.txt"
_NAME = lambda n: n.lower().replace("_", "-")  # noqa: E731


class PinError(ValueError):
    pass


def _is_dbt(name: str) -> bool:
    return _NAME(name) == "dbt-core" or _NAME(name).startswith("dbt-")


def path_of(project_path: str | Path) -> Path:
    return Path(project_path) / repofiles.locate(project_path, FILE)


def read(project_path: str | Path) -> str:
    p = path_of(project_path)
    try:
        return p.read_text()
    except OSError:
        return ""


def parse(text: str) -> list[Requirement]:
    out = []
    for raw in (text or "").splitlines():
        line = raw.split("#")[0].strip()
        if not line:
            continue
        try:
            out.append(Requirement(line))
        except InvalidRequirement as exc:
            raise PinError(f"Not a package requirement: {raw.strip()!r}") from exc
    return out


def clean(text: str) -> str:
    """Validate and normalise a pin file's text."""
    seen: dict[str, str] = {}
    for req in parse(text):
        if req.url or req.marker:
            raise PinError(f"{req.name}: use a plain version such as {req.name}==1.2.3")
        seen[_NAME(req.name)] = str(req)
    return "\n".join(seen.values()) + ("\n" if seen else "")


def write(project_path: str | Path, text: str) -> str:
    cleaned = clean(text)
    p = path_of(project_path)
    if cleaned:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(cleaned)
    elif p.exists():
        p.unlink()
    return cleaned


def dbt_pins(project_path: str | Path) -> list[str]:
    try:
        return sorted(str(r) for r in parse(read(project_path)) if _is_dbt(r.name))
    except PinError:
        return []


def python_pins(project_path: str | Path) -> list[str]:
    try:
        return [str(r) for r in parse(read(project_path)) if not _is_dbt(r.name)]
    except PinError:
        return []


def merge_python(central: str, project_path: str | Path) -> str:
    """The environment's central packages with the repo's pins laid over them."""
    pins = python_pins(project_path)
    if not pins:
        return central
    names = {_NAME(Requirement(p).name) for p in pins}
    kept = [ln for ln in (central or "").splitlines()
            if not (ln.strip() and _safe_name(ln) in names)]
    return "\n".join([*kept, *pins])


def _safe_name(line: str) -> str | None:
    try:
        return _NAME(Requirement(line.split(";")[0].strip()).name)
    except InvalidRequirement:
        return None


def venvs_dir() -> Path:
    return config.data_dir() / "dbt-venvs"


def _digest(pins: list[str]) -> str:
    return hashlib.sha256(("\n".join(pins) + sys.version).encode()).hexdigest()[:16]


def _bin(venv: Path) -> Path:
    return venv / ("Scripts/dbt.exe" if sys.platform == "win32" else "bin/dbt")


def _python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _pins_for(project: dict[str, Any]) -> list[str]:
    return dbt_pins(project["path"]) if project.get("path") else []


def executable(project: dict[str, Any]) -> str | None:
    """The dbt of this pin set if it is already built, else None (the image's dbt)."""
    pins = _pins_for(project)
    if not pins:
        return None
    exe = _bin(venvs_dir() / _digest(pins))
    return str(exe) if (venvs_dir() / _digest(pins) / ".ready").exists() and exe.exists() else None


def needs_build(project: dict[str, Any]) -> bool:
    return bool(_pins_for(project)) and executable(project) is None


def ensure(project: dict[str, Any], log=print) -> str | None:  # noqa: ANN001
    """Build (once) and return the dbt executable for the project's pins; None when it has none."""
    pins = _pins_for(project)
    if not pins:
        return None
    venv = venvs_dir() / _digest(pins)
    ready = venv / ".ready"
    if ready.exists() and _bin(venv).exists():
        return str(_bin(venv))
    venvs_dir().mkdir(parents=True, exist_ok=True)
    lock = open(venvs_dir() / f"{venv.name}.lock", "w")
    try:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        except ImportError:
            pass
        if ready.exists() and _bin(venv).exists():
            return str(_bin(venv))
        log(f"Installing {', '.join(pins)} (first run with these versions)...")
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--clear", str(venv)], check=True)
        res = subprocess.run([str(_python(venv)), "-m", "pip", "install", "--disable-pip-version-check", "-q", *pins],
                             capture_output=True, text=True)
        if res.returncode != 0:
            tail = "\n".join((res.stdout + res.stderr).strip().splitlines()[-12:])
            raise PinError(f"Could not install {', '.join(pins)} from {repofiles.locate(project['path'], FILE)}:\n{tail}")
        ready.write_text("\n".join(pins))
        log("dbt installed.")
    finally:
        lock.close()
    return str(_bin(venv))


def installed_version(project: dict[str, Any]) -> str | None:
    """dbt-core's version for these pins (the built one, else the image's)."""
    from importlib import metadata
    exe = executable(project)
    if exe:
        try:
            out = subprocess.run([str(_python(Path(exe).parent.parent)), "-c",
                                  "from importlib.metadata import version;print(version('dbt-core'))"],
                                 capture_output=True, text=True, timeout=20)
            return out.stdout.strip() or None
        except Exception:  # noqa: BLE001
            return None
    try:
        return metadata.version("dbt-core")
    except metadata.PackageNotFoundError:
        return None
