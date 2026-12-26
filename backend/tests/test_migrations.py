"""Numbered migrations: how a database is found, backed up, upgraded, and refused when it is too new.
Also the rule that keeps rolling back safe: no migration may drop, rename or retype anything."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from app import backup, config, db, migrations, store, version
from app.migrations import Migration


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_BACKUP_UPLOAD_COMMAND", "")
    db._db = None
    db._db_key = None
    yield tmp_path
    db._db = None
    db._db_key = None


def _schema_rows():
    return migrations.applied()


def test_new_database_is_migrated_without_a_backup(fresh):
    store.init()
    assert [r["number"] for r in _schema_rows()] == [m.number for m in migrations.MIGRATIONS]
    assert not [f for f in backup.files_on_disk() if "-preupgrade-" in f.name]
    store.init()  # again: nothing pending, nothing happens
    assert migrations.state()["pending"] == []


def test_database_from_before_versioning_is_backed_up_then_recorded(fresh):
    store.init()
    with db.get().connect() as conn:  # make it look like a 0.2.x database: tables, data, no schema_version
        conn.execute("INSERT INTO projects (name, path, created_at) VALUES ('keep me', '/x', 'now')")
        conn.execute("DROP TABLE schema_version")
    store.init()
    files = [f for f in backup.files_on_disk() if "-preupgrade-" in f.name]
    assert len(files) == 1 and "-preupgrade-s0-to-s%d" % migrations.latest() in files[0].name
    assert backup.verify(files[0])["ok"]
    assert [p["name"] for p in store.list_projects()] == ["keep me"]
    assert migrations.state()["current"] == migrations.latest()


def test_no_backup_no_upgrade(fresh, monkeypatch):
    store.init()
    with db.get().connect() as conn:
        conn.execute("DROP TABLE schema_version")

    def boom(*a):
        raise RuntimeError("disk full")

    monkeypatch.setattr(backup, "pre_upgrade", boom)
    with pytest.raises(migrations.UpgradeBlocked, match="disk full"):
        store.init()
    assert migrations.applied() == []  # nothing was changed


def test_upgrade_backup_can_be_switched_off(fresh, monkeypatch):
    store.init()
    with db.get().connect() as conn:
        conn.execute("DROP TABLE schema_version")
    monkeypatch.setenv("ELTMO_UPGRADE_BACKUP", "off")
    store.init()
    assert not [f for f in backup.files_on_disk() if "-preupgrade-" in f.name]


def _record(number: int, compatible: bool) -> None:
    with db.get().connect() as conn:
        conn.execute("INSERT INTO schema_version (number, name, applied_at, app_version, compatible) "
                     "VALUES (?, 'from the future', 'now', '9.9.9', ?)", (number, 1 if compatible else 0))


def test_refuses_a_database_a_newer_version_changed_incompatibly(fresh):
    store.init()
    _record(migrations.latest() + 1, compatible=False)
    with pytest.raises(migrations.UpgradeBlocked, match="newer Eltmo|9.9.9"):
        store.init()


def test_starts_on_a_database_with_only_additive_newer_migrations(fresh):
    store.init()
    _record(migrations.latest() + 1, compatible=True)
    store.init()  # an older app keeps working: rolling back the image is safe


def test_runners_wait_for_the_app_instead_of_migrating(fresh, monkeypatch):
    monkeypatch.setattr(migrations.time, "sleep", lambda s: (_ for _ in ()).throw(RuntimeError("waited")))
    with pytest.raises(RuntimeError, match="waited"):
        migrations.wait_until_ready(timeout=60)  # empty database: pending, so it waits (sleep was called)
    store.init()
    migrations.wait_until_ready(timeout=1)  # now ready: returns


# ---- the rollback rule: migrations only add -----------------------------------------------------

def _snapshot(conn: sqlite3.Connection) -> dict[str, dict[str, tuple]]:
    out: dict[str, dict[str, tuple]] = {}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"):
        out[name] = {r[1]: (r[2].upper(), bool(r[3]), r[4], bool(r[5]))
                     for r in conn.execute(f"PRAGMA table_info({name})")}
    return out


def breakage(before: dict, after: dict) -> list[str]:
    """What a change did that an older app could not live with."""
    problems = []
    for table, cols in before.items():
        if table not in after:
            problems.append(f"drops or renames table {table}")
            continue
        for col, (typ, _notnull, _default, _pk) in cols.items():
            if col not in after[table]:
                problems.append(f"drops or renames column {table}.{col}")
            elif after[table][col][0] != typ:
                problems.append(f"changes the type of {table}.{col} from {typ} to {after[table][col][0]}")
    for table, cols in after.items():
        for col, (_typ, notnull, default, pk) in cols.items():
            new = table not in before or col not in before[table]
            if new and table in before and notnull and default is None and not pk:
                problems.append(f"adds required column {table}.{col} without a default (old inserts would fail)")
    return problems


def _apply(migs: list[Migration]) -> tuple[dict, dict]:
    raw = sqlite3.connect(":memory:")
    conn = db.Conn(raw, "sqlite")
    before: dict = {}
    for m in migs[:-1]:
        m.run(conn)
    before = _snapshot(raw)
    migs[-1].run(conn)
    return before, _snapshot(raw)


def test_every_compatible_migration_only_adds():
    for i, m in enumerate(migrations.MIGRATIONS):
        if i == 0 or not m.compatible:
            continue  # the baseline creates everything; incompatible ones are declared and flagged breaking
        before, after = _apply(migrations.MIGRATIONS[: i + 1])
        assert not breakage(before, after), f"migration {m.number} ({m.name}) is not additive: {breakage(before, after)}. " \
                                            "Declare compatible=False and flag the release 'breaking', or make it additive."


def test_numbers_are_consecutive_and_unique():
    assert [m.number for m in migrations.MIGRATIONS] == list(range(1, len(migrations.MIGRATIONS) + 1))


def test_the_checker_catches_drops_renames_and_required_columns():
    def sql(stmts: str):
        return lambda conn: conn.raw.executescript(stmts)

    base = Migration(1, "base", sql("CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT, b INTEGER);"))
    for bad, text in [("DROP TABLE t;", "drops"), ("ALTER TABLE t DROP COLUMN a;", "drops"),
                      ("ALTER TABLE t RENAME COLUMN a TO c;", "drops"),
                      ("ALTER TABLE t RENAME TO u;", "drops")]:
        before, after = _apply([base, Migration(2, "bad", sql(bad))])
        assert any(text in p for p in breakage(before, after)), bad
    before, after = _apply([base, Migration(2, "bad", sql("ALTER TABLE t ADD COLUMN c TEXT NOT NULL DEFAULT 'x';"))])
    assert breakage(before, after) == []
    before, after = _apply([base, Migration(2, "ok", sql("CREATE TABLE n (id INTEGER); ALTER TABLE t ADD COLUMN c TEXT;"))])
    assert breakage(before, after) == []


# ---- the baseline is frozen ---------------------------------------------------------------------



def test_baseline_is_frozen():
    """Databases already at schema 1 never re-run it, so a table or column added to it would be missing
    there. New database changes are numbered migrations in migrations.py."""
    digest = hashlib.sha256((store._SCHEMA + "\n--\n" + store._INDEXES + "\n--\n" + repr(store._MIGRATIONS)).encode()).hexdigest()
    assert digest == (Path(__file__).parent / "baseline.sha256").read_text().strip(), (
        "store._SCHEMA, store._INDEXES or store._MIGRATIONS changed. Do not edit them: add a numbered Migration "
        "to app/migrations.py (see its docstring).")
