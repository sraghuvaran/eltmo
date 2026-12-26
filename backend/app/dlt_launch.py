"""Starts a dlt pipeline file, first making sure the packages it needs are installed.

Run as a script (not imported by the app) and kept to the standard library, because it runs
on whichever runner or pod picks the run up:

    python dlt_launch.py [--requirements FILE] [--venvs DIR] [--memory-mb N] SCRIPT

With a requirements file it builds (once per distinct requirements and Python) a virtual
environment under --venvs that sees the runner's own packages (dlt itself) and adds the
pipeline's. The pipeline then runs in that environment, so two pipelines can pin different
versions of the same library. Output goes to the run's log like any other output.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path


READY = (".eltmo-ready", ".datakiln-ready")  # the second is in environments built before the rename


def is_ready(venv: Path) -> bool:
    """Whether the environment's packages were installed completely."""
    return any((venv / name).exists() for name in READY)


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def venv_digest(blobs: list[bytes]) -> str:
    """The folder name of the environment built for these requirements (and this Python)."""
    return hashlib.sha256(b"\0".join(blobs) + sys.version.encode()).hexdigest()[:16]


def ensure_venv(requirements: list[Path], venvs: Path) -> Path:
    blob = b"\0".join(r.read_bytes() for r in requirements)
    digest = venv_digest([r.read_bytes() for r in requirements])
    venv = venvs / digest
    marker = venv / READY[0]
    if is_ready(venv):
        return _venv_python(venv)
    venvs.mkdir(parents=True, exist_ok=True)
    lock = open(venvs / f"{digest}.lock", "w")
    try:
        try:  # two runs that need the same packages must not install them twice at once
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        except ImportError:
            pass
        if is_ready(venv):
            return _venv_python(venv)
        names = ", ".join(r.name for r in requirements)
        print(f"Installing the packages in {names} (first run with these requirements)...", flush=True)
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--clear", str(venv)], check=True)
        if sys.prefix != sys.base_prefix:  # Eltmo itself runs in a venv: "system" packages are not the ones it has
            for site in venv.glob("lib/python*/site-packages"):
                (site / "eltmo-parent.pth").write_text("\n".join(p for p in sys.path if p.endswith("site-packages")) + "\n")
        pip = [str(_venv_python(venv)), "-m", "pip", "install", "--disable-pip-version-check", "-q",
               *[a for r in requirements for a in ("-r", str(r))]]
        result = subprocess.run(pip)
        if result.returncode != 0:
            print(f"\nCould not install the requirements in {names} (pip exit {result.returncode}).",
                  flush=True)
            sys.exit(result.returncode)
        marker.write_text(blob.decode(errors='replace'))
        print("Packages installed.", flush=True)
    finally:
        lock.close()
    return _venv_python(venv)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--requirements", action="append", default=[])
    ap.add_argument("--packages-env", help="name of an environment variable holding requirements text "
                                           "(the environment's central packages)")
    ap.add_argument("--install-only", action="store_true")
    ap.add_argument("--venvs", default=str(Path.home() / ".eltmo-venvs"))
    ap.add_argument("--memory-mb", type=int, default=0)
    ap.add_argument("script", nargs="?")
    args = ap.parse_args()
    python = sys.executable
    reqs = [Path(r) for r in args.requirements]
    text = os.environ.get(args.packages_env or "", "").strip()
    if text:  # the environment's central packages come first, then the pipeline's own
        central = Path(args.venvs) / "central"
        central.mkdir(parents=True, exist_ok=True)
        path = central / f"{hashlib.sha256(text.encode()).hexdigest()[:16]}.txt"
        path.write_text(text + "\n")
        reqs.insert(0, path)
    if reqs:
        python = str(ensure_venv(reqs, Path(args.venvs)))
    if args.install_only:
        print("Nothing to install." if not reqs else "The packages are installed.", flush=True)
        return
    if args.memory_mb > 0 and os.name != "nt":
        import resource

  # set after the install, so the limit applies to the pipeline only
        limit = args.memory_mb * 1024 * 1024
        try:
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        except (ValueError, OSError) as exc:
            print(f"Could not apply the {args.memory_mb} MB memory limit: {exc}", flush=True)
    # the shim applies the IDE's options (only some resources, a row limit, a refresh), then runs the script
    os.execv(python, [python, "-u", str(Path(__file__).with_name("dlt_shim.py")), args.script])


if __name__ == "__main__":
    main()
