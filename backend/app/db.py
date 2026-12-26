"""A thin database layer so the app can store its own data in SQLite or PostgreSQL.

SQLite (the default) suits one person or a small team on one server. For a shared
deployment set ELTMO_DATABASE_URL=postgresql://user:pass@host:5432/dbname.

Queries are written once with `?` placeholders and portable SQL; this module
translates them for PostgreSQL.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

from . import config

try:  # optional at import time so SQLite-only installs still work
    import psycopg2
    import psycopg2.extras
    import psycopg2.pool
except ImportError:  # pragma: no cover
    psycopg2 = None  # type: ignore[assignment]

IntegrityError: tuple[type[Exception], ...] = (sqlite3.IntegrityError,) + (
    (psycopg2.IntegrityError,) if psycopg2 else ()
)

_QMARK = re.compile(r"\?")


class Conn:
    """One connection, used inside a transaction."""

    def __init__(self, raw: Any, dialect: str) -> None:
        self.raw = raw
        self.dialect = dialect

    def _sql(self, sql: str) -> str:
        if self.dialect == "postgres":
            return _QMARK.sub("%s", sql.replace("%", "%%"))
        return sql

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        if self.dialect == "postgres":
            cur = self.raw.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cur.execute(self._sql(sql), tuple(params))
            return cur
        return self.raw.execute(sql, tuple(params))

    def executemany(self, sql: str, rows: list[Sequence[Any]]) -> None:
        if not rows:
            return
        if self.dialect == "postgres":
            with self.raw.cursor() as cur:
                psycopg2.extras.execute_batch(cur, self._sql(sql), rows, page_size=500)
        else:
            self.raw.executemany(sql, rows)

    def insert(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run an INSERT into a table with an `id` primary key and return the new id."""
        if self.dialect == "postgres":
            cur = self.execute(sql + " RETURNING id", params)
            return int(cur.fetchone()["id"])
        return int(self.raw.execute(sql, tuple(params)).lastrowid)

    def columns(self, table: str) -> set[str]:
        if self.dialect == "postgres":
            cur = self.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = ? "
                "AND table_schema = current_schema()", (table,))
            return {r["column_name"] for r in cur.fetchall()}
        return {r[1] for r in self.raw.execute(f"PRAGMA table_info({table})").fetchall()}

    def add_column(self, table: str, column: str, ddl: str) -> None:
        if column not in self.columns(table):
            self.raw.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}") if self.dialect == "sqlite" \
                else self.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {ddl}")

    def script(self, sql: str) -> None:
        if self.dialect == "postgres":
            sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
            with self.raw.cursor() as cur:
                cur.execute(sql)
        else:
            self.raw.executescript(sql)


_KEEP = 10  # connections kept open while idle; more are opened under load and closed after
_CHECK_AFTER = 30.0  # seconds idle after which a kept connection is tried before it is used


class _Pool(psycopg2.pool.ThreadedConnectionPool if psycopg2 else object):  # type: ignore[misc]
    """Keeps up to `_KEEP` connections open between requests. psycopg2's own pool closes all but `minconn`, so with
    a minimum of 1 every query that ran beside another one paid for a new connection, and a page asks for many at
    once. Opening the minimum up front is not wanted either: runners and tests need one or two."""

    def __init__(self, maxconn: int, url: str) -> None:
        super().__init__(1, maxconn, url)
        self.minconn = min(_KEEP, maxconn)
        self._used_at: dict[int, float] = {}

    def getconn(self, key: Any = None) -> Any:
        give_up = time.monotonic() + 10
        while True:
            try:
                conn = super().getconn(key)
            except psycopg2.pool.PoolError:  # all in use: a query takes milliseconds, so wait for one
                if self.closed or time.monotonic() > give_up:
                    raise
                time.sleep(0.01)
                continue
            used = self._used_at.pop(id(conn), None)
            if used is None or time.monotonic() - used < _CHECK_AFTER:
                return conn
            try:  # the server may have been restarted, or a firewall may have dropped it
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                conn.rollback()
                return conn
            except psycopg2.Error:
                super().putconn(conn, close=True)

    def putconn(self, conn: Any, key: Any = None, close: bool = False) -> None:
        self._used_at[id(conn)] = time.monotonic()
        super().putconn(conn, key, close)
        if conn.closed:
            self._used_at.pop(id(conn), None)


class Database:
    def __init__(self, url: str) -> None:
        self.url = url
        self.dialect = "postgres" if url.startswith(("postgres://", "postgresql://")) else "sqlite"
        self._lock = threading.Lock()
        self._pool = None
        if self.dialect == "postgres":
            if psycopg2 is None:
                raise RuntimeError("psycopg2 is required for a PostgreSQL app database")
            self._pool = _Pool(20, url)

    @contextmanager
    def connect(self) -> Iterator[Conn]:
        if self._pool is not None:
            raw = self._pool.getconn()
            try:
                yield Conn(raw, "postgres")
                raw.commit()
            except BaseException:
                raw.rollback()
                raise
            finally:
                self._pool.putconn(raw)
            return
        raw = sqlite3.connect(self.url, timeout=30)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA foreign_keys = ON")
        try:
            with self._lock:
                yield Conn(raw, "sqlite")
                raw.commit()
        finally:
            raw.close()


_db: Database | None = None
_db_key: str | None = None
_init_lock = threading.Lock()


def get() -> Database:
    """The app database, chosen from ELTMO_DATABASE_URL or the SQLite file in the data folder."""
    global _db, _db_key
    url = config.database_url() or str(config.db_path())
    with _init_lock:
        if _db is None or _db_key != url:
            _db, _db_key = Database(url), url
    return _db
