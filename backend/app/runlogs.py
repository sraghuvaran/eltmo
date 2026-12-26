"""Where the text of run logs lives.

A run's log used to be one growing TEXT column in the app database; every output line rewrote the whole
value. Logs now go to append-only files (or object storage), and the `runs` row keeps only a pointer
(`runs.log_ref`). A run whose `log_ref` is empty is an older run whose log is still in the database:
it keeps reading and writing there, so nothing has to be migrated for the app to work (a background job
moves old logs out anyway, see `store.migrate_db_logs`).

Backends, chosen by ELTMO_LOG_STORE:

* file (default)  `<ELTMO_LOG_DIR or ELTMO_DATA_DIR/run-logs>/<run id // 1000>/<run id>.log`. The
                  folder must be the same folder for the app, every replica and every runner, like the
                  data folder already is (a shared volume or NFS mount on several machines).
* s3              any S3-compatible bucket (needs `pip install boto3`). Appends become small objects named
                  by time under `<prefix>/<run id>/`, so any machine can append and any machine can read.
                  ELTMO_LOG_S3_BUCKET, ELTMO_LOG_S3_PREFIX (default `run-logs`),
                  ELTMO_LOG_S3_ENDPOINT (for MinIO, R2 and the like); credentials come from the usual
                  AWS_* variables or the instance role.
* db              the old behaviour, for tiny installs.

Offsets are bytes: readers ask for "everything after byte N" and get the new offset back.
"""
from __future__ import annotations

import atexit
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import config

log = logging.getLogger("eltmo.runlogs")

FLUSH_SECONDS = 1.0  # object storage: appends are grouped into one object per second per run


def mode() -> str:
    value = (config.env("ELTMO_LOG_STORE") or "file").strip().lower()
    return value if value in ("file", "s3", "db") else "file"


def log_dir() -> Path:
    path = Path(config.env("ELTMO_LOG_DIR") or (config.data_dir() / "run-logs")).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def new_ref(run_id: int) -> str | None:
    """The pointer to store on a new run, or None to keep its log in the database."""
    m = mode()
    if m == "file":
        return f"file:{run_id // 1000}/{run_id}.log"
    if m == "s3":
        return f"s3:{run_id}"
    return None


def _decode(data: bytes) -> tuple[str, int]:
    """Text of `data` and how many bytes it used: a partly written character at the end waits for the next read."""
    for cut in range(0, 4):
        try:
            end = len(data) - cut
            return data[:end].decode("utf-8"), end
        except UnicodeDecodeError:
            continue
    text = data.decode("utf-8", errors="replace")
    return text, len(data)


# ---- files ----------------------------------------------------------------------------------------

def _file(ref: str) -> Path:
    rel = ref.split(":", 1)[1]
    root = log_dir().resolve()
    path = (root / rel).resolve()
    if root not in path.parents:  # a pointer can never leave the log folder
        raise ValueError("bad log reference")
    return path


def _file_append(ref: str, text: str) -> None:
    path = _file(ref)
    try:
        f = open(path, "ab")
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        f = open(path, "ab")
    with f:
        f.write(text.encode("utf-8"))


def _file_read(ref: str, offset: int) -> tuple[str, int]:
    try:
        with open(_file(ref), "rb") as f:
            f.seek(offset)
            data = f.read()
    except FileNotFoundError:
        return "", offset
    text, used = _decode(data)
    return text, offset + used


# ---- object storage ---------------------------------------------------------------------------------

_client: Any = None


def _s3() -> tuple[Any, str, str]:
    global _client
    bucket = config.env("ELTMO_LOG_S3_BUCKET")
    if not bucket:
        raise RuntimeError("ELTMO_LOG_STORE=s3 needs ELTMO_LOG_S3_BUCKET")
    if _client is None:
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("ELTMO_LOG_STORE=s3 needs boto3 (pip install boto3)") from exc
        _client = boto3.client("s3", endpoint_url=config.env("ELTMO_LOG_S3_ENDPOINT") or None)
    return _client, bucket, (config.env("ELTMO_LOG_S3_PREFIX") or "run-logs").strip("/")


def _s3_prefix(ref: str) -> str:
    return f"{_s3()[2]}/{ref.split(':', 1)[1]}/"


_pending: dict[str, list[str]] = {}
_last_flush: dict[str, float] = {}
_lock = threading.Lock()


def _s3_put(ref: str, text: str) -> None:
    client, bucket, _ = _s3()
    key = f"{_s3_prefix(ref)}{time.time_ns():020d}-{uuid.uuid4().hex[:6]}.log"
    client.put_object(Bucket=bucket, Key=key, Body=text.encode("utf-8"))


def _s3_append(ref: str, text: str) -> None:
    with _lock:
        _pending.setdefault(ref, []).append(text)
        due = time.monotonic() - _last_flush.get(ref, -1e9) >= FLUSH_SECONDS
    if due:
        flush(ref)


def flush(ref: str | None = None) -> None:
    """Write what is buffered for one log (or all) to object storage. File logs need no flush."""
    with _lock:
        refs = [ref] if ref else list(_pending)
        batches = {r: "".join(_pending.pop(r, [])) for r in refs}
        for r in refs:
            _last_flush[r] = time.monotonic()
    for r, text in batches.items():
        if text:
            try:
                _s3_put(r, text)
            except Exception:  # noqa: BLE001 - keep the text for the next flush rather than lose it
                log.exception("could not write run log %s", r)
                with _lock:
                    _pending.setdefault(r, []).insert(0, text)


def _flusher() -> None:
    while True:
        time.sleep(FLUSH_SECONDS)
        if _pending:
            flush()


_thread: threading.Thread | None = None


def _ensure_flusher() -> None:
    global _thread
    if _thread is None:
        _thread = threading.Thread(target=_flusher, daemon=True, name="runlog-flush")
        _thread.start()
        atexit.register(flush)


def _s3_list(ref: str) -> list[tuple[str, int]]:
    client, bucket, _ = _s3()
    out: list[tuple[str, int]] = []
    token = None
    while True:
        args: dict[str, Any] = {"Bucket": bucket, "Prefix": _s3_prefix(ref)}
        if token:
            args["ContinuationToken"] = token
        resp = client.list_objects_v2(**args)
        out += [(o["Key"], int(o["Size"])) for o in resp.get("Contents", [])]
        if not resp.get("IsTruncated"):
            break
        token = resp.get("NextContinuationToken")
    return sorted(out)


def _s3_read(ref: str, offset: int) -> tuple[str, int]:
    client, bucket, _ = _s3()
    pos, parts = 0, []
    for key, size in _s3_list(ref):
        end = pos + size
        if end > offset:  # only chunks that reach past what the reader already has
            body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
            parts.append(body[max(offset - pos, 0):])
        pos = end
    text, used = _decode(b"".join(parts))
    return text, offset + used


# ---- the interface the rest of the app uses ----------------------------------------------------------

def append(ref: str, text: str) -> None:
    if ref.startswith("s3:"):
        _ensure_flusher()
        _s3_append(ref, text)
    else:
        _file_append(ref, text)


def read_from(ref: str, offset: int) -> tuple[str, int]:
    """(the log after byte `offset`, the offset to ask from next time)."""
    if ref.startswith("s3:"):
        flush(ref)  # this process's own buffered lines are part of the log too
        return _s3_read(ref, offset)
    return _file_read(ref, offset)


def read_all(ref: str) -> str:
    return read_from(ref, 0)[0]


def delete(ref: str) -> None:
    try:
        if ref.startswith("s3:"):
            with _lock:
                _pending.pop(ref, None)
            client, bucket, _ = _s3()
            for key, _size in _s3_list(ref):
                client.delete_object(Bucket=bucket, Key=key)
        else:
            _file(ref).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - a leftover log is harmless; never block a purge on it
        log.warning("could not delete run log %s", ref, exc_info=True)
