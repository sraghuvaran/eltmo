"""BI dashboards in the catalog: sync them from a BI tool and join them to dbt lineage.

A *connector* knows one BI tool's API and returns plain dashboards, each with its charts and
the warehouse tables (and, where the API says so, the columns) every chart reads. Eltmo stores
that raw upstream list and matches it to the project's models, sources and seeds whenever it is
needed, so the match always reflects the branch or environment someone is looking at.

* Lineage:      source -> models -> dashboard (`graph_extras`), and for a column, the dashboards that
                read it (`dashboards_using`).
* Exposures:    `export_exposures` writes the dashboards as real dbt exposures in the repository.
* Safety nets:  PR impact analysis (`affected`), data contract consumers (`readers`) and alerts
                (`check_broken`) all warn when a change would break a dashboard.

Credentials are stored like warehouse secrets: encrypted in the app database, or a `${vault:...}`
style reference to an external vault.
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

import sqlglot
from sqlglot import exp

from . import artifacts, files, netguard, secrets_store, store, vault

log = logging.getLogger("eltmo.bi")

NODE_PREFIX = "bi."
MASK = "••••••••"
EXPORT_DIR = "models/bi_exposures"


class BIError(ValueError):
    pass


# ---- plumbing -------------------------------------------------------------------------------

def _request(method: str, url: str, headers: dict[str, str] | None = None, body: Any = None,
             form: dict[str, str] | None = None, timeout: int = 30) -> Any:
    data = None
    hdrs = {"Accept": "application/json", **(headers or {})}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with netguard.urlopen(req, timeout=timeout, allow_private=True) as resp:
            raw = resp.read().decode() or "null"
    except urllib.error.HTTPError as exc:
        hint = {401: "check the credentials", 403: "the account may lack permission",
                404: "check the address and the API version"}.get(exc.code, "")
        raise BIError(f"{urllib.parse.urlsplit(url).netloc} answered {exc.code} for {urllib.parse.urlsplit(url).path}"
                      + (f" ({hint})" if hint else "")) from exc
    except urllib.error.URLError as exc:
        raise BIError(f"Could not reach {urllib.parse.urlsplit(url).netloc}: {exc.reason}") from exc
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise BIError(f"{urllib.parse.urlsplit(url).netloc} did not answer with JSON for "
                      f"{urllib.parse.urlsplit(url).path}") from exc


def _strip_sql_templates(sql: str) -> str:
    sql = sql.replace("[[", " ").replace("]]", " ")  # Metabase optional clauses: keep what they read
    sql = re.sub(r"\{\{#\d+[^}]*\}\}", "(select 1)", sql)  # a saved question used as a table
    return re.sub(r"\{\{[^}]*\}\}|\{%.*?%\}|\{#.*?#\}", "1", sql, flags=re.S)


def parse_sql(sql: str, dialect: str | None = None) -> list[dict[str, Any]]:
    """Tables a SQL query reads, with the columns it names for each (as far as they can be attributed:
    a column with no table prefix counts only when the query reads exactly one table)."""
    sql = _strip_sql_templates(sql or "")
    try:
        tree = sqlglot.parse_one(sql, dialect=dialect)
    except Exception:  # noqa: BLE001
        return []
    if tree is None:
        return []
    ctes = {c.alias.lower() for c in tree.find_all(exp.CTE)}
    aliases: dict[str, tuple[str | None, str | None, str]] = {}
    tables: dict[tuple[str | None, str | None, str], set[str]] = {}
    for t in tree.find_all(exp.Table):
        name = t.name
        if not name or (not t.db and name.lower() in ctes):
            continue
        key = ((t.catalog or None), (t.db or None), name)
        tables.setdefault(key, set())
        aliases[(t.alias or name).lower()] = key
        aliases[name.lower()] = key
    single = next(iter(tables)) if len(tables) == 1 else None
    for col in tree.find_all(exp.Column):
        if isinstance(col.this, exp.Star):
            continue
        key = aliases.get(col.table.lower()) if col.table else single
        if key:
            tables[key].add(col.name.lower())
    return [{"database": d, "schema": s, "table": n, "columns": sorted(cols)} for (d, s, n), cols in tables.items()]


def _merge(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per relation, columns united."""
    out: dict[tuple, dict[str, Any]] = {}
    for t in tables:
        key = tuple((t.get(k) or "").lower() for k in ("database", "schema", "table"))
        cur = out.setdefault(key, {"database": t.get("database"), "schema": t.get("schema"), "table": t["table"],
                                   "columns": []})
        cur["columns"] = sorted(set(cur["columns"]) | {c.lower() for c in t.get("columns") or [] if c})
    return list(out.values())


# ---- connectors -----------------------------------------------------------------------------
# fetch() returns [{external_id, name, url, owner, folder, description, kind, granularity,
#                   charts: [{name, tables: [{database, schema, table, columns}]}]}]

class Connector:
    kind = ""
    label = ""
    fields: list[dict[str, Any]] = []

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg

    def fetch(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def get(self, key: str) -> str:
        return str(self.cfg.get(key) or "").strip()


def _f(name: str, label: str, secret: bool = False, required: bool = True, placeholder: str = "", help: str = "") -> dict[str, Any]:
    return {"name": name, "label": label, "secret": secret, "required": required, "placeholder": placeholder, "help": help}


class Metabase(Connector):
    kind = "metabase"
    label = "Metabase"
    fields = [
        _f("url", "Metabase address", placeholder="https://metabase.example.com"),
        _f("api_key", "API key", secret=True, required=False, help="Admin > Settings > Authentication > API keys. Or use a username and password."),
        _f("username", "Username", required=False), _f("password", "Password", secret=True, required=False),
    ]

    def __init__(self, cfg):
        super().__init__(cfg)
        self.base = self.get("url").rstrip("/")
        self.headers: dict[str, str] = {}
        self._tables: dict[int, dict[str, Any]] | None = None
        self._fields: dict[int, dict[str, Any]] = {}
        self._cards: dict[int, dict[str, Any]] = {}
        self._dbs: dict[int, str] = {}

    def _login(self) -> None:
        if self.get("api_key"):
            self.headers = {"X-API-KEY": self.get("api_key")}
            return
        res = _request("POST", f"{self.base}/api/session", body={"username": self.get("username"), "password": self.get("password")})
        self.headers = {"X-Metabase-Session": (res or {}).get("id", "")}

    def _api(self, path: str) -> Any:
        return _request("GET", f"{self.base}/api/{path}", self.headers)

    def _table(self, tid: int) -> dict[str, Any] | None:
        if self._tables is None:
            data = self._api("table")
            self._tables = {t["id"]: t for t in (data.get("data") if isinstance(data, dict) else data) or []}
        return self._tables.get(tid)

    def _field(self, fid: int) -> dict[str, Any] | None:
        if fid not in self._fields:
            try:
                self._fields[fid] = self._api(f"field/{fid}")
            except BIError:
                self._fields[fid] = {}
        return self._fields[fid] or None

    def _database(self, db_id: Any) -> str | None:
        if not self._dbs:
            try:
                data = self._api("database")
                self._dbs = {d["id"]: d.get("name") for d in (data.get("data") if isinstance(data, dict) else data) or []}
            except BIError:
                self._dbs = {-1: None}
        return self._dbs.get(db_id)

    def _query_tables(self, query: Any, depth: int = 0) -> list[dict[str, Any]]:
        """Tables and fields an MBQL query (any Metabase version) or native query reads."""
        if not isinstance(query, dict):
            return []
        out: list[dict[str, Any]] = []
        native = None
        if isinstance(query.get("native"), dict):
            native = query["native"].get("query")
        for stage in query.get("stages") or []:
            if isinstance(stage, dict) and stage.get("native"):
                native = stage["native"]
        if isinstance(native, str):
            return parse_sql(native)
        used: dict[int, set[str]] = {}
        sources: set[int] = set()
        cards: set[int] = set()

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                st = node.get("source-table")
                if isinstance(st, int):
                    sources.add(st)
                elif isinstance(st, str) and st.startswith("card__") and st[6:].isdigit():
                    cards.add(int(st[6:]))
                sc = node.get("source-card")
                if isinstance(sc, int):
                    cards.add(sc)
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                if node and node[0] == "field":
                    fid = next((x for x in node[1:] if isinstance(x, int)), None)
                    if fid is not None:
                        used.setdefault(fid, set())
                    return
                for v in node:
                    walk(v)

        walk(query.get("query") if isinstance(query.get("query"), dict) else query)
        by_table: dict[int, set[str]] = {s: set() for s in sources}
        for fid in used:
            f = self._field(fid)
            if f and isinstance(f.get("table_id"), int):
                by_table.setdefault(f["table_id"], set()).add(str(f.get("name") or "").lower())
        for tid, cols in by_table.items():
            t = self._table(tid)
            if t:
                out.append({"database": self._database(t.get("db_id")), "schema": t.get("schema"), "table": t["name"],
                            "columns": sorted(c for c in cols if c)})
        if depth < 3:
            for cid in cards:
                card = self._card(cid)
                if card:
                    out.extend(self._query_tables(card.get("dataset_query"), depth + 1))
        return out

    def _card(self, cid: int) -> dict[str, Any] | None:
        if cid not in self._cards:
            try:
                self._cards[cid] = self._api(f"card/{cid}")
            except BIError:
                self._cards[cid] = {}
        return self._cards[cid] or None

    def fetch(self) -> list[dict[str, Any]]:
        self._login()
        listing = self._api("dashboard")
        listing = listing.get("data") if isinstance(listing, dict) else listing
        out = []
        for item in listing or []:
            if item.get("archived"):
                continue
            d = self._api(f"dashboard/{item['id']}")
            charts, seen = [], set()
            for dc in d.get("dashcards") or d.get("ordered_cards") or []:
                card = dc.get("card") or {}
                if not card.get("id") or card["id"] in seen:
                    continue
                seen.add(card["id"])
                full = self._card(card["id"]) or card
                charts.append({"name": full.get("name") or f"Card {card['id']}",
                               "tables": _merge(self._query_tables(full.get("dataset_query")))})
            creator = d.get("creator") or {}
            out.append({
                "external_id": d["id"], "name": d.get("name") or f"Dashboard {d['id']}",
                "url": f"{self.base}/dashboard/{d['id']}", "owner": creator.get("common_name") or creator.get("email"),
                "folder": (d.get("collection") or {}).get("name"), "description": d.get("description"),
                "kind": "dashboard", "granularity": "column", "charts": charts,
            })
        return out


class Superset(Connector):
    kind = "superset"
    label = "Apache Superset"
    fields = [_f("url", "Superset address", placeholder="https://superset.example.com"),
              _f("username", "Username"), _f("password", "Password", secret=True)]

    def __init__(self, cfg):
        super().__init__(cfg)
        self.base = self.get("url").rstrip("/")
        self.headers: dict[str, str] = {}
        self._datasets: dict[int, dict[str, Any]] = {}

    def _api(self, path: str) -> Any:
        return _request("GET", f"{self.base}/api/v1/{path}", self.headers)

    def _dataset(self, did: int) -> dict[str, Any]:
        if did not in self._datasets:
            try:
                self._datasets[did] = (self._api(f"dataset/{did}") or {}).get("result") or {}
            except BIError:
                self._datasets[did] = {}
        return self._datasets[did]

    @staticmethod
    def _used_columns(form: dict[str, Any]) -> set[str]:
        out: set[str] = set()

        def add(v: Any) -> None:
            if isinstance(v, str):
                out.add(v.lower())
            elif isinstance(v, dict):
                col = v.get("column")
                if isinstance(col, dict) and col.get("column_name"):
                    out.add(str(col["column_name"]).lower())
                elif isinstance(v.get("column_name"), str):
                    out.add(v["column_name"].lower())
                elif isinstance(v.get("subject"), str) and v.get("expressionType") != "SQL":
                    out.add(v["subject"].lower())
            elif isinstance(v, list):
                for x in v:
                    add(x)

        for key in ("groupby", "columns", "x_axis", "series", "entity", "metrics", "metric", "all_columns",
                    "adhoc_filters", "granularity_sqla", "temporal_columns_lookup", "order_by_cols"):
            if key in form and key != "temporal_columns_lookup":
                add(form[key])
        return out

    def fetch(self) -> list[dict[str, Any]]:
        res = _request("POST", f"{self.base}/api/v1/security/login",
                       body={"username": self.get("username"), "password": self.get("password"), "provider": "db", "refresh": False})
        self.headers = {"Authorization": f"Bearer {(res or {}).get('access_token', '')}"}
        dashboards, page = [], 0
        while True:
            data = self._api(f"dashboard/?q=(page:{page},page_size:100)") or {}
            dashboards += data.get("result") or []
            if not data.get("result") or len(dashboards) >= int(data.get("count") or 0):
                break
            page += 1
        out = []
        for d in dashboards:
            charts = []
            for ch in (self._api(f"dashboard/{d['id']}/charts") or {}).get("result") or []:
                form = ch.get("form_data") or {}
                ds = str(form.get("datasource") or "")
                did = int(ds.split("__")[0]) if ds.split("__")[0].isdigit() else ch.get("datasource_id")
                if not isinstance(did, int):
                    continue
                dataset = self._dataset(did)
                used = self._used_columns(form)
                if dataset.get("sql"):  # virtual dataset: the physical tables are in its SQL
                    tables = parse_sql(dataset["sql"])
                elif dataset.get("table_name"):
                    tables = [{"database": (dataset.get("database") or {}).get("database_name"),
                               "schema": dataset.get("schema"), "table": dataset["table_name"], "columns": sorted(used)}]
                else:
                    tables = []
                charts.append({"name": ch.get("slice_name") or f"Chart {ch.get('id')}", "tables": _merge(tables)})
            owner = d.get("changed_by_name") or " ".join(
                x for x in ((d.get("created_by") or {}).get(k) for k in ("first_name", "last_name")) if x) or None
            out.append({"external_id": d["id"], "name": d.get("dashboard_title") or f"Dashboard {d['id']}",
                        "url": f"{self.base}{d.get('url') or '/superset/dashboard/' + str(d['id']) + '/'}",
                        "owner": owner, "folder": None, "description": None, "kind": "dashboard",
                        "granularity": "column", "charts": charts})
        return out


_M_ITEM = re.compile(r'\[\s*Schema\s*=\s*"((?:[^"]|"")+)"\s*,\s*Item\s*=\s*"((?:[^"]|"")+)"\s*\]', re.I)
_M_SQL = re.compile(r'(?:Query\s*=\s*|Value\.NativeQuery\([^,]+,\s*)"((?:[^"]|"")*)"', re.I)


def parse_m_expression(expr: str) -> list[dict[str, Any]]:
    """Warehouse tables a Power Query (M) expression reads: navigation steps like
    {[Schema="analytics",Item="orders"]}[Data] and native SQL given to Value.NativeQuery or Query=."""
    tables = [{"database": None, "schema": s.replace('""', '"'), "table": i.replace('""', '"'), "columns": []}
              for s, i in _M_ITEM.findall(expr or "")]
    for sql in _M_SQL.findall(expr or ""):
        sql = sql.replace('""', '"').replace("#(lf)", "\n").replace("#(tab)", " ")
        if re.match(r"\s*(select|with)\b", sql, re.I):
            tables += parse_sql(sql)
    return tables


class PowerBI(Connector):
    kind = "powerbi"
    label = "Power BI"
    fields = [
        _f("tenant_id", "Tenant ID", placeholder="Microsoft Entra directory (tenant) ID"),
        _f("client_id", "Client (application) ID"), _f("client_secret", "Client secret", secret=True),
        _f("workspace_ids", "Workspace IDs", required=False, help="Comma-separated. Leave empty for every workspace the service principal can read."),
    ]

    def __init__(self, cfg):
        super().__init__(cfg)
        self.api = (self.get("api_url") or "https://api.powerbi.com/v1.0/myorg").rstrip("/")
        self.auth = (self.get("auth_url") or "https://login.microsoftonline.com").rstrip("/")
        self.web = (self.get("web_url") or "https://app.powerbi.com").rstrip("/")
        self.headers: dict[str, str] = {}

    def _login(self) -> None:
        res = _request("POST", f"{self.auth}/{self.get('tenant_id')}/oauth2/v2.0/token", form={
            "grant_type": "client_credentials", "client_id": self.get("client_id"),
            "client_secret": self.get("client_secret"), "scope": "https://analysis.windows.net/powerbi/api/.default"})
        self.headers = {"Authorization": f"Bearer {(res or {}).get('access_token', '')}"}

    def _scan(self, ids: list[str]) -> list[dict[str, Any]]:
        out = []
        for i in range(0, len(ids), 100):
            started = _request("POST", f"{self.api}/admin/workspaces/getInfo?lineage=True&datasourceDetails=True"
                                       "&datasetSchema=True&datasetExpressions=True", self.headers,
                               body={"workspaces": ids[i:i + 100]})
            scan = (started or {}).get("id")
            if not scan:
                raise BIError("Power BI did not start a workspace scan")
            for _ in range(60):
                status = (_request("GET", f"{self.api}/admin/workspaces/scanStatus/{scan}", self.headers) or {}).get("status")
                if status == "Succeeded":
                    break
                if status == "Failed":
                    raise BIError("The Power BI workspace scan failed")
                time.sleep(2)
            else:
                raise BIError("The Power BI workspace scan did not finish in time")
            out += (_request("GET", f"{self.api}/admin/workspaces/scanResult/{scan}", self.headers) or {}).get("workspaces") or []
        return out

    @staticmethod
    def _dataset_upstream(ds: dict[str, Any]) -> list[dict[str, Any]]:
        tables = []
        for t in ds.get("tables") or []:
            cols = [c["name"].lower() for c in t.get("columns") or [] if c.get("name") and c.get("columnType") != "Calculated"]
            for src in t.get("source") or []:
                for ref in parse_m_expression(src.get("expression") or ""):
                    tables.append({**ref, "columns": sorted(set(ref["columns"]) | set(cols))})
        return _merge(tables)

    def fetch(self) -> list[dict[str, Any]]:
        self._login()
        ids = [w.strip() for w in self.get("workspace_ids").split(",") if w.strip()]
        if not ids:
            ids = [w["id"] for w in _request("GET", f"{self.api}/admin/workspaces/modified?excludePersonalWorkspaces=True", self.headers) or []]
        out = []
        for ws in self._scan(ids):
            datasets = {d["id"]: d for d in ws.get("datasets") or []}
            reports = {r["id"]: r for r in ws.get("reports") or []}
            for r in reports.values():
                ds = datasets.get(r.get("datasetId"))
                out.append({"external_id": r["id"], "name": r.get("name"), "kind": "report", "granularity": "dataset",
                            "url": f"{self.web}/groups/{ws['id']}/reports/{r['id']}",
                            "owner": r.get("createdBy") or r.get("modifiedBy"), "folder": ws.get("name"), "description": None,
                            "charts": [{"name": ds.get("name") or "Dataset", "tables": self._dataset_upstream(ds)}] if ds else []})
            for d in ws.get("dashboards") or []:
                dsids = {t.get("datasetId") or (reports.get(t.get("reportId")) or {}).get("datasetId") for t in d.get("tiles") or []}
                charts = [{"name": datasets[i].get("name") or "Dataset", "tables": self._dataset_upstream(datasets[i])}
                          for i in dsids if i in datasets]
                out.append({"external_id": d["id"], "name": d.get("displayName") or d.get("name"), "kind": "dashboard",
                            "granularity": "dataset", "url": f"{self.web}/groups/{ws['id']}/dashboards/{d['id']}",
                            "owner": None, "folder": ws.get("name"), "description": None, "charts": charts})
        return out


CONNECTORS: dict[str, type[Connector]] = {c.kind: c for c in (Metabase, Superset, PowerBI)}
MAX_SYNC_MINUTES = 7 * 24 * 60


# ---- connections ----------------------------------------------------------------------------

def kinds() -> list[dict[str, Any]]:
    return [{"kind": c.kind, "label": c.label, "fields": c.fields} for c in CONNECTORS.values()]


def _secret_fields(kind: str) -> set[str]:
    return {f["name"] for f in CONNECTORS[kind].fields if f["secret"]}


def validate(kind: str, cfg: dict[str, Any], old: dict[str, Any] | None = None) -> dict[str, Any]:
    if kind not in CONNECTORS:
        raise BIError(f"BI tool must be one of {', '.join(CONNECTORS)}")
    old = old or {}
    secret = _secret_fields(kind)
    known = {f["name"] for f in CONNECTORS[kind].fields}
    out: dict[str, Any] = {}
    for key, value in cfg.items():
        if key not in known:
            continue
        if key in secret:
            if value in (None, "", MASK):
                value = old.get(key)
            elif not secrets_store.is_ref(value):
                value = vault.encrypt(str(value).strip())
            else:
                try:
                    secrets_store.check(value)
                except secrets_store.SecretError as exc:
                    raise BIError(str(exc)) from exc
        elif isinstance(value, str):
            value = value.strip()
        if value not in (None, ""):
            out[key] = value
    for f in CONNECTORS[kind].fields:
        if f["required"] and not out.get(f["name"]):
            raise BIError(f"{f['label']} is required")
    url = out.get("url")
    if url and not re.match(r"^https?://", url):
        raise BIError("The address must start with https:// (or http:// for a tool on your own network)")
    if kind == "metabase" and not out.get("api_key") and not (out.get("username") and out.get("password")):
        raise BIError("Give a Metabase API key, or a username and password")
    return out


def public(conn: dict[str, Any]) -> dict[str, Any]:
    secret = _secret_fields(conn["kind"])
    cfg = {k: (MASK if k in secret and v and not secrets_store.is_ref(v) else v) for k, v in (conn.get("config") or {}).items()}
    return {**conn, "config": cfg}


def _plain(cfg: dict[str, Any], kind: str) -> dict[str, Any]:
    secret = _secret_fields(kind)
    out = {}
    for k, v in cfg.items():
        if k in secret and v:
            v = str(secrets_store.resolve(v)) if secrets_store.is_ref(v) else (vault.decrypt(v) or "")
        out[k] = v
    return out


def connector(conn: dict[str, Any]) -> Connector:
    try:
        return CONNECTORS[conn["kind"]](_plain(conn["config"], conn["kind"]))
    except secrets_store.SecretError as exc:
        raise BIError(str(exc)) from exc


def test(conn: dict[str, Any]) -> dict[str, Any]:
    items = connector(conn).fetch()
    return {"dashboards": len(items), "charts": sum(len(d["charts"]) for d in items)}


# ---- matching dashboards to dbt nodes ---------------------------------------------------------

def _keys(database: str | None, schema: str | None, name: str | None) -> list[str]:
    parts = [p.strip('"`[]').lower() for p in (database, schema, name) if p]
    keys = [".".join(parts)]
    if len(parts) >= 2:
        keys.append(".".join(parts[-2:]))
    return keys


class Index:
    """Relation names of a project's models, sources, seeds and snapshots, for matching BI tables."""

    def __init__(self, project: dict[str, Any]):
        self.m = artifacts.manifest(project) or {}
        self.cat = artifacts.catalog(project)
        self.nodes = artifacts.all_nodes(self.m) if self.m else {}
        self.by_rel: dict[str, str] = {}
        self.by_name: dict[str, list[str]] = {}
        ordered = sorted(self.nodes.items(), key=lambda kv: kv[1].get("resource_type") != "source")
        for uid, n in ordered:
            if n.get("resource_type") not in ("model", "source", "seed", "snapshot"):
                continue
            name = (n.get("alias") or n.get("identifier") or n.get("name") or "").lower()
            for key in _keys(n.get("database"), n.get("schema"), name):
                self.by_rel.setdefault(key, uid)
            self.by_name.setdefault(name, []).append(uid)
        self._cols: dict[str, list[str] | None] = {}

    def find(self, t: dict[str, Any]) -> str | None:
        name = (t.get("table") or "").lower()
        if t.get("schema"):
            for key in _keys(t.get("database"), t["schema"], name):
                if key in self.by_rel:
                    return self.by_rel[key]
            return None
        hits = self.by_name.get(name) or []
        return hits[0] if len(hits) == 1 else None  # a bare name must be unambiguous

    def columns(self, uid: str) -> list[str] | None:
        """Lower-case column names, or None when nothing is known about them."""
        if uid not in self._cols:
            cols = [c["name"].lower() for c in artifacts.node_columns(self.m, self.cat, uid)]
            self._cols[uid] = cols or None
        return self._cols[uid]


def resolve(project: dict[str, Any], d: dict[str, Any], index: Index | None = None) -> dict[str, Any]:
    """The dashboard with its upstream matched to nodes: which models it reads and which of the
    columns it uses are missing from them."""
    idx = index or Index(project)
    upstream: dict[str, dict[str, Any]] = {}
    external: list[dict[str, Any]] = []
    for chart in d["charts"]:
        for t in chart["tables"]:
            uid = idx.find(t)
            label = ".".join(p for p in (t.get("schema"), t["table"]) if p)
            if not uid:
                if not any(e["relation"] == label for e in external):
                    external.append({"relation": label, "charts": []})
                next(e for e in external if e["relation"] == label)["charts"].append(chart["name"])
                continue
            node = idx.nodes[uid]
            u = upstream.setdefault(uid, {"unique_id": uid, "name": node.get("name"), "resource_type": node.get("resource_type"),
                                          "relation": label, "columns": {}, "charts": []})
            u["charts"].append(chart["name"])
            for c in t.get("columns") or []:
                u["columns"].setdefault(c, [])
            known = idx.columns(uid)
            for c in u["columns"]:
                u["columns"][c] = "unknown" if known is None else ("ok" if c in known else "missing")
    ups = []
    for u in upstream.values():
        u["charts"] = sorted(set(u["charts"]))
        u["columns"] = [{"name": c, "status": s} for c, s in sorted(u["columns"].items())]
        u["missing"] = [c["name"] for c in u["columns"] if c["status"] == "missing"]
        ups.append(u)
    missing = [(u["name"], c) for u in ups for c in u["missing"]]
    status = "broken" if missing else "ok" if ups else "external"
    return {"id": d["id"], "connection_id": d["connection_id"], "external_id": d["external_id"], "name": d["name"],
            "url": d.get("url"), "owner": d.get("owner"), "folder": d.get("folder"), "description": d.get("description"),
            "kind": d["kind"], "granularity": d["granularity"], "charts": len(d["charts"]), "synced_at": d["synced_at"],
            "status": status, "upstream": ups, "external": external,
            "issues": [f"{c} is not a column of {n}" for n, c in missing]}


_resolved_cache: dict[Any, list[dict[str, Any]]] = {}


def resolved(project: dict[str, Any], main_id: int | None = None) -> list[dict[str, Any]]:
    rows = store.list_bi_dashboards(main_id or project["id"])
    if not rows:
        return []
    try:
        mtime = (artifacts.target_dir(project) / "manifest.json").stat().st_mtime
    except OSError:
        mtime = 0.0
    key = (str(artifacts.target_dir(project)), mtime, tuple((d["id"], d["synced_at"]) for d in rows))
    if key not in _resolved_cache:
        if len(_resolved_cache) > 32:
            _resolved_cache.clear()
        idx = Index(project)
        _resolved_cache[key] = [resolve(project, d, idx) for d in rows]
    return _resolved_cache[key]


# ---- lineage, contracts ------------------------------------------------------------------------

def node_id(d: dict[str, Any]) -> str:
    return f"{NODE_PREFIX}{d['connection_id']}.{d['external_id']}"


def graph_extras(project: dict[str, Any], manifest: dict[str, Any] | None = None,
                 main_id: int | None = None) -> tuple[dict[str, dict], list[dict]]:
    """Dashboard nodes, and the edges from the models, sources and seeds each one reads."""
    items = resolved(project, main_id)
    conns = {c["id"]: c for c in store.list_bi_connections(main_id or project["id"])}
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    for d in items:
        uid = node_id(d)
        nodes[uid] = {
            "unique_id": uid, "name": d["name"], "label": conns.get(d["connection_id"], {}).get("name"),
            "resource_type": "bi_dashboard", "description": d.get("description") or f"{d['kind']} in {conns.get(d['connection_id'], {}).get('name', 'a BI tool')}",
            "schema": None, "path": d.get("url"), "url": d.get("url"), "materialized": f"{d['kind']} · {d['status']}",
            "tags": [], "column_count": 0, "relation_name": None, "source_name": None, "bi_status": d["status"],
            "owner": d.get("owner"),
        }
        edges += [{"source": u["unique_id"], "target": uid} for u in d["upstream"]]
    return nodes, edges


def readers(project_id: int, uid: str, project: dict[str, Any] | None = None,
            known: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Dashboards that read a node, in the shape of data contract consumers. ``known``: what ``resolved`` returned, for
    callers that ask about many nodes."""
    if known is None:
        if project is None or not store.list_bi_dashboards(project_id):
            return []
        known = resolved(project, project_id)
    out = []
    for d in known:
        if any(u["unique_id"] == uid for u in d["upstream"]):
            out.append({"unique_id": node_id(d), "name": d["name"], "type": "bi_dashboard", "owner": d.get("owner"),
                        "team": None, "url": d.get("url")})
    return out


def dashboards_using(project: dict[str, Any], pairs: set[tuple[str, str]], main_id: int | None = None) -> list[dict[str, Any]]:
    """Dashboards that read any of these (node, column) pairs, for the column lineage view."""
    out = []
    for d in resolved(project, main_id):
        hits = sorted({f"{u['name']}.{c['name']}" for u in d["upstream"] for c in u["columns"]
                       if (u["unique_id"], c["name"]) in pairs})
        if hits:
            out.append({"id": d["id"], "name": d["name"], "url": d.get("url"), "columns": hits, "kind": d["kind"],
                        "unique_id": node_id(d)})
    return out


# ---- PR impact -----------------------------------------------------------------------------------

def reached(base: dict[str, Any] | None, head: dict[str, Any], changed: set[str]) -> dict[str, str]:
    """Every node behind a changed one, with that changed node."""
    children: dict[str, set[str]] = {}
    for src in (head, base or {}):
        for k, v in (src.get("child_map") or {}).items():
            children.setdefault(k, set()).update(v)
    reach: dict[str, str] = {}
    for root in changed:
        stack = [root]
        while stack:
            cur = stack.pop()
            for ch in children.get(cur, ()):
                if ch not in reach and ch not in changed:
                    reach[ch] = root
                    stack.append(ch)
    return reach


def affected(project: dict[str, Any], result: dict[str, Any], base: dict[str, Any] | None, head: dict[str, Any],
             main_id: int | None = None) -> list[dict[str, Any]]:
    """Dashboards that a change reads through, from an impact result. A dashboard is `breaking` when
    a model it reads is removed or a documented column it uses is dropped, otherwise `affected`."""
    rows = store.list_bi_dashboards(main_id or project["id"])
    if not rows:
        return []
    base_nodes = artifacts.all_nodes(base) if base else {}
    head_nodes = artifacts.all_nodes(head)
    changed = {m["unique_id"]: m for m in result.get("modified", [])}
    reach = reached(base, head, set(changed))  # a dashboard behind a changed model is affected too
    head_idx = _ManifestIndex(head)
    out = []
    for d in rows:
        hits, breaking = [], []
        for chart in d["charts"]:
            for t in chart["tables"]:
                uid = head_idx.find(t) or _ManifestIndex(base or {}).find(t)
                if not uid:
                    continue
                via = uid if uid in changed else reach.get(uid)
                if not via:
                    continue
                ch = changed.get(uid)
                used = [c for c in t.get("columns") or []]
                reason = None
                if ch and ch["change"] == "removed":
                    reason = f"{ch['name']} is removed"
                elif ch and ch["change"] == "modified":
                    b, h = base_nodes.get(uid) or {}, head_nodes.get(uid) or {}
                    lost = [c for c in used if c in {x.lower() for x in b.get("columns") or {}}
                            and c not in {x.lower() for x in h.get("columns") or {}}]
                    if lost:
                        reason = f"{ch['name']} no longer documents {', '.join(lost)}, which {chart['name']} uses"
                hits.append({"unique_id": uid, "via": via})
                if reason:
                    breaking.append(reason)
        if hits:
            out.append({"id": d["id"], "name": d["name"], "url": d.get("url"), "kind": d["kind"], "owner": d.get("owner"),
                        "unique_id": node_id(d), "severity": "breaking" if breaking else "affected",
                        "reasons": sorted(set(breaking)),
                        "models": sorted({(head_nodes.get(h["unique_id"]) or base_nodes.get(h["unique_id"]) or {}).get("name") or h["unique_id"]
                                          for h in hits})})
    out.sort(key=lambda x: (x["severity"] != "breaking", x["name"]))
    return out


class _ManifestIndex(Index):
    """Index over a bare manifest (no project folder), for comparing two versions of a project."""

    def __init__(self, manifest: dict[str, Any]):
        self.m, self.cat = manifest or {}, None
        self.nodes = artifacts.all_nodes(self.m) if self.m else {}
        self.by_rel, self.by_name, self._cols = {}, {}, {}
        for uid, n in sorted(self.nodes.items(), key=lambda kv: kv[1].get("resource_type") != "source"):
            if n.get("resource_type") not in ("model", "source", "seed", "snapshot"):
                continue
            name = (n.get("alias") or n.get("identifier") or n.get("name") or "").lower()
            for key in _keys(n.get("database"), n.get("schema"), name):
                self.by_rel.setdefault(key, uid)
            self.by_name.setdefault(name, []).append(uid)


def apply_to_impact(result: dict[str, Any], dashboards: list[dict[str, Any]]) -> None:
    """Fold dashboards into an impact result: counts, and breaking entries the CI comment already prints."""
    result["dashboards"] = dashboards
    result.setdefault("counts", {})["dashboards"] = len(dashboards)
    for d in dashboards:
        if d["severity"] == "breaking":
            result.setdefault("breaking", []).append({
                "unique_id": d["unique_id"], "name": d["name"], "reason": f"{'report' if d['kind'] == 'report' else 'dashboard'} would break: " + "; ".join(d["reasons"]),
                "readers": [("report." if d["kind"] == "report" else "dashboard.") + d["name"].replace(".", "_")]})


# ---- exposures --------------------------------------------------------------------------------------

def _slug(text: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", text.lower())).strip("_") or "dashboard"


def export_exposures(project: dict[str, Any], conn_id: int, main_id: int | None = None) -> dict[str, Any]:
    """Write the connection's dashboards as dbt exposures (models/bi_exposures/<name>.yml)."""
    import yaml

    conn = store.get_bi_connection(conn_id)
    if not conn:
        raise BIError("BI connection not found")
    idx = Index(project)
    if not idx.m:
        raise BIError("Build or parse the project first so Eltmo can see its models")
    items = [resolve(project, d, idx) for d in store.list_bi_dashboards(main_id or project["id"], conn_id)]
    exposures, used = [], set()
    for d in items:
        deps = []
        for u in d["upstream"]:
            n = idx.nodes[u["unique_id"]]
            if n.get("resource_type") == "source":
                deps.append(f"source('{n['source_name']}', '{n['name']}')")
            elif n.get("resource_type") in ("model", "seed", "snapshot"):
                deps.append(f"ref('{n['name']}')")
        if not deps:
            continue
        name = _slug(f"{conn['name']}_{d['name']}")
        while name in used:
            name += "_2"
        used.add(name)
        owner = d.get("owner") or "unknown"
        exposures.append({
            "name": name, "label": d["name"], "type": "dashboard" if d["kind"] != "report" else "analysis",
            "maturity": "high", "url": d.get("url"), "description": d.get("description") or f"{d['name']} in {conn['name']}",
            "owner": ({"email": owner} if "@" in owner else {"name": owner}), "depends_on": sorted(deps),
            "meta": {"eltmo_bi_connection": conn["name"], "eltmo_bi_kind": conn["kind"]},
        })
    rel = f"{EXPORT_DIR}/{_slug(conn['name'])}.yml"
    header = ("# Written by Eltmo from the dashboards synced from " + conn["name"] + ".\n"
              "# Run the export again after a sync to refresh it; edit by hand and the next export overwrites it.\n")
    text = header + yaml.safe_dump({"version": 2, "exposures": exposures}, sort_keys=False, width=100)
    # depends_on entries are Jinja-free strings dbt reads as ref()/source() calls
    files.write(project, rel, text)
    return {"path": rel, "exposures": len(exposures), "skipped": len(items) - len(exposures)}


# ---- sync -----------------------------------------------------------------------------------------------

def _normalize(d: dict[str, Any]) -> dict[str, Any]:
    d = dict(d)
    d["name"] = str(d.get("name") or d["external_id"])
    d["charts"] = [{"name": str(c.get("name") or "Chart"), "tables": _merge([t for t in c.get("tables") or [] if t.get("table")])}
                   for c in d.get("charts") or []]
    return d


def sync(conn: dict[str, Any], main_project: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read every dashboard from the BI tool and replace the stored copy. Raises BIError if the tool can't be read
    (the earlier copy stays)."""
    try:
        items = [_normalize(d) for d in connector(conn).fetch()]
    except BIError as exc:
        store.update_bi_connection(conn["id"], last_sync_at=store.now(), last_status="failed", last_error=str(exc))
        raise
    except Exception as exc:  # noqa: BLE001 - a connector bug should not take the page down
        log.exception("BI sync failed for connection %s", conn["id"])
        store.update_bi_connection(conn["id"], last_sync_at=store.now(), last_status="failed", last_error=f"{type(exc).__name__}: {exc}")
        raise BIError(f"The {conn['kind']} connector failed: {exc}") from exc
    store.replace_bi_dashboards(conn["id"], conn["project_id"], items)
    store.update_bi_connection(conn["id"], last_sync_at=store.now(), last_status="ok", last_error=None)
    broken = []
    if main_project is not None:
        try:
            broken = check_broken(main_project, conn["project_id"])
        except Exception:  # noqa: BLE001 - alerts are an addition
            log.exception("BI dashboard check failed for project %s", conn["project_id"])
    return {"dashboards": len(items), "charts": sum(len(d["charts"]) for d in items), "broken": len(broken)}


def check_broken(project: dict[str, Any], project_id: int) -> list[dict[str, Any]]:
    """Dashboards that read a column no longer in the model they read; pages the subscribed channels and
    resolves the page once a dashboard is healthy again."""
    from . import alerts, config

    broken = [d for d in resolved(project, project_id) if d["status"] == "broken"]
    for d in resolved(project, project_id):
        key = f"eltmo-bi-{d['connection_id']}-{d['external_id']}"
        link = f"{config.public_url()}/p/{project_id}/dashboards"
        if d["status"] == "broken":
            alerts.notify(project_id, "dashboard_broken", {
                "action": "trigger", "key": key, "severity": "error", "component": d["name"], "link": link,
                "summary": f"Dashboard {d['name']} reads columns that no longer exist",
                "description": "\n".join(f"• {i}" for i in d["issues"][:10]),
                "details": {"dashboard": d["name"], "owner": d.get("owner") or "unknown", "url": d.get("url") or ""}})
        elif alerts._open_job_page(project_id, key):
            alerts.notify(project_id, "dashboard_broken", {
                "action": "resolve", "key": key, "link": link, "summary": f"Dashboard {d['name']} reads valid columns again"})
    return broken


def maybe_scheduled(main_project_for) -> int:
    """Sync the connections whose interval has passed. `main_project_for` maps a project id to its project."""
    n = 0
    now = datetime.now(timezone.utc)
    for c in store.list_bi_connections():
        mins = int(c.get("sync_minutes") or 0)
        if mins <= 0:
            continue
        last = c.get("last_sync_at")
        try:
            due = not last or datetime.fromisoformat(last) + timedelta(minutes=mins) <= now
        except ValueError:
            due = True
        if due:
            try:
                sync(c, main_project_for(c["project_id"]))
                n += 1
            except BIError as exc:
                log.warning("BI sync of %s failed: %s", c["name"], exc)
    return n


def overview(project: dict[str, Any], main_id: int | None = None) -> dict[str, Any]:
    pid = main_id or project["id"]
    items = resolved(project, pid)
    return {
        "kinds": kinds(),
        "connections": [{**public(c), "dashboards": sum(1 for d in items if d["connection_id"] == c["id"])}
                        for c in store.list_bi_connections(pid)],
        "dashboards": items,
        "counts": {"dashboards": len(items), "broken": sum(1 for d in items if d["status"] == "broken"),
                   "external": sum(1 for d in items if d["status"] == "external")},
    }
