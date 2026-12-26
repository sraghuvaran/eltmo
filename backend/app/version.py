"""What version of Eltmo this is, and the release notes that ship with it.

`VERSION` is the one place the number lives. A release bumps it, adds a section to CHANGELOG.md
(repo root, copied into the image), sets the Helm chart's appVersion to the same number and tags
the commit `v<VERSION>`; tests/test_release.py fails when those drift apart.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import config

VERSION = "0.5.0"

_HEADING = re.compile(r"^##\s+\[?v?(\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z.]+)?)\]?(?:\s*[-–]\s*(\S+))?\s*$")
KNOWN_FLAGS = ("needs-migration", "breaking")


def commit() -> str | None:
    """The git commit this build came from, when the platform tells us (Railway, or --build-arg)."""
    return (config.env("ELTMO_COMMIT") or config.env("RAILWAY_GIT_COMMIT_SHA")
            or config.env("SOURCE_COMMIT") or None)


def changelog_path() -> Path | None:
    here = Path(__file__).resolve()
    for p in (here.parents[2] / "CHANGELOG.md", here.parents[1] / "CHANGELOG.md", Path("/app/CHANGELOG.md")):
        if p.is_file():
            return p
    return None


def parse_changelog(text: str) -> list[dict[str, Any]]:
    """Sections of CHANGELOG.md, newest first as written:
    `## [0.3.0] - 2026-12-19`, an optional `Flags: needs-migration, breaking` line, then notes."""
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in text.splitlines():
        m = _HEADING.match(line.strip())
        if m:
            cur = {"version": m.group(1), "date": m.group(2), "flags": [], "notes": []}
            out.append(cur)
            continue
        if cur is None:
            continue
        if line.lower().startswith("flags:"):
            cur["flags"] = [f.strip().lower() for f in line.split(":", 1)[1].split(",") if f.strip()]
        elif line.strip():
            cur["notes"].append(line.rstrip())
    for entry in out:
        entry["notes"] = "\n".join(entry["notes"]).strip()
    return out


def changelog() -> list[dict[str, Any]]:
    path = changelog_path()
    return parse_changelog(path.read_text(encoding="utf-8")) if path else []
