"""Runs one visitor's query for the public demo, as a program of its own: ``python -I demoquery.py``.

It reads {path, sql, rows, seconds, memory, settings, most} from standard input and answers {columns, rows} or {error}.
A query that takes too much time or memory ends with this process, not with the server, and this process has no
environment variables, no session data and no way to write a file. publicdemo.run_apart starts it."""
import json
import os
import resource
import runpy
import sys
import threading
import time
from pathlib import Path


def watch(most: int) -> None:
    """End this process once it holds more than `most` bytes: DuckDB's own limit leaves out the values it hands over.
    (RLIMIT_AS counts what DuckDB only reserves, so ordinary queries would fail.)"""
    page = resource.getpagesize()
    while int(Path("/proc/self/statm").read_text().split()[1]) * page < most:
        time.sleep(0.02)
    os._exit(1)


def main() -> dict:
    ask = json.load(sys.stdin)
    try:  # where memory runs out all the same, the system ends this process and not the server
        Path("/proc/self/oom_score_adj").write_text("1000")
    except OSError:
        pass
    threading.Thread(target=watch, args=(ask["memory"],), daemon=True).start()
    resource.setrlimit(resource.RLIMIT_CPU, (ask["seconds"] * 2 + 2,) * 2)  # two threads
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    import duckdb

    jsonable = runpy.run_path(str(Path(__file__).with_name("jsonvalues.py")))["jsonable"]
    try:
        conn = duckdb.connect(ask["path"], read_only=True, config=ask["settings"])
        conn.execute("SET enable_external_access = false")
        conn.execute("SET lock_configuration = true")
        conn.execute(ask["sql"])
        columns = [d[0] for d in conn.description or []]
        rows, size = [], 0
        while len(rows) < ask["rows"] and (row := conn.fetchone()) is not None:
            rows.append([jsonable(v) for v in row])
            size += len(json.dumps(rows[-1]))
            if size > ask["most"]:
                return {"error": "The answer is too large for the demo. Ask for fewer rows or shorter values"}
        return {"columns": columns, "rows": rows}
    except Exception as exc:  # noqa: BLE001 - the database's message is the useful part
        return {"error": str(exc).strip()[:2000] or type(exc).__name__}


if __name__ == "__main__":
    json.dump(main(), sys.stdout)
