"""Runs a dlt pipeline file for Eltmo, applying the options the IDE sets in the environment.

    python dlt_shim.py SCRIPT

Standard library only until dlt is imported, because it runs on whichever runner picks the run up.
The script itself is untouched: it still runs as `__main__`, so `if __name__ == "__main__"` works.

    ELTMO_RESOURCES   comma-separated resource names: load only these
    ELTMO_ROW_LIMIT   stop each resource after this many pages (batches) of items
    ELTMO_REFRESH     drop_resources | drop_sources | drop_data: dlt's refresh, which resets the
                         selected resources' tables and incremental state before loading
"""
from __future__ import annotations

import json
import os
import runpy
import sys

MARK = "[eltmo-sync] "


def _report(pipeline) -> None:
    """Print one line with what this load did (rows per table, the schema), for Ingestion > Sync health.
    Never lets a reporting problem fail the load."""
    try:
        trace = pipeline.last_trace
        rows = dict((getattr(getattr(trace, "last_normalize_info", None), "row_counts", None) or {}))
        rows = {t: int(n) for t, n in rows.items() if not t.startswith("_dlt_")}
        schema = {}
        for tname, table in (pipeline.default_schema.tables or {}).items():
            if tname.startswith("_dlt_"):
                continue
            cols = {c: (spec.get("data_type") or "?") for c, spec in (table.get("columns") or {}).items()
                    if not c.startswith("_dlt_")}
            if cols:
                schema[tname] = cols
        print(MARK + json.dumps({"pipeline": pipeline.pipeline_name, "rows": rows, "schema": schema,
                                 "schema_hash": pipeline.default_schema.version_hash}), flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[eltmo] could not read the load summary: {exc}", flush=True)


def _patch(names: list[str], limit: int, refresh: str) -> None:
    try:
        from dlt.extract.resource import DltResource
        from dlt.extract.source import DltSource
        from dlt.pipeline.pipeline import Pipeline
    except ImportError:  # not a dlt install we know: run the script as it is
        print("[eltmo] could not apply the run options: unsupported dlt version", flush=True)
        return
    original = Pipeline.run

    def select(data):
        if isinstance(data, DltSource):
            if names:
                have = list(data.resources.keys())
                missing = [n for n in names if n not in have]
                if missing:
                    raise SystemExit(f"[eltmo] no resource named {', '.join(missing)} in source "
                                     f"{data.name}. It has: {', '.join(have)}")
                data = data.with_resources(*names)
            if limit:
                data = data.add_limit(limit)
            return data
        if isinstance(data, DltResource):
            if names and data.name not in names:
                print(f"[eltmo] skipping resource {data.name}", flush=True)
                return None
            return data.add_limit(limit) if limit else data
        if isinstance(data, (list, tuple)):
            return [x for x in (select(d) for d in data) if x is not None]
        return data

    def run(self, data=None, *args, **kwargs):
        data = select(data)
        if names:
            print(f"[eltmo] loading only: {', '.join(names)}", flush=True)
        if limit:
            print(f"[eltmo] each resource stops after {limit} page(s) of items", flush=True)
        if refresh and "refresh" not in kwargs:
            print(f"[eltmo] refresh={refresh}: resetting tables and incremental state first", flush=True)
            kwargs["refresh"] = refresh
        info = original(self, data, *args, **kwargs)
        _report(self)
        return info

    Pipeline.run = run


def _option(name: str) -> str:
    """An option, also under the name used before the rename (a run queued by an older web app)."""
    return os.environ.get("ELTMO_" + name) or os.environ.get("DATAKILN_" + name) or ""


def main() -> None:
    script = sys.argv[1]
    names = [n for n in _option("RESOURCES").split(",") if n]
    try:
        limit = int(_option("ROW_LIMIT") or 0)
    except ValueError:
        limit = 0
    refresh = _option("REFRESH")
    _patch(names, limit, refresh)  # always: it also reports each load's row counts and schema
    sys.argv = [script]
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
