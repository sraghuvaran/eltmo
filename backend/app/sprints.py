"""Sprint releases: one set of notes for everything that reached an environment in a period.

Eltmo writes a release each time code arrives (releases.py), so two weeks of work can be ten small releases. A sprint
release has a name, a first and a last day (UTC), and one draft that joins them: new models with their descriptions,
changed metrics, new things, fixes, what was deprecated, removed or rolled back. A change can be left out. The team
edits the wording, then shares it in a chat channel or downloads it.

It describes what has already gone out and never moves code. Until somebody edits the text, the draft follows new
releases that arrive in its period (`refresh`).
"""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from . import alerts, config, environments, git_ops, store

log = logging.getLogger("eltmo.sprints")
NEWS_KINDS = ("slack", "teams", "email", "webhook")  # not PagerDuty or Opsgenie: those wake people up
MAX_DAYS = 366


class SprintError(ValueError):
    pass


def _day(value: str, what: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SprintError(f"Give the {what} day as YYYY-MM-DD") from exc


def check_period(starts_on: str, ends_on: str) -> None:
    first, last = _day(starts_on, "first"), _day(ends_on, "last")
    if last < first:
        raise SprintError("The last day is before the first day")
    if (last - first).days > MAX_DAYS:
        raise SprintError("A period can be a year at most")


def releases_in(project_id: int, env_id: int, starts_on: str, ends_on: str) -> list[dict[str, Any]]:
    """The environment's releases in the period, oldest first."""
    until = (date.fromisoformat(ends_on) + timedelta(days=1)).isoformat()
    return list(reversed(store.list_releases(project_id, [env_id], since=starts_on, until=until, limit=500)))


# ---- gathering ---------------------------------------------------------------------------------------

def _key(e: dict[str, Any]) -> str:
    """What identifies a change, also after the draft is written again."""
    return f"pr{e['pr']}" if e.get("pr") else f"t:{e['title']}"


def _yaml(root: Path, sha: str, path: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(git_ops.git(["show", f"{sha}:{path}"], root))
    except (git_ops.GitError, yaml.YAMLError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _named(files: list[dict[str, Any]], section: str) -> dict[str, dict[str, Any]]:
    return {str(i["name"]): i for f in files for i in f.get(section) or [] if isinstance(i, dict) and i.get("name")}


def _meta(node: dict[str, Any]) -> dict[str, Any]:
    conf = node.get("config")
    meta = node.get("meta") or (conf.get("meta") if isinstance(conf, dict) else None)
    return meta if isinstance(meta, dict) else {}


def _deprecated(node: dict[str, Any]) -> bool:
    return bool(node.get("deprecation_date")) or _meta(node).get("certification") == "deprecated"


def _text(node: dict[str, Any] | None) -> str:
    """The first sentence or so of a description, unless it only points to a doc block."""
    text = " ".join(str((node or {}).get("description") or "").split())
    if "{{" in text:
        return ""
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return first if len(first) <= 200 else first[:197].rstrip() + "…"


def facts(root: Path, old: str, new: str, skip: set[str]) -> dict[str, Any]:
    """What the YAML files (but not those in `skip`) say changed between two commits: metrics, deprecated models, descriptions."""
    paths = [p for p in git_ops.git(["diff", "--name-only", "--no-renames", "-z", old, new], root).split("\0")
             if p.endswith((".yml", ".yaml")) and p not in skip][:500]
    before, after = ([_yaml(root, sha, p) for p in paths] for sha in (old, new))
    m0, m1 = _named(before, "metrics"), _named(after, "metrics")

    def label(m: dict[str, Any]) -> dict[str, str]:
        return {"name": str(m.get("label") or m["name"]), "description": _text(m)}

    def works_as(m: dict[str, Any]) -> dict[str, Any]:  # wording is not a change of the number
        return {k: v for k, v in m.items() if k not in ("description", "label", "meta", "config")}

    d0, d1 = _named(before, "models"), _named(after, "models")
    gone = [{"name": n, "date": str(d1[n].get("deprecation_date") or "")[:10], "instead": str(_meta(d1[n]).get("replaced_by") or "")}
            for n in sorted(d1) if _deprecated(d1[n]) and not _deprecated(d0.get(n) or {})]
    return {"metrics": {"added": [label(m1[n]) for n in sorted(set(m1) - set(m0))],
                        "changed": [label(m1[n]) for n in sorted(set(m1) & set(m0)) if works_as(m1[n]) != works_as(m0[n])],
                        "removed": [label(m0[n]) for n in sorted(set(m0) - set(m1))]},
            "deprecated": gone, "descriptions": {n: t for n, node in d1.items() if (t := _text(node))}}


def _files_of(root: Path, entry: dict[str, Any]) -> set[str]:
    sha = entry.get("sha")
    if not sha:
        return set()
    try:
        return set(git_ops.git(["diff", "--name-only", "--no-renames", f"{sha}^", sha], root).splitlines())
    except git_ops.GitError:
        return set()


def gather(project: dict[str, Any], env: dict[str, Any], starts_on: str, ends_on: str, leave_out: list[str] | None = None) -> dict[str, Any]:
    """Everything that reached the environment in the period, without what was rolled back and what is left out."""
    from . import rollbacks
    from .releases import ROLLED_BACK, _files, classify_files, label_kind

    rels = releases_in(project["id"], env["id"], starts_on, ends_on)
    undone = {rid for rid, r in rollbacks.by_release(project["id"]).items() if r["state"] == "done"}
    here = {r["id"] for r in rels}
    # the pull requests that undid something of this same period: both sides cancel out, so neither is news
    cancelled = {n for r in store.list_rollbacks(project["id"], env["id"]) if r["done_at"] and not r["returned_at"]
                 and set(r["data"].get("releases") or []) <= here for n in [(r["data"].get("pull") or {}).get("number")] if n}
    changes: dict[str, dict[str, Any]] = {}
    for r in rels:
        for e in (r.get("data") or {}).get("entries") or []:
            if e.get("pr") in cancelled:
                continue
            kind = "Rolled back" if r["id"] in undone or ROLLED_BACK.match(e["title"]) else label_kind(e)
            changes.pop(_key(e), None)  # sent twice: it counts where it went out last
            changes[_key(e)] = {"key": _key(e), "title": e["title"], "pr": e.get("pr"), "url": e.get("url"), "author": e.get("author"),
                                "sha": e.get("sha"), "kind": kind, "released_at": r["released_at"]}
    out = set(leave_out or [])
    data: dict[str, Any] = {"changes": list(changes.values()), "left_out": sorted(out & set(changes)), "release_ids": [r["id"] for r in rels],
                            "files": {}, "facts": {}}
    with_history = [r for r in rels if r.get("from_sha")]
    root = git_ops.repo_root(environments.deploy_view(project, env, create=False))
    if root and with_history:
        old, new = with_history[0]["from_sha"], with_history[-1]["to_sha"]
        try:
            files = _files(root, old, new)
            kept, dropped = set(), set()
            for c in changes.values():
                (dropped if c["key"] in out or c["kind"] == "Rolled back" else kept).update(_files_of(root, c))
            skip = dropped - kept  # files that only left out or rolled back changes touched
            data["files"] = classify_files([f for f in files if f["path"] not in skip])
            data["facts"] = facts(root, old, new, skip)
        except git_ops.GitError as exc:  # the branch was rewritten: the changes themselves are still known
            log.info("could not compare the first and last version of a sprint: %s", exc)
    return data


# ---- writing -----------------------------------------------------------------------------------------

def _say(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{d.day} {d:%b %Y}"


def _line(item: dict[str, str]) -> str:
    return f"- **{item['name']}**" + (f": {item['description']}" if item.get("description") else "")


def render(env: dict[str, Any], starts_on: str, ends_on: str, data: dict[str, Any]) -> str:
    """The draft, for people who use the data. A section with nothing in it is left out."""
    out = set(data.get("left_out") or [])
    changes = [c for c in data["changes"] if c["key"] not in out]
    live = [c for c in changes if c["kind"] != "Rolled back"]
    n = len(live)
    lines = [f"_{n} change{'s' if n != 1 else ''} reached {env['name']} from {_say(starts_on)} to {_say(ends_on)}._", ""]

    def section(title: str, rows: list[str]) -> None:
        if rows:
            lines.extend([f"## {title}", "", *rows, ""])

    if not changes:
        lines.append(f"Nothing reached {env['name']} in this period.")
        return "\n".join(lines) + "\n"
    found = data.get("facts") or {}
    metrics = found.get("metrics") or {}
    described = found.get("descriptions") or {}
    models = (data.get("files") or {}).get("model") or {}

    def titles(kind: str) -> list[str]:
        return [f"- {c['title']}" + (f" (#{c['pr']})" if c.get("pr") else "") for c in changes if c["kind"] == kind]

    section("New", titles("New"))
    section("New models", [_line({"name": m, "description": described.get(m, "")}) for m in models.get("added") or []])
    section("New metrics", [_line(m) for m in metrics.get("added") or []])
    section("Metrics that are calculated differently", [_line(m) for m in metrics.get("changed") or []])
    section("Fixes", titles("Fixes"))
    section("Other changes", titles("Other changes"))
    section("Going away", [f"- **{d['name']}** is deprecated" + (f" and will be removed on {d['date']}" if d["date"] else "")
                           + (f". Use {d['instead']} instead" if d["instead"] else "") + "." for d in found.get("deprecated") or []])
    section("Removed or breaking", [*titles("Breaking or removing"), *[f"- **{m}** (model) is no longer built." for m in models.get("removed") or []],
                                    *[f"- **{m['name']}** (metric) is gone." for m in metrics.get("removed") or []]])
    section("Rolled back", titles("Rolled back"))
    people = sorted({c["author"] for c in live if c.get("author")}, key=str.lower)
    if people:
        lines.append(f"_By {', '.join(people)}._")
    return "\n".join(lines).rstrip() + "\n"


def _env(project: dict[str, Any], env_id: int) -> dict[str, Any]:
    env = store.get_environment(env_id)
    if not env or env["project_id"] != project["id"] or env["kind"] == "development":
        raise SprintError("Pick Staging or Production")
    return env


def _name(name: str) -> str:
    name = name.strip()
    if not name:
        raise SprintError("Give the release a name, such as Sprint 14")
    return name[:200]


def create(project: dict[str, Any], name: str, env_id: int, starts_on: str, ends_on: str, leave_out: list[str], username: str | None) -> dict[str, Any]:
    env = _env(project, env_id)
    name = _name(name)
    check_period(starts_on, ends_on)
    data = gather(project, env, starts_on, ends_on, leave_out)
    return store.create_sprint(project_id=project["id"], environment_id=env["id"], name=name, starts_on=starts_on, ends_on=ends_on,
                               notes=render(env, starts_on, ends_on, data), data=data, created_by=username, created_at=store.now())


def rewrite(project: dict[str, Any], sprint: dict[str, Any], **change: Any) -> dict[str, Any]:
    """Write the draft again from what went out, for the same or another period; the wording edits are lost."""
    env = _env(project, sprint["environment_id"])
    first, last = change.get("starts_on") or sprint["starts_on"], change.get("ends_on") or sprint["ends_on"]
    check_period(first, last)
    left_out = change.get("leave_out")
    data = gather(project, env, first, last, (sprint["data"].get("left_out") or []) if left_out is None else left_out)
    return store.update_sprint(sprint["id"], name=_name(change.get("name") or sprint["name"]), starts_on=first, ends_on=last, data=data,
                               notes=render(env, first, last, data), edited=False, edited_by=None) or sprint


def refresh(project: dict[str, Any], env: dict[str, Any], when: str) -> None:
    """A release just arrived: drafts nobody has edited yet take it in."""
    for s in store.list_sprints(project["id"]):
        if s["environment_id"] == env["id"] and not s["edited"] and s["starts_on"] <= when[:10] <= s["ends_on"]:
            rewrite(project, s)


def missing(sprint: dict[str, Any]) -> int:
    """How many releases of its period an edited text does not know about yet."""
    rels = releases_in(sprint["project_id"], sprint["environment_id"], sprint["starts_on"], sprint["ends_on"])
    return len({r["id"] for r in rels} - set(sprint["data"].get("release_ids") or []))


# ---- what has not gone out yet -----------------------------------------------------------------------

def waiting(project: dict[str, Any], env: dict[str, Any]) -> dict[str, Any] | None:
    """The changes in the environment below that this one lacks, as they are now. None without one below."""
    from . import rollbacks
    from .releases import _commits, entries_from, expand

    below, _ = rollbacks._others(project, env)
    if not below:
        return None
    lower = below[0]
    root = rollbacks.repo(project, env, lower["branch"])
    here, there = f"origin/{env['branch']}", f"origin/{lower['branch']}"
    # only what still differs: a squashed promotion has another history but the same code
    files = rollbacks._names(root, here, there)[:2000]
    commits = _commits(root, [f"{here}..{there}", "--", *files]) if files else []
    entries = entries_from(expand(root, commits, []))
    return {"environment": lower["name"], "changes": [{"title": e["title"], "pr": e["pr"], "author": e["author"]} for e in entries]}


# ---- sharing -----------------------------------------------------------------------------------------

def share(project: dict[str, Any], sprint: dict[str, Any], channel_ids: list[int]) -> list[dict[str, Any]]:
    """Post the notes to the chosen channels. Says for each whether it arrived."""
    channels = [c for c in store.list_channels(project["id"]) if c["id"] in channel_ids and c["kind"] in NEWS_KINDS]
    if not channels:
        raise SprintError("Choose a Slack, Teams, email or webhook channel to share it in")
    alert = {"action": "trigger", "news": True, "key": f"eltmo-sprint-{sprint['id']}", "severity": "info",
             "summary": f"{project['name']}: {sprint['name']}", "description": sprint["notes"],
             "link": f"{config.public_url()}/p/{project['id']}/releases?view=sprints&sprint={sprint['id']}"}
    results = []
    for ch in channels:
        error = None
        try:
            alerts.send(ch, alert)
        except Exception as exc:  # noqa: BLE001 - one channel failing must not stop the others
            error = str(exc)
        store.add_alert_event(project_id=project["id"], channel_id=ch["id"], alert_key=alert["key"], kind="trigger",
                              status="failed" if error else "sent", detail=(error or alert["summary"])[:1000], event="sprint_shared")
        results.append({"channel": ch["name"], "ok": error is None, "error": error})
    if any(r["ok"] for r in results):
        store.update_sprint(sprint["id"], shared_at=store.now())
    return results


def markdown(project: dict[str, Any], sprint: dict[str, Any]) -> str:
    return f"# {project['name']}: {sprint['name']}\n\n{sprint['notes'].strip()}\n"
