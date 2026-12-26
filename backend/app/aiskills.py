"""How a team tells the AI to work: instructions it always gets, and skills it gets when the task calls for them.

Both are files in the dbt project, so they are changed, reviewed and versioned like the rest of it, and both follow open
conventions that other AI tools read as well:

* `AGENTS.md`: always sent along.
* `.agents/skills/<name>/SKILL.md` (https://agentskills.io): a name, a description of when to use it, and how to do it.
  The AI first gets the names and descriptions, and then only the text of the skills that fit.

They guide the AI and give it no rights. What is sent, what is checked and what a person has to accept is decided in
aitasks, whatever these files say. Scripts in a skill are never run.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import files

INSTRUCTIONS = "AGENTS.md"
FOLDER = ".agents/skills"
STARTERS = Path(__file__).parent / "ai_skills"
MAX_INSTRUCTIONS, MAX_SKILL, MAX_SKILLS = 20_000, 40_000, 40
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_HEAD = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(.*)\Z", re.S)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str = ""
    text: str = field(default="", repr=False)
    more: dict[str, str] = field(default_factory=dict, repr=False)  # further Markdown files of the skill, by path in it
    problem: str | None = None  # why it is not used


@dataclass(frozen=True)
class Guidance:
    instructions: str = ""
    skills: tuple[Skill, ...] = ()


def _read(root: Path, path: Path, inside: Path, limit: int) -> str | None:
    """A file, but not through a link that leads somewhere else, such as to a file with passwords."""
    real = path.resolve()
    if path.is_symlink() or not real.is_relative_to(inside.resolve()) or not real.is_relative_to(root) or not real.is_file():
        return None
    try:
        with real.open(encoding="utf-8") as f:
            return f.read(limit + 1)
    except (OSError, UnicodeDecodeError):
        return None


def _skill(root: Path, folder: Path) -> Skill:
    name = folder.name
    text = _read(root, folder / "SKILL.md", folder, MAX_SKILL)
    if text is None:
        return Skill(name, problem="There is no SKILL.md in this folder")
    if len(text) > MAX_SKILL:
        return Skill(name, problem=f"SKILL.md is longer than {MAX_SKILL:,} characters")
    found = _HEAD.match(text)
    try:
        head = yaml.safe_load(found.group(1)) if found else None
    except yaml.YAMLError:
        head = None
    if not found or not isinstance(head, dict):
        return Skill(name, problem="SKILL.md must begin with a name and a description between two lines of ---")
    about = " ".join(str(head.get("description") or "").split())
    if not about:
        return Skill(name, problem="The description is missing. It says when the AI should use this skill")
    if not NAME.fullmatch(name) or len(name) > 64:
        return Skill(name, about, problem="The folder name may only have small letters, digits and single hyphens")
    if not found.group(2).strip():
        return Skill(name, about, problem="There is no text below the description yet")
    more = {}
    for path in sorted(folder.rglob("*.md"))[:60]:
        extra = _read(root, path, folder, MAX_SKILL) if path.name != "SKILL.md" else None
        if extra and len(extra) <= MAX_SKILL:
            more[path.relative_to(folder).as_posix()] = extra
    return Skill(name, about[:1024], found.group(2).strip(), more)


def load(project: dict[str, Any]) -> Guidance:
    root = Path(project["path"]).resolve()
    text = _read(root, root / INSTRUCTIONS, root, MAX_INSTRUCTIONS) or ""
    base = root / FOLDER
    folders = sorted(p for p in base.iterdir() if p.is_dir() and not p.is_symlink()) if base.is_dir() and base.resolve().is_relative_to(root) else []
    return Guidance(text[:MAX_INSTRUCTIONS].strip(), tuple(_skill(root, p) for p in folders[:MAX_SKILLS]))


def overview(project: dict[str, Any]) -> dict[str, Any]:
    """What there is, for the person who edits it."""
    found = load(project)
    have = {s.name for s in found.skills}
    root = Path(project["path"]).resolve()
    return {"instructions": INSTRUCTIONS if (root / INSTRUCTIONS).is_file() else None,
            "instructions_cut": len(_read(root, root / INSTRUCTIONS, root, MAX_INSTRUCTIONS) or "") > MAX_INSTRUCTIONS,
            "skills": [{"name": s.name, "description": s.description, "problem": s.problem, "path": f"{FOLDER}/{s.name}/SKILL.md"} for s in found.skills],
            "starters": [{"name": s.name, "description": s.description} for s in starters() if s.name not in have]}


def starters() -> list[Skill]:
    root = STARTERS.resolve()
    return [_skill(root, p) for p in sorted(root.iterdir()) if p.is_dir()]


def add_starter(project: dict[str, Any], name: str) -> str:
    """Copy a starter skill into the project, as files the team can change. Gives the file to open."""
    if name not in {s.name for s in starters()}:
        raise files.FileError("There is no such starter skill")
    if files.safe_path(project, f"{FOLDER}/{name}").exists():
        raise files.FileError(f"This project has a skill called {name} already")
    for path in sorted((STARTERS / name).rglob("*")):
        if path.is_file():
            files.write(project, f"{FOLDER}/{name}/{path.relative_to(STARTERS / name).as_posix()}", path.read_text(encoding="utf-8"))
    return f"{FOLDER}/{name}/SKILL.md"
