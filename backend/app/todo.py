"""What governance asks of people: every open item in one list, whose it is, a weekly reminder and the progress.

Nothing here is stored as a task. The list is worked out from the project each time, so an item disappears when it is
done, wherever it was done. Only decisions are kept: "not sensitive", "still right" (see reviews.py), and one count a day.
"""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import access, artifacts, config, contract_checks, governance, people, products, reviews, stewardship, store

log = logging.getLogger("eltmo.todo")
NOT_SENSITIVE = "not_sensitive"
ORDER = ("review", "access", "consumer", "sensitivity", "suggestion", "term", "product", "deprecated", "contract", "ownership")


# ---- the list ----------------------------------------------------------------------------------------------

def _item(kind: str, key: str, name: str, text: str, to: tuple[str, str], who: dict[str, Any] | None = None, **more: Any) -> dict[str, Any]:
    w = who or {}
    return {"id": f"{kind}:{key}", "kind": kind, "name": name, "text": text, "to": {"type": to[0], "id": to[1]},
            **{k: w.get(k) for k in ("owner", "steward", "team", "domain")}, "level": "warn", "due": None, "for_role": None, **more}


def items(project: dict[str, Any]) -> list[dict[str, Any]]:
    conf = governance.settings(project["id"])
    m = artifacts.manifest(project)
    out: list[dict[str, Any]] = []
    listed: set[tuple[str, str]] = set()  # columns that carry sensitive data for sure need no guess from their name as well
    if m:
        nodes = artifacts.all_nodes(m)
        for r in governance.overview(project)["models"]:
            missing = [i["text"][3:] for i in r["issues"] if i["kind"] == "ownership"]
            if missing:  # one thing to do, however many of the three are missing
                out.append(_item("ownership", r["unique_id"], r["name"], "No " + (", ".join(missing[:-1]) + " or " if missing[1:] else "") + missing[-1], ("model", r["unique_id"]), r))
            for i in r["issues"]:
                if i["kind"] == "ownership":
                    continue
                more: dict[str, Any] = {}
                if i["kind"] == "sensitivity":
                    more["columns"] = {c["column"]: c["level"] for c in r["sensitive_columns"] if not c["declared"] and not c["derived"]}
                    listed |= {(r["unique_id"], c.lower()) for c in more["columns"]}
                if i["kind"] == "deprecated":
                    more["due"] = min((str(nodes[p]["deprecation_date"])[:10] for p in r["deprecated_parents"] if (nodes.get(p) or {}).get("deprecation_date")), default=None)
                out.append(_item(i["kind"], r["unique_id"], r["name"], i["text"] if i["kind"] != "sensitivity" else "Carries sensitive data without a tag", ("model", r["unique_id"]), r, **more))
        groups = m.get("groups") or {}
        looks: dict[str, dict[str, str]] = {}
        for s in governance.suggest(project)["suggestions"]:
            if (s["unique_id"], s["column"].lower()) not in listed:
                looks.setdefault(s["unique_id"], {})[s["column"]] = s["level"]
        for uid, cols in looks.items():
            n = nodes[uid]
            out.append(_item("suggestion", uid, n["name"], "May hold sensitive data", ("model", uid), governance.ownership(n, groups), columns=cols))
    try:
        overview = contract_checks.overview(project)["contracts"]
    except Exception:  # noqa: BLE001 - one broken contract file must not empty the list
        log.exception("could not read the contracts of project %s", project.get("id"))
        overview = []
    versions = {}
    for c in overview:
        if "error" in c:
            out.append(_item("contract", c["name"], c["name"], "The contract file cannot be read", ("contract", c["name"]), level="bad"))
            continue
        versions[c["name"]] = c["version"]
        if (c.get("check") or {}).get("status") == "breached" and c["status"] == "active":
            out.append(_item("contract", c["name"], c["name"], "The contract is broken", ("contract", c["name"]), c, level="bad"))
    for c in store.list_consumers(project["id"]):
        if c["contract"] in versions and contract_checks._needs_ack(c, versions[c["contract"]]):
            out.append(_item("consumer", str(c["id"]), c["contract"], f"{c['consumer']} has not acknowledged version {versions[c['contract']]}",
                             ("contract", c["contract"]), {"owner": c.get("contact") or c["consumer"], "team": c.get("team")}))
    if m:
        for p in products.overview(project)["products"]:
            gaps = [x["label"] for x in p["checklist"] if not x["ok"]]
            if p["status"] == "active" and gaps:
                out.append(_item("product", p["name"], p["title"], "In use, but it lacks: " + ", ".join(gaps), ("product", p["name"]), p))
    for t in store.list_terms(project["id"]):
        if t["status"] == "draft":
            out.append(_item("term", str(t["id"]), t["name"], "Waits for approval", ("term", str(t["id"])), {"domain": t["domain"]}, for_role="steward"))
    out += _reviews(project, conf)
    return sorted(out, key=lambda x: (x["level"] != "bad", x["due"] or "9999", ORDER.index(x["kind"]) if x["kind"] in ORDER else len(ORDER), (x["name"] or "").lower()))


def _reviews(project: dict[str, Any], conf: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    today, soon = date.today().isoformat(), (date.today() + timedelta(days=reviews.SOON)).isoformat()
    every = reviews.days_of(conf, "node")
    if every:
        for what, found in reviews.vouched(project).items():
            have = reviews.marks(project["id"], what)
            for key, x in found.items():
                day = reviews.due(have.get(key), every)
                if day and day <= soon:
                    word = {"node": "certified", "product": "active", "term": "approved"}[what]
                    out.append(_item("review", f"{what}:{key}", x["name"], f"Is it still right that this is {word}?",
                                     ({"node": "model"}.get(what, what), key), x, due=day, level="bad" if day < today else "warn",
                                     for_role=None if x.get("owner") or x.get("steward") else "steward", review={"what": what, "key": key}))
    if reviews.days_of(conf, "user"):
        late = [u for u in reviews.people_with_access(project) if u["overdue"]]
        if late:
            out.append(_item("access", "project", "Who has access", f"{len(late)} {'person' if len(late) == 1 else 'people'} to look at again",
                             ("access", ""), for_role="admin", due=min(u["due"] for u in late)))
    return out


# ---- whose it is --------------------------------------------------------------------------------------------

class Me:
    """One person against the list: what they own, look after, or do for the project by their role."""

    def __init__(self, project: dict[str, Any], user: dict[str, Any] | None, teams: dict[str, set[int]] | None = None,
                 scopes: dict[str, dict[str, list[str]]] | None = None) -> None:
        self.user = user or {}
        everyone = teams if teams is not None else {t["name"].lower(): {x["id"] for x in t["members"]} for t in store.list_teams()}
        self.teams = {name for name, ids in everyone.items() if self.user.get("id") in ids}
        self.role = access.project_role(user, project)
        self.scope = (scopes if scopes is not None else stewardship.assignments(project["id"])).get(self.user.get("username") or "") or {}

    def _in_scope(self, item: dict[str, Any], default: bool) -> bool:
        domains, teams = self.scope.get("domains") or [], self.scope.get("teams") or []
        if not domains and not teams:
            return default
        return (item["domain"] or "").lower() in {d.lower() for d in domains} or (item["team"] or "").lower() in {t.lower() for t in teams}

    def has(self, item: dict[str, Any]) -> bool:
        if item["for_role"] == "admin":
            return self.role == "admin"
        if item["for_role"] == "steward":
            return self.role == "admin" or (self.role == "steward" and self._in_scope(item, True))
        if any(people.is_me(self.user, item[k], self.teams) for k in ("owner", "steward", "team")):
            return True
        return self.role == "steward" and self._in_scope(item, False)


def nobodys(item: dict[str, Any]) -> bool:
    return not (item["owner"] or item["steward"] or item["for_role"])


def page(project: dict[str, Any], user: dict[str, Any] | None) -> dict[str, Any]:
    me = Me(project, user)
    env = (project.get("environment") or {}).get("name") or "Development"
    out = [{**i, "mine": me.has(i), "nobodys": nobodys(i)} for i in items(project)]
    conf = governance.settings(project["id"])
    built, today = bool(artifacts.manifest(project)), datetime.now(timezone.utc).date().isoformat()
    # the days kept so far, and today as it is right now
    progress = [{"day": s["day"], **s["counts"]} for s in store.list_progress(project["id"], env) if s["day"] != today]
    if built:
        progress.append({"day": today, **count(project, out)})
    return {"built": built, "environment": env, "items": out, "mine": sum(1 for i in out if i["mine"]),
            "progress": progress,
            "settings": {k: conf[k] for k in ("review_days", "access_review_days", "remind_weekly", "email_people")},
            "email": bool(config.env("ELTMO_SMTP_HOST"))}


# ---- once a day ---------------------------------------------------------------------------------------------

def count(project: dict[str, Any], open_items: list[dict[str, Any]] | None = None) -> dict[str, int]:
    c = governance.overview(project)["counts"]
    todo = items(project) if open_items is None else open_items
    return {"models": c["models"], "owned": c["models"] - c["unowned"], "in_domain": c["models"] - c["no_domain"],
            "certified": c["certified"], "todo": len(todo)}


def _views(project: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    from . import environments

    out = []
    for env in [None, *(e for e in store.list_environments(project["id"]) if e["kind"] != "development")]:
        try:
            view = environments.deploy_view(project, env, create=False) if env else environments.dev_view(project, None, create=False)
            if artifacts.manifest(view):
                out.append((env["name"] if env else (view.get("environment") or {}).get("name") or "Development", view))
        except Exception:  # noqa: BLE001 - one environment's trouble must not stop the others
            log.exception("could not read %s of project %s", env and env["name"], project["id"])
    return out


_busy = threading.Lock()


def maybe_scheduled() -> None:
    """Called by the leader replica every few seconds: once a day the counts and review clocks, once a week the reminder."""
    today = datetime.now(timezone.utc).date().isoformat()
    waiting = [p for p in store.list_projects() if store.get_setting(f"governance_day:{p['id']}") != today]
    if waiting and _busy.acquire(blocking=False):
        threading.Thread(target=_daily, args=(waiting, today), daemon=True).start()


def _daily(projects: list[dict[str, Any]], today: str) -> None:
    try:
        for project in projects:
            try:
                store.set_setting(f"governance_day:{project['id']}", today)  # before the work: trouble is not tried again every few seconds
                daily(project, today)
            except Exception:  # noqa: BLE001 - never stop the other projects
                log.exception("the daily governance round failed for project %s", project["id"])
    finally:
        _busy.release()


def daily(project: dict[str, Any], today: str) -> None:
    views = _views(project)
    if not views:
        return
    reviews.start_clocks(project["id"], [v for _, v in views])
    for name, view in views:
        store.save_progress(project["id"], name, today, count(view))
    if not governance.settings(project["id"])["remind_weekly"]:
        return
    last = store.get_setting(f"governance_reminded:{project['id']}")
    if not last or date.fromisoformat(last) + timedelta(days=7) <= date.fromisoformat(today):
        remind(project, views[-1][1])


# ---- reminding -----------------------------------------------------------------------------------------------

def remind(project: dict[str, Any], view: dict[str, Any]) -> list[dict[str, Any]]:
    """Email everybody who has something to do their own list. Returns each with whether it reached them."""
    store.set_setting(f"governance_reminded:{project['id']}", datetime.now(timezone.utc).date().isoformat())
    open_items = items(view)
    teams = {t["name"].lower(): {x["id"] for x in t["members"]} for t in store.list_teams()}
    scopes = stewardship.assignments(project["id"])
    link = f"{config.public_url()}/p/{project['id']}/todo"
    out = []
    for user in store.list_users():
        if user.get("disabled") or user.get("provider") == "service":
            continue
        me = Me(view, user, teams, scopes)
        if not access.has(me.role, "viewer"):
            continue
        mine = [i for i in open_items if me.has(i)]
        if not mine:
            continue
        lines = [f"- {i['name']}: {i['text']}" + (f" ({', '.join(i['columns'])})" if i.get("columns") else "") + (f" (by {i['due']})" if i["due"] else "") for i in mine[:12]]
        if len(mine) > 12:
            lines.append(f"and {len(mine) - 12} more")
        n = f"{len(mine)} {'thing' if len(mine) == 1 else 'things'} to do"
        out += [{**p, "items": len(mine)} for p in people.tell(project["id"], [{"who": user["username"]}], f"{project['name']}: {n}", f"You have {n} in {project['name']}:\n\n" + "\n".join(lines), link)]
    return out


# ---- deciding ------------------------------------------------------------------------------------------------

def bulk_app(project: dict[str, Any], user: dict[str, Any] | None, wanted: list[dict[str, Any]], fields: dict[str, Any], env_id: int | None) -> dict[str, Any]:
    return _bulk(wanted, stewardship.StewardError, lambda w: stewardship.set_node(project, user, w["uid"], fields, w.get("columns") or None, env_id))


def bulk_file(project: dict[str, Any], user: dict[str, Any] | None, wanted: list[dict[str, Any]], fields: dict[str, Any]) -> dict[str, Any]:
    from . import files

    return _bulk(wanted, (governance.GovernanceError, files.FileError), lambda w: governance.update_model(project, w["uid"], fields, w.get("columns") or None, user))


def _bulk(wanted: list[dict[str, Any]], refused: Any, change: Any) -> dict[str, Any]:
    """Change them one by one: one that is refused does not stop the others, and is named with the reason."""
    done, failed, changed_files = [], [], set()
    for w in wanted:
        name = w["uid"].split(".")[-1]
        try:
            res = change(w)
        except refused as exc:
            failed.append({"unique_id": w["uid"], "name": name, "error": str(exc)})
            continue
        done.append(w["uid"])
        if res.get("file"):
            changed_files.add(res["file"])
    return {"done": done, "failed": failed, "files": sorted(changed_files)}
