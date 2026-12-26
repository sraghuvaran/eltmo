"""DuckDB and MotherDuck (dbt-duckdb)."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .. import publicdemo
from .base import Adapter, Field, WarehouseError, missing_driver

_harden_lock = threading.Lock()


class DuckDBAdapter(Adapter):
    def __init__(self) -> None:
        super().__init__(
            type="duckdb", label="DuckDB", dialect="duckdb", param_style="qmark", driver_package="duckdb",
            fields=[
                Field("path", required=True, default="dev.duckdb",
                      help="Relative paths are resolved from the project folder. Use md:<db> for MotherDuck."),
                Field("schema", default="main"),
                Field("threads", "number", default=4),
                Field("motherduck_token", "password", secret=True, label="MotherDuck token",
                      help="Only for md: paths."),
            ],
        )

    def connect(self, out: dict[str, Any], project_path: Path) -> Any:
        try:
            import duckdb
        except ImportError as exc:
            raise missing_driver(self, exc) from exc
        path = str(out.get("path", ":memory:"))
        remote = path.startswith("md:")
        if path != ":memory:" and not remote and not Path(path).is_absolute():
            path = str(project_path / path)
        if out.get("_create") and path != ":memory:" and not remote:  # Test connection makes the empty file
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        elif path != ":memory:" and not remote and not Path(path).exists():
            raise WarehouseError(f"DuckDB file {path} does not exist yet; run the project first")
        config = {"motherduck_token": out["motherduck_token"]} if remote and out.get("motherduck_token") else {}
        if publicdemo.enabled():
            config.update(publicdemo.DUCKDB)
        conn = duckdb.connect(path, read_only=not out.get("_writable"), config=config)
        for item in out.get("attach") or []:  # dbt-duckdb's attach: other databases, e.g. production's
            if not isinstance(item, dict) or not item.get("path"):
                continue
            target = str(item["path"])
            if not target.startswith(("md:", "s3:", "http")) and not Path(target).is_absolute():
                target = str(project_path / target)
            alias = str(item.get("alias") or Path(target).stem).replace('"', "")
            if conn.execute("select 1 from duckdb_databases() where lower(database_name) = lower(?)", [alias]).fetchone():
                continue  # another query has the file open: connections to one file share what is attached
            opts = " (READ_ONLY)" if item.get("read_only") else ""
            try:
                conn.execute(f"ATTACH '{target.replace(chr(39), chr(39) * 2)}' AS \"{alias}\"{opts}")
            except Exception as exc:  # noqa: BLE001
                if "already" not in str(exc).lower():
                    conn.close()
                    raise WarehouseError(f"Could not attach {target}: {exc}") from exc
        return conn

    def harden(self, conn: Any, timeout: int) -> None:
        """Used for the SQL page and profiling, where people type queries: no reading or writing of the
        server's own files (read_csv('/etc/passwd'), read_text('/proc/self/environ'), COPY ... TO), and
        no changing these settings back. Databases attached at connect time keep working."""
        with _harden_lock:
            self._harden(conn)

    def _harden(self, conn: Any) -> None:
        try:
            paths = [str(r[0] or "") for r in conn.execute("select path from duckdb_databases()").fetchall()]
            remote = any(p.startswith("md:") for p in paths)
            # Connections to one file in this process share its settings. When another query already closed and locked
            # them there is nothing left to do (and changing them again is an error).
            locked, external, closed = conn.execute(
                "select current_setting('lock_configuration')::varchar, current_setting('enable_external_access')::varchar, "
                "current_setting('disabled_filesystems')::varchar").fetchone()
            if locked == "true" and (external == "false" or (remote and "LocalFileSystem" in (closed or ""))):
                return
            if remote:  # MotherDuck needs its network access; only the local disk is closed
                conn.execute("SET disabled_filesystems = 'LocalFileSystem'")
            else:
                conn.execute("SET enable_external_access = false")
            conn.execute("SET lock_configuration = true")
        except Exception as exc:  # noqa: BLE001
            raise WarehouseError(f"Could not lock down the DuckDB connection: {exc}") from exc
