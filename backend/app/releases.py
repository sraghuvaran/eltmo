"""Release notes: written automatically each time an environment's branch moves.

When Staging or Production receives new code (a pull request merged into its branch, the moment
deploy on merge notices it), Eltmo writes a release: which pull requests went out, who wrote
them, and which models, seeds, macros, tests, dlt pipelines and jobs were added, changed or removed.
The notes come from git itself (no GitHub access needed): the branch's own commits, and the list
a promotion pull request carries. Where GitHub can be reached, pull requests add their labels.

A release can be edited (an admin or developer fixes the wording) or written again from the
commits. The Releases page shows them as a list and as a calendar, and `changelog` joins them
into one markdown file.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from . import alerts, config, environments, git_ops, github_flow, sprints, store

log = logging.getLogger("eltmo.releases")
PR_NUMBER = re.compile(r"\(#(\d+)\)\s*$|^Merge pull request #(\d+)\b")
CI_MARK = re.compile(r"\s*\[(?:skip ci|ci skip|no ci|skip actions|actions skip)\]", re.I)  # for GitHub, not for readers
MERGED_FROM = re.compile(r"^Merge pull request #\d+ from [^/\s]+/(?P<head>\S+)")
ROLLED_BACK = re.compile(r"^(?:roll\s?back|revert)\b", re.I)
BULLET = re.compile(r"^\s*[-*]\s+(.+?)(?:\s+\(([0-9a-f]{7,40}),\s*([^)]*)\))?\s*$")
MAX_ENTRIES = 200


def _pr_of(subject: str) -> int | None:
    m = PR_NUMBER.search(CI_MARK.sub("", subject).strip())
    return int(next(g for g in m.groups() if g)) if m else None


def _clean(subject: str) -> str:
    """A title without the PR number, "[skip ci]" or a trailing "Co-authored-by: ..." trailer."""
    subject = re.split(r"\s+Co-authored-by:", subject, maxsplit=1, flags=re.I)[0]
    subject = CI_MARK.sub("", subject)
    return re.sub(r"\s*\(#\d+\)\s*$", "", subject).strip()


def _log(root: Any, old: str, new: str) -> list[dict[str, str]]:
    """The first-parent history between two commits (merge and squash commits, not the branch commits inside them)."""
    return _commits(root, [f"{old}..{new}"])


def _commits(root: Any, what: list[str]) -> list[dict[str, str]]:
    out = git_ops.git(["log", "--first-parent", "--format=%H%x1f%an%x1f%aI%x1f%s%x1f%b%x1f%P%x1e", "-n", str(MAX_ENTRIES), *what], root)
    commits = []
    for chunk in out.split("\x1e"):
        parts = chunk.strip("\n").split("\x1f")
        if len(parts) >= 4 and parts[0].strip():
            commits.append({"sha": parts[0].strip(), "author": parts[1], "at": parts[2], "subject": parts[3],
                            "body": parts[4].strip() if len(parts) > 4 else "", "parents": parts[5] if len(parts) > 5 else ""})
    return commits


def expand(root: Any, commits: list[dict[str, str]], branches: list[str]) -> list[dict[str, str]]:
    """A merged promotion ("Merge pull request #9 from acme/stage") stands for the changes it carried: put those in its place."""
    heads = {b for b in branches if b}
    out: list[dict[str, str]] = []
    for c in commits:
        m = MERGED_FROM.match(c["subject"])
        parents = c.get("parents", "").split()
        if m and len(parents) == 2 and (m["head"] in heads or m["head"].startswith("promote/")):
            files = git_ops.git(["diff", "--name-only", "-z", parents[0], c["sha"]], root).split("\0")
            inside = [i for i in _commits(root, [f"{parents[0]}..{parents[1]}", "--", *[f for f in files if f][:2000]])
                      if not i["subject"].startswith("Promote ")] if any(files) else []
            if inside:
                out += inside
                continue
        out.append(c)
    return out


def entries_from(commits: list[dict[str, str]]) -> list[dict[str, Any]]:
    """One entry per change that went out. A promotion carries a list of the commits it moves: those are the entries."""
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(subject: str, author: str, sha: str | None, body: str = "", via: str | None = None) -> None:
        pr = _pr_of(subject)
        key = f"pr{pr}" if pr else _clean(subject)
        if key in seen:
            return
        seen.add(key)
        entries.append({"title": _clean(subject), "pr": pr, "author": author, "sha": (sha or "")[:10],
                        "body": body, "labels": [], "via": via})

    for c in commits:
        bullets = [BULLET.match(line) for line in c["body"].splitlines()]
        bullets = [b for b in bullets if b]
        promotion = bool(re.search(r"promote", c["subject"], re.I)) and bool(bullets) and not ROLLED_BACK.match(c["subject"])
        if promotion:
            for b in bullets:
                add(b.group(1), (b.group(3) or c["author"]).strip(), b.group(2), via=_clean(c["subject"]))
        else:
            body = "\n".join(line for line in c["body"].splitlines() if line.strip() and not line.lower().startswith(("co-authored-by", "claude-session", "signed-off-by")))
            subject = c["subject"]
            if MERGED_FROM.match(subject) and body:  # GitHub puts the pull request's title on the first line of the text
                title, _, body = body.partition("\n")
                subject = f"{title} (#{_pr_of(subject)})"
            add(subject, c["author"], c["sha"], body[:400])
    return entries


FILE_KINDS = [
    ("model", re.compile(r"(?:^|/)(?:models)/.+\.(?:sql|py)$")),
    ("seed", re.compile(r"(?:^|/)seeds/.+\.csv$")),
    ("snapshot", re.compile(r"(?:^|/)snapshots/.+\.(?:sql|yml)$")),
    ("test", re.compile(r"(?:^|/)tests/.+\.sql$")),
    ("macro", re.compile(r"(?:^|/)macros/.+\.sql$")),
    ("properties", re.compile(r"(?:^|/)models/.+\.ya?ml$")),
    ("pipeline", re.compile(r"(?:^|/)ingest/[^/]+\.py$")),
    ("job", re.compile(r"(?:^|/)\.(?:eltmo|datakiln)/jobs/.+\.ya?ml$")),
    ("packages", re.compile(r"(?:^|/)(?:packages|dependencies)\.yml$")),
    ("project", re.compile(r"(?:^|/)dbt_project\.yml$")),
]


def classify_files(files: list[dict[str, str]]) -> dict[str, dict[str, list[str]]]:
    """Files changed, by what they are and whether they were added (A), changed (M) or removed (D)."""
    out: dict[str, dict[str, list[str]]] = {}
    for f in files:
        path = f["path"]
        for kind, pattern in FILE_KINDS:
            if pattern.search(path):
                name = path.rsplit("/", 1)[-1]
                name = name.rsplit(".", 1)[0] if kind in ("model", "seed", "snapshot", "test", "macro", "pipeline", "job") else name
                bucket = {"A": "added", "D": "removed"}.get(f["status"], "changed")
                out.setdefault(kind, {"added": [], "changed": [], "removed": []})[bucket].append(name)
                break
    return {k: {b: sorted(set(v)) for b, v in d.items()} for k, d in out.items()}


def _files(root: Any, old: str, new: str) -> list[dict[str, str]]:
    files = []
    for line in git_ops.git(["diff", "--name-status", "--no-renames", old, new], root).splitlines()[:2000]:
        status, _, path = line.partition("\t")
        files.append({"status": status[:1], "path": path})
    return files


def label_kind(entry: dict[str, Any]) -> str:
    labels = " ".join(entry.get("labels") or []).lower()
    title = entry["title"].lower()
    if ROLLED_BACK.match(title):
        return "Rolled back"
    if "break" in labels or title.startswith(("breaking", "remove", "drop")):
        return "Breaking or removing"
    if "bug" in labels or re.match(r"^(fix|bugfix|hotfix)\b", title):
        return "Fixes"
    if "feature" in labels or "enhancement" in labels or re.match(r"^(add|new|feat|feature)\b", title):
        return "New"
    return "Other changes"


def render(project_name: str, env: dict[str, Any], released_at: str, data: dict[str, Any]) -> tuple[str, str]:
    """(title, markdown) for a release."""
    entries = data.get("entries") or []
    models = (data.get("files") or {}).get("model", {"added": [], "changed": [], "removed": []})
    day = released_at[:10]
    bits = [f"{len(entries)} change{'s' if len(entries) != 1 else ''}"]
    if models["added"]:
        bits.append(f"{len(models['added'])} new model{'s' if len(models['added']) != 1 else ''}")
    if models["removed"]:
        bits.append(f"{len(models['removed'])} model{'s' if len(models['removed']) != 1 else ''} removed")
    title = f"{env['name']} release, {day}" if entries else f"{env['name']} update, {day}"
    lines = [f"_{', '.join(bits)}. Released {released_at.replace('T', ' ')[:16]} UTC to **{env['name']}**._", ""]
    if not entries:
        lines += ["The branch moved, but no commits were found between the two versions.", ""]
    groups: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        groups.setdefault(label_kind(e), []).append(e)
    for name in ("Breaking or removing", "Rolled back", "New", "Fixes", "Other changes"):
        if name not in groups:
            continue
        lines += [f"## {name}", ""]
        for e in groups[name]:
            ref = f" (#{e['pr']})" if e.get("pr") else ""
            who = f" by {e['author']}" if e.get("author") else ""
            lines.append(f"- **{e['title']}**{ref}{who}")
            body = (e.get("body") or "").strip()
            if body and not e.get("via"):
                first = " ".join(body.split("\n")[:3]).strip()
                if first and first.lower() != e["title"].lower():
                    lines.append(f"  {first[:240]}")
        lines.append("")
    files = data.get("files") or {}
    names = {"model": "Models", "seed": "Seeds", "snapshot": "Snapshots", "macro": "Macros", "test": "Tests",
             "pipeline": "dlt pipelines", "job": "Jobs", "packages": "dbt packages", "properties": "Model properties (YAML)",
             "project": "dbt project settings"}
    section = []
    for kind in ("model", "seed", "snapshot", "macro", "test", "pipeline", "job", "properties", "packages", "project"):
        d = files.get(kind)
        if not d:
            continue
        parts = [f"{b} {', '.join(f'`{n}`' for n in d[b][:12])}{' …' if len(d[b]) > 12 else ''}" for b in ("added", "changed", "removed") if d[b]]
        if parts:
            section.append(f"- **{names[kind]}:** " + "; ".join(parts))
    if section:
        lines += ["## What changed in the project", "", *section, ""]
    if models["removed"]:
        lines += ["> **Heads up:** removed models stay in the warehouse until someone drops them, but anything that reads them from the next build on will break.", ""]
    return title, "\n".join(lines).rstrip() + "\n"


def _enrich(project: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    """Add GitHub labels where the API is reachable; everything works without."""
    for e in entries[:40]:
        if not e.get("pr"):
            continue
        try:
            pr = github_flow._api(project, "GET", f"/pulls/{e['pr']}")  # noqa: SLF001
        except Exception:  # noqa: BLE001 - no token, a deploy key, offline: the commit text is enough
            return
        e["labels"] = [lbl.get("name", "") for lbl in pr.get("labels") or []]
        e["author"] = (pr.get("user") or {}).get("login") or e.get("author")
        if pr.get("title"):
            e["title"] = _clean(pr["title"])
        e["url"] = pr.get("html_url")


def build(project: dict[str, Any], env: dict[str, Any], old: str | None, new: str, released_at: str | None = None,
          enrich: bool = True) -> dict[str, Any]:
    """The data of a release: entries (changes) and files changed, from git."""
    view = environments.deploy_view(project, env, create=False)
    root = git_ops.repo_root(view)
    data: dict[str, Any] = {"entries": [], "files": {}}
    if root and old and old != new:
        try:
            data["entries"] = entries_from(expand(root, _log(root, old, new), [e["branch"] for e in store.list_environments(project["id"]) if e["id"] != env["id"]]))
            data["files"] = classify_files(_files(root, old, new))
        except git_ops.GitError as exc:
            log.warning("could not read the history for release notes: %s", exc)
    if enrich:
        _enrich(project, data["entries"])
    return data


def record(project: dict[str, Any], env: dict[str, Any], old: str | None, new: str, released_at: str | None = None,
           notify: bool = True, enrich: bool = True) -> dict[str, Any] | None:
    """Write the release for a branch that moved from `old` to `new` (once per commit)."""
    if store.get_release_for(env["id"], new):
        return None
    when = released_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    data = build(project, env, old, new, enrich=enrich)
    title, notes = render(project["name"], env, when, data)
    rel = store.create_release(project_id=project["id"], environment_id=env["id"], from_sha=old, to_sha=new,
                               released_at=when, title=title, notes=notes, data=data)
    try:
        sprints.refresh(project, env, when)
    except Exception:  # noqa: BLE001 - the release itself is written; a sprint can be written again by hand
        log.warning("could not add release %s to its sprint", rel["id"], exc_info=True)
    if not notify:
        return rel
    try:
        alerts.notify(project["id"], "release_published", {
            "action": "trigger", "key": f"eltmo-release-{rel['id']}", "severity": "info", "news": True, "component": env["name"],
            "summary": f"{title}: {len(data['entries'])} change(s)", "description": notes[:1500],
            "link": f"{config.public_url()}/p/{project['id']}/releases"})
    except Exception:  # noqa: BLE001 - a channel that is down must not lose the release
        log.warning("could not announce release %s", rel["id"], exc_info=True)
    return rel


def regenerate(project: dict[str, Any], rel: dict[str, Any], who: str | None = None) -> dict[str, Any]:
    env = store.get_environment(rel["environment_id"])
    if not env:
        raise ValueError("The environment no longer exists")
    data = build(project, env, rel.get("from_sha"), rel["to_sha"])
    title, notes = render(project["name"], env, rel["released_at"], data)
    return store.update_release(rel["id"], title=title, notes=notes, data=data, edited=False, edited_by=None) or rel


def changelog(project: dict[str, Any], rels: list[dict[str, Any]], env_names: dict[int, str]) -> str:
    """Every release in one markdown file, newest first."""
    out = [f"# {project['name']}: changelog", ""]
    for r in rels:
        out += [f"## {r['title']}", ""]
        out += [("#" + line) if line.startswith("## ") else line for line in r["notes"].splitlines()]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def backfill(project: dict[str, Any], env: dict[str, Any], count: int = 10) -> list[dict[str, Any]]:
    """Write releases for the branch's recent history, newest last, for an environment that had none."""
    view = environments.deploy_view(project, env, create=False)
    root = git_ops.repo_root(view)
    if not root:
        return []
    ref = f"origin/{env['branch']}" if env.get("branch") else "HEAD"
    try:
        out = git_ops.git(["log", "--first-parent", "--format=%H %P%x1f%aI", "-n", str(max(1, min(count, 50))), ref], root)
    except git_ops.GitError:
        return []
    made = []
    for line in out.splitlines():
        head, _, at = line.partition("\x1f")
        shas = head.split()
        if len(shas) < 2:
            continue  # the very first commit has nothing to compare with
        rel = record(project, env, shas[1], shas[0], released_at=at[:19] + "+00:00" if len(at) >= 19 else None, notify=False, enrich=False)
        if rel:
            made.append(rel)
    return made
