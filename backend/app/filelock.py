"""A lock that holds across threads and across processes on the shared data folder, so several app
replicas never clone or update the same checkout at once."""
from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from typing import Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - not on Windows
    fcntl = None  # type: ignore[assignment]

_threads: dict[str, threading.Lock] = {}
_guard = threading.Lock()


@contextlib.contextmanager
def locked(path: Path | str) -> Iterator[None]:
    """Hold a lock named by a path; the lock file sits beside it (best effort when the folder is read-only)."""
    key = str(path)
    with _guard:
        tlock = _threads.setdefault(key, threading.Lock())
    with tlock:
        handle = None
        if fcntl is not None:
            try:
                lockfile = Path(key + ".lock")
                lockfile.parent.mkdir(parents=True, exist_ok=True)
                handle = open(lockfile, "a")
                fcntl.flock(handle, fcntl.LOCK_EX)
            except OSError:
                handle = None
        try:
            yield
        finally:
            if handle is not None:
                try:
                    fcntl.flock(handle, fcntl.LOCK_UN)
                finally:
                    handle.close()
