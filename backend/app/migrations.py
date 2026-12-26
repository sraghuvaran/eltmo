"""Numbered, ordered changes to the app database, and the rules for applying them safely.

How an upgrade works
  * Every change to the database is a numbered `Migration` below. Applied ones are recorded in the
    `schema_version` table (number, name, when, by which app version).
  * At startup the app looks at what is pending. If the database is not new, it first takes a
    verified backup (backup.pre_upgrade); if that fails, it does not touch the database and does
    not start. `ELTMO_UPGRADE_BACKUP=off` skips the backup (do not, unless your database
    service takes snapshots for you).
  * Several replicas starting together are safe: on PostgreSQL one holds an advisory lock while it
    migrates, the rest wait and then find nothing pending.
  * An app refuses to start on a database that a *newer* app has changed in a way it cannot work
    with. Migrations marked `compatible=True` only add things (tables, nullable or defaulted
    columns, indexes), so an older app still works on them, which is what makes rolling back an
    image safe. A migration that drops, renames or tightens something must say `compatible=False`;
    older apps then refuse to start on it, and rolling back means restoring the pre-upgrade backup.
    tests/test_migrations.py enforces this.

Adding a migration: append to MIGRATIONS with the next number. Never edit or remove one that has
shipped. Do not add to store._MIGRATIONS (the old add-a-column list, now frozen); use a migration.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

from . import config, db, version

log = logging.getLogger("eltmo.migrations")

_LOCK_KEY = 7_281_906_001  # PostgreSQL advisory lock id for "migrating the Eltmo schema"


class UpgradeBlocked(RuntimeError):
    """The app must not start (or migrate) against this database. The message says what to do."""


@dataclass(frozen=True)
class Migration:
    number: int
    name: str
    run: Callable[[db.Conn], None]
    compatible: bool = True  # an older app keeps working on the result (only additions)
    since: str = ""          # first app version that carries it


def _baseline(conn: db.Conn) -> None:
    from . import store

    store.apply_baseline(conn)


def _report_tables(conn: db.Conn) -> None:
    """Who sees a report, set by an admin for one environment at once, and everyone's favourite reports."""
    conn.script("""
        CREATE TABLE IF NOT EXISTS report_access (
            project_id INTEGER NOT NULL,
            environment_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            path TEXT NOT NULL,
            inherit INTEGER NOT NULL DEFAULT 0,
            viewers TEXT NOT NULL,
            updated_by TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (environment_id, kind, path)
        );
        CREATE TABLE IF NOT EXISTS report_stars (
            project_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            slug TEXT NOT NULL,
            PRIMARY KEY (project_id, user_id, slug)
        );
    """)


def _ai_usage(conn: db.Conn) -> None:
    """What the AI features used: who, which feature, which model, how many tokens. Never the text."""
    conn.script("""
        CREATE TABLE IF NOT EXISTS ai_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL,
            project_id INTEGER,
            username TEXT,
            feature TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            own INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_ai_usage_at ON ai_usage (at);
    """)


def _term_relations(conn: db.Conn) -> None:
    """How glossary terms belong together: [{"id": other term, "kind": part_of | calculated_from | replaced_by | related}]."""
    if "related" not in _columns(conn, "glossary_terms"):
        conn.execute("ALTER TABLE glossary_terms ADD COLUMN related TEXT NOT NULL DEFAULT '[]'")


def _governance_marks(conn: db.Conn) -> None:
    """Decisions on governance items ("not sensitive", "still right") and one count a day, for the progress."""
    conn.script("""
        CREATE TABLE IF NOT EXISTS governance_marks (
            project_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            key TEXT NOT NULL,
            at TEXT NOT NULL,
            by_user TEXT,
            PRIMARY KEY (project_id, kind, key)
        );
        CREATE TABLE IF NOT EXISTS governance_progress (
            project_id INTEGER NOT NULL,
            environment TEXT NOT NULL,
            day TEXT NOT NULL,
            counts TEXT NOT NULL,
            PRIMARY KEY (project_id, environment, day)
        );
    """)


def _sprints_and_rollbacks(conn: db.Conn) -> None:
    """Release notes a team writes for a period (a sprint), and the pull requests that undo a release."""
    conn.script("""
        CREATE TABLE IF NOT EXISTS sprint_releases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            environment_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            data TEXT NOT NULL DEFAULT '{}',
            edited INTEGER NOT NULL DEFAULT 0,
            edited_by TEXT,
            created_by TEXT,
            created_at TEXT NOT NULL,
            shared_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_sprint_releases_project ON sprint_releases (project_id, starts_on);
        CREATE TABLE IF NOT EXISTS rollbacks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            environment_id INTEGER NOT NULL,
            release_id INTEGER NOT NULL,
            scope TEXT NOT NULL,
            from_sha TEXT NOT NULL,
            to_sha TEXT NOT NULL,
            data TEXT NOT NULL DEFAULT '{}',
            opened_by TEXT,
            opened_at TEXT NOT NULL,
            done_at TEXT,
            done_sha TEXT,
            allowed INTEGER NOT NULL DEFAULT 0,
            returned_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_rollbacks_env ON rollbacks (environment_id, id);
    """)


def _columns(conn: db.Conn, table: str) -> set[str]:
    if conn.dialect == "postgres":
        cur = conn.execute("SELECT column_name FROM information_schema.columns "
                           "WHERE table_schema = current_schema() AND table_name = ?", (table,))
        return {r["column_name"] for r in cur.fetchall()}
    return {r[1] for r in conn.raw.execute(f"PRAGMA table_info({table})").fetchall()}


MIGRATIONS: list[Migration] = [
    Migration(1, "baseline: every table, column and index up to 0.3.0", _baseline, True, "0.3.0"),
    Migration(2, "reports: access set by admins, favourites", _report_tables, True, "0.4.0"),
    Migration(3, "AI: tokens used per person and feature", _ai_usage, True, "0.5.0"),
    Migration(4, "glossary: how terms belong together", _term_relations, True, "0.5.0"),
    Migration(5, "governance: decisions, reviews and daily progress", _governance_marks, True, "0.5.0"),
    Migration(6, "releases: one for a sprint, and rolling one back", _sprints_and_rollbacks, True, "0.5.0"),
]


def latest() -> int:
    return MIGRATIONS[-1].number


def _tables(conn: db.Conn) -> set[str]:
    if conn.dialect == "postgres":
        cur = conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")
        return {r["table_name"] for r in cur.fetchall()}
    return {r[0] for r in conn.raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}


def _ensure_table(conn: db.Conn) -> None:
    conn.script("CREATE TABLE IF NOT EXISTS schema_version ("
                "number INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL, "
                "app_version TEXT, compatible INTEGER NOT NULL DEFAULT 1);")


def applied(conn: db.Conn | None = None) -> list[dict[str, Any]]:
    def read(c: db.Conn) -> list[dict[str, Any]]:
        if "schema_version" not in _tables(c):
            return []
        return [dict(r) for r in c.execute("SELECT * FROM schema_version ORDER BY number").fetchall()]

    if conn is not None:
        return read(conn)
    with db.get().connect() as c:
        return read(c)


def state() -> dict[str, Any]:
    """Where the database stands against this code: how it was found, and what is pending."""
    with db.get().connect() as conn:
        tables = _tables(conn)
        rows = applied(conn)
    have = {r["number"] for r in rows}
    return {"existing": bool(tables & {"projects", "users", "settings"}), "applied": rows,
            "current": max(have) if have else 0, "latest": latest(),
            "pending": [m for m in MIGRATIONS if m.number not in have]}


def _too_new(rows: list[dict[str, Any]]) -> str | None:
    """Refuse only when a migration this code has never heard of is not backward compatible."""
    unknown = [r for r in rows if r["number"] > latest()]
    if not unknown:
        return None
    blocking = [r for r in unknown if not r["compatible"]]
    if blocking:
        r = blocking[0]
        return (f"This database is at schema {max(x['number'] for x in unknown)} (changed by Eltmo "
                f"{r['app_version'] or 'a newer version'}, migration {r['number']}: {r['name']}), but this "
                f"is Eltmo {version.VERSION}, which knows schema {latest()} and cannot work with that change. "
                "Start the newer Eltmo again, or to go back to this version restore the backup taken "
                "before that upgrade (see docs/install.md, 'Upgrading and rolling back').")
    return None


def run(*, backup: bool = True) -> dict[str, Any]:
    """Bring the database up to date. Returns what happened. Raises UpgradeBlocked when it must not go on."""
    st = state()
    refuse = _too_new(st["applied"])
    if refuse:
        raise UpgradeBlocked(refuse)
    if st["current"] > latest():
        log.warning("The database was upgraded by a newer Eltmo (schema %s, this build knows %s); its "
                    "changes are additive, so this version keeps working.", st["current"], latest())
    pending = st["pending"]
    result: dict[str, Any] = {"from": st["current"], "to": max(st["current"], latest()), "applied": [],
                              "backup": None}
    if not pending:
        return result
    skip = (config.env("ELTMO_UPGRADE_BACKUP", "on") or "").lower() in ("off", "false", "0", "no", "skip")
    if backup and st["existing"] and not skip:
        from . import backup as backup_mod

        try:
            result["backup"] = backup_mod.pre_upgrade(st["current"], latest())
        except Exception as exc:  # noqa: BLE001
            raise UpgradeBlocked(
                f"Eltmo {version.VERSION} needs to change the database (schema {st['current']} to {latest()}) "
                f"and could not take the backup it requires first: {exc}. Nothing was changed. Fix the backup "
                "(for PostgreSQL the server needs pg_dump) or take your own and set ELTMO_UPGRADE_BACKUP=off.") from exc
    with db.get().connect() as conn:
        if conn.dialect == "postgres":
            conn.execute("SELECT pg_advisory_xact_lock(?)", (_LOCK_KEY,))
        _ensure_table(conn)
        have = {r["number"] for r in applied(conn)}  # re-read: another replica may have just done it
        for m in MIGRATIONS:
            if m.number in have:
                continue
            log.info("applying migration %s: %s", m.number, m.name)
            m.run(conn)
            conn.execute("INSERT INTO schema_version (number, name, applied_at, app_version, compatible) "
                         "VALUES (?, ?, ?, ?, ?)",
                         (m.number, m.name, time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
                          version.VERSION, 1 if m.compatible else 0))
            result["applied"].append(m.number)
    return result


def wait_until_ready(timeout: float = 600.0) -> None:
    """For runners and other processes that must not migrate: wait for the web app to have done it."""
    deadline = time.monotonic() + timeout
    warned = False
    while True:
        st = state()
        refuse = _too_new(st["applied"])
        if refuse:
            raise UpgradeBlocked(refuse)
        if not st["pending"]:
            return
        if time.monotonic() > deadline:
            raise UpgradeBlocked("The database has not been upgraded yet. Start (or upgrade) the Eltmo web app "
                                 "first: it migrates the database; runners wait for it.")
        if not warned:
            log.warning("Waiting for the Eltmo web app to upgrade the database (schema %s, this build needs %s)...",
                        st["current"], latest())
            warned = True
        time.sleep(5)


def main(argv: list[str] | None = None) -> None:
    """python -m app.migrations status|run"""
    import argparse
    import sys

    p = argparse.ArgumentParser(prog="python -m app.migrations")
    p.add_argument("cmd", choices=["status", "run"])
    args = p.parse_args(argv)
    if args.cmd == "status":
        st = state()
        print(f"Eltmo {version.VERSION}; database schema {st['current']} (this build knows {st['latest']}); "
              f"{len(st['pending'])} pending")
        for r in st["applied"]:
            print(f"  {r['number']:>3}  {r['name']}  ({r['app_version'] or '?'}, {r['applied_at']})")
        sys.exit(0)
    try:
        out = run()
    except UpgradeBlocked as exc:
        sys.exit(str(exc))
    print(f"schema {out['from']} -> {out['to']}; applied {out['applied'] or 'nothing'}"
          + (f"; backup {out['backup']}" if out["backup"] else ""))


if __name__ == "__main__":
    main()
