"""The report builder's side of a report: a page as a list of blocks, and each block as its settings.

The markdown file stays the only copy. A page is read into blocks (charts, filters, layout, text, queries), each with
the exact place it has in the file, and a change rewrites only the block it is about. Everything Evidence offers is in
``report_tags.json``; a block written in a way that has no form (a page variable, for example) keeps its text and is
edited as text.
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from .semantic_sql import SCHEMA, TABLE

MODEL_SCHEMA = "dbt"
METRICS_TABLE = f"{SCHEMA}.{TABLE}"
# What holds other blocks. Everything else with something inside is one block with its parts (a table's columns).
LAYOUT = ("row", "stack", "tabs", "tab", "accordion", "accordion_item", "accordion_title", "filter_bar", "details", "modal",
          "note", "callout", "if", "else_if", "else", "repeat", "print_group", "hidden_in_print", "only_in_print")
_ONLY = {"tabs": ("tab",), "accordion": ("accordion_item",)}  # and nothing between them
MAX_DEPTH = 12


class ChartError(ValueError):
    """Shown to the person as is."""


@lru_cache(maxsize=1)
def catalog() -> dict[str, Any]:
    return json.loads((Path(__file__).parent / "report_tags.json").read_text())


def _known(tag: str) -> dict[str, Any] | None:
    return catalog()["tags"].get(tag)


# ---- settings -> markdown -------------------------------------------------------------------------------

_KEY = re.compile(r"^[A-Za-z_]\w*$")
_RAW = re.compile(r"\{\{[^{}]*\}\}|\$[A-Za-z_][\w.]*")


def _value(v: Any) -> str:
    if isinstance(v, dict):
        if set(v) == {"$raw"}:  # {{filter}} or $variable, written without quotes
            if not isinstance(v["$raw"], str) or not _RAW.fullmatch(v["$raw"]):
                raise ChartError("That is not a variable")
            return v["$raw"]
        return "{" + " ".join(f"{k if _KEY.match(str(k)) else json.dumps(str(k), ensure_ascii=False)}={_value(x)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    if isinstance(v, str):
        if "{%" in v or "%}" in v:
            raise ChartError("Text in a setting cannot contain {% or %}")
        return json.dumps(" ".join(v.split("\n")), ensure_ascii=False)
    if v is None or isinstance(v, (bool, int, float)):
        return json.dumps(v)
    raise ChartError("That setting cannot be written in a report")


def _head(tag: str, attrs: Any, alone: bool, indent: str = "") -> str:
    if not isinstance(tag, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", tag):
        raise ChartError("Pick what to add")
    if not isinstance(attrs, dict) or not all(isinstance(k, str) and _KEY.match(k) for k in attrs):
        raise ChartError("Those settings cannot be written in a report")
    given = [f"{k}={_value(v)}" for k, v in attrs.items()]
    end = "/%}" if alone else "%}"
    line = " ".join(["{%", tag, *given, end])
    if len(line) + len(indent) <= 120 or len(given) < 2:
        return indent + line
    return "\n".join([f"{indent}{{% {tag}", *(f"{indent}    {g}" for g in given), indent + end])


def _check(tag: str, attrs: dict[str, Any], parent: str | None = None) -> None:
    known = _known(tag)
    if not known:
        raise ChartError(f"There is nothing called {tag}")
    if known.get("parents") and parent is not None and parent not in known["parents"]:
        raise ChartError(f"{tag} belongs inside {' or '.join(known['parents'])}")
    missing = [a["name"] for a in known["attributes"] if a.get("required") and attrs.get(a["name"]) in (None, "", [])]
    if missing:
        raise ChartError(f"Fill in {', '.join(m.replace('_', ' ') for m in missing)}")
    if attrs.get("id") is not None and not _KEY.match(str(attrs["id"])):
        raise ChartError("Give the filter a name of letters, numbers and _")
    sources = known.get("sources")
    if sources and not any(all(attrs.get(k) not in (None, "", []) for k in s["requires"])
                           and not any(k in attrs for k in s.get("forbids", [])) for s in sources):
        raise ChartError(f"Pick what to show: {' or '.join(', '.join(s['requires']) for s in sources)}")


def render(block: dict[str, Any], indent: str = "") -> str:
    """One block as it stands in the file. A layout block comes out empty: what it holds are blocks of their own."""
    kind = block.get("kind") or "tag"
    if kind in ("text", "raw"):
        text = str(block.get("text") or "").strip("\n")
        if not text.strip():
            raise ChartError("Write something first")
        return text
    if kind == "sql":
        name, text = str(block.get("name") or ""), str(block.get("text") or "").strip()
        if not _KEY.match(name):
            raise ChartError("Give the query a name of letters, numbers and _")
        if not text or "```" in text:
            raise ChartError("Write the query")
        return f"```sql {name}\n{text}\n```"
    tag, attrs = block.get("tag") or "", block.get("attrs") or {}
    if not isinstance(attrs, dict):
        raise ChartError("Those settings cannot be written in a report")
    known = _known(tag)
    _check(tag, attrs)
    parts, body = block.get("parts") or [], block.get("body")
    if known and known.get("body"):
        text = str(body or "").strip("\n")
        if not text.strip():
            raise ChartError("Write the code first")
        if re.search(rf"\{{%\s*/{tag}", text):
            raise ChartError(f"The code cannot contain the end of {tag}")
        return f"{_head(tag, attrs, False, indent)}\n{text}\n{indent}{{% /{tag} %}}"
    if tag in LAYOUT:
        return f"{_head(tag, attrs, False, indent)}\n{indent}{{% /{tag} %}}"
    lines = []
    for p in parts:
        if not isinstance(p, dict) or not isinstance(p.get("attrs") or {}, dict):
            raise ChartError("Those settings cannot be written in a report")
        allowed = (known or {}).get("children")
        if allowed is not None and p.get("tag") not in allowed:
            raise ChartError(f"{p.get('tag')} cannot be inside {tag}")
        _check(p["tag"], p.get("attrs") or {}, tag)
        lines.append(_head(p["tag"], p.get("attrs") or {}, True, indent + "    "))
    if not lines:
        return _head(tag, attrs, True, indent)
    return "\n".join([_head(tag, attrs, False, indent), *lines, f"{indent}{{% /{tag} %}}"])


# ---- markdown -> settings -------------------------------------------------------------------------------

_STRING = r'"(?:[^"\\]|\\.)*"'
_TAG = re.compile(rf"\{{%\s*(/?)\s*([a-z][a-z0-9_]*)((?:{_STRING}|(?!%\}})[^\"])*?)(/?)\s*%\}}", re.S)
_FENCE = re.compile(r"^(```+|~~~+)([^\n]*)\n(.*?)^\1[ \t]*$", re.S | re.M)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_FRONT = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", re.S | re.M)
_ATOM = re.compile(rf"(?P<raw>{_RAW.pattern})|(?P<json>{_STRING}|-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|true\b|false\b|null\b)")
_NAME = re.compile(rf"([A-Za-z_][\w-]*|{_STRING})\s*[=:]\s*")


def _parse_attributes(text: str) -> dict[str, Any] | None:
    pos = 0

    def skip() -> None:
        nonlocal pos
        while pos < len(text) and text[pos] in " \t\r\n,":
            pos += 1

    def pairs(end: str) -> dict[str, Any]:
        nonlocal pos
        out: dict[str, Any] = {}
        while True:
            skip()
            if pos >= len(text):
                if end:
                    raise ValueError
                return out
            if text[pos] == end:
                pos += 1
                return out
            m = _NAME.match(text, pos)
            if not m:
                raise ValueError
            pos = m.end()
            key = json.loads(m.group(1)) if m.group(1).startswith('"') else m.group(1)
            if key in out or not end and not _KEY.match(key):
                raise ValueError  # said twice, or a shape of ours that cannot write it back
            out[key] = value()

    def value() -> Any:
        nonlocal pos
        m = _ATOM.match(text, pos)
        if m:
            pos = m.end()
            return {"$raw": m["raw"]} if m["raw"] else json.loads(m["json"], strict=False)
        if text[pos] == "{":
            pos += 1
            return pairs("}")
        if text[pos] == "[":
            pos += 1
            out = []
            while True:
                skip()
                if text[pos] == "]":
                    pos += 1
                    return out
                out.append(value())
        raise ValueError

    try:
        return pairs("")
    except (ValueError, IndexError):
        return None


def _closing(text: str, tag: str, pos: int, end: int) -> re.Match[str] | None:
    """The end of a tag that started before ``pos``, stepping over the same tag inside it and over code."""
    depth = 0
    for m in _tags(text, pos, end):
        if m.group(2) != tag:
            continue
        if m.group(1):
            if depth == 0:
                return m
            depth -= 1
        elif not m.group(4):
            depth += 1
    return None


def _tags(text: str, pos: int, end: int) -> Iterator[re.Match[str]]:
    skipped = [m.span() for p in (_FENCE, _COMMENT) for m in p.finditer(text, pos, end)]
    for m in _TAG.finditer(text, pos, end):
        if not any(a <= m.start() < b for a, b in skipped):
            yield m


def _body_start(text: str) -> int:
    m = _FRONT.match(text)
    return m.end() if m else 0


def outline(text: str) -> list[dict[str, Any]]:
    """Every block of the page in order; blocks that hold others have ``children``. start/end are places in the text."""
    return _blocks(text, _body_start(text), len(text), 0)


def _blocks(text: str, start: int, end: int, depth: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    done = start  # everything before it belongs to a block already

    def words(a: int, b: int) -> None:
        """What is between two blocks: queries, and text."""
        pos = a
        for m in [*_FENCE.finditer(text, a, b), None]:
            stop = m.start() if m else b
            piece = text[pos:stop]
            if piece.strip():
                lead = len(piece) - len(piece.lstrip())
                body = piece.strip()
                out.append({"kind": "text", "start": pos + lead, "end": pos + lead + len(body), "text": body})
            if m:
                info = m.group(2).split()
                if len(info) >= 2 and info[0].lower() == "sql" and _KEY.match(info[1]) and len(info) == 2:
                    out.append({"kind": "sql", "start": m.start(), "end": m.end(), "name": info[1], "text": m.group(3).rstrip("\n")})
                else:
                    out.append({"kind": "text", "start": m.start(), "end": m.end(), "text": m.group(0)})
                pos = m.end()

    for m in _tags(text, start, end):
        if m.start() < done or m.group(1):
            continue
        line = text.rfind("\n", 0, m.start()) + 1
        if text[max(line, done):m.start()].strip():
            continue  # a value inside a sentence
        tag, attrs, alone = m.group(2), m.group(3), bool(m.group(4))
        inner_end = stop = m.end()
        closing = None if alone else _closing(text, tag, m.end(), end)
        if closing:
            inner_end, stop = closing.start(), closing.end()
        rest = _TAG.sub("", text[stop:end].split("\n", 1)[0]).strip()
        if rest and not rest.startswith("{%"):
            continue
        words(done, m.start())
        given = _parse_attributes(attrs)
        b: dict[str, Any] = {"kind": "tag", "tag": tag, "start": m.start(), "end": stop, "attrs": given, "text": text[m.start():stop]}
        body = text[m.end():inner_end] if closing else ""
        known = _known(tag)
        if tag in LAYOUT and closing and depth < MAX_DEPTH:
            b.update(head=m.end(), tail=closing.start(), children=_blocks(text, m.end(), closing.start(), depth + 1))
        elif known and known.get("body"):
            b["body"] = body.strip("\n")
        elif body.strip():
            parts = []
            left = body
            for p in _TAG.finditer(body):
                own = _parse_attributes(p.group(3)) if not p.group(1) else {}
                if own is None or (not p.group(1) and not p.group(4) and not re.search(rf"\{{%\s*/{p.group(2)}\s*%\}}", body[p.end():])):
                    b["attrs"] = None
                elif not p.group(1):
                    parts.append({"tag": p.group(2), "attrs": own})
                left = left.replace(p.group(0), "", 1)
            if left.strip():
                b["attrs"] = None  # words or comments among the parts: only its text says it all
            b["parts"] = parts
        if known is None:
            b["attrs"] = None  # a component of the project's own
        out.append(b)
        done = stop
    words(done, end)
    return out


def flat(found: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for b in found:
        yield b
        yield from flat(b.get("children") or [])


def revision(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def public(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The blocks without the places, for the page."""
    return [{k: (public(v) if k == "children" else v) for k, v in b.items()
             if k not in ("start", "end", "head", "tail") and not (k == "text" and "children" in b)} for b in found]


def metric_names(text: str) -> set[str]:
    """The dbt metrics a page names."""
    out: set[str] = set()

    def look(attrs: dict[str, Any], from_metrics: bool) -> None:
        named = attrs.get("metric")
        out.update(n for n in (named if isinstance(named, list) else [named]) if isinstance(n, str))
        if from_metrics:
            for v in attrs.values():
                for x in v if isinstance(v, list) else [v]:
                    if isinstance(x, str):
                        out.update(re.findall(r"\bmax\(\s*([A-Za-z_]\w*)\s*\)", x, re.I))

    for b in flat(outline(text)):
        if b["kind"] != "tag":
            continue
        if b["attrs"] is None:
            for m in re.finditer(r'\bmetric\s*=\s*(\[[^\]]*\]|"[^"]*")', b["text"]):
                out.update(re.findall(r'"([^"]+)"', m.group(1)))
            continue
        own = str(b["attrs"].get("data", "")).lower() == METRICS_TABLE
        # A dimension grid's "metric" is a calculation, not the name of a metric
        look({k: v for k, v in b["attrs"].items() if not (k == "metric" and b["tag"] == "dimension_grid")}, own)
        for p in b.get("parts") or []:
            look(p["attrs"], own)
    return {n for n in out if _KEY.match(n)}


# ---- changing a page ------------------------------------------------------------------------------------

def _at(found: list[dict[str, Any]], path: Any) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """(the block at a path like [2, 0], the blocks beside it). An empty path is the page itself."""
    block, level = None, found
    if not isinstance(path, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in path):
        raise ChartError("That block is not there any more")
    for n, i in enumerate(path):
        beside = level
        if not 0 <= i < len(level):
            raise ChartError("That block is not there any more")
        block = level[i]
        if n < len(path) - 1:
            if "children" not in block:
                raise ChartError("That block is not there any more")
            level = block["children"]
        else:
            level = beside
    return block, level


def _allowed(tag: str | None, block: dict[str, Any]) -> None:
    inside = block.get("tag") if (block.get("kind") or "tag") == "tag" else block.get("kind")
    only = _ONLY.get(tag or "") or (_known(tag) or {}).get("children") if tag else None
    if only and inside not in only:
        raise ChartError(f"{(tag or '').replace('_', ' ').capitalize()} can only hold {', '.join(o.replace('_', ' ') for o in only)}")
    parents = (_known(str(inside)) or {}).get("parents")
    if parents and tag not in parents:
        raise ChartError(f"{str(inside).replace('_', ' ').capitalize()} belongs inside {' or '.join(p.replace('_', ' ') for p in parents)}")


def _insert(text: str, parent: Any, at: Any, piece: str) -> str:
    """Put a block in place ``at`` of a layout block or the page, on lines of its own."""
    found = outline(text)
    holder, _ = _at(found, parent) if parent else (None, [])
    if holder is not None and "children" not in holder:
        raise ChartError("Pick a row, tab or section to put it in")
    beside = holder["children"] if holder else found
    place = len(beside) if not isinstance(at, int) or at >= len(beside) or at < 0 else at
    if place < len(beside):
        pos = beside[place]["start"]
        line = text.rfind("\n", 0, pos) + 1
        pos = line if not text[line:pos].strip() else pos
        return text[:pos] + piece + "\n\n" + text[pos:]
    if beside:
        pos = beside[-1]["end"]
        return text[:pos] + "\n\n" + piece + ("\n" if holder and not text[pos:holder["tail"]].count("\n") else "") + text[pos:]
    if holder:
        return text[:holder["head"]] + "\n" + piece + "\n" + text[holder["tail"]:]
    lead = text.rstrip()
    return (lead + "\n\n" if lead else "") + piece + "\n"


def _cut(text: str, block: dict[str, Any]) -> str:
    a, z = block["start"], block["end"]
    line = text.rfind("\n", 0, a) + 1
    if not text[line:a].strip():
        a = line
    before, after = text[:a].rstrip(" \t"), text[z:].lstrip(" \t")
    if before.endswith("\n") and after.startswith("\n"):
        after = after[1:]
    if not after.strip():
        return before.rstrip() + "\n"
    return re.sub(r"\n{3,}\Z", "\n\n", before) + (after.lstrip("\n") if before.endswith("\n\n") else after)


def _replace_head(text: str, old: dict[str, Any], tag: str, attrs: dict[str, Any]) -> str:
    """New settings for a layout block; what it holds stays as it is."""
    line = text[text.rfind("\n", 0, old["start"]) + 1:old["start"]]
    head = _head(tag, attrs, False, line if not line.strip() else "").lstrip()
    end = f"{{% /{tag} %}}" if tag != old["tag"] else text[old["tail"]:old["end"]]
    return text[:old["start"]] + head + text[old["head"]:old["tail"]] + end + text[old["end"]:]


def _write(text: str, old: dict[str, Any], attrs: dict[str, Any]) -> str:
    """The same block with other settings."""
    if "children" in old:
        return _replace_head(text, old, old["tag"], attrs)
    known = _known(old["tag"]) or {}
    line = text[text.rfind("\n", 0, old["start"]) + 1:old["start"]]
    made = render({**old, "attrs": attrs, "body": old.get("body")}, line if not line.strip() and not known.get("body") else "")
    return text[:old["start"]] + made.lstrip() + text[old["end"]:]


# -- what a filter for viewers filters

def _fragments(where: str) -> list[str]:
    """The conditions of a WHERE, split at each "and" that is not inside brackets or quotes."""
    out, depth, quote, last, i = [], 0, False, 0, 0
    while i < len(where):
        c = where[i]
        if c == "'":
            quote = not quote
        elif not quote:
            depth += (c == "(") - (c == ")")
            if depth == 0 and re.match(r"\s(and)\s", where[i:i + 5], re.I) and not re.search(r"\bbetween\s+\S+$", where[last:i], re.I):
                out.append(where[last:i])
                i += 5
                last = i
                continue
        i += 1
    return [p.strip() for p in [*out, where[last:]] if p.strip()]


def _uses(value: Any, name: str) -> bool:
    if isinstance(value, dict):
        return any(_uses(v, name) for v in value.values())
    if isinstance(value, list):
        return any(_uses(v, name) for v in value)
    return isinstance(value, str) and bool(re.search(rf"\{{\{{\s*{re.escape(name)}\b", value))


def _link(attrs: dict[str, Any], name: str, on: bool, how: dict[str, Any]) -> dict[str, Any]:
    """The settings of a chart that does, or does not, follow the filter called ``name``."""
    out = dict(attrs)
    filters = [f for f in out.get("filters") or [] if f != name] if isinstance(out.get("filters"), list) else []
    where = [p for p in _fragments(out["where"]) if not _uses(p, name)] if isinstance(out.get("where"), str) else []
    for key in ("date_grain", "comparison"):
        if key in out and _uses(out[key], name):
            del out[key]
    if on:
        if how["as"] == "filters":
            filters.append(name)
        elif how["as"] == "where":
            fragment = str(how.get("where") or "")
            if not _uses(fragment, name) or "{%" in fragment:
                raise ChartError("Pick what this filter searches")
            where.append(fragment)
        elif how["as"] == "date_grain":
            out["date_grain"] = {"$raw": "{{" + name + "}}"}
        elif how["as"] == "comparison":
            out["comparison"] = {"compare_vs": {"$raw": "{{" + name + "}}"}}
    for key, value in (("filters", filters), ("where", " and ".join(where))):
        if value:
            out[key] = value
        elif key in out and out[key] != value:
            del out[key]
    return out


def apply_filter(text: str, name: str, paths: Any, how: dict[str, Any], was: str | None = None) -> str:
    """Make exactly the charts at ``paths`` follow the filter; only settings change, so every block keeps its path."""
    if not _KEY.match(name or "") or not isinstance(paths, list) or not isinstance(how, dict) or how.get("as") not in ("filters", "where", "date_grain", "comparison"):
        raise ChartError("Pick what this filter is for")
    wanted = {tuple(p) for p in paths if isinstance(p, list)}

    def every(found: list[dict[str, Any]], above: tuple[int, ...]) -> Iterator[tuple[tuple[int, ...], dict[str, Any]]]:
        for i, b in enumerate(found):
            yield (*above, i), b
            yield from every(b.get("children") or [], (*above, i))

    for path, _ in list(every(outline(text), ())):
        b = _at(outline(text), list(path))[0]
        if not b or b["kind"] != "tag" or b["attrs"] is None or b["attrs"].get("id") in [n for n in (name, was) if n]:
            continue
        now = b["attrs"]
        if was and was != name:
            now = _link(now, was, False, how)
        linked = path in wanted
        changed = _link(now, name, linked, how) if linked or _uses(now, name) or name in (now.get("filters") or []) else now
        if changed != b["attrs"]:
            text = _write(text, b, changed)
    return text


def alone(text: str, made: str) -> str:
    """A page with one block, and what it needs of the page it comes from: queries, and the filters it follows."""
    keep: dict[int, str] = {}
    have = {b["attrs"].get("id") for b in flat(outline(made)) if b["kind"] == "tag" and b["attrs"]}
    others = [b for b in flat(outline(text)) if b["kind"] == "sql"
              or b["kind"] == "tag" and b["attrs"] and "children" not in b and b["attrs"].get("id") not in (None, *have)]
    look = [made]
    while look:
        piece = look.pop()
        for b in others:
            name = b["name"] if b["kind"] == "sql" else str(b["attrs"]["id"])
            if b["start"] not in keep and re.search(rf"(?<![\w.]){re.escape(name)}\b", piece):
                keep[b["start"]] = text[b["start"]:b["end"]]
                look.append(keep[b["start"]])
    page = {k: v for k, v in settings(text).items() if k in ("cards", "down_is_good") and v is not None}
    return set_page("\n" + "\n\n".join([*(keep[k] for k in sorted(keep)), made]) + "\n", {"title": "Preview", **page})


# -- the page's own settings

def settings(text: str) -> dict[str, Any]:
    import yaml

    m = _FRONT.match(text)
    try:
        data = yaml.safe_load(m.group(1)) if m else {}
    except yaml.YAMLError:
        data = {}
    data = data if isinstance(data, dict) else {}
    return {k: data.get(k) for k in PAGE_SETTINGS}


PAGE_SETTINGS: dict[str, Any] = {"title": str, "description": str, "cross_filter": bool, "page_width": ("article", "full"), "cards": bool,
                                 "table_of_contents": bool, "auto_refresh": int, "sidebar_position": int, "down_is_good": bool}


def set_page(text: str, changes: dict[str, Any]) -> str:
    """Change lines of the frontmatter; the ones the builder does not know stay as they are. None takes a line out."""
    m = _FRONT.match(text)
    lines = m.group(1).rstrip("\n").split("\n") if m and m.group(1).strip() else []
    for key, value in changes.items():
        kind = PAGE_SETTINGS.get(key)
        if kind is None:
            raise ChartError(f"There is no page setting called {key}")
        if value is not None and (value not in kind if isinstance(kind, tuple) else not isinstance(value, kind) or kind is int and isinstance(value, bool)):
            raise ChartError(f"{key.replace('_', ' ').capitalize()} cannot be {value!r}")
        if key == "title" and not str(value or "").strip():
            raise ChartError("Give the report a title")
        at = next((i for i, line in enumerate(lines) if re.match(rf"{key}\s*:", line)), None)
        stop = at
        if at is not None:  # with the lines that continue it
            stop = at + 1
            while stop < len(lines) and (lines[stop].startswith((" ", "\t")) or not lines[stop].strip()):
                stop += 1
        new = [] if value is None else [f"{key}: {json.dumps(value, ensure_ascii=False)}"]
        if at is None:
            lines += new
        else:
            lines[at:stop] = new
    body = text[m.end():] if m else text
    return "---\n" + "\n".join(lines) + "\n---\n" + ("" if m or body.startswith("\n") else "\n") + body


# -- one change

def change(text: str, op: dict[str, Any]) -> str:
    action = op.get("action")
    if action == "settings":
        return set_page(text, op.get("settings") or {})
    if action in ("add", "replace") and op.get("follow"):
        f = op["follow"]
        name = str(((op.get("block") or {}).get("attrs") or {}).get("id") or "")
        was = None
        if action == "replace":
            old = _at(outline(text), op.get("path"))[0]
            was = ((old or {}).get("attrs") or {}).get("id")
        text = apply_filter(text, name, f.get("paths"), f, was)
    found = outline(text)
    if action == "add":
        block, parent = op.get("block") or {}, op.get("parent") or []
        holder = _at(found, parent)[0] if parent else None
        if holder is not None and "children" not in holder:
            raise ChartError("Pick a row, tab or section to put it in")
        _allowed(holder["tag"] if holder else None, block)
        name = (block.get("attrs") or {}).get("id") if (block.get("kind") or "tag") == "tag" else None
        if name and any((b.get("attrs") or {}).get("id") == name for b in flat(found) if b["kind"] == "tag"):
            raise ChartError(f"There is already something called {name} in this report")
        made = render(block)
        if block.get("tag") in _ONLY and (block.get("kind") or "tag") == "tag":  # tabs without a tab are nothing
            inner = _ONLY[block["tag"]][0]
            names = [str(n) for n in block.get("names") or [] if str(n).strip()] or ["First", "Second"]
            head, tail = made.rsplit("\n", 1)
            made = "\n".join([head, *(render({"tag": inner, "attrs": {"title": n}}) for n in names), tail])
        if op.get("place") == "top" and not parent:
            return _to_top(text, found, block, made)
        return _insert(text, parent, op.get("at"), made)
    block, beside = _at(found, op.get("path"))
    if not op.get("path") or block is None:
        raise ChartError("That block is not there any more")
    index = op["path"][-1]
    if action == "replace":
        new = op.get("block") or {}
        name = (new.get("attrs") or {}).get("id") if (new.get("kind") or "tag") == "tag" else None
        if name and any((b.get("attrs") or {}).get("id") == name for b in flat(found) if b["kind"] == "tag" and b["start"] != block["start"]):
            raise ChartError(f"There is already something called {name} in this report")
        if "children" in block and (new.get("kind") or "tag") == "tag":
            _check(new.get("tag") or "", new.get("attrs") or {})
            if new["tag"] != block["tag"] and (new["tag"] in _ONLY or block["tag"] in _ONLY):
                raise ChartError("Tabs and sections cannot be turned into something else")
            return _replace_head(text, block, new["tag"], new.get("attrs") or {})
        line = text[text.rfind("\n", 0, block["start"]) + 1:block["start"]]
        by = line if not line.strip() and (new.get("kind") or "tag") == "tag" else ""
        return text[:block["start"]] + render(new, by).lstrip() + text[block["end"]:]
    if action == "remove":
        name = (block.get("attrs") or {}).get("id") if block["kind"] == "tag" else None
        if name:  # a chart that still names a filter that is gone shows an error
            text = apply_filter(text, name, [], {"as": "filters"})
            block = _at(outline(text), op["path"])[0]
        if op.get("keep") and block and block.get("children"):  # only the row or section goes
            return text[:block["start"]] + text[block["head"]:block["tail"]].strip("\n") + text[block["end"]:]
        return _cut(text, block)
    if action == "move":
        parent, at = op.get("parent") or [], op.get("at")
        if parent[:len(op["path"])] == op["path"]:
            raise ChartError("A block cannot move into itself")
        holder = _at(found, parent)[0] if parent else None
        if holder is not None and "children" not in holder:
            raise ChartError("Pick a row, tab or section to put it in")
        _allowed(holder["tag"] if holder else None, block)
        into = holder["children"] if holder else found
        at = len(into) if not isinstance(at, int) or not 0 <= at <= len(into) else at
        if parent == op["path"][:-1] and at in (index, index + 1):
            return text
        return _move(text, block, parent, at, text[block["start"]:block["end"]])
    if action == "beside":  # next to the block above it
        if index == 0:
            raise ChartError("There is nothing above it")
        above = beside[index - 1]
        for b in (above, block):
            if b["kind"] == "sql":
                raise ChartError("A query has no place on the page")
        mine = text[block["start"]:block["end"]]
        if above.get("tag") == "row" and "children" in above:
            return change(text, {"action": "move", "path": op["path"], "parent": [*op["path"][:-1], index - 1]})
        line = text[text.rfind("\n", 0, above["start"]) + 1:above["start"]]
        by = line if not line.strip() else ""
        both = f"{{% row %}}\n{text[above['start']:above['end']]}\n\n{mine}\n{{% /row %}}"
        return text[:above["start"]] + (both if not by else both.replace("\n{% /row %}", f"\n{by}{{% /row %}}")) + text[block["end"]:]
    raise ChartError("Unknown change")


def _to_top(text: str, found: list[dict[str, Any]], block: dict[str, Any], made: str) -> str:
    """A filter for viewers: into the bar of filters the page has, else into a new one under the first heading."""
    fits = block.get("tag") in ((_known("filter_bar") or {}).get("children") or ())
    bar = next((i for i, b in enumerate(found) if b.get("tag") == "filter_bar" and "children" in b), None)
    if fits and bar is not None:
        return _insert(text, [bar], None, made)
    first = bar + 1 if bar is not None else next((i + 1 for i, b in enumerate(found) if b["kind"] == "text"), 0)
    if first > 1 and bar is None and any(b["kind"] == "tag" for b in found[:first]):
        first = 0  # the first text is somewhere down the page
    return _insert(text, [], first, "{% filter_bar %}\n" + made + "\n{% /filter_bar %}" if fits else made)


def _move(text: str, block: dict[str, Any], parent: list[int], at: int, piece: str) -> str:
    # A stand-in of the same length keeps every place in the file, and so every path, until the copy is in
    after = _insert(text, parent, at, "\x01" + piece + "\x02")
    copy = after.index("\x01")
    start = block["start"] if copy > block["start"] else block["start"] + (len(after) - len(text))
    after = _cut(after, {"start": start, "end": start + len(piece)})
    return after.replace("\x01", "").replace("\x02", "")
