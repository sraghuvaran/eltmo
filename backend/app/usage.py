"""Usage analytics: who reads which table, so unused models can be found and retired safely.

Two sources feed one daily count per table, user and source:

* ``eltmo``      queries run through Eltmo: the SQL page and the Catalog data preview.
* ``warehouse``  the warehouse's own query log (Snowflake, BigQuery, Databricks, Redshift), read on a
                 schedule. It catches BI tools and notebooks too. Queries by the connection Eltmo and
                 dbt build with are left out, because those are builds, not readers.

PostgreSQL and DuckDB keep no usable per-query log, so there only the Eltmo source is counted.

Only counts are kept, never query text. A table with no readers for the window, no downstream model,
dashboard, metric or exposure that is used, and no registered contract consumer is reported as safe
to retire; anything else says what is in the way.
"""
from __future__ import annotations

import json
import logging
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

import sqlglot
from sqlglot import exp

from . import artifacts, connections, governance, store

log = logging.getLogger("eltmo.usage")

TYPES = ("model", "seed", "snapshot", "source")
DEFAULTS: dict[str, Any] = {
    "enabled": True,           # read the warehouse query log on a schedule
    "unused_days": 60,         # no reads for this long counts as unused
    "every_minutes": 360,
    "backfill_days": 30,       # how far back the first read of the warehouse log goes
    "exclude_users": [],       # warehouse users that build rather than read (the connection's user is always left out)
    "keep_days": 400,
}
_running: set[int] = set()
_lock = threading.Lock()


# ---- settings ---------------------------------------------------------------------------------

def settings(project_id: int) -> dict[str, Any]:
    raw = store.get_setting(f"usage:{project_id}")
    return {**DEFAULTS, **(json.loads(raw) if raw else {})}


def save_settings(project_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    out = settings(project_id)
    for key, default in DEFAULTS.items():
        if key not in fields:
            continue
        value = fields[key]
        if isinstance(default, bool):
            value = bool(value)
        elif key == "exclude_users":
            value = sorted({str(v).strip().lower() for v in (value or []) if str(v).strip()})
        else:
            value = max(1, min(int(value or default), 3650 if key != "every_minutes" else 7 * 24 * 60))
        out[key] = value
    store.set_setting(f"usage:{project_id}", json.dumps(out))
    return out


# ---- reading tables out of SQL -----------------------------------------------------------------

def tables_in(sql: str, dialect: str | None) -> set[tuple[str, str]]:
    """Every table a query reads as ``(schema, name)``, lower case; ``schema`` is empty when not written."""
    try:
        trees = sqlglot.parse(sql, read=dialect or None)
    except Exception:  # noqa: BLE001 - a query we cannot parse is simply not counted
        return set()
    found: set[tuple[str, str]] = set()
    for tree in trees:
        if tree is None:
            continue
        ctes = {c.alias.lower() for c in tree.find_all(exp.CTE) if c.alias}
        for t in tree.find_all(exp.Table):
            name = (t.name or "").lower()
            if not name or (not t.db and name in ctes):
                continue
            found.add(((t.db or "").lower(), name))
    return found


def _relations(m: dict[str, Any]) -> tuple[dict[tuple[str, str], str], dict[str, list[str]]]:
    """(schema, name) -> unique_id, and name -> unique_ids for queries that wrote no schema."""
    exact: dict[tuple[str, str], str] = {}
    by_name: dict[str, list[str]] = defaultdict(list)
    root = (m.get("metadata") or {}).get("project_name")
    for section in ("nodes", "sources"):
        for uid, n in (m.get(section) or {}).items():
            if n.get("resource_type") not in TYPES or not n.get("schema"):
                continue
            if n.get("package_name") not in (root, None) and n.get("resource_type") != "source":
                continue
            name = str(n.get("identifier") or n.get("alias") or n.get("name")).lower()
            exact[(str(n["schema"]).lower(), name)] = uid
            by_name[name].append(uid)
    return exact, by_name


def map_tables(m: dict[str, Any], refs: set[tuple[str, str]]) -> set[str]:
    exact, by_name = _relations(m)
    out: set[str] = set()
    for schema, name in refs:
        if schema and (schema, name) in exact:
            out.add(exact[(schema, name)])
        elif not schema and len(by_name.get(name, [])) == 1:
            out.add(by_name[name][0])
    return out


def _env(project: dict[str, Any]) -> str:
    return (project.get("environment") or {}).get("name") or "Development"


def _dialect(project: dict[str, Any]) -> str | None:
    try:
        return connections.adapter_for(project)[0].dialect
    except Exception:  # noqa: BLE001
        return None


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ---- recording --------------------------------------------------------------------------------

def record_uids(project: dict[str, Any], uids: set[str] | list[str], username: str | None, source: str = "eltmo") -> None:
    """Count one read of each node. Never raises: usage is a side record and must not break a query."""
    try:
        now = datetime.now(timezone.utc)
        for uid in uids:
            store.add_usage(project["id"], _env(project), uid, now.strftime("%Y-%m-%d"), source, username or "",
                            1, now.isoformat(timespec="seconds"))
    except Exception:  # noqa: BLE001
        log.exception("could not record usage")


def record_sql(project: dict[str, Any], sql: str, username: str | None, source: str = "eltmo") -> None:
    try:
        m = artifacts.manifest(project)
        if not m:
            return
        uids = map_tables(m, tables_in(sql, _dialect(project)))
        if uids:
            record_uids(project, uids, username, source)
    except Exception:  # noqa: BLE001
        log.exception("could not record usage of a query")


# ---- warehouse query log -----------------------------------------------------------------------

def _as_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _state_key(project: dict[str, Any]) -> str:
    return f"usage_sync:{project['id']}:{_env(project)}"


def sync_state(project: dict[str, Any]) -> dict[str, Any]:
    raw = store.get_setting(_state_key(project))
    return json.loads(raw) if raw else {}


def sync_warehouse(project: dict[str, Any]) -> dict[str, Any]:
    """Read new queries from the warehouse log and count the tables they read. Returns a short result;
    problems (no privilege on the log, a driver missing) are kept as ``error`` and shown on the page."""
    cfg = settings(project["id"])
    state = sync_state(project)
    now = datetime.now(timezone.utc)
    try:
        adapter, out = connections.adapter_for(project)
    except Exception as exc:  # noqa: BLE001
        return _save_state(project, state, {"supported": False, "error": str(exc)[:300]})
    cursor = _as_utc(state.get("cursor"))
    days = cfg["backfill_days"] if not cursor else max(1, (now - cursor).days + 2)
    sql = adapter.usage_log_sql(out, min(days, 365))
    if not sql:
        return _save_state(project, state, {"supported": False, "error": None})
    try:
        res = connections.query(project, sql, limit=50_000)
    except Exception as exc:  # noqa: BLE001
        return _save_state(project, state, {"supported": True, "error": str(exc)[:300], "at": now.isoformat(timespec="seconds")})
    m = artifacts.manifest(project) or {}
    skip = {str(out.get("user") or "").lower(), *cfg["exclude_users"]} - {""}
    newest = cursor
    counts: dict[tuple[str, str, str], list[Any]] = {}
    read = 0
    for row in res["rows"]:
        at = _as_utc(row.get("start_time"))
        text = str(row.get("query_text") or "")
        user = str(row.get("user_name") or "").lower()
        if not at or (cursor and at <= cursor):
            continue
        newest = at if not newest or at > newest else newest  # the cursor moves past queries we skip, too
        if user in skip or '"app": "dbt"' in text[:300]:
            continue
        read += 1
        for uid in map_tables(m, tables_in(text, adapter.dialect)):
            key = (at.strftime("%Y-%m-%d"), uid, user)
            bucket = counts.setdefault(key, [0, at])
            bucket[0] += 1
            bucket[1] = max(bucket[1], at)
    for (day, uid, user), (n, last) in counts.items():
        store.add_usage(project["id"], _env(project), uid, day, "warehouse", user, n, last.isoformat(timespec="seconds"))
    return _save_state(project, state, {"supported": True, "error": None, "at": now.isoformat(timespec="seconds"),
                                         "cursor": (newest or now).isoformat(timespec="seconds"),
                                         "queries_read": read, "tables_counted": len({k[1] for k in counts})})


def _save_state(project: dict[str, Any], old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    merged = {**old, **new}
    if not new.get("cursor") and old.get("cursor"):
        merged["cursor"] = old["cursor"]
    store.set_setting(_state_key(project), json.dumps(merged))
    return merged


# ---- the report ------------------------------------------------------------------------------

def _dashboard_reads(project: dict[str, Any]) -> dict[str, list[str]]:
    """unique_id -> names of synced BI dashboards that read it."""
    out: dict[str, list[str]] = defaultdict(list)
    try:
        from . import bi

        for d in bi.resolved(project, project["id"]):
            for u in d["upstream"]:
                out[u["unique_id"]].append(d["name"])
    except Exception:  # noqa: BLE001 - dashboards are an addition
        pass
    try:
        from . import reportlineage

        for r in reportlineage.resolved(project):
            for uid in {u["unique_id"] for u in [*r["upstream"], *r["through"]]}:
                out[uid].append(r["title"])
    except Exception:  # noqa: BLE001 - and so are reports
        pass
    return out


def _contract_consumers(project: dict[str, Any]) -> dict[str, list[str]]:
    """unique_id -> consumers registered on contracts that target it."""
    out: dict[str, list[str]] = defaultdict(list)
    try:
        from . import contracts

        people: dict[str, list[str]] = defaultdict(list)
        for c in store.list_consumers(project["id"]):
            people[c["contract"]].append(c["consumer"])
        for c in contracts.discover(project):
            tgt = contracts.target(c["doc"]) if c.get("doc") else None
            if tgt and people.get(c["name"]):
                out[tgt].extend(people[c["name"]])
    except Exception:  # noqa: BLE001
        pass
    return out


def _source(row: dict[str, Any]) -> str:
    return "eltmo" if row["source"] == "datakiln" else row["source"]  # rows from before the rename


def totals(project: dict[str, Any], days: int) -> dict[str, dict[str, Any]]:
    """Per unique_id: queries, users, last read and a split by source, over the last ``days`` days."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    out: dict[str, dict[str, Any]] = {}
    for r in store.usage_rows(project["id"], _env(project), since):
        t = out.setdefault(r["uid"], {"queries": 0, "users": set(), "last": None, "sources": defaultdict(int)})
        t["queries"] += r["queries"]
        if r["username"]:
            t["users"].add(r["username"])
        t["sources"][_source(r)] += r["queries"]
        stamp = r.get("last_at") or r["day"]
        if not t["last"] or stamp > t["last"]:
            t["last"] = stamp
    return out


def report(project: dict[str, Any], days: int | None = None) -> dict[str, Any]:
    cfg = settings(project["id"])
    days = days or cfg["unused_days"]
    m = artifacts.manifest(project)
    state = sync_state(project)
    first = store.usage_first_day(project["id"], _env(project))
    try:
        adapter, _ = connections.adapter_for(project)
        log_supported = adapter.usage_log_sql({}, 1) is not None
    except Exception:  # noqa: BLE001
        log_supported = False
    head = {"environment": _env(project), "days": days, "settings": cfg, "tracking_since": first,
            "warehouse_log": {"supported": log_supported, "last_sync": state.get("at"), "error": state.get("error"),
                              "queries_read": state.get("queries_read")}}
    if not m:
        return {**head, "nodes": [], "counts": {"tracked": 0, "queried": 0, "unused": 0, "retirable": 0}, "top_users": [],
                "enough_history": False}
    use = totals(project, days)
    groups = m.get("groups") or {}
    root = (m.get("metadata") or {}).get("project_name")
    children = m.get("child_map") or {}
    all_nodes = artifacts.all_nodes(m)
    dashboards = _dashboard_reads(project)
    consumers = _contract_consumers(project)
    memo: dict[str, bool] = {}

    def reads(uid: str) -> int:
        return use.get(uid, {}).get("queries", 0)

    def kids(uid: str) -> list[str]:
        return [c for c in children.get(uid, []) if not c.startswith(("test.", "unit_test."))]

    def needed(uid: str, seen: frozenset = frozenset()) -> bool:
        """Something downstream still depends on this: a read downstream, a dashboard, a metric or exposure."""
        if uid in memo:
            return memo[uid]
        if uid in seen:
            return False
        yes = False
        for c in kids(uid):
            kind = c.split(".")[0]
            if kind in ("exposure", "metric", "semantic_model", "saved_query") or dashboards.get(c) or reads(c) or needed(c, seen | {uid}):
                yes = True
                break
        memo[uid] = yes
        return yes

    nodes = []
    users: dict[str, int] = defaultdict(int)
    for uid, n in all_nodes.items():
        if n.get("resource_type") not in TYPES:
            continue
        if n.get("resource_type") != "source" and n.get("package_name") != root:
            continue
        t = use.get(uid, {})
        own = governance.ownership(n, groups)
        q = t.get("queries", 0)
        blockers: list[str] = []
        if not q:
            direct = [c.split(".")[-1] for c in kids(uid)]
            if dashboards.get(uid):
                blockers.append("Read by dashboard " + ", ".join(sorted(set(dashboards[uid]))[:3]))
            if any(c.split(".")[0] in ("exposure", "metric", "semantic_model", "saved_query") for c in kids(uid)):
                blockers.append("Used by an exposure or metric")
            elif needed(uid):
                blockers.append("Feeds models that are still read")
            if consumers.get(uid):
                blockers.append("Contract consumers: " + ", ".join(sorted(set(consumers[uid]))[:3]))
            if (n.get("access") or (n.get("config") or {}).get("access")) == "public":
                blockers.append("Public model: other teams may read it")
            if n.get("resource_type") == "source" and direct and not needed(uid):
                blockers.append(f"Read by {len(direct)} model(s) that nobody queries")
        state_ = "active" if q else ("blocked" if blockers else "retirable")
        nodes.append({
            "unique_id": uid, "name": n.get("name"), "type": n.get("resource_type"), "schema": n.get("schema"),
            "owner": own.get("owner"), "team": own.get("team"), "domain": own.get("domain"),
            "certification": governance.certification(n) if n.get("resource_type") != "source" else None,
            "queries": q, "users": sorted(t.get("users", [])), "last_queried": t.get("last"),
            "sources": dict(t.get("sources", {})), "downstream": len(kids(uid)), "state": state_,
            "blockers": [b for b in blockers if b],
        })
        for u in t.get("users", ()):
            users[u] += q
    nodes.sort(key=lambda x: (-x["queries"], x["name"] or ""))
    enough = bool(first) and first <= (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    return {**head, "nodes": nodes, "enough_history": enough,
            "counts": {"tracked": len(nodes), "queried": sum(1 for x in nodes if x["queries"]),
                       "unused": sum(1 for x in nodes if not x["queries"]),
                       "retirable": sum(1 for x in nodes if x["state"] == "retirable")},
            "top_users": [{"user": u, "queries": q} for u, q in sorted(users.items(), key=lambda kv: -kv[1])[:10]]}


def for_node(project: dict[str, Any], uid: str, days: int = 30) -> dict[str, Any]:
    """Usage of one node, with a per-day series for the last ``days`` days."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = [r for r in store.usage_rows(project["id"], _env(project), since) if r["uid"] == uid]
    per_day: dict[str, int] = defaultdict(int)
    users: dict[str, int] = defaultdict(int)
    sources: dict[str, int] = defaultdict(int)
    for r in rows:
        per_day[r["day"]] += r["queries"]
        if r["username"]:
            users[r["username"]] += r["queries"]
        sources[_source(r)] += r["queries"]
    series = []
    for i in range(days - 1, -1, -1):
        d = (datetime.now(timezone.utc) - timedelta(days=i)).strftime("%Y-%m-%d")
        series.append({"day": d, "queries": per_day.get(d, 0)})
    last = max((r.get("last_at") or r["day"] for r in rows), default=None)
    return {"days": days, "queries": sum(per_day.values()), "last_queried": last, "series": series,
            "users": [{"user": u, "queries": q} for u, q in sorted(users.items(), key=lambda kv: -kv[1])],
            "sources": dict(sources), "tracking_since": store.usage_first_day(project["id"], _env(project))}


# ---- scheduling ------------------------------------------------------------------------------

def _scheduled(project: dict[str, Any]) -> None:
    from . import environments

    try:
        store.prune_usage(settings(project["id"])["keep_days"])
        for env in store.list_environments(project["id"]) or [None]:
            try:
                if env and env["kind"] != "development":
                    view = environments.deploy_view(project, env, create=False)
                else:
                    view = environments.dev_view(project, None, create=False)
                sync_warehouse(view)
            except Exception:  # noqa: BLE001 - one environment's trouble must not stop the others
                log.exception("usage sync failed for project %s", project["id"])
    finally:
        with _lock:
            _running.discard(project["id"])


def maybe_scheduled() -> None:
    """Called by the leader replica every few seconds: read the warehouse query log of projects that are due."""
    for project in store.list_projects():
        try:
            cfg = settings(project["id"])
            if not cfg["enabled"]:
                continue
            key = f"usage_last:{project['id']}"
            last = store.get_setting(key)
            now = datetime.now(timezone.utc)
            if last is None:  # first sight: start the clock; "Read now" on the Usage page does it sooner
                store.set_setting(key, now.isoformat(timespec="seconds"))
                continue
            if now < datetime.fromisoformat(last) + timedelta(minutes=cfg["every_minutes"]):
                continue
            with _lock:
                if project["id"] in _running:
                    continue
                _running.add(project["id"])
            store.set_setting(key, now.isoformat(timespec="seconds"))
            threading.Thread(target=_scheduled, args=(project,), daemon=True).start()
        except Exception:  # noqa: BLE001
            log.exception("usage schedule failed for project %s", project["id"])
