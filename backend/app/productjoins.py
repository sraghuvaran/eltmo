"""How the models of a data product connect, and the setup that is missing before metrics can use a connection.

Three places say that two models belong together: the entities of dbt semantic models, `relationships` tests, and foreign
keys. MetricFlow joins on entities only, so a connection that is only tested or declared cannot be used by Explore or Ask
yet. For those the missing entities are drafted into the YAML; a person reads the change and saves it.
"""
from __future__ import annotations

import difflib
import hashlib
import io
import re
from pathlib import Path
from typing import Any

from . import artifacts, files, governance, products

KEYED = ("primary", "unique", "natural")
PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
KEY_NAME = re.compile(r"_(id|key|uuid|sk|code)$", re.I)
LAYER = re.compile(r"^(dim|fct|fact|stg|int|mart|rpt)_")
# what MetricFlow accepts as a name (UniqueAndValidNameRule)
NAME_OK = re.compile(r"\A[a-z]((?!__)[a-z0-9_])*[a-z0-9]\Z")
RESERVED = {"nanosecond", "microsecond", "millisecond", "second", "minute", "hour", "day", "week", "month", "quarter", "year",
            "metric_time", "mf_internal_uuid"}
MAX_GUESSES = 5


class JoinError(products.ProductError):
    pass


# ---- what is declared ------------------------------------------------------------------------------------------------

def _entities(raw: Any) -> list[dict[str, str]]:
    return [{"name": str(e["name"]), "type": str(getattr(e.get("type"), "value", e.get("type")) or "").lower(), "expr": str(e.get("expr") or e["name"])}
            for e in raw or [] if isinstance(e, dict) and e.get("name")]


def _semantic(m: dict[str, Any]) -> list[dict[str, Any]]:
    """Every semantic model as it was last built: which model it describes, and its entities."""
    out = []
    for s in (m.get("semantic_models") or {}).values():
        on = next((u for u in (s.get("depends_on") or {}).get("nodes", []) if u in (m.get("nodes") or {})), None)
        out.append({"name": s.get("name"), "model": on, "file": s.get("original_file_path"), "entities": _entities(s.get("entities")),
                    "primary": s.get("primary_entity")})
    return out


def _named(m: dict[str, Any], ref: str, near: list[str]) -> str | None:
    """The model that `ref('x')`, `"db"."schema"."x"` or `schema.x` names, looked for in `near` first."""
    nodes = m.get("nodes") or {}
    found = re.search(r"ref\(\s*(?:['\"][^'\"]+['\"]\s*,\s*)?['\"]([^'\"]+)['\"]", ref or "")
    if found:
        return next((u for u in [*near, *nodes] if u in nodes and nodes[u].get("name") == found.group(1)
                     and nodes[u].get("resource_type") in products.KINDS), None)
    parts = [p.strip('"`[] ').lower() for p in (ref or "").split("(")[0].split(".")]
    if not parts[-1]:
        return None
    for uid, n in nodes.items():
        if n.get("resource_type") in products.KINDS and str(n.get("alias") or n.get("name")).lower() == parts[-1] \
                and (len(parts) < 2 or str(n.get("schema") or "").lower() == parts[-2]):
            return uid
    return None


def _tested(m: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """(from, column, to, column) of every relationships test."""
    out = []
    for t in (m.get("nodes") or {}).values():
        meta = t.get("test_metadata") or {}
        if t.get("resource_type") != "test" or meta.get("name") != "relationships":
            continue
        args = {**(meta.get("kwargs") or {}), **((meta.get("kwargs") or {}).get("arguments") or {})}
        column, field, at = args.get("column_name") or t.get("column_name"), args.get("field"), t.get("attached_node")
        near = (t.get("depends_on") or {}).get("nodes", [])
        to = _named(m, str(args.get("to") or ""), near) if "ref(" in str(args.get("to")) else None
        if at and to and column and field:
            out.append((at, str(column).strip('"`'), to, str(field).strip('"`')))
    return out


def _foreign(m: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """(from, column, to, column) of every foreign key in a model contract."""
    out = []
    for uid, n in (m.get("nodes") or {}).items():
        found = [(c, c.get("columns") or []) for c in n.get("constraints") or []]
        found += [(c, [name]) for name, col in (n.get("columns") or {}).items() for c in col.get("constraints") or []]
        for c, columns in found:
            if str(getattr(c.get("type"), "value", c.get("type"))) != "foreign_key" or not columns:
                continue
            said = str(c.get("to") or c.get("expression") or "")
            target = [str(x) for x in c.get("to_columns") or []]
            inside = re.search(r"\(([^()]*)\)\s*$", said) if not c.get("to") else None
            if not target and inside:
                target = [x.strip(' "`') for x in inside.group(1).split(",") if x.strip()]
            to = _named(m, re.sub(r"^\s*references\s+", "", said, flags=re.I), (n.get("depends_on") or {}).get("nodes", []))
            if to and len(target) == len(columns):
                out.append((uid, ", ".join(columns), to, ", ".join(target)))
    return out


def _joined(semantic: list[dict[str, Any]]) -> list[tuple[str, str, str, str, str]]:
    """(from, column, to, column, entity) of every pair that MetricFlow can join directly. The far side has to be a key,
    or rows would be counted twice."""
    out = []
    for a in semantic:
        for b in semantic:
            if a is b or not a["model"] or not b["model"] or a["model"] == b["model"]:
                continue
            for x in a["entities"]:
                for y in b["entities"]:
                    if x["name"].lower() == y["name"].lower() and y["type"] in KEYED and not x["type"] == y["type"] == "natural":
                        out.append((a["model"], x["expr"], b["model"], y["expr"], x["name"]))
    return out


def _all(m: dict[str, Any], semantic: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    def add(source: str, a: str, ac: str, b: str, bc: str, entity: str | None = None) -> None:
        key, back = (a, ac.lower(), b, bc.lower()), (b, bc.lower(), a, ac.lower())
        hit = out.get(key) or out.get(back)
        if a == b:
            return
        if not hit:
            hit = out[key] = {"from": a, "from_column": ac, "to": b, "to_column": bc, "sources": [], "entity": None}
        if source not in hit["sources"]:
            hit["sources"].append(source)
        hit["entity"] = hit["entity"] or entity

    for row in _tested(m):
        add("test", *row)
    for row in _foreign(m):
        add("foreign key", *row)
    for row in _joined(semantic):
        add("semantic model", *row)
    return list(out.values())


# ---- one row is ------------------------------------------------------------------------------------------------------

def _unique(m: dict[str, Any]) -> dict[str, list[list[str]]]:
    """model -> the columns, alone or together, that a test or constraint says are different in every row"""
    out: dict[str, list[list[str]]] = {}
    for uid, n in (m.get("nodes") or {}).items():
        for c in n.get("constraints") or []:
            if c.get("type") in ("primary_key", "unique") and c.get("columns"):
                out.setdefault(uid, []).append([str(x) for x in c["columns"]])
        for name, col in (n.get("columns") or {}).items():
            if any(c.get("type") in ("primary_key", "unique") for c in col.get("constraints") or []):
                out.setdefault(uid, []).append([name])
        meta = n.get("test_metadata") or {}
        at = n.get("attached_node")
        if n.get("resource_type") != "test" or not at or (n.get("config") or {}).get("where"):
            continue
        args = {**(meta.get("kwargs") or {}), **((meta.get("kwargs") or {}).get("arguments") or {})}
        if meta.get("name") == "unique" and (args.get("column_name") or n.get("column_name")):
            out.setdefault(at, []).append([str(args.get("column_name") or n.get("column_name")).strip('"`')])
        many = args.get("combination_of_columns") or (args.get("column_list") if meta.get("name") == "expect_compound_columns_to_be_unique" else None)
        if isinstance(many, list) and many:
            out.setdefault(at, []).append([str(x) for x in many])
    return out


def _key_of(uid: str, semantic: list[dict[str, Any]], unique: dict[str, list[list[str]]]) -> list[str]:
    for s in semantic:
        if s["model"] == uid:
            for e in s["entities"]:
                if e["type"] == "primary":
                    return [e["expr"]]
    found = unique.get(uid) or []
    return min(found, key=len) if found else []


# ---- for a product ---------------------------------------------------------------------------------------------------

def of(project: dict[str, Any], m: dict[str, Any], ids: list[str]) -> dict[str, Any]:
    """The connections between the product's own models, what has none, and what one row of each model is."""
    nodes, inside = m.get("nodes") or {}, set(ids)
    semantic, unique = _semantic(m), _unique(m)
    every = _all(m, semantic)
    links = [x for x in every if x["from"] in inside and x["to"] in inside]
    later = _saved(project, m, {u for x in links if not x["entity"] for u in (x["from"], x["to"])}) if any(not x["entity"] for x in links) else []
    ready = {(a, ac.lower(), b, bc.lower()) for a, ac, b, bc, _ in _joined(later)}
    linked = {u for x in links for u in (x["from"], x["to"])}
    loose = [u for u in ids if u not in linked] if len(ids) > 1 else []
    guesses = _guesses(project, m, ids, links)
    name = lambda u: nodes[u]["name"]  # noqa: E731

    def show(x: dict[str, Any]) -> dict[str, Any]:
        key = (x["from"], x["from_column"].lower(), x["to"], x["to_column"].lower())
        saved = not x["entity"] and (key in ready or (*key[2:], *key[:2]) in ready)
        return {**x, "from_name": name(x["from"]), "to_name": name(x["to"]), "usable": bool(x["entity"]), "saved": saved,
                "can_draft": not x["entity"] and not saved and bool(PLAIN.match(x["from_column"]) and PLAIN.match(x["to_column"]))}

    alone = []
    for u in loose:
        near = sorted({name(o) for x in every for o in (x["from"], x["to"]) if u in (x["from"], x["to"]) and o not in inside and o in nodes})
        alone.append({"unique_id": u, "name": name(u), "outside": near[:4]})
    return {"links": sorted((show(x) for x in links), key=lambda x: (not x["usable"], x["from_name"], x["to_name"], x["from_column"])),
            "alone": alone, "guesses": [show({**g, "sources": [], "entity": None}) for g in guesses],
            "keys": {u: _key_of(u, semantic, unique) for u in ids}}


def _bare(name: str) -> str:
    return LAYER.sub("", name.lower())


def _guesses(project: dict[str, Any], m: dict[str, Any], ids: list[str], links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Connections that only the names of columns suggest, between models that nothing ties together, also not through others."""
    group = {u: u for u in ids}
    for x in links:
        old, new = group[x["from"]], group[x["to"]]
        group = {u: new if g == old else g for u, g in group.items()}
    if len(set(group.values())) < 2:
        return []
    cat = artifacts.catalog(project)
    nodes = m.get("nodes") or {}
    columns = {u: {c["name"].lower(): c["name"] for c in artifacts.node_columns(m, cat, u)} for u in ids}
    out = []
    for a in ids:
        for b in ids:
            if group[a] == group[b]:
                continue
            target = _bare(nodes[b]["name"])
            for low, column in columns[a].items():
                base = KEY_NAME.sub("", low)
                if base == low or target not in (base, base + "s", base + "es", re.sub(r"y$", "ies", base)):
                    continue
                field = columns[b].get(low) or columns[b].get("id")
                # where both tables have it as their key there is no telling them apart; one direction is enough
                if field and not any({x["from"], x["to"]} == {a, b} for x in out):
                    out.append({"from": a, "from_column": column, "to": b, "to_column": field})
    return out[:MAX_GUESSES]


# ---- the missing setup -----------------------------------------------------------------------------------------------

class _Files:
    """The YAML files a draft touches, read once, changed in memory."""

    def __init__(self, project: dict[str, Any]) -> None:
        self.project = project
        self.texts: dict[str, str] = {}
        self.docs: dict[str, Any] = {}
        self.changed: list[str] = []

    def open(self, rel: str) -> Any:
        if rel not in self.docs:
            try:
                self.texts[rel] = files.read(self.project, rel)
            except files.FileError:
                self.texts[rel] = ""
            try:
                doc = governance._load_doc(self.texts[rel]) or {"version": 2}
            except Exception as exc:  # noqa: BLE001 - ruamel and PyYAML raise different errors
                raise JoinError(f"{rel} is not valid YAML, so nothing can be added to it") from exc
            if not isinstance(doc, dict):
                raise JoinError(f"{rel} is not a dbt properties file")
            self.docs[rel] = doc
        return self.docs[rel]

    def touch(self, rel: str) -> None:
        if rel not in self.changed:
            self.changed.append(rel)

    def result(self) -> list[dict[str, Any]]:
        return [{"path": rel, "before": self.texts[rel], "after": _dump(self.docs[rel], self.texts[rel])} for rel in self.changed]


def _dump(doc: Any, before: str) -> str:
    """The YAML with only the new lines added. Writing a file again can change how other lines look, so what was added
    is worked out against the same file written again without a change, and put into the text as it is."""
    def text(value: Any) -> str:
        y = governance._yaml()
        if re.search(r"^([ ]*)[\w-]+:[ \t]*\n\1- ", before, re.M):
            y.indent(mapping=2, sequence=2, offset=0)
        buf = io.StringIO()
        y.dump(value, buf)
        return buf.getvalue()

    after = text(doc)
    if not before.strip():
        return after
    old, plain, new = before.splitlines(), text(governance._load_doc(before)).splitlines(), after.splitlines()
    steps = [s for s in difflib.SequenceMatcher(None, plain, new, autojunk=False).get_opcodes() if s[0] != "equal"]
    if len(old) != len(plain) or any(s[0] != "insert" for s in steps):
        return after
    for _, at, _, i, j in reversed(steps):
        gap = [""] if at == len(old) and not new[i][:1].isspace() and new[i][:1] != "-" else []
        while at and not old[at - 1].strip():  # the blank line below a list stays below it
            at -= 1
        old[at:at] = gap + new[i:j]
    return "\n".join(old) + "\n"


def _append(seq: Any, item: dict[str, Any]) -> None:
    """Add to the end of a list, on one line where the items above are."""
    from ruamel.yaml.comments import CommentedMap

    new = CommentedMap(item)
    if seq and isinstance(seq[-1], CommentedMap) and seq[-1].fa.flow_style():
        new.fa.set_flow_style()
    seq.append(new)


def _files_of(project: dict[str, Any], m: dict[str, Any], uids: set[str]) -> list[str]:
    nodes = m.get("nodes") or {}
    out = [s["file"] for s in _semantic(m) if s["file"]] + [governance._patch_file(project, nodes[u]) for u in uids if u in nodes]
    return list(dict.fromkeys(out))


def _saved(project: dict[str, Any], m: dict[str, Any], uids: set[str], books: _Files | None = None) -> list[dict[str, Any]]:
    """The semantic models as the files have them now, which may be ahead of the last build. `entry` is the YAML itself."""
    books = books or _Files(project)
    out, seen = [], set()
    for rel in _files_of(project, m, uids):
        try:
            doc = books.open(rel)
        except JoinError:
            continue
        for entry in doc.get("semantic_models") or []:
            if isinstance(entry, dict) and entry.get("name"):
                seen.add(entry["name"])
                out.append({"name": entry["name"], "model": _named(m, str(entry.get("model") or ""), []), "file": rel,
                            "entities": _entities(entry.get("entities")), "primary": entry.get("primary_entity"), "entry": entry})
    # those of packages, and those written under a model, which dbt 1.12 allows
    return out + [{**s, "entry": None} for s in _semantic(m) if s["name"] not in seen]


def _kinds(m: dict[str, Any], semantic: list[dict[str, Any]]) -> dict[str, str]:
    """name -> what it is used for. dbt refuses a name that is an entity in one semantic model and a field in another."""
    out: dict[str, str] = {}
    for s in [*(m.get("semantic_models") or {}).values(), *(x["entry"] for x in semantic if x["entry"])]:
        for kind, key in (("entity", "entities"), ("dimension", "dimensions"), ("measure", "measures")):
            for x in s.get(key) or []:
                if isinstance(x, dict) and x.get("name"):
                    out[str(x["name"])] = f"{kind}:{getattr(x.get('type'), 'value', x.get('type'))}" if kind == "dimension" else kind
        if s.get("primary_entity"):
            out[str(s["primary_entity"])] = "entity"
    return out


def _calendar(m: dict[str, Any]) -> bool:
    return any(n.get("time_spine") or n.get("name") == "metricflow_time_spine" for n in (m.get("nodes") or {}).values() if n.get("resource_type") == "model")


def _pick_name(link: dict[str, Any], model_name: str, a: list[dict[str, Any]], b: list[dict[str, Any]], every: list[dict[str, Any]], kinds: dict[str, str]) -> str:
    """The entity's name: one of the two sides may have it already; otherwise the key's name without `_id`."""
    ac, bc = link["from_column"].lower(), link["to_column"].lower()
    near = [e for s in b for e in s["entities"] if e["expr"].lower() == bc and e["type"] in KEYED]
    far = [e for s in a for e in s["entities"] if e["expr"].lower() == ac]
    own = [KEY_NAME.sub("", c) for c in (bc, ac)]
    for name in [*(e["name"] for e in near + far), *(n for n in own if n not in ("id", "key", "code")), _bare(model_name), f"{_bare(model_name)}_key"]:
        clash_a = any(e["name"] == name and e["expr"].lower() != ac for s in a for e in s["entities"])
        clash_b = any(e["name"] == name and (e["expr"].lower() != bc or e["type"] not in KEYED) for s in b for e in s["entities"])
        elsewhere = any(e["name"] == name and e["type"] in KEYED for s in every if s not in a and s not in b for e in s["entities"])
        fits = NAME_OK.match(name) and name not in RESERVED and kinds.get(name, "entity") == "entity"
        if fits and not clash_a and not clash_b and (not elsewhere or any(e["name"] == name for e in near)):
            return name
    raise JoinError("No name is free for this connection. Add the entity to both semantic models by hand.")


def _fields(project: dict[str, Any], m: dict[str, Any], uid: str, skip: set[str], kinds: dict[str, str]) -> list[dict[str, Any]]:
    """The columns people would split numbers by: categories and dates. Keys, numbers and sensitive columns stay out."""
    out = []
    for c in artifacts.node_columns(m, artifacts.catalog(project), uid):
        name, kind = str(c["name"]).lower(), str(c.get("type") or "").lower()
        if name in skip or KEY_NAME.search(name) and not name.endswith("_code") or c.get("sensitivity") not in (None, "", "public", "internal") \
                or not NAME_OK.match(name) or name in RESERVED:
            continue
        if re.search(r"date|time", kind):
            found: dict[str, Any] = {"name": name, "type": "time", "type_params": {"time_granularity": "day"}}
        elif re.search(r"char|text|string|bool|enum", kind):
            found = {"name": name, "type": "categorical"}
        else:
            continue
        if kinds.get(name, f"dimension:{found['type']}") == f"dimension:{found['type']}":
            out.append(found)
    return out


def _find(project: dict[str, Any], name: str, link: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    m = artifacts.manifest(project)
    if not m:
        raise JoinError("Build the project first so that its models are known")
    ids, _ = products.resolve(m, products._names((products.find(project, name)["doc"] or {}).get("models")))
    found = of(project, m, ids)
    for x in [*found["links"], *found["guesses"]]:
        if all(x[k] == link.get(k) for k in ("from", "from_column", "to", "to_column")):
            if x["usable"] or x["saved"]:
                raise JoinError("This connection is set up already" + ("" if x["usable"] else ". It counts after the next build"))
            if not x["can_draft"]:
                raise JoinError("This connection uses more than one column or an expression. Add its entities by hand.")
            return m, x
    raise JoinError("This connection is not in the data product any more. Load the page again.")


def draft(project: dict[str, Any], name: str, link: dict[str, str]) -> dict[str, Any]:
    """The YAML that makes a connection usable, as whole files before and after. Writes nothing."""
    m, x = _find(project, name, link)
    nodes = m["nodes"]
    if not m.get("semantic_models") and not _calendar(m):
        raise JoinError("The project has no calendar table (a time spine) yet, and dbt refuses semantic models without one. Add that first: "
                        "docs.getdbt.com/docs/build/metricflow-time-spine")
    books = _Files(project)
    every = _saved(project, m, {x["from"], x["to"]}, books)
    kinds, unique = _kinds(m, every), _unique(m)
    sides = {u: [s for s in every if s["model"] == u] for u in (x["from"], x["to"])}
    entity = _pick_name(x, nodes[x["to"]]["name"], sides[x["from"]], sides[x["to"]], every, kinds)
    kinds.setdefault(entity, "entity")
    notes: list[str] = []
    folders = {str(Path(s["file"]).parent): s["file"] for s in every if s["entry"] is not None}
    for uid, column, keyed in ((x["to"], x["to_column"], True), (x["from"], x["from_column"], False)):
        if any(e["name"] == entity and e["expr"].lower() == column.lower() for s in sides[uid] for e in s["entities"]):
            continue
        alone = [column.lower()] in [[c.lower() for c in u] for u in unique.get(uid, [])]
        new: dict[str, Any] = {"name": entity, "type": "foreign"}
        if column != entity:
            new["expr"] = column
        mine = next((s for s in sides[uid] if s["entry"] is not None), None)
        if not mine and sides[uid]:
            raise JoinError(f"The semantic model of {nodes[uid]['name']} is not written in a semantic_models list, so Eltmo cannot change it. "
                            f"Add an entity {entity} on {column} by hand.")
        if mine:
            has_key = bool(mine["primary"]) or any(e["type"] == "primary" for e in mine["entities"])
            new["type"] = ("unique" if has_key else "primary") if keyed else "unique" if alone else "foreign"
            if not isinstance(mine["entry"].get("entities"), list):
                mine["entry"]["entities"] = []
            _append(mine["entry"]["entities"], new)
            books.touch(mine["file"])
            continue
        # no semantic model yet: one with its key, this connection, and the columns to split by
        entities = [new]
        if keyed or alone:
            new["type"] = "primary"
        else:
            own = next((u[0] for u in unique.get(uid, []) if len(u) == 1), None)
            called = KEY_NAME.sub("", own.lower()) if own else ""
            called = called if called not in ("", "id") else _bare(nodes[uid]["name"])
            taken = any(e["name"] == called and e["type"] in KEYED for s in every for e in s["entities"])
            if own and called != entity and NAME_OK.match(called) and called not in RESERVED and kinds.get(called, "entity") == "entity" and not taken:
                entities.insert(0, {"name": called, "type": "primary", "expr": own})
                kinds[called] = "entity"
        title = nodes[uid]["name"].lower()
        if not NAME_OK.match(title) or any(s["name"] == title for s in every):
            title = f"{_bare(title)}_rows"
        made: dict[str, Any] = {"name": title, "model": f"ref('{nodes[uid]['name']}')", "entities": entities}
        if entities[0]["type"] == "primary":
            fields = _fields(project, m, uid, {column.lower(), *(e["name"] for e in entities)}, kinds)
            if fields:
                made["dimensions"] = fields
                kinds.update({f["name"]: f"dimension:{f['type']}" for f in fields})
        above = Path(nodes[uid].get("original_file_path") or "").parents  # where the project keeps its semantic models already
        rel = next((folders[str(p)] for p in above if str(p) in folders), None) or governance._patch_file(project, nodes[uid])
        doc = books.open(rel)
        if not isinstance(doc.get("semantic_models"), list):
            doc["semantic_models"] = []
        _append(doc["semantic_models"], made)
        books.touch(rel)
        if not keyed:
            notes.append(f"{nodes[uid]['name']} gets its first semantic model. It has no metrics yet, so add one when you want to count or sum its rows.")
    if not any([x["to_column"].lower()] == [c.lower() for c in u] for u in unique.get(x["to"], [])):
        notes.insert(0, f"No test says that {x['to_column']} is different in every row of {x['to_name']}. Check that first: with doubles, numbers are counted twice.")
    if not x["sources"]:
        notes.insert(0, "This connection is a guess from the names of the columns. Save it only when you know that they hold the same values.")
    if not books.changed:
        raise JoinError("This connection is set up already. It counts after the next build")
    out = books.result()
    return {"entity": entity, "files": out, "notes": notes, "mark": _mark(out)}


def _mark(found: list[dict[str, Any]]) -> str:
    return hashlib.sha256("\0".join(f"{f['path']}\0{f['before']}\0{f['after']}" for f in found).encode()).hexdigest()[:24]


def save(project: dict[str, Any], name: str, link: dict[str, str], mark: str) -> dict[str, Any]:
    """Write a draft that a person has read. When a file changed in the meantime the draft is another one, and is refused."""
    made = draft(project, name, link)
    if made["mark"] != mark:
        raise JoinError("The files changed since you opened this. Look at the change again.")
    for f in made["files"]:
        files.write(project, f["path"], f["after"])
    return {"entity": made["entity"], "files": [f["path"] for f in made["files"]]}
