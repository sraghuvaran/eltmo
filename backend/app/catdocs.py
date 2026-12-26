"""Rich documentation in the Catalog: doc blocks, image assets and the description editor.

Descriptions are markdown. dbt already resolves ``{{ doc('name') }}`` into the manifest, so the Catalog
shows the finished text. Editing works on the raw YAML text so a doc() reference is kept as written,
and the change is written into the model's properties file on the person's own branch, like the
Governance editor does. The browser renders the markdown itself without raw HTML.
"""
from __future__ import annotations

import base64
import binascii
import re
from pathlib import Path
from typing import Any

import yaml

from . import artifacts, files, governance

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp", ".svg": "image/svg+xml"}
MAX_ASSET_BYTES = 5 * 1024 * 1024
MAX_TEXT = 20000
BLOCK_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
KINDS = {"model": "models", "seed": "seeds", "snapshot": "snapshots"}


class DocsError(ValueError):
    pass


# ---- assets --------------------------------------------------------------------------------------

def asset_dirs(project: dict[str, Any]) -> list[str]:
    """The folders dbt serves images from (``asset-paths`` in dbt_project.yml, default ``assets``)."""
    try:
        conf = yaml.safe_load(files.read(project, "dbt_project.yml")) or {}
    except (files.FileError, yaml.YAMLError):
        conf = {}
    paths = conf.get("asset-paths") if isinstance(conf, dict) else None
    out = [str(p).strip("/") for p in paths if isinstance(p, str) and p.strip("/")] if isinstance(paths, list) else []
    return out or ["assets"]


def find_asset(project: dict[str, Any], rel: str) -> tuple[Path, str]:
    """The image file for a markdown path such as ``assets/er.png`` or ``er.png``."""
    rel = rel.strip().lstrip("/")
    ext = Path(rel).suffix.lower()
    if ext not in IMAGE_TYPES:
        raise DocsError("Only png, jpg, gif, webp and svg images can be shown")
    dirs = asset_dirs(project)
    candidates = [rel] + [f"{d}/{rel}" for d in dirs]
    for cand in candidates:
        try:
            p = files.safe_path(project, cand)
        except files.FileError:
            continue
        if p.is_file() and any(cand == d or cand.startswith(d + "/") for d in dirs):
            return p, IMAGE_TYPES[ext]
    raise DocsError("Image not found")


def save_asset(project: dict[str, Any], name: str, data_b64: str) -> dict[str, Any]:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(name or "").name).strip(".-")
    ext = Path(name).suffix.lower()
    if not name or ext not in IMAGE_TYPES:
        raise DocsError("Choose a png, jpg, gif, webp or svg image")
    try:
        data = base64.b64decode(data_b64.split(",", 1)[-1], validate=False)
    except (binascii.Error, ValueError) as exc:
        raise DocsError("The image could not be read") from exc
    if not data or len(data) > MAX_ASSET_BYTES:
        raise DocsError("Images can be up to 5 MB")
    folder = asset_dirs(project)[0]
    target = files.safe_path(project, f"{folder}/{name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"file": f"{folder}/{name}", "markdown": f"![{Path(name).stem}]({folder}/{name})"}


def list_assets(project: dict[str, Any]) -> list[dict[str, Any]]:
    root = files.safe_path(project, ".")
    out = []
    for d in asset_dirs(project):
        base = root / d
        if base.is_dir():
            for p in sorted(base.rglob("*")):
                if p.is_file() and p.suffix.lower() in IMAGE_TYPES:
                    out.append({"path": str(p.relative_to(root)), "size": p.stat().st_size})
    return out


# ---- doc blocks ----------------------------------------------------------------------------------

def _root_package(m: dict[str, Any]) -> str | None:
    return (m.get("metadata") or {}).get("project_name")


def list_blocks(project: dict[str, Any]) -> list[dict[str, Any]]:
    m = artifacts.manifest(project) or {}
    root = _root_package(m)
    refs = _block_users(project)
    out = []
    for d in (m.get("docs") or {}).values():
        if d.get("package_name") != root or d.get("name") == "__overview__":
            continue
        out.append({"name": d.get("name"), "file": d.get("original_file_path"), "content": d.get("block_contents") or "",
                    "used_by": refs.get(d.get("name"), [])})
    return sorted(out, key=lambda b: b["name"] or "")


def _block_users(project: dict[str, Any]) -> dict[str, list[str]]:
    """Which YAML files mention each doc block, read from the project's properties files."""
    users: dict[str, list[str]] = {}
    pat = re.compile(r"""doc\(\s*['"]([A-Za-z0-9_]+)['"]""")
    for f in files.tree(project):
        if not f["path"].endswith((".yml", ".yaml")):
            continue
        try:
            text = files.read(project, f["path"])
        except files.FileError:
            continue
        for name in set(pat.findall(text)):
            users.setdefault(name, []).append(f["path"])
    return users


def save_block(project: dict[str, Any], name: str, content: str) -> dict[str, Any]:
    if not BLOCK_NAME.match(name or ""):
        raise DocsError("A doc block name uses letters, digits and underscores, and starts with a letter")
    if len(content) > MAX_TEXT:
        raise DocsError("A doc block can be up to 20,000 characters")
    if re.search(r"{%\s*enddocs\s*%}", content):
        raise DocsError("The text cannot contain an enddocs tag")
    existing = next((b for b in list_blocks(project) if b["name"] == name), None)
    block = f"{{% docs {name} %}}\n{content.strip()}\n{{% enddocs %}}\n"
    if existing and existing["file"]:
        rel = existing["file"]
        text = files.read(project, rel)
        pat = re.compile(r"{%-?\s*docs\s+" + re.escape(name) + r"\s*-?%}.*?{%-?\s*enddocs\s*-?%}\n?", re.S)
        if not pat.search(text):
            raise DocsError(f"Could not find {name} in {rel}")
        files.write(project, rel, pat.sub(lambda _m: block, text, count=1))
        return {"file": rel, "created": False}
    rel = "models/docs.md"
    try:
        text = files.read(project, rel)
    except files.FileError:
        text = ""
    files.write(project, rel, (text.rstrip() + "\n\n" if text.strip() else "") + block)
    return {"file": rel, "created": True}


# ---- descriptions --------------------------------------------------------------------------------

def _node(project: dict[str, Any], uid: str) -> tuple[dict[str, Any], dict[str, Any], str]:
    m = artifacts.manifest(project)
    node = artifacts.all_nodes(m or {}).get(uid) if m else None
    if not node or node.get("resource_type") not in KINDS:
        raise DocsError("Descriptions can be edited on models, seeds and snapshots")
    return m, node, KINDS[node["resource_type"]]


def raw_descriptions(project: dict[str, Any], uid: str) -> dict[str, Any]:
    """The text as written in YAML (doc() calls unresolved), for the node and its columns."""
    _m, node, kind = _node(project, uid)
    rel = governance._patch_file(project, node)
    try:
        doc = governance._load_doc(files.read(project, rel))
    except files.FileError:
        doc = None
    entry = governance._find_entry(doc, kind, node["name"]) if isinstance(doc, dict) else None
    entry = entry or {}
    cols = {str(c.get("name")): str(c.get("description") or "") for c in (entry.get("columns") or []) if isinstance(c, dict)}
    return {"file": rel, "description": str(entry.get("description") or node.get("description") or ""),
            "in_yaml": bool(entry), "columns": cols}


def _text(value: str) -> Any:
    value = value.strip("\n")
    if "\n" in value:
        from ruamel.yaml.scalarstring import LiteralScalarString
        return LiteralScalarString(value + "\n")
    return value


def update_description(project: dict[str, Any], uid: str, description: str | None,
                       columns: dict[str, str | None] | None = None) -> dict[str, Any]:
    """Write the description of a model (and of some of its columns) into its YAML file.

    ``description`` None leaves it alone and "" removes it. ``columns`` maps a column to its text,
    or to ""/None to remove it."""
    m, node, kind = _node(project, uid)
    for text in [description, *(columns or {}).values()]:
        if text and len(text) > MAX_TEXT:
            raise DocsError("A description can be up to 20,000 characters")
    if columns:
        known = {c.lower() for c in (node.get("columns") or {})} | {
            c["name"].lower() for c in artifacts.node_columns(m, artifacts.catalog(project), uid)}
        for name in columns:
            if name.lower() not in known:
                raise DocsError(f"{node['name']} has no column {name!r}")
    rel = governance._patch_file(project, node)
    try:
        text = files.read(project, rel)
    except files.FileError:
        text = ""
    doc = governance._load_doc(text) or {"version": 2}
    if not isinstance(doc, dict):
        raise DocsError(f"{rel} is not a dbt properties file")
    entries = doc.setdefault(kind, [])
    entry = governance._find_entry(doc, kind, node["name"])
    if entry is None:
        entry = {"name": node["name"]}
        entries.append(entry)
    if description is not None:
        if description.strip():
            entry["description"] = _text(description)
        else:
            entry.pop("description", None)
    if columns:
        cols = entry.setdefault("columns", [])
        for name, value in columns.items():
            col = next((c for c in cols if isinstance(c, dict) and str(c.get("name", "")).lower() == name.lower()), None)
            if not (value or "").strip():
                if col is not None:
                    col.pop("description", None)
                continue
            if col is None:
                col = {"name": name}
                cols.append(col)
            col["description"] = _text(value)
        if not cols:
            entry.pop("columns", None)
    files.write(project, rel, governance._dump_doc(doc))
    return {"file": rel, "created": not text}
