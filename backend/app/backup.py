"""Backups of the app database (projects, users, jobs, run history, audit log).

* SQLite: a consistent online copy (SQLite's backup API), gzipped.
* PostgreSQL: `pg_dump --format=custom` (needs the PostgreSQL client tools on the server).

Backups go to ELTMO_BACKUP_DIR (default <data dir>/backups). The leader app replica takes
one on ELTMO_BACKUP_SCHEDULE (cron, UTC; default "0 3 * * *", "off" to disable) and keeps
the newest ELTMO_BACKUP_KEEP (default 14). Admins can also take one from Admin > Runners
and backups, or run `python -m app.backup create`.

Every backup is checked right after it is taken (SQLite: restored to a scratch file and checked;
PostgreSQL: the archive is read, and restored into ELTMO_BACKUP_VERIFY_URL when that scratch
database is set), and its sha256 is recorded. ELTMO_BACKUP_UPLOAD_COMMAND copies each one off
the server (for example `aws s3 cp {file} s3://my-bucket/eltmo/{name}`). With
ELTMO_BACKUP_INCLUDE_WORKSPACES=true a second archive holds the developers' working folders,
so uncommitted edits survive too.

Restore (with the app stopped): `python -m app.backup restore <file>`; see docs/disaster-recovery.md.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from croniter import croniter

from . import config, db, store


def backup_dir() -> Path:
    path = Path(config.env("ELTMO_BACKUP_DIR") or (config.data_dir() / "backups"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _keep() -> int:
    return max(1, int(config.env("ELTMO_BACKUP_KEEP", "14") or 14))


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _include_workspaces() -> bool:
    return (config.env("ELTMO_BACKUP_INCLUDE_WORKSPACES", "false") or "").lower() in ("1", "true", "yes", "on")


def _dump(stamp: str, suffix: str = "") -> Path:
    """Write one backup of the app database into the backup folder and return its path."""
    out = backup_dir()
    if db.get().dialect == "sqlite":
        file = out / f"eltmo-{stamp}{suffix}.sqlite3.gz"
        tmp = out / f".eltmo-{stamp}.sqlite3"
        src = sqlite3.connect(str(config.db_path()))
        dst = sqlite3.connect(str(tmp))
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        with open(tmp, "rb") as fin, gzip.open(file, "wb") as fout:
            shutil.copyfileobj(fin, fout)
        tmp.unlink()
    else:
        if not shutil.which("pg_dump"):
            raise RuntimeError("pg_dump is not installed on this server; install the PostgreSQL client tools, "
                               "or use your database service's own backups")
        file = out / f"eltmo-{stamp}{suffix}.pgdump"
        res = subprocess.run(["pg_dump", "--format=custom", "--no-owner", f"--file={file}",
                              config.database_url() or ""], capture_output=True, text=True, timeout=3600)
        if res.returncode != 0:
            raise RuntimeError((res.stderr or "pg_dump failed").strip()[-500:])
    os.chmod(file, 0o600)
    return file


def pre_upgrade(from_schema: int, to_schema: int) -> str:
    """The backup taken before a database migration. It is checked (restored into a scratch copy) and
    must pass, or the upgrade does not go ahead. Returns the file name. Works on a database too old to
    have a backups table: the file is what matters, the row is a courtesy."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")[:-3]
    file = _dump(stamp, f"-preupgrade-s{from_schema}-to-s{to_schema}")
    result = verify(file, scratch=True)
    if not result["ok"]:
        raise RuntimeError(f"the backup {file.name} did not pass its restore check ({result['detail']})")
    try:
        row = store.add_backup(file=file.name, kind=db.get().dialect, bytes=file.stat().st_size, status="success",
                               started_by="upgrade", created_at=store.now(), sha256=_sha256(file))
        _check_and_ship(row, file)
    except Exception:  # noqa: BLE001 - an old database may not have the table or columns yet
        pass
    _prune_pre_upgrade()
    return file.name


# What a full files backup leaves out: the backups themselves, the live SQLite database (it has its own
# backup), scratch files, and Python environments, which the next run builds again.
_NOT_DATA = {"backups", "tmp", "dbt-venvs", "dlt-venvs"}
KEEP_FILE_ARCHIVES = 2


def _data_entries() -> list[Path]:
    root, live = config.data_dir(), config.db_path().name
    own = backup_dir().resolve()
    return [p for p in sorted(root.iterdir())
            if p.name not in _NOT_DATA and p.resolve() != own and p.name not in (live, live + "-wal", live + "-shm")
            and ".before-restore" not in p.name]


def _size(path: Path) -> int:
    if path.is_symlink() or not path.is_dir():
        return path.lstat().st_size
    total = 0
    for folder, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def _database_bytes() -> int:
    if db.get().dialect == "sqlite":
        return config.db_path().stat().st_size if config.db_path().exists() else 0
    with store.connect() as conn:
        return int(conn.execute("SELECT pg_database_size(current_database()) AS n").fetchone()["n"])


def upgrade_space() -> dict[str, Any]:
    """Room needed for before_upgrade (as if nothing compressed, and some to spare) and room there is."""
    need = sum(_size(p) for p in _data_entries()) + _database_bytes() + (512 << 20)
    free = shutil.disk_usage(backup_dir()).free
    return {"need": need, "free": free, "enough": free >= need}


def before_upgrade(from_version: str, to_version: str) -> dict[str, Any]:
    """The full backup behind the Upgrade button: the database, and every file in the data folder
    (checkouts, uncommitted work, DuckDB files, the secret key). Both are checked. Raises when either
    cannot be made. The app must be locked, so that the two belong together."""
    space = upgrade_space()
    if not space["enough"]:
        raise RuntimeError(f"not enough disk space for the backup: it may need {space['need'] >> 20} MB and "
                           f"{space['free'] >> 20} MB are free in {backup_dir()}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")[:-3]
    suffix = f"-preupgrade-v{from_version}-to-v{to_version}"
    database = _dump(stamp, suffix)
    checked = verify(database, scratch=True)
    if not checked["ok"]:
        raise RuntimeError(f"the database backup did not pass its check ({checked['detail']})")
    files = backup_dir() / f"eltmo-data-{stamp}{suffix}.tar.gz"
    part = files.with_name("." + files.name)
    try:
        for attempt in range(3):
            try:
                with tarfile.open(part, "w:gz", compresslevel=1) as tar:
                    for entry in _data_entries():
                        tar.add(entry, arcname=entry.name)
                break
            except OSError:  # a file changed or went away while it was read (a git fetch finishing): start over
                if attempt == 2:
                    raise
                time.sleep(5)
        os.chmod(part, 0o600)
        os.replace(part, files)
    finally:
        part.unlink(missing_ok=True)
    listed = verify(files)
    if not listed["ok"]:
        raise RuntimeError(f"the files backup did not pass its check ({listed['detail']})")
    for file, kind, result in ((database, db.get().dialect, checked), (files, "files", listed)):
        row = store.add_backup(file=file.name, kind=kind, bytes=file.stat().st_size, status="success",
                               started_by="upgrade", created_at=store.now(), sha256=_sha256(file))
        store.update_backup(row["id"], verified_at=store.now(), verify_status="ok", verify_detail=result["detail"][:500])
        _ship(row, file)
    _prune_pre_upgrade()
    return {"database": database.name, "files": files.name, "detail": checked["detail"],
            "bytes": database.stat().st_size + files.stat().st_size}


def _prune_pre_upgrade() -> None:
    keep = max(1, int(config.env("ELTMO_UPGRADE_BACKUP_KEEP", "5") or 5))
    mine = [f for f in files_on_disk() if "-preupgrade-" in f.name]
    for f in [f for f in mine if "-data-" not in f.name][keep:] + [f for f in mine if "-data-" in f.name][KEEP_FILE_ARCHIVES:]:
        f.unlink(missing_ok=True)


def create(started_by: str | None = None) -> dict[str, Any]:
    """Back up the app database (and the developers' working folders when asked), check the backup,
    copy it off the server when an upload command is set, and drop the oldest ones."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")[:-3]
    dialect = db.get().dialect
    try:
        file = _dump(stamp)
        os.chmod(file, 0o600)
        row = store.add_backup(file=file.name, kind=dialect, bytes=file.stat().st_size, status="success",
                               started_by=started_by, created_at=store.now(), sha256=_sha256(file))
        _check_and_ship(row, file)
        row = next(b for b in store.list_backups(5) if b["id"] == row["id"])
    except Exception as exc:  # noqa: BLE001
        row = store.add_backup(file="", kind=dialect, bytes=None, status="error", error=str(exc),
                               started_by=started_by, created_at=store.now())
    if _include_workspaces():
        try:
            _backup_workspaces(stamp, started_by)
        except Exception as exc:  # noqa: BLE001
            store.add_backup(file="", kind="files", bytes=None, status="error", error=str(exc),
                             started_by=started_by, created_at=store.now())
    prune()
    return row


def _backup_workspaces(stamp: str, started_by: str | None) -> None:
    skip = {"target", "dbt_packages", "logs", "node_modules", "__pycache__"}

    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(info.name).parts
        if any(p in skip for p in parts) or info.name.endswith((".duckdb", ".duckdb.wal")):
            return None
        return info

    file = backup_dir() / f"eltmo-files-{stamp}.tar.gz"
    src = config.workspaces_dir()
    with tarfile.open(file, "w:gz") as tar:
        tar.add(src, arcname="workspaces", filter=keep)
    os.chmod(file, 0o600)
    row = store.add_backup(file=file.name, kind="files", bytes=file.stat().st_size, status="success",
                           started_by=started_by, created_at=store.now(), sha256=_sha256(file))
    _check_and_ship(row, file)


def _check_and_ship(row: dict[str, Any], file: Path) -> None:
    """Verify a fresh backup and copy it off the server; the results are kept on its row."""
    result = verify(file)
    store.update_backup(row["id"], verified_at=store.now(), verify_status="ok" if result["ok"] else "failed",
                        verify_detail=result["detail"][:500])
    _ship(row, file)


def _ship(row: dict[str, Any], file: Path) -> None:
    command = config.env("ELTMO_BACKUP_UPLOAD_COMMAND")
    if command:
        try:
            args = [a.format(file=str(file), name=file.name) for a in shlex.split(command)]
            res = subprocess.run(args, capture_output=True, text=True, timeout=3600)
            ok = res.returncode == 0
            detail = "uploaded" if ok else (res.stderr or res.stdout or "upload failed").strip()[-300:]
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, str(exc)[:300]
        store.update_backup(row["id"], upload_status="ok" if ok else f"failed: {detail}",
                            uploaded_at=store.now() if ok else None)


REQUIRED_TABLES = {"users", "projects", "jobs", "runs", "settings", "audit_log", "api_tokens"}
COUNTED_TABLES = ("users", "projects", "jobs", "job_runs", "runs", "audit_log")


def verify(file: str | Path, scratch: bool = False) -> dict[str, Any]:
    """Check that a backup can be restored, without touching the live database.

    SQLite: unpack to a scratch file, run SQLite's integrity check, make sure the core tables are
    there, and count rows. PostgreSQL: read the archive; restore it into ELTMO_BACKUP_VERIFY_URL
    (a scratch database that must not be the live one) and count rows when that is set. With `scratch`
    and no such setting, a temporary database is created next to the live one for the check, where the
    database user may do that; the result says which of the two was done."""
    path = Path(file)
    if not path.exists():
        path = backup_dir() / str(file)
    started = time.monotonic()
    if not path.exists():
        return {"ok": False, "detail": f"No such backup: {file}", "counts": {}, "seconds": 0.0}
    try:
        if path.name.endswith(".sqlite3.gz"):
            with tempfile.TemporaryDirectory() as tmp:
                scratch = Path(tmp) / "check.sqlite3"
                with gzip.open(path, "rb") as fin, open(scratch, "wb") as fout:
                    shutil.copyfileobj(fin, fout)
                conn = sqlite3.connect(str(scratch))
                try:
                    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                    missing = REQUIRED_TABLES - tables
                    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                              for t in COUNTED_TABLES if t in tables}
                finally:
                    conn.close()
            if integrity != "ok":
                return _result(False, f"SQLite integrity check failed: {integrity}", counts, started)
            if missing:
                return _result(False, "Missing tables: " + ", ".join(sorted(missing)), counts, started)
            return _result(True, "Restored to a scratch file; integrity check passed", counts, started)
        if path.name.endswith(".pgdump"):
            if not shutil.which("pg_restore"):
                return _result(False, "pg_restore is not installed here, so the archive cannot be checked", {}, started)
            listing = subprocess.run(["pg_restore", "--list", str(path)], capture_output=True, text=True, timeout=600)
            if listing.returncode != 0:
                return _result(False, "Not a readable PostgreSQL archive: " + (listing.stderr or "").strip()[-300:],
                               {}, started)
            scratch_url = config.env("ELTMO_BACKUP_VERIFY_URL")
            if not scratch_url and scratch:
                tried = _restore_into_temporary(path, started)
                if tried:
                    return tried
            if not scratch_url:
                return _result(True, "Archive is readable (set ELTMO_BACKUP_VERIFY_URL to also test a restore)",
                               {}, started)
            if scratch_url == config.database_url():
                return _result(False, "ELTMO_BACKUP_VERIFY_URL is the live database; refusing to restore into it",
                               {}, started)
            errors = _pg_restore(path, scratch_url, clean=True)
            counts = _pg_counts(scratch_url)
            if "users" not in counts or "projects" not in counts:
                return _result(False, "Restore into the scratch database failed: " +
                               (errors[-300:] or "tables are missing"), counts, started)
            return _result(True, "Restored into the scratch database" + (" (with warnings)" if errors else ""),
                           counts, started)
        if path.name.endswith(".tar.gz"):
            with tarfile.open(path) as tar:
                names = tar.getnames()
            return _result(True, f"Archive is readable ({len(names)} entries)", {}, started)
        return _result(False, "Unknown backup format", {}, started)
    except Exception as exc:  # noqa: BLE001
        return _result(False, f"Could not check the backup: {exc}", {}, started)


def _pg_restore(path: Path, url: str, clean: bool) -> str:
    """Restore an archive; returns the errors that matter ("" when it worked). A pg_restore newer than
    the server sets options the server does not know, and reports that as an error; it is harmless."""
    args = ["--clean", "--if-exists"] if clean else []
    res = subprocess.run(["pg_restore", *args, "--no-owner", f"--dbname={url}", str(path)],
                         capture_output=True, text=True, timeout=3600, env={**os.environ, "LC_ALL": "C"})
    if res.returncode == 0:
        return ""
    errors = [line for line in (res.stderr or "").splitlines() if "error:" in line]
    real = [line for line in errors if "unrecognized configuration parameter" not in line]
    if errors and not real:
        return ""
    return "\n".join(real) or (res.stderr or "").strip() or "pg_restore failed"


def _restore_into_temporary(path: Path, started: float) -> dict[str, Any] | None:
    """Restore into a database made for this check and dropped after it. None when one cannot be made
    (the database user may not create databases)."""
    from urllib.parse import urlsplit, urlunsplit

    import psycopg2

    live = config.database_url() or ""
    parts = urlsplit(live)
    if not parts.scheme.startswith("postgres"):
        return None
    name = "eltmo_check_" + secrets.token_hex(6)
    try:
        admin = psycopg2.connect(live, connect_timeout=10)
        admin.autocommit = True
        try:
            admin.cursor().execute(f'CREATE DATABASE "{name}" TEMPLATE template0')
        except Exception:  # noqa: BLE001
            admin.close()
            return None
    except Exception:  # noqa: BLE001
        return None
    url = urlunsplit(parts._replace(path="/" + name))
    try:
        errors = _pg_restore(path, url, clean=False)
        counts = _pg_counts(url)
        if errors or "users" not in counts or "projects" not in counts:
            return _result(False, "Test restore failed: " + (errors[-300:] or "tables are missing"), counts, started)
        return _result(True, "Restored into a temporary database and read back", counts, started)
    finally:
        try:
            admin.cursor().execute(f'DROP DATABASE IF EXISTS "{name}"')
        finally:
            admin.close()


def _pg_counts(url: str) -> dict[str, int]:
    import psycopg2

    try:
        conn = psycopg2.connect(url, connect_timeout=10)
    except Exception:  # noqa: BLE001
        return {}
    try:
        with conn.cursor() as cur:
            out = {}
            for t in COUNTED_TABLES:
                try:
                    cur.execute(f"SELECT COUNT(*) FROM {t}")
                    out[t] = cur.fetchone()[0]
                except Exception:  # noqa: BLE001
                    conn.rollback()
            return out
    finally:
        conn.close()


def _result(ok: bool, detail: str, counts: dict[str, int], started: float) -> dict[str, Any]:
    return {"ok": ok, "detail": detail, "counts": counts, "seconds": round(time.monotonic() - started, 2)}


def prune() -> None:
    good = [b for b in store.list_backups(1000) if b["status"] == "success" and b.get("started_by") != "upgrade"]
    for b in store.list_backups(1000):
        if b.get("started_by") == "upgrade" and b["status"] == "success" and path_of(b) is None:
            store.delete_backup_row(b["id"])  # its file was pruned by _prune_pre_upgrade
    for kind_files in (False, True):
        mine = [b for b in good if (b["kind"] == "files") == kind_files]
        for b in mine[_keep():]:
            (backup_dir() / b["file"]).unlink(missing_ok=True)
            store.delete_backup_row(b["id"])
    for b in [b for b in store.list_backups(1000) if b["status"] == "error"][20:]:
        store.delete_backup_row(b["id"])


def status() -> dict[str, Any]:
    """Is the backup plan healthy? What the Runners page and the metrics show."""
    rows = store.list_backups(200)
    db_rows = [b for b in rows if b["kind"] != "files"]
    ok = next((b for b in db_rows if b["status"] == "success"), None)
    max_age = float(config.env("ELTMO_BACKUP_MAX_AGE_HOURS", "26") or 26)
    age = None
    if ok:
        age = round((datetime.now(timezone.utc) - datetime.fromisoformat(ok["created_at"])).total_seconds() / 3600, 1)
    warnings: list[str] = []
    if schedule() is None:
        warnings.append("Scheduled backups are off.")
    if not ok:
        warnings.append("There is no successful backup yet.")
    elif age is not None and age > max_age:
        warnings.append(f"The last good backup is {age:g} hours old (limit {max_age:g}).")
    if db_rows and db_rows[0]["status"] == "error":
        warnings.append("The latest backup failed: " + (db_rows[0].get("error") or "")[:160])
    if ok and ok.get("verify_status") == "failed":
        warnings.append("The latest backup did not pass its restore check: " + (ok.get("verify_detail") or ""))
    if config.env("ELTMO_BACKUP_UPLOAD_COMMAND"):
        if ok and (ok.get("upload_status") or "").startswith("failed"):
            warnings.append("The latest backup could not be copied off the server: " + ok["upload_status"][8:])
    else:
        warnings.append("Backups stay on this server's disk. Set ELTMO_BACKUP_UPLOAD_COMMAND to copy them elsewhere.")
    if not config.env("ELTMO_SECRET_KEY"):
        warnings.append("ELTMO_SECRET_KEY is not set, so the key for stored secrets is a file in the data folder "
                        "that backups do not hold. Set it, and keep a copy outside the server.")
    return {"last_success_at": ok["created_at"] if ok else None, "age_hours": age, "max_age_hours": max_age,
            "stale": bool(ok is None or (age is not None and age > max_age)),
            "last_verify": ok.get("verify_status") if ok else None,
            "last_verify_detail": ok.get("verify_detail") if ok else None,
            "last_upload": ok.get("upload_status") if ok else None,
            "upload_command": bool(config.env("ELTMO_BACKUP_UPLOAD_COMMAND")),
            "includes_workspaces": _include_workspaces(), "warnings": warnings,
            "healthy": not [w for w in warnings if not w.startswith(("Backups stay", "ELTMO_SECRET_KEY"))]}


def path_of(backup: dict[str, Any]) -> Path | None:
    if not backup.get("file") or "/" in backup["file"] or backup["file"].startswith("."):
        return None
    path = backup_dir() / backup["file"]
    return path if path.exists() else None


def schedule() -> str | None:
    value = config.env("ELTMO_BACKUP_SCHEDULE", "0 3 * * *") or ""
    return None if value.lower() in ("off", "false", "0", "no", "") else value


def next_due() -> str | None:
    cron = schedule()
    if not cron or not croniter.is_valid(cron):
        return None
    last = next((b for b in store.list_backups(50) if b["started_by"] == "schedule"), None)
    base = datetime.fromisoformat(last["created_at"]) if last else datetime.now(timezone.utc)
    if not last:
        stored = store.get_setting("backup_schedule_from")
        if not stored:
            store.set_setting("backup_schedule_from", base.isoformat(timespec="seconds"))
        else:
            base = datetime.fromisoformat(stored)
    return croniter(cron, base).get_next(datetime).isoformat(timespec="seconds")


def maybe_scheduled() -> None:
    """Called by the leader replica: take the scheduled backup when it is due."""
    due = next_due()
    if due and due <= store.now():
        create("schedule")


def files_on_disk() -> list[Path]:
    """Backup files in the backup folder, newest first, under the app's old and new name."""
    return sorted((f for name in ("eltmo", "datakiln") for f in backup_dir().glob(f"{name}-*") if f.is_file()),
                  key=lambda f: f.name.partition("-")[2], reverse=True)


def restore(file: str) -> None:
    """Restore a backup into the configured app database. Stop every app replica first.
    "latest" picks the newest database backup in the backup folder."""
    if file == "latest":
        newest = next((f for f in files_on_disk() if _is_database(f)), None)
        if not newest:
            sys.exit(f"There are no backups in {backup_dir()}")
        file = str(newest)
    path = Path(file)
    if not path.exists():
        path = backup_dir() / file
    if not path.exists():
        sys.exit(f"No such backup: {file}")
    if not path.name.endswith(".tar.gz"):
        check = verify(path)
        if not check["ok"]:
            sys.exit(f"Not restoring: {path.name} did not pass its check ({check['detail']})")
        print(f"Checked {path.name}: {check['detail']}")
    if path.name.startswith("eltmo-data-"):
        _restore_data(path)
    elif path.name.endswith(".tar.gz"):
        dest = config.workspaces_dir()
        if any(dest.iterdir()):
            keep = dest.with_name(dest.name + ".before-restore")
            shutil.rmtree(keep, ignore_errors=True)
            dest.rename(keep)
            dest.mkdir()
            print(f"Kept the current workspaces folder as {keep}")
        with tarfile.open(path) as tar:
            tar.extractall(dest.parent, filter="data")
        print(f"Restored the working folders from {path.name}")
    elif path.name.endswith(".sqlite3.gz"):
        target = config.db_path()
        if target.exists():
            keep = target.with_name(target.name + ".before-restore")
            shutil.copy2(target, keep)
            print(f"Kept the current database as {keep}")
        tmp = target.with_name(target.name + ".restoring")
        with gzip.open(path, "rb") as fin, open(tmp, "wb") as fout:
            shutil.copyfileobj(fin, fout)
        for suffix in ("-wal", "-shm"):
            Path(str(target) + suffix).unlink(missing_ok=True)
        os.replace(tmp, target)
        print(f"Restored {path.name} into {target}")
    elif path.name.endswith(".pgdump"):
        if not shutil.which("pg_restore"):
            sys.exit("pg_restore is not installed here; install the PostgreSQL client tools")
        errors = _pg_restore(path, config.database_url() or "", clean=True)
        if errors:
            sys.exit(f"pg_restore reported errors:\n{errors}")
        print(f"Restored {path.name}")
    else:
        sys.exit("Unknown backup format")


def _is_database(file: Path) -> bool:
    return file.name.endswith((".sqlite3.gz", ".pgdump"))


def _restore_data(path: Path) -> None:
    """Put every file of an upgrade backup back. What is there now is moved aside, not deleted."""
    root = config.data_dir()
    aside = root / f"replaced.before-restore-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    current = _data_entries()
    aside.mkdir()
    for entry in current:
        entry.rename(aside / entry.name)
    with tarfile.open(path) as tar:
        tar.extractall(root, filter="tar")  # its own archive: links inside checkouts and virtual folders are kept
    print(f"Restored the data folder from {path.name}; what was there is in {aside}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.backup", description="Back up or restore the Eltmo app database.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("create", help="take a backup now")
    sub.add_parser("list", help="list backups")
    r = sub.add_parser("restore", help="restore a backup (stop the app first)")
    r.add_argument("file", help="a backup file, or 'latest'")
    v = sub.add_parser("verify", help="check that a backup can be restored (default: the newest one)")
    v.add_argument("file", nargs="?")
    sub.add_parser("status", help="show whether the backup plan is healthy")
    args = parser.parse_args(argv)
    if args.cmd in ("create", "status"):
        store.init()  # list, verify and restore must work even when the database is the problem
    if args.cmd == "create":
        row = create("cli")
        if row["status"] != "success":
            sys.exit(row["error"])
        print(backup_dir() / row["file"])
    elif args.cmd == "list":
        # the files on disk are the truth when the database itself is what was lost
        for f in files_on_disk():
            print(datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"), f.name,
                  f.stat().st_size)
    elif args.cmd == "verify":
        name = args.file or next((f.name for f in files_on_disk() if _is_database(f)), None)
        if not name:
            sys.exit("There are no backups to check")
        result = verify(name)
        print(("OK   " if result["ok"] else "FAIL ") + f"{name}: {result['detail']} ({result['seconds']}s)")
        for table, n in result["counts"].items():
            print(f"       {table}: {n}")
        sys.exit(0 if result["ok"] else 1)
    elif args.cmd == "status":
        info = status()
        print(json.dumps(info, indent=2))
        sys.exit(0 if info["healthy"] else 1)
    else:
        restore(args.file)


if __name__ == "__main__":
    main()
