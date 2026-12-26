"""The app's own folder in a dbt repository: jobs, version pins and quality targets.

It is called `.eltmo`, or `.datakiln` in repositories from before the rename. A file is read and updated
where it is and never moved: a repository can use either name, or both while a team moves its files over
(the same file in both: the one in `.eltmo` counts).
"""
from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("eltmo.repofiles")
FOLDERS = (".eltmo", ".datakiln")  # the order they are read in
DEFAULT = ".eltmo"  # for a repository that has neither
_warned: set[tuple[str, str]] = set()


def folder(root: str | Path) -> str:
    """The folder a new file goes into."""
    return next((f for f in FOLDERS if (Path(root) / f).is_dir()), DEFAULT)


def locate(root: str | Path, name: str) -> str:
    """The path of one of our files relative to the repository's dbt project: where it is, or where it would go."""
    found = [f"{f}/{name}" for f in FOLDERS if (Path(root) / f / name).is_file()]
    if len(found) > 1 and (str(root), name) not in _warned:
        _warned.add((str(root), name))
        log.warning("%s has both %s; using %s", root, " and ".join(found), found[0])
    return found[0] if found else f"{folder(root)}/{name}"


def listing(root: str | Path, name: str, pattern: str) -> list[str]:
    """Relative paths of the files in a subfolder, from both folders. A file name in both counts once."""
    out: dict[str, str] = {}
    for f in FOLDERS:
        for path in sorted((Path(root) / f / name).glob(pattern)):
            if path.is_file():
                out.setdefault(path.name, f"{f}/{name}/{path.name}")
    return [out[k] for k in sorted(out)]
