"""Compliance reports: evidence an auditor asks for, built from what Eltmo already records.

Each report is a table (columns + rows) with a short summary, for a period where it makes sense. The
same data is shown in the app and exported as CSV or PDF. Reports are read-only views of the audit log,
users, grants, deployments, runs and the governance tags in the dbt project.

* access_review       who has which role, where, and who has not signed in lately
* permission_changes  every change to users, teams, grants, tokens and sign-in mapping
* changes             everything anyone changed through Eltmo (the audit log)
* prod_changes        deployments, job runs and settings changes of the Production environment
* data_access         every SQL page query, with what was masked
* sign_ins            successful and failed sign-ins
* pii_inventory       every sensitive column, tagged or inherited through lineage, and who sees it unmasked
"""
from __future__ import annotations

import csv
import io
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from . import artifacts, environments, governance, store

log = logging.getLogger("eltmo.compliance")

STALE_DAYS = 90
MAX_ROWS = 20000

REPORTS: list[dict[str, Any]] = [
    {"id": "access_review", "title": "Access review", "period": False,
     "description": "Every account with its role, project access, teams, API tokens and last sign-in. "
                    "Accounts that never signed in, or have not for 90 days, are flagged for review."},
    {"id": "permission_changes", "title": "Permission changes", "period": True,
     "description": "Who gave or removed access: users, teams, project roles, API tokens, sign-in groups, and who sees which "
                    "pages, reports and unmasked values."},
    {"id": "changes", "title": "Change history", "period": True,
     "description": "Every change made through Eltmo, newest first: who, what, when, and whether it was allowed."},
    {"id": "prod_changes", "title": "Production changes", "period": True,
     "description": "What reached Production: deployments with commits and approvers, job runs, and edits to "
                    "Production's environment and connection settings."},
    {"id": "data_access", "title": "Data access", "period": True,
     "description": "Every time somebody read data in Eltmo: the SQL page, Explore, reports, metrics, previews, test loads and "
                    "failing rows, with the environment, rows returned and any masked columns."},
    {"id": "sign_ins", "title": "Sign-ins", "period": True,
     "description": "Successful and failed sign-ins, to spot guessing and dormant accounts."},
    {"id": "pii_inventory", "title": "Sensitive data inventory", "period": False,
     "description": "Every sensitive column (tagged in the dbt project or inherited through column lineage), "
                    "whether it is masked, and its owner."},
]


class ReportError(ValueError):
    pass


def catalogue() -> list[dict[str, Any]]:
    return [dict(r) for r in REPORTS]


# ---- period -----------------------------------------------------------------------------------

def period(since: str | None, until: str | None, days: int = 30) -> tuple[str, str]:
    """ISO bounds. Dates (YYYY-MM-DD) cover whole days; the default is the last ``days`` days."""
    def parse(value: str, end: bool) -> str:
        try:
            if len(value) == 10:
                d = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
                return (d + timedelta(days=1) if end else d).isoformat(timespec="seconds")
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).isoformat(timespec="seconds")
        except ValueError as exc:
            raise ReportError(f"{value!r} is not a date (use YYYY-MM-DD)") from exc

    end = parse(until, True) if until else (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat(timespec="seconds")
    start = parse(since, False) if since else (datetime.fromisoformat(end) - timedelta(days=days)).isoformat(timespec="seconds")
    if start >= end:
        raise ReportError("The start of the period must be before its end")
    return start, end


def _like_any(column: str, patterns: list[str]) -> tuple[str, list[str]]:
    return "(" + " OR ".join(f"{column} LIKE ?" for _ in patterns) + ")", list(patterns)


def _audit_rows(since: str, until: str, *, paths: list[str] | None = None, writes_only: bool = True,
                extra: str = "", extra_params: tuple = ()) -> list[dict[str, Any]]:
    where, params = ["at >= ?", "at < ?"], [since, until]
    if writes_only:
        where.append("method <> 'GET'")
    if paths:
        clause, p = _like_any("path", paths)
        where.append(clause)
        params += p
    if extra:
        where.append(extra)
        params += list(extra_params)
    with store.connect() as conn:
        return store._rows(conn.execute(
            f"SELECT * FROM audit_log WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT {MAX_ROWS + 1}", params))


def _col(key: str, label: str) -> dict[str, str]:
    return {"key": key, "label": label}


def _days_since(stamp: str | None) -> int | None:
    if not stamp:
        return None
    try:
        d = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - (d if d.tzinfo else d.replace(tzinfo=timezone.utc))).days


def _what(a: dict[str, Any]) -> str:
    return a.get("detail") or f"{a['method']} {a['path']}"


# ---- reports ----------------------------------------------------------------------------------

def access_review() -> dict[str, Any]:
    users = store.list_users()
    teams = store.list_teams()
    grants = store.list_grants()
    projects = {p["id"]: p["name"] for p in store.list_projects()}
    env_names: dict[int, str] = {}
    for pid in projects:
        for e in store.list_environments(pid):
            env_names[e["id"]] = e["name"]
    team_of: dict[int, list[str]] = {}
    for t in teams:
        for m in t["members"]:
            team_of.setdefault(m["id"], []).append(t["name"])
    team_ids_of: dict[int, list[int]] = {}
    for t in teams:
        for m in t["members"]:
            team_ids_of.setdefault(m["id"], []).append(t["id"])
    tokens: dict[int, list[dict[str, Any]]] = {}
    for t in store.list_api_tokens():
        tokens.setdefault(t["user_id"], []).append(t)

    def grant_text(g: dict[str, Any], via: str = "") -> str:
        where = projects.get(g["project_id"], f"project {g['project_id']}")
        if g.get("environment_id"):
            where += f" / {env_names.get(g['environment_id'], 'environment ' + str(g['environment_id']))}"
        return f"{where}: {g['role']}{via}"

    rows, stale = [], 0
    for u in sorted(users, key=lambda x: (x.get("username") or "").lower()):
        mine = [grant_text(g) for g in grants if g["principal"] == "user" and g["principal_id"] == u["id"]]
        mine += [grant_text(g, f" (via team {g['principal_name']})") for g in grants
                 if g["principal"] == "team" and g["principal_id"] in team_ids_of.get(u["id"], [])]
        toks = tokens.get(u["id"], [])
        last = u.get("last_login_at")
        idle = _days_since(last)
        service = u.get("provider") == "service"
        flag = ""
        if u.get("disabled"):
            flag = "disabled"
        elif not service and (idle is None or idle > STALE_DAYS):
            flag = "never signed in" if idle is None else f"no sign-in for {idle} days"
            stale += 1
        rows.append({
            "username": u["username"], "name": u.get("name") or "", "email": u.get("email") or "",
            "type": "service account" if service else (u.get("provider") or "local"),
            "role": u["role"], "role_source": u.get("role_source") or "", "status": "disabled" if u.get("disabled") else "active",
            "last_sign_in": last or "", "review": flag, "teams": ", ".join(team_of.get(u["id"], [])),
            "project_access": "; ".join(mine), "tokens": len(toks),
            "token_last_used": max((t["last_used_at"] for t in toks if t.get("last_used_at")), default="")})
    active = [r for r in rows if r["status"] == "active"]
    return {"columns": [_col("username", "User"), _col("name", "Name"), _col("email", "Email"), _col("type", "Type"),
                        _col("role", "Role"), _col("role_source", "Role set by"), _col("status", "Status"),
                        _col("last_sign_in", "Last sign-in"), _col("review", "Review"), _col("teams", "Teams"),
                        _col("project_access", "Project access"), _col("tokens", "API tokens"),
                        _col("token_last_used", "Token last used")],
            "rows": rows,
            "summary": [{"label": "Accounts", "value": len(rows)}, {"label": "Active", "value": len(active)},
                        {"label": "Admins", "value": sum(1 for r in active if r["role"] == "admin")},
                        {"label": "Need review", "value": stale},
                        {"label": "Disabled", "value": len(rows) - len(active)},
                        {"label": "API tokens", "value": sum(r["tokens"] for r in rows)}]}


_PERMISSION_PATHS = ["/api/users%", "/api/teams%", "/api/assignments%", "/api/sso%", "/api/tokens%", "/api/me/tokens%",
                     "/api/service-accounts%", "/api/projects/%/grants%", "/api/grants/%", "/api/projects/%/access",
                     "/api/projects/%/page-access", "/api/projects/%/stewards", "/api/projects/%/governance/settings",
                     "/api/projects/%/reports/access%", "/api/limits%"]


def _audit_report(rows: list[dict[str, Any]], note: str = "") -> dict[str, Any]:
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    out = [{"at": a["at"], "who": a.get("username") or "(system)", "what": _what(a),
            "result": "allowed" if (a.get("status") or 0) < 400 else f"refused ({a['status']})",
            "request": f"{a['method']} {a['path']}"} for a in rows]
    refused = sum(1 for r in out if r["result"] != "allowed")
    people = {r["who"] for r in out}
    summary = [{"label": "Events", "value": len(out)}, {"label": "People", "value": len(people)},
               {"label": "Refused", "value": refused}]
    if truncated:
        summary.append({"label": "Note", "value": f"Only the newest {MAX_ROWS} events are listed; narrow the period"})
    return {"columns": [_col("at", "When (UTC)"), _col("who", "Who"), _col("what", "What"), _col("result", "Result"),
                        _col("request", "Request")], "rows": out, "summary": summary}


def permission_changes(since: str, until: str) -> dict[str, Any]:
    return _audit_report(_audit_rows(since, until, paths=_PERMISSION_PATHS))


def changes(since: str, until: str) -> dict[str, Any]:
    return _audit_report(_audit_rows(since, until, extra="path NOT LIKE ?", extra_params=("/api/auth/%",)))


def sign_ins(since: str, until: str) -> dict[str, Any]:
    rows = _audit_rows(since, until, paths=["/api/auth/login", "/api/auth/oauth%", "/api/auth/logout"], writes_only=False)
    out = []
    for a in rows[:MAX_ROWS]:
        ok = (a.get("status") or 0) < 400
        out.append({"at": a["at"], "who": a.get("username") or "", "event": a.get("detail") or a["path"],
                    "result": "success" if ok else "failed"})
    failed = sum(1 for r in out if r["result"] == "failed")
    by_person: dict[str, int] = {}
    for r in out:
        if r["result"] == "failed":
            by_person[r["who"]] = by_person.get(r["who"], 0) + 1
    worst = max(by_person.items(), key=lambda kv: kv[1], default=None)
    summary = [{"label": "Sign-ins", "value": len(out) - failed}, {"label": "Failed", "value": failed}]
    if worst:
        summary.append({"label": "Most failures", "value": f"{worst[0] or '(unknown)'}: {worst[1]}"})
    return {"columns": [_col("at", "When (UTC)"), _col("who", "Username"), _col("event", "Event"), _col("result", "Result")],
            "rows": out, "summary": summary}


_READS = [("/api/projects/%/sql/run", "/sql/run", "SQL page"),
          ("/api/projects/%/reports/view/%/api/query", "/reports/view/", "Report"),
          ("/api/projects/%/metrics/explore", "/metrics/explore", "Explore"),
          ("/api/projects/%/metrics/values", "/metrics/values", "Explore"),
          ("/api/projects/%/metrics/query", "/metrics/query", "Metrics"),
          ("/api/projects/%/sl/%", "/sl/", "Semantic layer"),
          ("/api/projects/%/catalog/preview", "/catalog/preview", "Data preview"),
          ("/api/projects/%/ide/preview", "/ide/preview", "Develop"),
          ("/api/projects/%/ingest/%/preview", "/ingest/", "Ingestion test load"),
          ("/api/projects/%/dataquality/failing-rows", "/dataquality/failing-rows", "Failing rows")]


def data_access(since: str, until: str) -> dict[str, Any]:
    rows = _audit_rows(since, until, paths=[r[0] for r in _READS], writes_only=False)
    out = []
    for a in rows[:MAX_ROWS]:
        d = a.get("detail") or ""
        env = d.split("env=", 1)[1].split(" ", 1)[0] if "env=" in d else ""
        said = next((k for k in ("sql=", "explore=") if k in d), "")
        sql = d.split(said, 1)[1].split(" | ", 1)[0] if said else ""
        where = next((r[2] for r in _READS if r[1] in a["path"]), "")
        count = d.split("rows=", 1)[1].split(" ", 1)[0] if "rows=" in d else ""
        masked = d.split("masked=", 1)[1].split(" ", 1)[0] if "masked=" in d else ""
        failed = (a.get("status") or 0) >= 400 or "refused or failed" in d
        out.append({"at": a["at"], "who": a.get("username") or "", "where": where, "environment": env, "query": sql,
                    "rows": count, "masked": masked, "result": "refused or failed" if failed else "ok"})
    return {"columns": [_col("at", "When (UTC)"), _col("who", "Who"), _col("where", "Where"),
                        _col("environment", "Environment"), _col("query", "Query"), _col("rows", "Rows"), _col("masked", "Masked columns"),
                        _col("result", "Result")],
            "rows": out,
            "summary": [{"label": "Queries", "value": len(out)}, {"label": "People", "value": len({r["who"] for r in out})},
                        {"label": "With masking", "value": sum(1 for r in out if r["masked"])},
                        {"label": "Refused or failed", "value": sum(1 for r in out if r["result"] != "ok")}]}


def prod_changes(since: str, until: str) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for p in store.list_projects():
        prod = next((e for e in store.list_environments(p["id"]) if e["kind"] == "production"), None)
        if not prod:
            continue
        with store.connect() as conn:
            deps = store._rows(conn.execute(
                "SELECT * FROM deployments WHERE project_id = ? AND environment_id = ? AND finished_at >= ?"
                " AND finished_at < ? ORDER BY id DESC", (p["id"], prod["id"], since, until)))
            runs = store._rows(conn.execute(
                "SELECT jr.*, j.name AS job_name FROM job_runs jr JOIN jobs j ON j.id = jr.job_id"
                " WHERE jr.project_id = ? AND jr.environment_id = ? AND jr.queued_at >= ? AND jr.queued_at < ?"
                " ORDER BY jr.id DESC", (p["id"], prod["id"], since, until)))
        for d in deps:
            try:
                approvers = ", ".join(json.loads(d.get("approved_by") or "[]"))
            except ValueError:
                approvers = ""
            sha = (d.get("commit_sha") or "")[:10]
            rows.append({"at": d["finished_at"], "project": p["name"], "kind": "deployment",
                         "who": d.get("triggered_by") or "", "what": (d.get("commit_message") or d.get("job_name") or "").split("\n")[0],
                         "detail": f"{d.get('branch') or ''} {sha}".strip(), "approved_by": approvers, "result": d["status"]})
        for r in runs:
            rows.append({"at": r.get("started_at") or r["queued_at"], "project": p["name"], "kind": "job run",
                         "who": r.get("triggered_by") or r.get("trigger") or "", "what": r["job_name"],
                         "detail": f"trigger {r['trigger']}" + (f", commit {(r.get('commit_sha') or '')[:10]}" if r.get("commit_sha") else ""),
                         "approved_by": "", "result": r["status"]})
        for a in _audit_rows(since, until, paths=[f"/api/projects/{p['id']}/environments%", f"/api/projects/{p['id']}/connections%",
                                                   f"/api/environments/{prod['id']}%", f"/api/projects/{p['id']}/deploy%"]):
            if f"/api/environments/" in a["path"] and f"/api/environments/{prod['id']}" not in a["path"]:
                continue
            rows.append({"at": a["at"], "project": p["name"], "kind": "settings change", "who": a.get("username") or "",
                         "what": _what(a), "detail": f"{a['method']} {a['path']}", "approved_by": "",
                         "result": "allowed" if (a.get("status") or 0) < 400 else f"refused ({a['status']})"})
    rows.sort(key=lambda r: r["at"] or "", reverse=True)
    rows = rows[:MAX_ROWS]
    kinds = {k: sum(1 for r in rows if r["kind"] == k) for k in ("deployment", "job run", "settings change")}
    return {"columns": [_col("at", "When (UTC)"), _col("project", "Project"), _col("kind", "Kind"), _col("who", "Who"),
                        _col("what", "What"), _col("detail", "Detail"), _col("approved_by", "Approved by"),
                        _col("result", "Result")],
            "rows": rows,
            "summary": [{"label": "Deployments", "value": kinds["deployment"]}, {"label": "Job runs", "value": kinds["job run"]},
                        {"label": "Settings changes", "value": kinds["settings change"]},
                        {"label": "Failed", "value": sum(1 for r in rows if str(r["result"]).startswith(("fail", "error", "refused")))}]}


def pii_inventory(project_id: int | None = None) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    notes: list[str] = []
    for p in store.list_projects():
        if project_id and p["id"] != project_id:
            continue
        view = p
        prod = next((e for e in store.list_environments(p["id"]) if e["kind"] == "production"), None)
        if prod:
            try:
                candidate = environments.deploy_view(p, prod, create=False)
                if artifacts.manifest(candidate):
                    view = candidate
            except Exception:  # noqa: BLE001 - fall back to the main checkout
                log.debug("no production checkout for %s", p["name"])
        m = artifacts.manifest(view)
        if not m:
            notes.append(f"{p['name']}: no dbt manifest yet, run docs generate or a build")
            continue
        conf = governance.settings(p["id"])
        masked = set(conf.get("masked_levels") or []) if conf.get("mask") else set()
        nodes = artifacts.all_nodes(m)
        try:
            levels = governance.effective_levels(view)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"{p['name']}: could not read column lineage ({exc})")
            levels = {k: {"level": v, "declared": True, "inherited_from": [], "derived": False}
                      for k, v in governance.declared_levels(m).items()}
        for (uid, column), info in sorted(levels.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            node = nodes.get(uid) or {}
            if info["level"] == "public":
                continue
            src = ", ".join(f"{nodes.get(u, {}).get('name', u)}.{c}" for u, c in info["inherited_from"][:3])
            meta = governance.ownership(node, m.get("groups")) if node.get("resource_type") in ("model", "seed", "snapshot") else {}
            rows.append({"project": p["name"], "model": node.get("name") or uid, "kind": node.get("resource_type", ""),
                         "column": column, "level": info["level"],
                         "how": "tagged" if info["declared"] else ("inherited (calculated)" if info["derived"] else "inherited"),
                         "from": src, "masked": "yes" if info["level"] in masked else "no",
                         "owner": (meta or {}).get("owner") or "", "team": (meta or {}).get("team") or ""})
    by_level: dict[str, int] = {}
    for r in rows:
        by_level[r["level"]] = by_level.get(r["level"], 0) + 1
    summary = [{"label": "Sensitive columns", "value": len(rows)}]
    summary += [{"label": lvl, "value": n} for lvl, n in sorted(by_level.items())]
    summary += [{"label": "Not masked", "value": sum(1 for r in rows if r["masked"] == "no")},
                {"label": "No owner", "value": sum(1 for r in rows if not r["owner"])}]
    summary += [{"label": "Note", "value": n} for n in notes]
    return {"columns": [_col("project", "Project"), _col("model", "Model"), _col("kind", "Type"), _col("column", "Column"),
                        _col("level", "Sensitivity"), _col("how", "How"), _col("from", "Inherited from"),
                        _col("masked", "Masked"), _col("owner", "Owner"), _col("team", "Team")],
            "rows": rows, "summary": summary}


def build(report_id: str, since: str | None = None, until: str | None = None, project_id: int | None = None,
          user: dict[str, Any] | None = None) -> dict[str, Any]:
    meta = next((r for r in REPORTS if r["id"] == report_id), None)
    if not meta:
        raise ReportError(f"Unknown report {report_id!r}")
    start = end = None
    if meta["period"]:
        start, end = period(since, until)
    if report_id == "access_review":
        body = access_review()
    elif report_id == "pii_inventory":
        body = pii_inventory(project_id)
    else:
        fn = {"permission_changes": permission_changes, "changes": changes, "sign_ins": sign_ins,
              "data_access": data_access, "prod_changes": prod_changes}[report_id]
        body = fn(start, end)  # type: ignore[arg-type]
    return {"id": report_id, "title": meta["title"], "description": meta["description"],
            "since": start, "until": end, "generated_at": store.now(),
            "generated_by": (user or {}).get("username"), **body}


# ---- export -----------------------------------------------------------------------------------

def to_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    for row in ([[report["title"]], [f"Generated {report['generated_at']} UTC"
                                     + (f" by {report['generated_by']}" if report.get("generated_by") else "")]]
                + ([[f"Period {report['since']} to {report['until']}"]] if report.get("since") else [])
                + [[f"{s['label']}: {s['value']}"] for s in report["summary"]] + [[]]):
        w.writerow(row)
    w.writerow([c["label"] for c in report["columns"]])
    for r in report["rows"]:
        # a cell that starts with = + - @ would run as a formula when opened in a spreadsheet
        w.writerow([("'" + str(v)) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v
                    for v in (r.get(c["key"], "") for c in report["columns"])])
    return buf.getvalue()


def _pdf_text(value: Any) -> str:
    text = " ".join(str(value if value is not None else "").split())
    text = text.encode("latin-1", "replace").decode("latin-1")
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def to_pdf(report: dict[str, Any]) -> bytes:
    """A plain landscape A4 PDF (built-in Helvetica, no extra libraries)."""
    W, H, M = 842, 595, 36
    size, lead = 7.5, 10
    cols = report["columns"]
    weights = []
    for c in cols:
        longest = max([len(c["label"])] + [len(str(r.get(c["key"], ""))) for r in report["rows"][:200]])
        weights.append(max(6, min(longest, 48)))
    total = sum(weights)
    avail = W - 2 * M
    widths = [avail * w / total for w in weights]

    def fit(text: str, width: float) -> str:
        n = max(1, int(width / (size * 0.5)))
        return text if len(text) <= n else text[: max(1, n - 1)] + "~"

    pages: list[list[str]] = []
    cur: list[str] = []
    y = H - M

    def put(text: str, x: float, yy: float, font: str = "F1", sz: float = size) -> None:
        cur.append(f"BT /{font} {sz} Tf {x:.1f} {yy:.1f} Td ({_pdf_text(text)}) Tj ET")

    def new_page() -> float:
        nonlocal cur
        if cur:
            pages.append(cur)
        cur = []
        return H - M

    put(report["title"], M, y - 12, "F2", 16)
    y -= 30
    put(f"Generated {report['generated_at']} UTC" + (f" by {report['generated_by']}" if report.get("generated_by") else "")
        + (f"   Period {report['since'][:10]} to {report['until'][:10]}" if report.get("since") else ""), M, y)
    y -= lead + 4
    for s in report["summary"]:
        put(f"{s['label']}: {s['value']}", M, y, "F1", 9)
        y -= 12
    y -= 8

    def header(yy: float) -> float:
        x = M
        for c, w in zip(cols, widths):
            put(fit(c["label"], w - 4), x, yy, "F2")
            x += w
        cur.append(f"{M} {yy - 3:.1f} m {W - M} {yy - 3:.1f} l 0.6 w S")
        return yy - lead - 2

    y = header(y)
    for r in report["rows"]:
        if y < M + lead:
            y = header(new_page())
        x = M
        for c, w in zip(cols, widths):
            put(fit(str(r.get(c["key"], "") if r.get(c["key"], "") is not None else ""), w - 4), x, y)
            x += w
        y -= lead
    if not report["rows"]:
        put("No records for this report.", M, y)
    pages.append(cur)

    objs: list[bytes] = []

    def add(body: str | bytes) -> int:
        objs.append(body.encode("latin-1") if isinstance(body, str) else body)
        return len(objs)

    add("<< /Type /Catalog /Pages 2 0 R >>")
    add("")  # pages, filled in below
    f1 = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    f2 = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
    kids = []
    for i, ops in enumerate(pages):
        foot = f"BT /F1 7 Tf {W - M - 60} 18 Td (Page {i + 1} of {len(pages)}) Tj ET"
        stream = ("\n".join(ops) + "\n" + foot).encode("latin-1", "replace")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page = add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] /Contents {content} 0 R "
                   f"/Resources << /Font << /F1 {f1} 0 R /F2 {f2} 0 R >> >> >>")
        kids.append(f"{page} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode("latin-1")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)
