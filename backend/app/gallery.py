"""Source gallery: pick a source, fill in a form, get a working dlt pipeline.

Each source in `CATALOG` describes its form (fields) and has a builder that turns the answers into
the pipeline's Python (ingest/<name>.py), the secrets it needs (saved as environment variables named
the dlt way, SOURCES__<NAME>__<KEY>), and the Python packages it needs (ingest/<name>.requirements.txt).

The generated file is ordinary dlt code that names no destination, so it is edited, reviewed and run
like any hand-written pipeline. Every value from the form reaches the code through `repr()` of a
validated string, never by string splicing, so a form value cannot add code.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from . import files, ingest, store, varsets

PERSONAL = 0  # pseudo environment id: the caller's own variables
LIB_SRC = Path(__file__).parent / "dlt_sources"
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")
HOST = re.compile(r"^[A-Za-z0-9.\-_:\[\]]{1,253}$")
URL = re.compile(r"^https?://[^\s\"'<>]+$")


class GalleryError(ValueError):
    pass


def _f(key: str, label: str, kind: str = "text", **kw: Any) -> dict[str, Any]:
    return {"key": key, "label": label, "type": kind, **kw}


_SQL_FIELDS = lambda port, ssl: [  # noqa: E731
    _f("host", "Host", placeholder="db.example.com", required=True),
    _f("port", "Port", "number", default=port, required=True),
    _f("database", "Database", required=True, placeholder="app_db"),
    _f("user", "User", required=True, help="A read-only user is best."),
    _f("password", "Password", "password", secret=True, required=True),
    *([_f("sslmode", "SSL", "select", default="require", options=["require", "prefer", "disable"],
          help="Use require for managed databases (RDS, Aiven, Supabase...).")] if ssl else []),
    _f("schema", "Schema", default="public" if ssl else "", help="Leave empty for the database's default schema."),
]

_TABLES = _f("tables", "Tables", "lines", placeholder="customers\norders:updated_at",
             help="One per line. Leave empty to copy every table. Add :column to load only new or changed rows "
                  "by that column (for example orders:updated_at); other tables are copied in full each run.")


CATALOG: list[dict[str, Any]] = [
    {"id": "postgres", "label": "PostgreSQL", "group": "Databases",
     "blurb": "Copy tables from a PostgreSQL database, in full or incrementally.",
     "fields": [*_SQL_FIELDS(5432, True), _TABLES]},
    {"id": "postgres_cdc", "label": "PostgreSQL (CDC)", "group": "Databases",
     "blurb": "Change data capture: an initial copy, then only the inserts, updates and deletes, including deletes.",
     "notes": ["The database needs wal_level=logical and a user with the REPLICATION attribute that owns the tables.",
               "Every table needs a primary key.",
               "Eltmo creates a replication slot and a publication. Run the pipeline regularly: an idle "
               "slot makes the server keep WAL files and can fill its disk."],
     "fields": [*_SQL_FIELDS(5432, True)[:6],
                _f("schema", "Schema", default="public", required=True),
                _f("tables", "Tables", "lines", required=True, placeholder="customers\norders",
                   help="One per line. Each needs a primary key."),
                _f("slot", "Replication slot", help="Created on the first run. Default: eltmo_<name>."),
                _f("publication", "Publication", help="Created on the first run. Default: eltmo_<name>_pub.")]},
    {"id": "mysql", "label": "MySQL / MariaDB", "group": "Databases",
     "blurb": "Copy tables from MySQL or MariaDB, in full or incrementally.",
     "fields": [*_SQL_FIELDS(3306, False), _TABLES]},
    {"id": "sql_url", "label": "Other SQL database", "group": "Databases",
     "blurb": "Any database SQLAlchemy supports (SQL Server, Oracle, SQLite, ...). Paste its connection URL.",
     "fields": [_f("url", "Connection URL", "password", secret=True, required=True,
                   placeholder="mssql+pymssql://user:password@host:1433/db",
                   help="Needs the database's Python driver: add it to the pipeline's requirements file."),
                _f("driver", "Python driver package", placeholder="pymssql", help="Added to the requirements file."),
                _f("schema", "Schema"), _TABLES]},
    {"id": "stripe", "label": "Stripe", "group": "SaaS apps",
     "blurb": "Customers, charges, invoices, subscriptions and more from the Stripe API.",
     "fields": [_f("api_key", "Secret or restricted API key", "password", secret=True, required=True,
                   placeholder="sk_live_... or rk_live_...", help="A restricted key with read access is enough."),
                _f("objects", "What to load", "checks", required=True,
                   options=["customers", "charges", "invoices", "subscriptions", "products", "prices",
                            "payment_intents", "refunds", "balance_transactions", "payouts", "disputes"],
                   default=["customers", "charges", "invoices", "subscriptions"]),
                _f("mode", "Each run loads", "select", default="incremental",
                   options=["incremental", "full"],
                   labels={"incremental": "New records since the last run (fast)", "full": "Everything again (catches edits)"})]},
    {"id": "hubspot", "label": "HubSpot", "group": "SaaS apps",
     "blurb": "Contacts, companies, deals and tickets from HubSpot's CRM.",
     "fields": [_f("token", "Private app access token", "password", secret=True, required=True,
                   placeholder="pat-na1-...", help="Create a private app in HubSpot with the crm.objects.*.read scopes."),
                _f("objects", "What to load", "checks", required=True,
                   options=["contacts", "companies", "deals", "tickets", "products", "line_items"],
                   default=["contacts", "companies", "deals"])]},
    {"id": "salesforce", "label": "Salesforce", "group": "SaaS apps",
     "blurb": "Accounts, contacts, opportunities and more through a Salesforce connected app.",
     "notes": ["Create a connected app with the client credentials flow enabled and a run-as user.",
               "Each run loads every record of the chosen objects."],
     "fields": [_f("instance_url", "Instance URL", required=True, placeholder="https://mycompany.my.salesforce.com"),
                _f("client_id", "Consumer key", "password", secret=True, required=True),
                _f("client_secret", "Consumer secret", "password", secret=True, required=True),
                _f("objects", "What to load", "checks", required=True,
                   options=["Account", "Contact", "Lead", "Opportunity", "Case", "User", "Campaign", "Product2"],
                   default=["Account", "Contact", "Opportunity"]),
                _f("extra_objects", "Other objects", "lines", placeholder="MyCustomObject__c",
                   help="API names, one per line.")]},
    {"id": "rest_api", "label": "REST API", "group": "Other",
     "blurb": "Any JSON API: base URL, sign-in, endpoints and paging.",
     "fields": [_f("base_url", "Base URL", required=True, placeholder="https://api.example.com/v1/"),
                _f("auth", "Sign-in", "select", default="none", options=["none", "bearer", "api_key", "basic"],
                   labels={"none": "None", "bearer": "Bearer token", "api_key": "API key in a header",
                           "basic": "Username and password"}),
                _f("token", "Token or API key", "password", secret=True, show_if={"auth": ["bearer", "api_key"]}),
                _f("header", "Header name", default="X-API-Key", show_if={"auth": ["api_key"]}),
                _f("username", "Username", show_if={"auth": ["basic"]}),
                _f("password", "Password", "password", secret=True, show_if={"auth": ["basic"]}),
                _f("endpoints", "Endpoints", "lines", required=True, placeholder="users\norders: /v2/orders",
                   help="One per line: name, or name: path. The name becomes the table."),
                _f("data_selector", "Where the rows are", placeholder="data",
                   help="The JSON key that holds the list of rows, such as data or results. Leave empty if the "
                        "response is the list."),
                _f("paginator", "Paging", "select", default="auto",
                   options=["auto", "json_link", "page_number", "offset", "cursor", "single_page"],
                   labels={"auto": "Detect automatically", "json_link": "Next-page URL in the response",
                           "page_number": "Page numbers", "offset": "Offset and limit",
                           "cursor": "Cursor in the response", "single_page": "No paging"}),
                _f("next_url_path", "Next URL key", placeholder="links.next", show_if={"paginator": ["json_link"]}),
                _f("page_param", "Page parameter", default="page", show_if={"paginator": ["page_number"]}),
                _f("limit_param", "Limit parameter", default="limit", show_if={"paginator": ["offset"]}),
                _f("offset_param", "Offset parameter", default="offset", show_if={"paginator": ["offset"]}),
                _f("page_size", "Page size", "number", default=100, show_if={"paginator": ["offset"]}),
                _f("cursor_path", "Cursor key in the response", placeholder="meta.next_cursor",
                   show_if={"paginator": ["cursor"]}),
                _f("cursor_param", "Cursor parameter", default="cursor", show_if={"paginator": ["cursor"]})]},
]
BY_ID = {s["id"]: s for s in CATALOG}


def public_catalog() -> list[dict[str, Any]]:
    return [{k: v for k, v in s.items()} for s in CATALOG]


# ---- validation -----------------------------------------------------------------------------------

def _val(src: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """The form's answers, checked against the source's fields."""
    out: dict[str, Any] = {}

    def effective(key: str) -> Any:
        return values[key] if values.get(key) not in (None, "") else _default(src, key)

    for fld in src["fields"]:
        key, kind = fld["key"], fld["type"]
        raw = effective(key)
        if kind in ("lines", "checks"):
            items = raw if isinstance(raw, list) else str(raw or "").splitlines()
            raw = [str(i).strip() for i in items if str(i).strip()]
        elif kind == "number":
            try:
                raw = int(raw) if raw not in (None, "") else None
            except (TypeError, ValueError) as exc:
                raise GalleryError(f"{fld['label']} must be a number") from exc
        else:
            raw = str(raw if raw is not None else "").strip()
        cond = fld.get("show_if") or {}
        hidden = any(str(effective(k)) not in allowed for k, allowed in cond.items())
        if fld.get("required") and not raw and not hidden:
            raise GalleryError(f"{fld['label']} is required")
        if kind == "select" and raw and raw not in fld["options"]:
            raise GalleryError(f"{fld['label']} must be one of {', '.join(fld['options'])}")
        if kind == "checks" and any(i not in fld["options"] for i in raw):
            raise GalleryError(f"{fld['label']}: unknown choice")
        out[key] = None if hidden else raw
    return out


def _default(src: dict[str, Any], key: str) -> Any:
    return next((f.get("default") for f in src["fields"] if f["key"] == key), "")


def _host(v: dict[str, Any]) -> str:
    if not HOST.match(v["host"]):
        raise GalleryError("The host is a name or IP address, without a scheme or path")
    return v["host"]


def _ident(label: str, value: str) -> str:
    if not IDENT.match(value):
        raise GalleryError(f"{label} {value!r}: use letters, digits and underscores")
    return value


def _tables(lines: list[str]) -> list[tuple[str, str | None]]:
    out = []
    for line in lines:
        table, _, cursor = line.partition(":")
        out.append((_ident("Table", table.strip()), _ident("Cursor column", cursor.strip()) if cursor.strip() else None))
    return out


def _url(label: str, value: str) -> str:
    if not URL.match(value):
        raise GalleryError(f"{label} must start with https:// (or http://)")
    return value


# ---- code ---------------------------------------------------------------------------------------

def _head(label: str, blurb: str, name: str, dataset: str) -> str:
    return f'''"""{label}.

{blurb}

Generated by the Eltmo source gallery: edit it freely. Eltmo sets the destination and its
credentials from the environment the run uses, so this file names none. Secrets are read from the
environment's variables (SOURCES__{name.upper()}__...), set on the Environments page.
"""
import dlt
'''


def _main(name: str, dataset: str, run: str = "pipeline.run(source)") -> str:
    return f'''

if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="{name}", dataset_name="{dataset}", progress="log")
    print({run})
'''


def _sk(name: str, key: str) -> str:
    return f'dlt.secrets["sources.{name}.{key}"]'


def _sql(src_id: str, name: str, dataset: str, v: dict[str, Any]) -> tuple[str, dict[str, str], list[str]]:
    label = BY_ID[src_id]["label"]
    reqs = ["sqlalchemy>=2.0"]
    if src_id == "sql_url":
        url = v["url"]
        if "://" not in url:
            raise GalleryError("The connection URL looks like dialect://user:password@host/db")
        if v.get("driver"):
            reqs.append(re.sub(r"[^A-Za-z0-9._<>=!~\-\[\]]", "", v["driver"]))
    else:
        port = v["port"] or (5432 if src_id == "postgres" else 3306)
        auth = f"{quote(v['user'], safe='')}:{quote(v['password'], safe='')}"
        if src_id == "postgres":
            url = f"postgresql://{auth}@{_host(v)}:{port}/{quote(v['database'], safe='')}?sslmode={v['sslmode']}"
            reqs.append("psycopg2-binary")
        else:
            url = f"mysql+pymysql://{auth}@{_host(v)}:{port}/{quote(v['database'], safe='')}"
            reqs.append("pymysql")
    tables = _tables(v["tables"])
    schema = _ident("Schema", v["schema"]) if v.get("schema") else None
    cursors = {t: c for t, c in tables if c}
    code = _head(label, f"Copies {'the chosen tables' if tables else 'every table'} of a {label} database.", name, dataset)
    code += "from dlt.sources.sql_database import sql_database\n\n"
    code += f"source = sql_database(\n    credentials={_sk(name, 'credentials')},\n"
    if schema:
        code += f"    schema={schema!r},\n"
    if tables:
        code += f"    table_names={[t for t, _ in tables]!r},  # leave out to copy every table\n"
    code += ")\n\n"
    code += (f"# Tables with a cursor column load only new or changed rows (merged on the primary key);\n"
             f"# every other table is replaced in full on each run.\nCURSORS = {cursors!r}\n\n")
    code += ('for table_name, table in source.resources.items():\n'
             '    cursor = CURSORS.get(table_name)\n'
             '    if cursor:\n'
             '        table.apply_hints(write_disposition="merge", incremental=dlt.sources.incremental(cursor))\n'
             '    else:\n'
             '        table.apply_hints(write_disposition="replace")\n')
    code += _main(name, dataset)
    return code, {"credentials": url}, reqs


def _cdc(name: str, dataset: str, v: dict[str, Any]) -> tuple[str, dict[str, str], list[str]]:
    port = v["port"] or 5432
    url = (f"postgresql://{quote(v['user'], safe='')}:{quote(v['password'], safe='')}@{_host(v)}:{port}/"
           f"{quote(v['database'], safe='')}?sslmode={v['sslmode']}")
    schema = _ident("Schema", v["schema"])
    tables = [_ident("Table", t) for t in v["tables"]]
    slot = _ident("Slot", v.get("slot") or f"eltmo_{name}")
    pub = _ident("Publication", v.get("publication") or f"eltmo_{name}_pub")
    code = _head("PostgreSQL change data capture", "Initial copy of the chosen tables, then only their changes (inserts, "
                 "updates and deletes), read from a logical replication slot.", name, dataset)
    code += f'''from lib.pg_replication import init_replication, replication_resource
from lib.pg_replication.helpers import replication_slot_exists

SLOT = {slot!r}
PUBLICATION = {pub!r}
SCHEMA = {schema!r}
TABLES = {tables!r}


def load(pipeline):
    credentials = {_sk(name, "credentials")}
    first_run = not replication_slot_exists(SLOT, credentials)
    # creates the slot and publication when missing; on the first run it also returns the initial copy
    snapshot = init_replication(
        slot_name=SLOT, pub_name=PUBLICATION, schema_name=SCHEMA, table_names=TABLES,
        credentials=credentials, initial_snapshot="direct" if first_run else None,
    )
    if first_run:
        pipeline.run(snapshot)
    # reads the changes since the last run and moves the slot forward
    return pipeline.run(replication_resource(SLOT, PUBLICATION, credentials=credentials))


if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="{name}", dataset_name="{dataset}", progress="log")
    print(load(pipeline))
'''
    return code, {"credentials": url}, ["psycopg2-binary", "sqlalchemy>=2.0"]


_STRIPE_PAGINATOR = '''

class StripePaginator(BasePaginator):
    """Stripe pages with starting_after=<id of the last object> while has_more is true."""

    def __init__(self):
        super().__init__()
        self._last_id = None

    def update_state(self, response, data=None):
        body = response.json()
        rows = body.get("data") or []
        self._last_id = rows[-1]["id"] if rows else None
        self._has_next_page = bool(body.get("has_more")) and self._last_id is not None

    def update_request(self, request):
        request.params = {**(request.params or {}), "starting_after": self._last_id}
'''

_HUBSPOT_PROPS = {
    "contacts": "firstname,lastname,email,phone,company,lifecyclestage,createdate,lastmodifieddate",
    "companies": "name,domain,industry,city,country,numberofemployees,createdate,hs_lastmodifieddate",
    "deals": "dealname,amount,dealstage,pipeline,closedate,createdate,hs_lastmodifieddate",
    "tickets": "subject,content,hs_pipeline,hs_pipeline_stage,hs_ticket_priority,createdate,hs_lastmodifieddate",
    "products": "name,price,description,createdate,hs_lastmodifieddate",
    "line_items": "name,quantity,price,amount,createdate,hs_lastmodifieddate",
}


def _stripe(name: str, dataset: str, v: dict[str, Any]) -> tuple[str, dict[str, str], list[str]]:
    incremental = v["mode"] == "incremental"
    disposition = "merge" if incremental else "replace"
    code = _head("Stripe", "Objects from the Stripe API: " + ", ".join(v["objects"]) + ".", name, dataset)
    code += "from dlt.sources.helpers.rest_client.paginators import BasePaginator\nfrom dlt.sources.rest_api import rest_api_source\n\n"
    code += _STRIPE_PAGINATOR
    resources = []
    for obj in v["objects"]:
        ep: dict[str, Any] = {"path": obj}
        if incremental:
            ep["params"] = {"created[gte]": {"type": "incremental", "cursor_path": "created", "initial_value": 0}}
        resources.append({"name": obj, "endpoint": ep})
    code += f'''

source = rest_api_source({{
    "client": {{
        "base_url": "https://api.stripe.com/v1/",
        "auth": {{"type": "bearer", "token": {_sk(name, "api_key")}}},
        "paginator": StripePaginator(),
    }},
    "resource_defaults": {{
        "primary_key": "id",
        "write_disposition": "{disposition}",
        "endpoint": {{"data_selector": "data", "params": {{"limit": 100}}}},
    }},
    "resources": {_pp(resources, 4)},
}})
'''
    code += _main(name, dataset)
    return code, {"api_key": v["api_key"]}, []


def _hubspot(name: str, dataset: str, v: dict[str, Any]) -> tuple[str, dict[str, str], list[str]]:
    code = _head("HubSpot", "CRM objects from HubSpot: " + ", ".join(v["objects"]) + ".", name, dataset)
    code += "from dlt.sources.rest_api import rest_api_source\n\n"
    resources = [{"name": o, "endpoint": {"path": f"crm/v3/objects/{o}",
                                         "params": {"properties": _HUBSPOT_PROPS[o]}}} for o in v["objects"]]
    code += f'''source = rest_api_source({{
    "client": {{
        "base_url": "https://api.hubapi.com/",
        "auth": {{"type": "bearer", "token": {_sk(name, "token")}}},
        "paginator": {{"type": "json_link", "next_url_path": "paging.next.link"}},
    }},
    "resource_defaults": {{
        "primary_key": "id",
        "write_disposition": "replace",
        "endpoint": {{"data_selector": "results", "params": {{"limit": 100}}}},
    }},
    "resources": {_pp(resources, 4)},
}})
'''
    code += _main(name, dataset)
    return code, {"token": v["token"]}, []


def _salesforce(name: str, dataset: str, v: dict[str, Any]) -> tuple[str, dict[str, str], list[str]]:
    instance = _url("Instance URL", v["instance_url"]).rstrip("/")
    objects = list(dict.fromkeys([*v["objects"], *[_ident("Object", o) for o in v["extra_objects"]]]))
    code = _head("Salesforce", "Objects from Salesforce: " + ", ".join(objects) + ".", name, dataset)
    code += '''import requests
from dlt.sources.helpers.rest_client.auth import BearerTokenAuth
from dlt.sources.rest_api import rest_api_source


def access_token(instance_url: str) -> str:
    """Client credentials flow of a Salesforce connected app."""
    response = requests.post(
        f"{instance_url}/services/oauth2/token",
        data={
            "grant_type": "client_credentials",
            "client_id": %s,
            "client_secret": %s,
        },
        timeout=60,
    )
    response.raise_for_status()
    return response.json()["access_token"]


''' % (_sk(name, "client_id"), _sk(name, "client_secret"))
    resources = [{"name": o.lower(), "endpoint": {"path": "services/data/v60.0/query",
                                                  "params": {"q": f"SELECT FIELDS(STANDARD) FROM {o}"}}} for o in objects]
    code += f'''INSTANCE_URL = {instance!r}

source = rest_api_source({{
    "client": {{
        "base_url": INSTANCE_URL + "/",
        "auth": BearerTokenAuth(token=access_token(INSTANCE_URL)),
        "paginator": {{"type": "json_link", "next_url_path": "nextRecordsUrl"}},
    }},
    "resource_defaults": {{
        "primary_key": "Id",
        "write_disposition": "replace",
        "endpoint": {{"data_selector": "records"}},
    }},
    "resources": {_pp(resources, 4)},
}})
'''
    code += _main(name, dataset)
    return code, {"client_id": v["client_id"], "client_secret": v["client_secret"]}, []


def _rest(name: str, dataset: str, v: dict[str, Any]) -> tuple[str, dict[str, str], list[str]]:
    base = _url("Base URL", v["base_url"])
    if not base.endswith("/"):
        base += "/"
    auth = v["auth"]
    secrets: dict[str, str] = {}
    client: list[str] = [f"        \"base_url\": {base!r},"]
    if auth == "bearer":
        if not v["token"]:
            raise GalleryError("Token or API key is required")
        secrets["token"] = v["token"]
        client.append(f'        "auth": {{"type": "bearer", "token": {_sk(name, "token")}}},')
    elif auth == "api_key":
        if not v["token"]:
            raise GalleryError("Token or API key is required")
        if not re.match(r"^[A-Za-z0-9\-_]{1,64}$", v["header"] or ""):
            raise GalleryError("Header name: letters, digits, - and _")
        secrets["token"] = v["token"]
        client.append(f'        "auth": {{"type": "api_key", "name": {v["header"]!r}, "api_key": {_sk(name, "token")}, "location": "header"}},')
    elif auth == "basic":
        if not (v["username"] and v["password"]):
            raise GalleryError("Username and password are required")
        secrets["password"] = v["password"]
        client.append(f'        "auth": {{"type": "http_basic", "username": {v["username"]!r}, "password": {_sk(name, "password")}}},')
    pag = v["paginator"]
    if pag == "json_link":
        client.append(f'        "paginator": {{"type": "json_link", "next_url_path": {(v["next_url_path"] or "next")!r}}},')
    elif pag == "page_number":
        client.append(f'        "paginator": {{"type": "page_number", "page_param": {(v["page_param"] or "page")!r}, '
                      '"base_page": 1, "total_path": None, "stop_after_empty_page": True},')
    elif pag == "offset":
        client.append(f'        "paginator": {{"type": "offset", "limit": {v["page_size"] or 100}, "offset_param": '
                      f'{(v["offset_param"] or "offset")!r}, "limit_param": {(v["limit_param"] or "limit")!r}, '
                      '"total_path": None, "stop_after_empty_page": True},')
    elif pag == "cursor":
        if not v["cursor_path"]:
            raise GalleryError("Cursor key in the response is required")
        client.append(f'        "paginator": {{"type": "cursor", "cursor_path": {v["cursor_path"]!r}, "cursor_param": '
                      f'{(v["cursor_param"] or "cursor")!r}}},')
    elif pag == "single_page":
        client.append('        "paginator": "single_page",')
    resources = []
    for line in v["endpoints"]:
        res, _, path = line.partition(":")
        res = _ident("Endpoint name", res.strip())
        path = path.strip().lstrip("/") or res
        if not re.match(r"^[\w\-./{}~%]+$", path):
            raise GalleryError(f"Endpoint path {path!r} has characters that don't belong in a path")
        resources.append({"name": res, "endpoint": {"path": path}})
    endpoint_defaults = f'"data_selector": {v["data_selector"]!r}' if v["data_selector"] else ""
    code = _head("REST API", f"JSON API at {base}", name, dataset)
    code += "from dlt.sources.rest_api import rest_api_source\n\n"
    code += "source = rest_api_source({\n    \"client\": {\n" + "\n".join(client) + "\n    },\n"
    code += f'    "resource_defaults": {{"write_disposition": "replace", "endpoint": {{{endpoint_defaults}}}}},\n'
    code += f'    "resources": {_pp(resources, 4)},\n}})\n'
    code += _main(name, dataset)
    return code, secrets, []


def _pp(obj: Any, indent: int) -> str:
    """Compact, readable repr of nested lists and dicts, one resource per line."""
    pad = " " * indent
    if isinstance(obj, list):
        return "[\n" + "".join(f"{pad}    {item!r},\n" for item in obj) + pad + "]"
    return repr(obj)


BUILDERS: dict[str, Callable[..., tuple[str, dict[str, str], list[str]]]] = {
    "postgres": lambda n, d, v: _sql("postgres", n, d, v),
    "mysql": lambda n, d, v: _sql("mysql", n, d, v),
    "sql_url": lambda n, d, v: _sql("sql_url", n, d, v),
    "postgres_cdc": _cdc, "stripe": _stripe, "hubspot": _hubspot, "salesforce": _salesforce, "rest_api": _rest,
}


# ---- create ---------------------------------------------------------------------------------------

def generate(source_id: str, name: str, dataset: str, values: dict[str, Any]) -> dict[str, Any]:
    src = BY_ID.get(source_id)
    if not src:
        raise GalleryError(f"Unknown source {source_id!r}")
    if not ingest.NAME_OK.match(name or ""):
        raise GalleryError("Name the pipeline in lower_snake_case, e.g. stripe_billing")
    dataset = (dataset or f"raw_{name}").strip()
    if not ingest.NAME_OK.match(dataset):
        raise GalleryError("The dataset (schema) name is lower_snake_case, e.g. raw_stripe")
    code, secrets, reqs = BUILDERS[source_id](name, dataset, _val(src, values))
    compile(code, f"{name}.py", "exec")  # never write code that does not parse
    return {"code": code, "secrets": secrets, "requirements": reqs, "dataset": dataset}


def _save_personal(project_id: int, user: dict[str, Any], name: str, secrets: dict[str, str]) -> None:
    """Secrets for this developer's own runs only (on top of the development environment's variables)."""
    old = store.get_dev_vars(user["id"], project_id)
    keep = [{**v, "value": varsets.MASK if v.get("secret") else v.get("value", "")} for v in old.get("env_vars") or []]
    names = {ingest.env_name(f"sources.{name}.{k}"): val for k, val in secrets.items()}
    keep = [v for v in keep if v["name"] not in names] + [{"name": n, "value": val, "secret": True} for n, val in names.items()]
    store.set_dev_vars(user["id"], project_id, old.get("dbt_vars"), varsets.clean_env_vars(keep, old.get("env_vars")))


def _save_secrets(project_id: int, user: dict[str, Any], name: str, secrets: dict[str, str],
                  env_ids: list[int]) -> list[dict[str, Any]]:
    saved = []
    for env_id in env_ids:
        if env_id == PERSONAL:
            _save_personal(project_id, user, name, secrets)
            saved.append({"id": PERSONAL, "name": "Only me"})
            continue
        env = store.get_environment(env_id)
        if not env or env["project_id"] != project_id:
            raise GalleryError("Unknown environment")
        keep = [{**v, "value": varsets.MASK if v.get("secret") else v.get("value", "")} for v in env.get("env_vars") or []]
        names = {ingest.env_name(f"sources.{name}.{k}"): val for k, val in secrets.items()}
        keep = [v for v in keep if v["name"] not in names]
        keep += [{"name": n, "value": val, "secret": True} for n, val in names.items()]
        store.update_environment(env_id, env_vars=varsets.clean_env_vars(keep, env.get("env_vars")))
        saved.append({"id": env_id, "name": env["name"]})
    return saved


def create(view: dict[str, Any], project: dict[str, Any], user: dict[str, Any], spec: dict[str, Any],
           allowed_envs: set[int]) -> dict[str, Any]:
    """Write the pipeline file, its requirements and (for CDC) the vendored source, and save its secrets."""
    name = (spec.get("name") or "").strip()
    out = generate(spec.get("source") or "", name, spec.get("dataset") or "", spec.get("values") or {})
    rel = f"{ingest.FOLDER}/{name}.py"
    if files.safe_path(view, rel).exists():
        raise GalleryError(f"{rel} already exists: pick another name")
    env_ids = [int(i) for i in spec.get("environments") or []]
    if any(i not in allowed_envs for i in env_ids):
        raise GalleryError("You can save secrets only to environments you manage")
    files.write(view, rel, out["code"])
    reqs = out["requirements"]
    if reqs:
        files.write(view, f"{ingest.FOLDER}/{name}.requirements.txt", "\n".join(reqs) + "\n")
    if spec.get("source") == "postgres_cdc":
        _vendor_pg_replication(view)
    gitignore = files.safe_path(view, f"{ingest.FOLDER}/.gitignore")
    if not gitignore.exists():
        gitignore.write_text("# local dlt secrets: in Eltmo, use the environment's variables instead\n"
                             ".dlt/secrets.toml\n")
    ingest._starter_files(view, name)
    saved = _save_secrets(project["id"], user, name, out["secrets"], env_ids) if env_ids else []
    return {"path": rel, "name": name, "dataset": out["dataset"],
            "secrets": [ingest.env_name(f"sources.{name}.{k}") for k in out["secrets"]],
            "saved_to": saved, "requirements": reqs}


def _vendor_pg_replication(view: dict[str, Any]) -> None:
    dest = Path(view["path"]) / ingest.FOLDER / "lib" / "pg_replication"
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(LIB_SRC / "pg_replication", dest, ignore=shutil.ignore_patterns("__pycache__"))
    init = dest.parent / "__init__.py"
    if not init.exists():
        init.write_text("")
