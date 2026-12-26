"""Who may open which report: ``reports/access.yaml``, kept in git and enforced by Eltmo.

The file has the form of Evidence's own (which only its paid service enforces):

    project:
      grants: {viewers: [$org]}          # everyone who can open Reports here
    folders:
      finance:                           # everything under pages/finance/
        inherit: false                   # only these, not the people above
        grants: {viewers: [finance-team]}
    pages:
      finance/board:
        grants: {viewers: [ceo@example.com]}   # these too

It narrows what a person's role and environment already allow and never adds to it. Developers and admins see
every report: they can read the files anyway. A file that cannot be understood hides the reports from everyone
else, because guessing could show one to the wrong person.

An admin can also set who sees a report in one environment at once, without a pull request. That is kept in the app's
database, is audited, and stands in for what the file says about the same report, folder or project until it is undone.
"""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import yaml

from . import access, auth, files, store

FILE = "reports/access.yaml"
EVERYONE = "$org"
_PATH = re.compile(r"^[a-z0-9_.-]+(/[a-z0-9_.-]+)*$")


class AccessError(ValueError):
    """Shown to the person as is."""


def team_id(name: str) -> str:
    """A team's name as written in the file: "Finance team" is finance-team."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _viewers(node: Any, where: str, everyone: bool) -> list[str]:
    grants = node.get("grants") if isinstance(node, dict) else None
    viewers = grants.get("viewers") if isinstance(grants, dict) else None
    if not isinstance(viewers, list) or not all(isinstance(v, str) and v.strip() for v in viewers):
        raise AccessError(f"{where} needs grants: {{viewers: [...]}} with a list of teams and email addresses")
    out = [v.strip().lower() for v in viewers]
    for v in out:
        if v == EVERYONE and not everyone:
            raise AccessError(f"{where}: {EVERYONE} (everyone) can only be used under project")
        if v != EVERYONE and "@" not in v and team_id(v) != v:
            raise AccessError(f"{where}: write the team {v!r} as {team_id(v)}")
    return out


def parse(text: str) -> dict[str, Any]:
    """{'project': viewers, 'folders': {path: (inherit, viewers)}, 'pages': {...}}"""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise AccessError(f"it is not valid YAML ({str(exc).splitlines()[0]})") from exc
    if not isinstance(doc, dict) or "project" not in doc:
        raise AccessError("it needs a project entry with its viewers")
    extra = sorted(str(k) for k in set(doc) - {"project", "folders", "pages"})
    if extra:
        raise AccessError(f"{', '.join(extra)} is not known here. Use project, folders and pages")
    out: dict[str, Any] = {"project": _viewers(doc["project"], "project", True), "folders": {}, "pages": {}}
    for part in ("folders", "pages"):
        rules = doc.get(part) or {}
        if not isinstance(rules, dict):
            raise AccessError(f"{part} must list paths")
        for path, rule in rules.items():
            where = f"{part}: {path}"
            if not isinstance(path, str) or not _PATH.match(path) or path.endswith(".md"):
                raise AccessError(f"{where}: write the path in lower case, without a slash at either end and without .md")
            if not isinstance(rule, dict) or set(rule) - {"inherit", "grants"}:
                raise AccessError(f"{where} can only have inherit and grants")
            inherit = rule.get("inherit", True)
            if not isinstance(inherit, bool):
                raise AccessError(f"{where}: inherit is true or false")
            out[part][path] = (inherit, _viewers(rule, where, False))
    return out


def _shared_env(project: dict[str, Any]) -> dict[str, Any] | None:
    """The environment being viewed, unless it is Development, where the file itself is edited."""
    env = project.get("environment") or {}
    return env if env.get("id") and env.get("kind") != "development" else None


def set_here(project: dict[str, Any]) -> list[dict[str, Any]]:
    """What admins set in this environment."""
    env = _shared_env(project)
    return store.report_access(env["id"]) if env else []


def rules(project: dict[str, Any]) -> dict[str, Any] | None:
    """The rules of the environment being viewed; None when there are none, so everyone sees every report."""
    found, extra = _in_git(project), set_here(project)
    if not extra:
        return found
    out = {"project": [EVERYONE], "folders": {}, "pages": {}} if found is None else \
        {"project": found["project"], "folders": dict(found["folders"]), "pages": dict(found["pages"])}
    for r in extra:
        if r["kind"] == "project":
            out["project"] = r["viewers"]
        else:
            out[r["kind"] + "s"][r["path"]] = (r["inherit"], r["viewers"])
    return out


def _in_git(project: dict[str, Any]) -> dict[str, Any] | None:
    root = Path(project["path"]) / "reports"
    found = [p for p in (root / "access.yaml", root / "access.yml") if p.exists() or p.is_symlink()]
    if not found:
        return None
    if len(found) > 1:
        raise AccessError("there is both an access.yaml and an access.yml. Keep one")
    if found[0].is_symlink() or not found[0].is_file():
        raise AccessError("it must be a plain file")
    try:
        return parse(found[0].read_text())
    except (OSError, UnicodeDecodeError) as exc:
        raise AccessError("it cannot be read") from exc


def _levels(found: dict[str, Any], slug: str, folder: bool = False) -> list[tuple[str, str, list[str]]]:
    """(kind, path, viewers) of every rule that counts for a page: from the deepest place that stops inheriting, down."""
    parts = slug.lower().split("/")
    levels = [("project", "", True, found["project"])]
    levels += [("folder", p, *found["folders"][p]) for p in ("/".join(parts[:n]) for n in range(1, len(parts) + folder))
               if p in found["folders"]]
    if not folder and slug.lower() in found["pages"]:
        levels.append(("page", slug.lower(), *found["pages"][slug.lower()]))
    start = max((i for i, (_, _, inherit, _) in enumerate(levels) if not inherit), default=0)
    return [(kind, path, viewers) for kind, path, _, viewers in levels[start:]]


def audience(found: dict[str, Any], slug: str, folder: bool = False) -> set[str]:
    """Everyone the rules let in."""
    return {v for _, _, viewers in _levels(found, slug, folder) for v in viewers}


def _sees_all(user: dict[str, Any] | None, project: dict[str, Any]) -> bool:
    env = (project.get("environment") or {}).get("id") or access.dev_env_id(project["id"])
    return access.has(access.project_role(user, project, env), "developer")


def _names(user: dict[str, Any] | None) -> set[str]:
    if not user or not user.get("id"):
        return {EVERYONE}
    mine = set(store.user_team_ids(user["id"]))
    names = {team_id(t["name"]) for t in store.list_teams() if t["id"] in mine}
    if user.get("email"):
        names.add(user["email"].strip().lower())
    return names | {EVERYONE}


class View:
    """What one person may open in one environment."""

    def __init__(self, project: dict[str, Any], user: dict[str, Any] | None = None, team: str | None = None):
        user = user if user is not None else auth.current_user()
        self.all = not team and _sees_all(user, project)
        self.problem: str | None = None
        self.rules: dict[str, Any] | None = None
        try:
            self.rules = rules(project)
        except AccessError as exc:
            self.problem = str(exc)
        self.names = {team, EVERYONE} if team else set() if self.all or not self.rules else _names(user)

    def sees(self, slug: str) -> bool:
        if self.all or (self.rules is None and not self.problem):
            return True
        return self.rules is not None and bool(audience(self.rules, slug) & self.names)

    def sees_file(self, path: str) -> bool:
        """For places that show files of the repository."""
        page = re.search(r"(?:^|/)reports/pages/(.+)\.md$", path, re.I)  # the project can be a folder of the repository
        if page:
            return self.sees(page[1])
        return self.all or not re.search(r"(?:^|/)reports/(?:access|folders)\.ya?ml$", path, re.I)

    def sees_in_git(self, root: Path | None, path: str) -> bool:
        """For a path given to git, which also takes folders and patterns: those could reach a hidden report."""
        if self.all or (self.rules is None and not self.problem):
            return True
        target = (root / path).resolve() if root else None
        return bool(target and target.is_file() and target.is_relative_to(root.resolve())
                    and self.sees_file(target.relative_to(root.resolve()).as_posix()))


def describe(project: dict[str, Any], slugs: list[str], folders: list[str] | None = None) -> dict[str, Any]:
    """For developers: who sees each report and folder and why, and what in the rules matches nothing."""
    out: dict[str, Any] = {"problem": None, "warnings": [], "audience": {}, "folders": {}, "why": {}, "rules": [],
                           "can_set": can_set(project)}
    try:
        in_git, found = _in_git(project), rules(project)
    except AccessError as exc:
        return {**out, "problem": f"{FILE} has a mistake: {exc}. Until it is fixed, only developers and admins see reports."}
    if found is None:
        return out
    here = {(r["kind"], r["path"]): r for r in set_here(project)}
    teams = {team_id(t["name"]) for t in store.list_teams()}
    emails = {(u.get("email") or "").strip().lower() for u in store.list_users()}
    named = {*found["project"], *(v for part in ("folders", "pages") for _, vs in found[part].values() for v in vs)} - {EVERYONE}
    warnings = [f"No team is called {v}." if "@" not in v else f"No user has the email address {v}."
                for v in sorted(named) if v not in (emails if "@" in v else teams)]
    lower = {s.lower() for s in slugs}
    known = {f.lower() for f in folders or []}
    warnings += [f"There is no report {p}." for p in found["pages"] if p not in lower]
    warnings += [f"There is no folder {f}." for f in found["folders"] if f not in known and not any(s.startswith(f + "/") for s in lower)]

    def rule(kind: str, path: str, inherit: bool, viewers: list[str]) -> dict[str, Any]:
        mine = here.get((kind, path))
        before = None
        if in_git:
            before = (True, in_git["project"]) if kind == "project" else in_git[kind + "s"].get(path)
        return {"kind": kind, "path": path, "inherit": inherit, "viewers": viewers, "set_here": bool(mine),
                "by": mine["updated_by"] if mine else None, "at": mine["updated_at"] if mine else None,
                "in_git": {"inherit": before[0], "viewers": before[1]} if mine and before else None}

    listed = [rule("project", "", True, found["project"])]
    listed += [rule(k, p, *found[k + "s"][p]) for k in ("folder", "page") for p in found[k + "s"]]
    why = {s: [{"kind": k, "path": p} for k, p, _ in _levels(found, s)] for s in slugs}
    return {**out, "warnings": warnings, "audience": {s: sorted(audience(found, s)) for s in slugs},
            "folders": {f: sorted(audience(found, f, True)) for f in folders or []}, "why": why, "rules": listed}


def can_set(project: dict[str, Any]) -> bool:
    """May this person change who sees a report here at once? Admins of the environment, outside Development."""
    env = _shared_env(project)
    return bool(env and access.has(access.project_role(auth.current_user(), project, env["id"]), "admin"))


def set_now(project: dict[str, Any], kind: str, path: str, viewers: list[str] | None, inherit: bool = False) -> str:
    """An admin's choice for the environment being viewed, from now on; None goes back to the file in git."""
    env = _shared_env(project)
    if not env or not can_set(project):
        raise PermissionError("Only admins of an environment can change who sees its reports at once")
    path = "" if kind == "project" else path.lower()
    if kind != "project" and not _PATH.match(path):
        raise AccessError("Name the report or folder")
    if viewers is not None:
        viewers = _viewers({"grants": {"viewers": viewers}}, "The list", kind == "project")
        if kind == "project":
            inherit = True
    store.set_report_access(project["id"], env["id"], kind, path, inherit, viewers, (auth.current_user() or {}).get("username"))
    what = "all reports" if kind == "project" else f"{'folder' if kind == 'folder' else 'report'} {path}"
    if viewers is None:
        return f"who sees {what} in {env['name']}: as in git again"
    return f"who sees {what} in {env['name']}: {', '.join(viewers) or 'developers and admins only'}" + (" (and those above it)" if inherit and kind != "project" else "")


def seen_by(project: dict[str, Any], slugs: list[str], who: str) -> dict[str, Any]:
    """The reports one person or team would find in this environment."""
    who = who.strip().lower()
    env = project.get("environment") or {}
    name = env.get("name") or "Development"
    if "@" not in who:
        team = next((t for t in store.list_teams() if team_id(t["name"]) == who), None)
        if not team:
            raise AccessError("There is no such team")
        view = View(project, team=who)
        return {"reports": [s for s in slugs if view.sees(s)],
                "note": f"What {team['name']} opens for people who may open reports in {name}. Someone can see more through another team."}
    user = next((u for u in store.list_users() if (u.get("email") or "").strip().lower() == who), None)
    if not user:
        raise AccessError("There is no user with that email address")
    label = user.get("name") or user["username"]
    role = access.project_role(user, project, env.get("id") or access.dev_env_id(project["id"]))
    if user.get("disabled") or not access.has(role, "consumer"):
        return {"reports": [], "note": f"{label} cannot open {name}, so no report of it either. An admin can change that under Access."}
    view = View(project, user)
    return {"reports": [s for s in slugs if view.sees(s)],
            "note": f"{label} is {'an admin' if role == 'admin' else 'a ' + role} here and sees every report." if view.all else f"The reports {label} finds in {name}."}


def choices() -> list[dict[str, str]]:
    return ([{"value": team_id(t["name"]), "label": t["name"], "hint": f"team, {len(t['members'])} people"} for t in store.list_teams()]
            + [{"value": u["email"].strip().lower(), "label": u.get("name") or u["username"], "hint": u["email"]}
               for u in store.list_users() if u.get("email")])


def _file(project: dict[str, Any]) -> str:
    return "reports/access.yml" if (Path(project["path"]) / "reports/access.yml").exists() else FILE


def _edit(project: dict[str, Any], change: Any) -> None:
    """Change the file and keep its comments. ``change`` gets the document."""
    from ruamel.yaml import YAML

    _in_git(project)  # do not write into a file that has a mistake
    path = _file(project)
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    exists = files.safe_path(project, path).exists()
    doc = y.load(files.read(project, path)) if exists else {"project": {"grants": {"viewers": [EVERYONE]}}}
    change(doc)
    for part in ("folders", "pages"):
        if part in doc and not doc[part]:
            doc.pop(part)
    out = io.StringIO()
    y.dump(doc, out)
    parse(out.getvalue())
    files.write(project, path, out.getvalue())


def save(project: dict[str, Any], path: str, viewers: list[str] | None, kind: str = "page", inherit: bool = False) -> None:
    """Give a report, a folder or the project its own audience in the file, or (None) let it follow what is above it."""
    if viewers is None and not files.safe_path(project, _file(project)).exists():
        return

    def change(doc: Any) -> None:
        names = None if viewers is None else [v.strip().lower() for v in viewers]
        if kind == "project":
            doc["project"] = {"grants": {"viewers": [EVERYONE] if names is None else names}}
            return
        part = doc.get(kind + "s") or {}
        if names is None:
            part.pop(path.lower(), None)
        else:
            part[path.lower()] = {"inherit": inherit, "grants": {"viewers": names}}
        doc[kind + "s"] = part

    _edit(project, change)


def moved(project: dict[str, Any], kind: str, old: str, new: str | None) -> None:
    """A page or folder got another address (or, with None, is gone): its rules go with it."""
    old, new = old.lower(), new.lower() if new else None
    if new:
        store.report_moved(project["id"], kind, old, new)
    found = _in_git(project)
    if not found or not any(p == old or (kind == "folder" and p.startswith(old + "/")) for part in ("folders", "pages") for p in found[part]):
        return

    def change(doc: Any) -> None:
        for part in ("folders", "pages"):
            for p in list(doc.get(part) or {}):
                if (p == old and part == kind + "s") or (kind == "folder" and p.startswith(old + "/")):
                    rule = doc[part].pop(p)
                    if new:
                        doc[part][new + p[len(old):]] = rule

    _edit(project, change)
