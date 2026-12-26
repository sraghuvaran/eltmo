"""Reports: Evidence (evidence.dev) pages kept in the project's ``reports/`` folder.

A report is a markdown file with charts, in the same repository as the models it reads, so it is edited in
Develop and moves to Production through the same pull request. Evidence renders the pages; Eltmo stays in
front of it:

* the Evidence server listens on 127.0.0.1 only, gets a made-up connection and none of Eltmo's environment,
  so it can reach neither the warehouse nor any secret;
* the browser's queries come to Eltmo, which runs them like the SQL page does: read-only, on the connection
  of the environment being viewed, with sensitive columns masked for the person asking, and audited;
* ``dbt.<model>`` in a report means that model wherever the environment built it, so one file works in every
  environment;
* the project's dbt metrics are the report's metrics (semantic_sql.py): there is no second place to define one.
"""
from __future__ import annotations

import atexit
import hashlib
import http.client
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp

from . import (artifacts, config, connections, files, governance, reportaccess, reportcharts, semantic_sql, sqlquery,
               store)

log = logging.getLogger("eltmo.reports")

FOLDER = "reports"
MODEL_SCHEMA = "dbt"
IDLE_SECONDS = 60 * 60
MAX_COLUMNS = 100_000  # columns listed when Evidence asks what exists
MAX_BYTES = 50 * 1024 * 1024
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,59}$")
# These run the author's own scripts (in a frame without an origin) or load maps and pages from other sites
_OUTSIDE_TAGS = ("html", "iframe", "custom_echart", "custom_map", "map")
_TAG = re.compile(r"\{%\s*([a-z_]+)")
_PREVIEW = "eltmo-preview-"  # draft pages of the chart builder, only ever in the server's copy
_MODEL_REF = re.compile(rf"\b{MODEL_SCHEMA}\.\"?([A-Za-z_]\w*)")


class ReportError(ValueError):
    """Shown to the person as is."""


def binary() -> str | None:
    if (config.env("ELTMO_REPORTS") or "on").lower() in ("off", "false", "0", "no"):
        return None
    return shutil.which(config.env("ELTMO_EVIDENCE_BIN") or "evidence")


def outside() -> bool:
    """May reports run the author's own code and load maps and pages from other sites?"""
    return (config.env("ELTMO_REPORTS_OUTSIDE") or "on").lower() not in ("off", "false", "0", "no")


def max_sites() -> int:
    return max(1, int(config.env("ELTMO_REPORTS_MAX", "4") or 4))


# ---- the files -----------------------------------------------------------------------------------

def _source_files(root: Path) -> list[tuple[str, Path]]:
    """Regular files under reports/. Links are skipped, so a report cannot publish a file from outside it, and so
    are hidden files and connection.yaml, which Eltmo writes itself."""
    out = []
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "node_modules"
                         and not (Path(folder) / d).is_symlink())
        for name in sorted(names):
            path = Path(folder) / name
            if name.startswith(".") or path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if rel.lower() in ("connection.yaml", "connection.yml", "access.yaml", "access.yml", "folders.yaml") or rel.lower().startswith("metrics/"):
                continue  # metrics come from dbt, see _metrics_file
            out.append((rel, path))
    return out


def _frontmatter(text: str) -> dict[str, Any]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.S)
    if not m:
        return {}
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _models(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Name -> node for every model, seed and snapshot; the project's own win over a package's."""
    m = artifacts.manifest(project) or {}
    own = (m.get("metadata") or {}).get("project_name")
    found: dict[str, dict[str, Any]] = {}
    for uid, node in (m.get("nodes") or {}).items():
        if node.get("resource_type") not in ("model", "seed", "snapshot") or not node.get("schema"):
            continue
        if (node.get("config") or {}).get("materialized") == "ephemeral":
            continue
        name = str(node.get("name", "")).lower()
        if name not in found or node.get("package_name") == own:
            found[name] = {**node, "unique_id": uid}
    return found


def _kind(project: dict[str, Any]) -> str:
    try:
        return connections.adapter_for(project)[0].type
    except Exception as exc:  # noqa: BLE001
        raise ReportError(str(exc)) from exc


def metrics(project: dict[str, Any]) -> semantic_sql.Layer | None:
    """The environment's dbt metrics. A problem with them is shown where a metric is used, not on every report."""
    try:
        return semantic_sql.layer(project, _kind(project))
    except (ReportError, sqlquery.QueryError):
        return None


_facts_kept: dict[str, tuple[tuple[int, int], tuple]] = {}


def _facts(path: Path) -> tuple[dict[str, Any], list[str], list[str], set[str]]:
    """What a report's file says: its header, the models and metrics it names, and its tags. Read again when it changes."""
    st = path.stat()
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _facts_kept.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    text = path.read_text(errors="replace")
    out = (_frontmatter(text), sorted({n.lower() for n in _MODEL_REF.findall(text)}),
           sorted(reportcharts.metric_names(text)), set(_TAG.findall(text)))
    if len(_facts_kept) > 2000:
        _facts_kept.clear()
    _facts_kept[str(path)] = (stamp, out)
    return out


def pages(project: dict[str, Any]) -> list[dict[str, Any]]:
    root = Path(project["path"]) / FOLDER
    base = root / "pages"
    if not base.is_dir():
        return []
    models = _models(project)
    layer = metrics(project)
    known = layer.metrics if layer else {}
    out = []
    for rel, path in _source_files(root):
        if not rel.startswith("pages/") or not rel.endswith(".md"):
            continue
        meta, used, wanted, tags = _facts(path)
        if meta.get("type") == "partial":
            continue
        slug = rel[len("pages/"):-len(".md")]
        name = slug.rsplit("/", 1)[-1]
        position = meta.get("sidebar_position")
        out.append({
            "slug": slug, "path": "/" + slug, "file": f"{FOLDER}/{rel}",
            "title": str(meta.get("title") or name.replace("-", " ").replace("_", " ").capitalize()),
            "description": str(meta["description"]) if meta.get("description") else None,
            "models": [{"name": n, "unique_id": models[n]["unique_id"]} for n in used if n in models],
            "missing": [n for n in used if n not in models] if models else [],
            "metrics": [{"name": n, "label": known[n.lower()]["label"]} for n in wanted if n.lower() in known],
            "missing_metrics": [n for n in wanted if n.lower() not in known],
            "blocked": [] if outside() else sorted(t for t in tags if t in _OUTSIDE_TAGS),
            "_position": position if isinstance(position, (int, float)) else 1e9,
        })
    # Evidence shows one root page at "/": home, else index, else README
    home = next((p for want in ("home", "index", "readme") for p in out if p["slug"].lower() == want), None)
    if home:
        home["path"] = "/"
    out.sort(key=lambda p: (p is not home, p["_position"], p["title"].lower()))
    for p in out:
        del p["_position"]
    return out


def create(project: dict[str, Any], title: str, model: str = "", folder: str = "") -> dict[str, str]:
    """A new report: empty, or started from one model (how many rows, a chart when it has a date, the first rows)."""
    title = " ".join((title or "").split())[:100]
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60].strip("-")
    if not _SLUG.match(slug):
        raise ReportError("Give the report a name with letters or numbers")
    if folder:
        if not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]*", part) for part in folder.split("/")):
            raise ReportError("That folder is not there any more")
        slug = f"{folder}/{slug}"
    rel = f"{FOLDER}/pages/{slug}.md"
    if files.safe_path(project, rel).exists():
        raise ReportError(f"{rel} already exists")
    lines = ["---", f"title: {json.dumps(title, ensure_ascii=False)}", "cross_filter: true", "---", "", f"# {title}", ""]
    if model:
        node = _node(project, model)
        cols = _columns(project, node)
        data = f"{MODEL_SCHEMA}.{node['name']}"
        day = next((c["name"] for c in cols if c["kind"] == "time"), None)
        lines += [f'{{% big_value data="{data}" value="count(*)" title="Rows" fmt="num0" /%}}', ""]
        if day:
            lines += [f'{{% bar_chart data="{data}" x="{day}" y="count(*)" date_grain="month" title="Rows by month" y_fmt="num0" /%}}', ""]
        lines += [f'{{% table data="{data}" limit=20 /%}}', ""]
    files.write(project, rel, "\n".join(lines))
    return {"file": rel, "slug": slug}


def _node(project: dict[str, Any], model: str) -> dict[str, Any]:
    node = _models(project).get((model or "").lower())
    if not node:
        raise ReportError(f"There is no built model called {model!r} in this environment")
    return node


def _columns(project: dict[str, Any], node: dict[str, Any]) -> list[dict[str, str]]:
    try:
        cols = sqlquery.columns(project, node["schema"], node.get("alias") or node["name"])
    except sqlquery.QueryError:
        return []
    def kind(t: str) -> str:
        if re.match(r"(date|timestamp|datetime)", t, re.I):
            return "time"
        return "number" if re.match(r"(u?(big|small|tiny|huge)?int|integer|numeric|decimal|number|float|double|real|byteint)", t, re.I) else "text"
    return [{"name": c["name"], "kind": kind(c["type"])} for c in cols]


# ---- the chart builder -----------------------------------------------------------------------------

def fields(project: dict[str, Any], model: str = "") -> dict[str, Any]:
    """What a chart can show: the dbt metrics with their dimensions, or the columns of one model."""
    if model:
        return {"columns": [c for c in _columns(project, _node(project, model)) if re.fullmatch(r"[A-Za-z_]\w*", c["name"])]}
    problem = None
    try:
        layer = semantic_sql.layer(project, _kind(project))
    except sqlquery.QueryError as exc:
        layer, problem = None, str(exc)
    return {"metrics": [{k: m[k] for k in ("name", "label", "description", "type", "dimensions", "time_grain", "additive")}
                        for m in layer.metrics.values()] if layer else [],
            "dimensions": layer.dimensions if layer else {}, "problem": problem,
            "models": sorted(n["name"] for n in _models(project).values())}


def page_file(project: dict[str, Any], slug: str) -> str:
    """The file of a report that is in the list, so an address cannot name any other file."""
    page = next((p for p in pages(project) if p["slug"] == slug), None)
    if not page or not reportaccess.View(project).sees(slug):
        raise ReportError("There is no such report in this environment")
    return page["file"]


def catalog_file() -> Path:
    return Path(__file__).parent / "report_tags.json"


def _outline(text: str) -> dict[str, Any]:
    return {"rev": reportcharts.revision(text), "text": text, "settings": reportcharts.settings(text),
            "blocks": reportcharts.public(reportcharts.outline(text))}


def blocks(project: dict[str, Any], slug: str) -> dict[str, Any]:
    return _outline(files.read(project, page_file(project, slug)))


def page_text(project: dict[str, Any], slug: str) -> str:
    return files.read(project, page_file(project, slug))


def write_page(project: dict[str, Any], slug: str, before: str, text: str) -> None:
    """Save a page that was worked out from ``before``, unless someone else saved it since."""
    rel = page_file(project, slug)
    if files.read(project, rel) != before:
        raise ReportError("The report changed in the meantime. Look at it again and retry.")
    if text != before:
        files.write(project, rel, text)


def change(project: dict[str, Any], slug: str, rev: str, op: dict[str, Any]) -> dict[str, Any]:
    """One change to a page. ``rev`` is the version the person was looking at: if the file moved on, nothing changes."""
    rel = page_file(project, slug)
    text = files.read(project, rel)
    if reportcharts.revision(text) != rev:
        raise ReportError("The report changed in the meantime. Look at it again and retry.")
    try:
        made = op.get("text") if op.get("action") == "restore" else reportcharts.change(text, op)
    except reportcharts.ChartError as exc:
        raise ReportError(str(exc)) from exc
    if not isinstance(made, str):
        raise ReportError("There is nothing to go back to")
    if made != text:
        files.write(project, rel, made)
    return _outline(made)


def preview(project: dict[str, Any], slug: str, block: dict[str, Any], parent: str = "") -> dict[str, str]:
    """Put one block on a page of its own in the running server's copy, with the queries and filters of its report
    that it uses. The repository is not touched."""
    try:
        made = reportcharts.render(block)
        if parent:  # a tab or a section shows only inside its own kind
            made = f"{{% {parent} %}}\n{made}\n{{% /{parent} %}}"
        text = files.read(project, page_file(project, slug)) if slug else ""
        made = reportcharts.alone(text, made)
    except reportcharts.ChartError as exc:
        raise ReportError(str(exc)) from exc
    site = ensure(project, empty_ok=True)
    folder = site.folder / "site" / "pages"
    name = _PREVIEW + hashlib.sha256(made.encode()).hexdigest()[:16]
    (folder / f"{name}.md").write_text(made)
    for old in sorted(folder.glob(f"{_PREVIEW}*.md"), key=lambda p: p.stat().st_mtime_ns)[:-10]:
        old.unlink(missing_ok=True)
    return {"path": f"/{name}", "markdown": made}


# ---- queries -------------------------------------------------------------------------------------

_METADATA = re.compile(r"\binformation_schema\s*\.\s*(columns|views)\b", re.I)


def resolve_models(project: dict[str, Any], sql: str, dialect: str | None) -> str:
    """Point ``dbt.<model>`` at the table this environment built for it."""
    if not re.search(rf"\b{MODEL_SCHEMA}\b", sql, re.I):
        return sql
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.SqlglotError:
        return sql  # the read-only check that follows explains what is wrong with it
    models = _models(project)
    changed = False
    for table in list(tree.find_all(exp.Table)):
        if table.db.lower() != MODEL_SCHEMA or table.catalog:
            continue
        node = models.get(table.name.lower())
        if not node:
            raise sqlquery.QueryError(f"There is no model called {table.name} in this environment yet. "
                                      "Build it, or check the name in the report.")
        name = table.name
        table.set("this", exp.to_identifier(node.get("alias") or node["name"], quoted=True))
        table.set("db", exp.to_identifier(node["schema"], quoted=True))
        if node.get("database"):
            table.set("catalog", exp.to_identifier(node["database"], quoted=True))
        if not table.alias:
            table.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
        changed = True
    for col in tree.find_all(exp.Column):  # dbt.orders.amount: the table is now called orders
        if changed and col.db.lower() == MODEL_SCHEMA:
            col.set("db", None)
    return tree.sql(dialect=dialect) if changed else sql


def resolve_metrics(project: dict[str, Any], sql: str, dialect: str | None) -> str:
    """Let MetricFlow answer what the report asks of ``semantic.metrics``."""
    if not semantic_sql.mentions(sql):
        return sql
    return semantic_sql.resolve(semantic_sql.layer(project, _kind(project)), sql, dialect)


def _with_models(project: dict[str, Any], result: dict[str, Any]) -> None:
    """Evidence asks which tables and columns exist; list every model as dbt.<model> as well."""
    by_table: dict[str, list[str]] = {}
    for node in _models(project).values():
        key = f"{node['schema']}.{node.get('alias') or node['name']}".lower()
        by_table.setdefault(key, []).append(f"{MODEL_SCHEMA}.{node['name']}")
    extra = [[alias, *row[1:]] for row in result["rows"] for alias in by_table.get(str(row[0]).lower(), [])]
    kind = _kind(project)
    layer = metrics(project)
    if layer:
        table = f"{semantic_sql.SCHEMA}.{semantic_sql.TABLE}"
        own = [[table, name, type_] for name, type_ in semantic_sql.columns(layer, kind)]
        extra = (own if len(result["columns"]) == 3 else [[table]]) + extra
    result["rows"] = extra + result["rows"]


_TYPES = {"number": "float8", "string": "text", "boolean": "bool", "date": "timestamp", "object": "json"}


def _js_type(values: Any) -> str:
    for v in values:
        if v is None:
            continue
        if isinstance(v, bool):
            return "boolean"
        if isinstance(v, (int, float)):
            return "number"
        if isinstance(v, (dict, list)):
            return "object"
        if isinstance(v, str) and re.match(r"^\d{4}-\d\d-\d\d(T\d\d:\d\d:\d\d(\.\d+)?([+-]\d\d:\d\d|Z)?)?$", v):
            return "date"
        return "string"
    return "string"


def page_of(referer: str | None) -> str:
    """The report a query came from, for the audit log."""
    m = re.search(r"/reports/view/\d+(/[^?#\s]*)?", referer or "")
    return (m.group(1) or "/")[:200] if m else "?"


def is_metadata(sql: str) -> bool:
    """Evidence's own question about which columns or views exist (three columns or one, tableName/name first)."""
    if not _METADATA.search(sql):
        return False
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except sqlglot.errors.SqlglotError:
        return False
    return isinstance(tree, exp.Select) and [e.alias_or_name.lower() for e in tree.selects] in (
        ["tablename", "columnname", "columntype"], ["name"])


def to_evidence(project: dict[str, Any], result: dict[str, Any], metadata: bool) -> dict[str, Any]:
    if metadata:
        _with_models(project, result)
    names = result["columns"]
    kinds = [_js_type(r[i] for r in result["rows"]) for i in range(len(names))]
    return {"rows": [dict(zip(names, r)) for r in result["rows"]],
            "columns": [{"name": n, "jsType": k, "clickhouseType": _TYPES[k]} for n, k in zip(names, kinds)]}


# ---- answers kept for a while ----------------------------------------------------------------------

MAX_CELLS = 1_000_000  # over all answers kept


class _Answer:
    def __init__(self, result: dict[str, Any], sql: str, dialect: str | None, metadata: bool):
        self.result, self.sql, self.dialect, self.metadata = result, sql, dialect, metadata
        self.at = time.monotonic()
        self.cells = len(result["rows"]) * max(1, len(result["columns"]))
        self.wire: bytes | None = None  # as sent to someone from whom nothing is hidden


_answers: OrderedDict[tuple, _Answer] = OrderedDict()
_running: dict[tuple, threading.Lock] = {}
_asked: dict[str, OrderedDict[str, None]] = {}  # Evidence's own questions about the warehouse, by kind of warehouse


def keep_seconds() -> int:
    """How long a chart's answer is reused. 0 asks the warehouse every time."""
    return max(0, int(config.env("ELTMO_REPORTS_CACHE_SECONDS", "300") or 0))


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _state(project: dict[str, Any]) -> tuple:
    """What an answer depends on besides its SQL: where and as whom the warehouse is asked, and what dbt last built."""
    out = connections.resolve(project)
    target = artifacts.target_dir(project)
    stamps = [_stamp(target / name) for name in ("manifest.json", "semantic_manifest.json", "run_results.json")]
    if out.get("type") == "duckdb" and not str(out.get("path", "")).startswith(("md:", ":")):
        file = Path(project["path"]) / str(out.get("path", ""))
        stamps += [_stamp(file), _stamp(file.with_name(file.name + ".wal"))]
    who = hashlib.sha256(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()
    return str(project.get("id")), str(Path(project["path"]).resolve()), who, tuple(stamps)


def _key(project: dict[str, Any], sql: str) -> tuple:
    try:
        return (*_state(project), sql)
    except connections.ConnectionError_ as exc:
        raise sqlquery.QueryError(str(exc)) from exc


def _kept(key: tuple) -> _Answer | None:
    keep = keep_seconds()
    with _guard:
        hit = _answers.get(key)
        # which columns exist changes only with a build, or when someone makes a table by hand
        if hit and keep and time.monotonic() - hit.at < (max(keep, 3600) if hit.metadata else keep):
            _answers.move_to_end(key)
            return hit
    return None


def kept(project: dict[str, Any], sql: str) -> _Answer | None:
    """The rows for a chart's query when they are still good from before. They are the same for everyone who uses this
    connection; what a person may not see is hidden from a copy (see ``wire``)."""
    return _kept(_key(project, sql))


def answer(project: dict[str, Any], sql: str) -> _Answer:
    """The rows for a chart's query, from the warehouse unless someone just asked the same."""
    keep = keep_seconds()
    key = _key(project, sql)
    with _guard:
        lock = _running.setdefault(key, threading.Lock())
    try:
        with lock:  # two charts (or people) asking the same thing: one asks the warehouse
            if hit := _kept(key):
                return hit
            dialect = connections.adapter_for(project)[0].dialect
            final = resolve_metrics(project, resolve_models(project, sql, dialect), dialect)
            metadata = is_metadata(final)
            result = sqlquery.execute(project, final, MAX_COLUMNS if metadata else sqlquery.max_rows(),
                                      MAX_COLUMNS if metadata else None)
            made = _Answer(result, final, dialect, metadata)
            if keep and not result["truncated"] and made.cells <= MAX_CELLS // 4:
                with _guard:
                    if metadata:
                        asked = _asked.setdefault(_kind(project), OrderedDict())
                        asked[sql] = None
                        while len(asked) > 4:
                            asked.popitem(last=False)
                    _answers[key] = made
                    while sum(a.cells for a in _answers.values()) > MAX_CELLS or len(_answers) > 1000:
                        _answers.popitem(last=False)
            return made
    finally:
        with _guard:
            _running.pop(key, None)


def forget(project: dict[str, Any]) -> None:
    """Refresh: ask the warehouse again."""
    path = str(Path(project["path"]).resolve())
    with _guard:
        for key in [k for k in _answers if k[1] == path]:
            del _answers[key]


def wire(project: dict[str, Any], user: dict[str, Any] | None, found: _Answer) -> tuple[bytes, dict[str, Any]]:
    """An answer as Evidence wants it, with what this person may not see hidden."""
    result = governance.apply_mask(project, user, dict(found.result), found.sql, found.dialect)
    if not result["masked"] and found.wire:
        return found.wire, result
    made = json.dumps(to_evidence(project, result, found.metadata), separators=(",", ":")).encode()
    if not result["masked"]:
        found.wire = made
    return made, result


# ---- the Evidence server ---------------------------------------------------------------------------

# Only the type matters (it decides the SQL dialect charts are written in): the server never gets a query to run
_CONNECTIONS: dict[str, dict[str, Any]] = {
    "duckdb": {"type": "motherduck", "token": "unused", "database": "unused"},
    "postgres": {"type": "postgres", "host": "127.0.0.1", "port": 1, "user": "unused", "password": "unused",
                 "database": "unused"},
    "redshift": {"type": "redshift", "host": "127.0.0.1", "port": 1, "user": "unused", "password": "unused",
                 "database": "unused"},
    "snowflake": {"type": "snowflake", "account": "unused", "user": "unused", "password": "unused",
                  "warehouse": "unused", "database": "unused"},
    "bigquery": {"type": "bigquery", "project": "unused", "adc": True, "datasets": ["unused"]},
    "databricks": {"type": "databricks", "host": "unused.cloud.databricks.com", "http_path": "/sql/1.0/warehouses/unused",
                   "token": "unused", "catalog": "unused"},
}


class _Site:
    def __init__(self, key: str, folder: Path, port: int, proc: subprocess.Popen, print_: str, pages_: dict[str, tuple[int, int]]):
        self.key, self.folder, self.port, self.proc, self.fingerprint = key, folder, port, proc, print_
        self.pages = pages_  # the report files it has, with the time and size each had
        self.used = time.monotonic()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stop(self) -> None:
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        shutil.rmtree(self.folder, ignore_errors=True)


_sites: dict[str, _Site] = {}
_guard = threading.Lock()
_key_locks: dict[str, threading.Lock] = {}
_reaper: threading.Thread | None = None


def _fingerprint(files_: list[tuple[str, Path]], kind: str, metrics_file: str) -> str:
    """What Evidence reads once, when it starts. Reports themselves it reads again each time one is opened."""
    h = hashlib.sha256(f"{kind}\0{metrics_file}".encode())
    for rel, path in files_:
        if not _slug_of(rel):
            st = path.stat()
            h.update(f"{rel}\0{st.st_mtime_ns}\0{st.st_size}\n".encode())
    return h.hexdigest()


def _page_stamps(files_: list[tuple[str, Path]], hidden: frozenset[str]) -> dict[str, tuple[int, int]]:
    out = {}
    for rel, path in files_:
        if (slug := _slug_of(rel)) and slug not in hidden:
            st = path.stat()
            out[rel] = (st.st_mtime_ns, st.st_size)
    return out


def _update_pages(site: _Site, files_: list[tuple[str, Path]], now: dict[str, tuple[int, int]]) -> None:
    """Bring edited, new, moved and deleted reports to a running server, which takes no restart."""
    if sum(size for _, size in now.values()) > MAX_BYTES:
        raise ReportError(f"The {FOLDER} folder is larger than {MAX_BYTES // 2**20} MB. Keep data out of it.")
    top = site.folder / "site"
    for rel in site.pages.keys() - now.keys():
        (top / rel).unlink(missing_ok=True)
        for parent in (top / rel).parents:  # an empty folder would stay in the report's own menu
            if parent == top / "pages" or not parent.is_dir() or any(parent.iterdir()):
                break
            parent.rmdir()
    for rel, path in files_:
        if rel in now and site.pages.get(rel) != now[rel]:
            dest = top / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = site.folder / "incoming.md"  # moved into place whole, so nobody opens half a report
            shutil.copyfile(path, part, follow_symlinks=False)
            os.replace(part, dest)
    site.pages = now


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _metrics_file(project: dict[str, Any]) -> str:
    """The dbt metrics as Evidence's metrics/*.yaml, so a chart can say metric="revenue"."""
    layer = metrics(project)
    if not layer:
        return ""
    return yaml.safe_dump(semantic_sql.evidence_view(layer, connections.adapter_for(project)[0].dialect),
                          sort_keys=False, allow_unicode=True)


def _start(key: str, root: Path, kind: str, print_: str, exe: str, metrics_file: str = "",
           hidden: frozenset[str] = frozenset(), pages_: dict[str, tuple[int, int]] | None = None) -> _Site:
    folder = Path(tempfile.mkdtemp(prefix="eltmo-reports-"))
    site, home = folder / "site", folder / "home"
    try:
        (site / "pages").mkdir(parents=True)
        (home / ".evd").mkdir(parents=True)
        total = 0
        for rel, path in _source_files(root):
            if _slug_of(rel) in hidden:
                continue
            total += path.stat().st_size
            if total > MAX_BYTES:
                raise ReportError(f"The {FOLDER} folder is larger than {MAX_BYTES // 2**20} MB. Keep data out of it.")
            dest = site / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest, follow_symlinks=False)
        (site / "connection.yaml").write_text(yaml.safe_dump(_CONNECTIONS[kind]))
        if metrics_file:
            (site / "metrics").mkdir(exist_ok=True)
            (site / "metrics" / "dbt.yaml").write_text(metrics_file)
        # A fresh answer to "is there a newer version?", so it does not ask its maker's site: the version is
        # pinned by Eltmo, and an install without internet access must work too
        (home / ".evd" / "version-cache.json").write_text(json.dumps(
            {"latest": "0.0.1", "minimum": "0.0.1", "binaries": {}, "checkedAt": 32503680000000}))
        port = _free_port()
        out = (folder / "server.log").open("wb")
        # its own small environment: Eltmo's holds the database address, keys and warehouse passwords
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(folder),
               "LANG": os.environ.get("LANG", "C.UTF-8"), "EVIDENCE_TELEMETRY_DISABLED": "true", "DO_NOT_TRACK": "1"}
        try:
            proc = subprocess.Popen([exe, "serve", "--host", "127.0.0.1", "--port", str(port)], cwd=site,
                                    env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        except OSError as exc:
            raise ReportError(f"The report server could not start: {exc}") from exc
        finally:
            out.close()
        made = _Site(key, folder, port, proc, print_, pages_ or {})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if not made.alive():
                text = (folder / "server.log").read_text(errors="replace")[-600:].strip()
                log.error("the report server stopped at start: %s", text)
                raise ReportError("The report server stopped while starting" + (f": {text}" if text else ""))
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    return made
            except OSError:
                time.sleep(0.1)
        made.stop()
        raise ReportError("The report server took too long to start. Try again.")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _reap() -> None:
    while True:
        time.sleep(60)
        with _guard:
            old = [s for s in _sites.values() if not s.alive() or time.monotonic() - s.used > IDLE_SECONDS]
            for s in old:
                del _sites[s.key]
        for s in old:
            s.stop()


def _slug_of(rel: str) -> str | None:
    return rel[len("pages/"):-len(".md")] if rel.startswith("pages/") and rel.endswith(".md") else None


def ensure(project: dict[str, Any], empty_ok: bool = False, view: reportaccess.View | None = None) -> _Site:
    """The running server for this checkout's reports, started (or restarted after an edit) when needed.

    People who may not open every report get a server that does not have the others at all, shared by everyone who
    may open the same ones: Evidence itself knows nothing about access and lists all of its pages to the browser."""
    global _reaper
    exe = binary()
    if not exe:
        raise ReportError("Reports are not available on this server: the Evidence program is not installed "
                          "(see docs/reports.md)")
    root = Path(project["path"]) / FOLDER
    if not (root / "pages").is_dir() and not empty_ok and str(root.resolve()) not in _sites:
        raise ReportError("There are no reports in this environment yet")
    kind = _kind(project)
    if kind not in _CONNECTIONS:
        raise ReportError(f"Reports do not support {kind} connections yet")
    files_ = _source_files(root)
    hidden = frozenset(s for s in (_slug_of(rel) for rel, _ in files_) if s and view and not view.sees(s))
    key = str(root.resolve()) + ("\0" + hashlib.sha256("\0".join(sorted(hidden)).encode()).hexdigest() if hidden else "")
    metrics_file = _metrics_file(project)
    print_ = _fingerprint(files_, kind, metrics_file)
    with _guard:
        lock = _key_locks.setdefault(key, threading.Lock())
    with lock:
        with _guard:
            now = _sites.get(key)
        if now and now.alive() and now.fingerprint == print_:
            now.used = time.monotonic()
            stamps = _page_stamps(files_, hidden)
            if stamps != now.pages:
                _update_pages(now, files_, stamps)
            return now
        made = _start(key, root, kind, print_, exe, metrics_file, hidden, _page_stamps(files_, hidden))
        with _guard:
            stale = [s for s in (_sites.pop(key, None),) if s]
            _sites[key] = made
            for s in sorted(_sites.values(), key=lambda s: s.used)[:max(0, len(_sites) - max_sites())]:
                stale.append(_sites.pop(s.key))
            if _reaper is None:
                _reaper = threading.Thread(target=_reap, name="reports-reaper", daemon=True)
                _reaper.start()
        for s in stale:
            s.stop()
        return made


def warm(project: dict[str, Any], view: reportaccess.View | None = None) -> None:
    """Get ready for the report that is about to be opened. Nobody waits for this, so a problem shows later."""
    try:
        ensure(project, view=view)
        for sql in list(_asked.get(_kind(project), ())):
            if not kept(project, sql):
                answer(project, sql)
    except (ReportError, sqlquery.QueryError):
        pass
    except Exception:  # noqa: BLE001
        log.exception("could not get the reports ready")


def warm_up() -> None:
    """After a start: load MetricFlow, which takes seconds, before the first person opens Reports."""
    try:
        folders = [Path(p["path"]) for p in store.list_projects()]
        folders += [f for kind in ("workspaces", "environments") for f in (config.data_dir() / kind).glob("*/*")]
        if binary() and any((f / FOLDER / "pages").is_dir() for f in folders):
            semantic_sql.preload()
    except Exception:  # noqa: BLE001
        log.exception("could not load MetricFlow ahead of time")


def stop_all() -> None:
    with _guard:
        sites = list(_sites.values())
        _sites.clear()
    for s in sites:
        s.stop()


atexit.register(stop_all)


# ---- passing pages through ---------------------------------------------------------------------------

_PATH_OK = re.compile(r"^[^\x00-\x20\x7f]*$")
_KEEP = ("content-type", "content-encoding", "vary")


def fetch(site: _Site, path: str, query: str, accept: str, gzip: bool) -> tuple[int, dict[str, str], bytes]:
    """One GET from the report server. Nothing about the person (cookies, tokens) is passed on."""
    target = "/" + path + (f"?{query}" if query else "")
    if not _PATH_OK.match(target):
        raise ReportError("Not a valid report address")
    conn = http.client.HTTPConnection("127.0.0.1", site.port, timeout=60)
    try:
        conn.request("GET", target, headers={"Accept": accept, "Accept-Encoding": "gzip" if gzip else "identity"})
        res = conn.getresponse()
        body = res.read()
    except (OSError, http.client.HTTPException) as exc:
        raise ReportError("The report server did not answer. Reload the page.") from exc
    finally:
        conn.close()
    headers = {k: v for k, v in ((k, res.getheader(k)) for k in (*_KEEP, "location")) if v}
    return res.status, headers, body


SHIM_PATH = "_eltmo.js"
# Runs before Evidence's own code. Evidence believes it lives at "/": send its queries to this address with the
# header Eltmo asks of every write, keep its links inside it, and tell the page around it what is open.
SHIM = r"""(function () {
  var m = location.pathname.match(/^\/api\/projects\/\d+\/reports\/view\/\d+/)
  if (!m) return
  var base = m[0]
  try { localStorage.setItem('mode-watcher-mode', 'light') } catch (e) { /* Eltmo is light only */ }
  function inside(u) { return typeof u === 'string' && u[0] === '/' && u[1] !== '/' && u !== base && u.indexOf(base + '/') !== 0 }
  var fetch0 = window.fetch
  window.fetch = function (input, init) {
    if (inside(input)) {
      init = Object.assign({}, init)
      var h = new Headers(init.headers)
      h.set('X-Requested-With', 'eltmo')
      init.headers = h
      input = base + input
    }
    return fetch0.call(this, input, init)
  }
  // Blocks with the author's own code (html, custom_echart, custom_map) run in a frame without an origin. Evidence
  // writes that frame's page into the element, where it would fall under this page's policy, so it gets an address of
  // its own instead: a page that is sandboxed by its headers and waits to be told what to show.
  function framed(el, text) {
    if (!__OUTSIDE__) return false
    var src = (text.match(/<script src="([^"]+\/sandbox\/[^"]+)"><\/script>/) || [])[1]
    if (!src) return false
    var path = src.replace(location.origin, '')
    var code = fetch0(inside(path) ? base + path : path).then(function (r) { if (!r.ok) throw new Error('not found'); return r.text() })
    el.addEventListener('load', function () {
      code.then(function (js) {
        var nonce = Array.from(crypto.getRandomValues(new Uint8Array(16)), function (b) { return b.toString(16).padStart(2, '0') }).join('')
        // the frame has no login to fetch the script with, so it comes along with the page
        var page = text.replace(/<script src="[^"]+\/sandbox\/[^"]+"><\/script>/, function () {
          return '<script nonce="' + nonce + '">' + js.replace(/<\/script/gi, '<\\/script') + '</' + 'script>'
        }).replace(/script-src ([^;"]*)/, function (all, list) { return list.indexOf("'unsafe-inline'") < 0 ? all + " 'nonce-" + nonce + "'" : all })
        el.contentWindow.postMessage({ type: 'eltmo-frame', page: page }, '*')
      })
    }, { once: true })
    el.setAttribute('src', base + '/__FRAME__')
    return true
  }
  var prop = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, 'srcdoc')
  Object.defineProperty(HTMLIFrameElement.prototype, 'srcdoc', { configurable: true, enumerable: true, get: prop.get,
    set: function (v) { if (!framed(this, String(v))) prop.set.call(this, v) } })
  var set0 = HTMLIFrameElement.prototype.setAttribute
  HTMLIFrameElement.prototype.setAttribute = function (k, v) { if (String(k).toLowerCase() !== 'srcdoc' || !framed(this, String(v))) set0.call(this, k, v) }
  function fix(el) {
    if (el.nodeType !== 1) return
    var attr = el.tagName === 'A' ? 'href' : el.tagName === 'IMG' ? 'src' : null
    if (attr && inside(el.getAttribute(attr))) el.setAttribute(attr, base + el.getAttribute(attr))
  }
  function all(root) { fix(root); if (root.querySelectorAll) root.querySelectorAll('a[href^="/"],img[src^="/"]').forEach(fix) }
  new MutationObserver(function (list) {
    list.forEach(function (r) { if (r.type === 'attributes') fix(r.target); else r.addedNodes.forEach(all) })
  }).observe(document, { subtree: true, childList: true, attributes: true, attributeFilter: ['href', 'src'] })
  document.addEventListener('click', function (e) { var a = e.target.closest && e.target.closest('a'); if (a) fix(a) }, true)
  function tell() {
    if (window.parent !== window) window.parent.postMessage({ type: 'eltmo-report', path: decodeURI(location.pathname.slice(base.length)) || '/' }, location.origin)
  }
  ;['pushState', 'replaceState'].forEach(function (k) {
    var f = history[k]
    history[k] = function () { var r = f.apply(this, arguments); tell(); return r }
  })
  window.addEventListener('popstate', tell)
  tell()
})()
"""
FRAME_PATH = "_frame.html"
FRAME = """<!doctype html><script>addEventListener('message', function (e) {
  if (e.source !== parent || !e.data || e.data.type !== 'eltmo-frame') return
  document.open(); document.write(e.data.page); document.close()
})</script>"""


def shim() -> str:
    return SHIM.replace("__FRAME__", FRAME_PATH).replace("__OUTSIDE__", "true" if outside() else "false")


def _shim_version() -> str:
    return hashlib.sha256(shim().encode()).hexdigest()[:12]


# No origin, so no cookies and no way to the page around it. What it may load is in the page that is written into it.
FRAME_POLICY = "sandbox allow-scripts; frame-ancestors 'self'"

# What Evidence's maps load: the map program, the background map, and the outlines of countries and states. 'unsafe-eval'
# is how Evidence checks that a custom chart is valid JavaScript; the code itself runs only in the frame above.
_MAPLIBRE = "https://cdn.jsdelivr.net/npm/maplibre-gl@6.4.1/"
_MAP_DATA = "https://tiles.openfreemap.org https://geo.evidence.work"

# Eltmo lists the reports itself, and there is nobody to log in to Evidence
_STYLE = ('<style>[data-slot="sidebar"],[data-slot="sidebar-trigger"],[data-sidebar="trigger"]'
          "{display:none!important}</style>")


def rewrite_html(body: bytes, base: str) -> tuple[bytes, str]:
    """The page with Eltmo's script first, and its security policy: only Evidence's own scripts run."""
    nonce = secrets.token_urlsafe(16)
    html = body.decode("utf-8", "replace")

    def script(m: re.Match) -> str:
        if "src=" in m.group(1) or not ("__sveltekit_" in m.group(2) or "mode-watcher" in m.group(2)):
            return m.group(0)
        return f'<script nonce="{nonce}"{m.group(1)}>{m.group(2)}</script>'

    html = re.sub(r"<script([^>]*)>(.*?)</script>", script, html, flags=re.S)
    html = html.replace("<head>", f'<head><script src="{base}/{SHIM_PATH}?v={_shim_version()}"></script>{_STYLE}', 1)
    more = {"script": f" 'unsafe-eval' {_MAPLIBRE}", "connect": f" {_MAP_DATA}", "frame": " https:", "worker": f" {_MAPLIBRE}"} if outside() else {}
    policy = (f"default-src 'self'; script-src 'self' 'nonce-{nonce}'{more.get('script', '')}; style-src 'self' 'unsafe-inline'; "
              f"img-src 'self' data: blob: https:; font-src 'self' data:; connect-src 'self'{more.get('connect', '')}; "
              f"frame-src 'self'{more.get('frame', '')}; worker-src 'self' blob:{more.get('worker', '')}; "
              "frame-ancestors 'self'; base-uri 'self'; object-src 'none'; form-action 'self'")
    return html.encode(), policy
