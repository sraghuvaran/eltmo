"""How reports are organised: folders, their names and order, and moving a report from one to another.

A folder of reports is a folder under ``reports/pages/``. Its name for people and its place are in
``reports/folders.yaml``, which also keeps a folder that has no report yet:

    finance: {title: Finance, position: 1}
    finance/board: {title: Board pack}

A report's own name and place are in its page (``title`` and ``sidebar_position``, as Evidence has them). All of this
is files, so it is changed in Development and reaches the other environments like any other change.
"""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import yaml

from . import files, reportaccess, reportcharts
from .reports import FOLDER, ReportError, pages

FILE = f"{FOLDER}/folders.yaml"
MAX_DEPTH = 5


def _known(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    path = Path(project["path"]) / FILE
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        doc = yaml.safe_load(path.read_text())
    except (yaml.YAMLError, OSError, UnicodeDecodeError):
        return {}
    return {str(k).strip("/").lower(): v if isinstance(v, dict) else {} for k, v in doc.items()} if isinstance(doc, dict) else {}


def _above(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:n]) for n in range(1, len(parts))]


def listing(project: dict[str, Any], slugs: list[str], every: bool = True) -> list[dict[str, Any]]:
    """The folders of these reports, and with ``every`` also the empty ones, in order."""
    known = _known(project)
    found = {f for s in slugs for f in _above(s)}
    if every:
        found |= {f for k in known for f in (*_above(k), k)}
    out = []
    for path in found:
        own = known.get(path.lower(), {})
        position = own.get("position")
        out.append({"path": path, "title": str(own.get("title") or path.rsplit("/", 1)[-1].replace("-", " ").replace("_", " ").capitalize()),
                    "_position": position if isinstance(position, (int, float)) else 1e9})
    out.sort(key=lambda f: (f["_position"], f["title"].lower()))
    return [{k: v for k, v in f.items() if k != "_position"} for f in out]


def _write(project: dict[str, Any], change: Any) -> None:
    from ruamel.yaml import YAML

    y = YAML()
    y.width = 4096
    exists = files.safe_path(project, FILE).exists()
    doc = (y.load(files.read(project, FILE)) if exists else None) or {}
    if not isinstance(doc, dict):
        raise ReportError(f"{FILE} has a mistake. Fix it in Develop first")
    change(doc)
    out = io.StringIO()
    y.dump(doc, out)
    files.write(project, FILE, out.getvalue() if doc else "{}\n")


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60].strip("-")


def _folder(project: dict[str, Any], path: str, slugs: list[str]) -> str:
    """An existing folder ('' is the top), as it is written on disk."""
    if not path:
        return ""
    found = next((f["path"] for f in listing(project, slugs) if f["path"].lower() == path.lower()), None)
    if found is None:
        raise ReportError("That folder is not there any more")
    return found


def _title(value: Any) -> str:
    title = " ".join(str(value or "").split())[:100]
    if not title:
        raise ReportError("Give it a name")
    return title


def _relink(project: dict[str, Any], old: str, new: str, folder: bool) -> None:
    """Links in other reports follow a report that moved."""
    end = "/" if folder else "[)\"'?#]"
    link = re.compile(f"(?<=[(\"'])/{re.escape(old)}(?={end})")
    for path in sorted((Path(project["path"]) / FOLDER / "pages").rglob("*.md")):
        if path.is_symlink() or not path.is_file():
            continue
        text = path.read_text(errors="surrogateescape")
        changed = link.sub(lambda _: "/" + new, text)
        if changed != text:
            path.write_text(changed, errors="surrogateescape")


def organize(project: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    """One change to the list of reports. Answers with where the report or folder is now."""
    listed = pages(project)
    slugs = [p["slug"] for p in listed]
    action, base = op.get("action"), Path(project["path"]) / FOLDER / "pages"

    def report(slug: Any) -> dict[str, Any]:
        page = next((p for p in listed if p["slug"] == slug), None)
        if not page:
            raise ReportError("That report is not there any more")
        return page

    if action == "new_folder":
        title, parent = _title(op.get("title")), _folder(project, op.get("parent") or "", slugs)
        name = _slug(title)
        if not name:
            raise ReportError("Give the folder a name with letters or numbers")
        path = f"{parent}/{name}" if parent else name
        if path.count("/") >= MAX_DEPTH:
            raise ReportError("Folders cannot go deeper than this")
        if any(f["path"].lower() == path for f in listing(project, slugs)):
            raise ReportError(f"There is already a folder called {title} here")
        _write(project, lambda d: d.__setitem__(path, {"title": title}))
        return {"folder": path}

    if action == "rename":
        title = _title(op.get("title"))
        if op.get("report"):
            page = report(op["report"])
            text = files.read(project, page["file"])
            text = reportcharts.set_page(text, {"title": title})
            heading = re.compile(rf"^# {re.escape(page['title'])}[ \t]*$", re.M)
            files.write(project, page["file"], heading.sub(lambda _: f"# {title}", text, count=1))
            return {"report": page["slug"]}
        path = _folder(project, op.get("folder") or "", slugs)
        if not path:
            raise ReportError("Name the folder")
        _write(project, lambda d: d.__setitem__(path.lower(), {**(d.get(path.lower()) or {}), "title": title}))
        return {"folder": path}

    if action == "move":
        to = _folder(project, op.get("to") or "", slugs)
        kind, old = ("page", report(op["report"])["slug"]) if op.get("report") else ("folder", _folder(project, op.get("folder") or "", slugs))
        if not old:
            raise ReportError("Name what to move")
        name = old.rsplit("/", 1)[-1]
        new = f"{to}/{name}" if to else name
        if new == old:
            return {"report" if kind == "page" else "folder": old}
        if kind == "folder" and (to.lower() + "/").startswith(old.lower() + "/"):
            raise ReportError("A folder cannot move into itself")
        if kind == "page" and old.lower() in ("home", "index", "readme"):
            raise ReportError("This is the first page of the reports, so it stays at the top")
        ext = ".md" if kind == "page" else ""
        source, target = files.safe_path(project, f"{FOLDER}/pages/{old}{ext}"), files.safe_path(project, f"{FOLDER}/pages/{new}{ext}")
        if target.exists() or (kind == "folder" and any(f["path"].lower() == new.lower() for f in listing(project, slugs))):
            raise ReportError(f"There is already a {'report' if kind == 'page' else 'folder'} called {name} there")
        reportaccess.moved(project, kind, old, new)  # first: it refuses when access.yaml has a mistake
        if source.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
        _keep(project, _above(old))
        if kind == "folder":
            def rename(d: Any) -> None:
                for k in list(d):
                    if k == old.lower() or str(k).startswith(old.lower() + "/"):
                        d[new.lower() + k[len(old):]] = d.pop(k)
            _write(project, rename)
        _relink(project, old, new, kind == "folder")
        _tidy(base)
        return {"report" if kind == "page" else "folder": new}

    if action == "order":
        parent = _folder(project, op.get("parent") or "", slugs)
        wanted = [str(s) for s in op.get("reports") or []]
        for n, slug in enumerate(wanted, 1):
            page = report(slug)
            if slug.rpartition("/")[0].lower() != parent.lower():
                raise ReportError("Only reports of the same folder can be put in order")
            text = files.read(project, page["file"])
            made = reportcharts.set_page(text, {"sidebar_position": n})
            if made != text:
                files.write(project, page["file"], made)
        folders = [_folder(project, str(f), slugs) for f in op.get("folders") or []]
        if folders:
            def place(d: Any) -> None:
                for n, f in enumerate(folders, 1):
                    d[f.lower()] = {**(d.get(f.lower()) or {}), "position": n}
            _write(project, place)
        return {"ok": True}

    if action == "delete":
        if op.get("report"):
            page = report(op["report"])
            reportaccess.moved(project, "page", page["slug"], None)
            files.delete(project, page["file"])
            _keep(project, _above(page["slug"]))
            _tidy(base)
            return {"ok": True}
        path = _folder(project, op.get("folder") or "", slugs)
        if not path or any(s.lower().startswith(path.lower() + "/") for s in slugs):
            raise ReportError("Move or delete the reports in the folder first")
        if any(f["path"].lower().startswith(path.lower() + "/") for f in listing(project, slugs)):
            raise ReportError("Delete the folders inside it first")
        reportaccess.moved(project, "folder", path, None)
        _write(project, lambda d: d.pop(path.lower(), None))
        return {"ok": True}
    raise ReportError("Unknown change")


def _keep(project: dict[str, Any], paths: list[str]) -> None:
    """A folder stays when its last report leaves."""
    known = _known(project)
    left = [p["slug"].lower() for p in pages(project)]
    gone = [f for f in paths if f.lower() not in known and not any(s.startswith(f.lower() + "/") for s in left)]
    if gone:
        _write(project, lambda d: [d.setdefault(f.lower(), {"title": f.rsplit("/", 1)[-1].replace("-", " ").replace("_", " ").capitalize()}) for f in gone])


def _tidy(base: Path) -> None:
    """Remove folders on disk that hold nothing; git does not keep them either."""
    for folder in sorted((p for p in base.rglob("*") if p.is_dir() and not p.is_symlink()), key=lambda p: -len(p.parts)):
        if not any(folder.iterdir()):
            folder.rmdir()
