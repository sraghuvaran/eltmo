"""A data contract as a form: the parts people change (who, promises, columns, rules) read from the file and put back.

Only what the form changed is touched. Everything else in the file stays: other ODCS fields, SQL rules, comments.
Saving still goes through contracts.save, so the version rules and the warnings are the same as for the YAML.
"""
from __future__ import annotations

import re
from typing import Any

from . import contracts
from .contracts import ContractError

RULE_KEYS = set(contracts.OPERATORS) | set(contracts.OPERATOR_ALIASES)


def _load(text: str) -> tuple[Any, Any]:
    import io

    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError

    y = YAML()
    y.preserve_quotes = True
    y.width = 100
    # keep lists where the file has them: under their key, or two spaces in
    if re.search(r"^\S[^\n]*:\s*\n- ", text, re.M):
        y.indent(mapping=2, sequence=2, offset=0)
    else:
        y.indent(mapping=2, sequence=4, offset=2)
    try:
        doc = y.load(io.StringIO(text))
    except YAMLError as exc:
        raise ContractError(f"This is not valid YAML: {exc}") from exc
    if not isinstance(doc, dict):
        raise ContractError("A contract is a YAML mapping with apiVersion, kind, name, version and schema")
    return y, doc


# ---- reading ---------------------------------------------------------------------------------------------

def _rule(rule: Any, at: int) -> dict[str, Any]:
    """One quality rule; ``locked`` when it says more than the form can show, so it is changed in the file."""
    op = contracts.operator_of(rule) if isinstance(rule, dict) else None
    if isinstance(rule, dict) and op and rule.get("metric") in contracts.METRICS and not isinstance(op[1], (list, dict)) \
            and rule.get("type") in (None, "library"):
        valid = (rule.get("arguments") or {}).get("validValues")
        return {"at": at, "metric": rule["metric"], "operator": op[0], "value": op[1], "unit": rule.get("unit"),
                "valid": [str(v) for v in valid] if isinstance(valid, list) else []}
    text = ""
    if isinstance(rule, dict):
        text = str(rule.get("description") or rule.get("name") or rule.get("query") or rule.get("metric") or rule.get("type") or "")
    return {"at": at, "locked": True, "text": text or "A rule of its own"}


def read(text: str) -> dict[str, Any]:
    doc = contracts.parse(text)
    fresh = next((s for s in doc.get("slaProperties") or [] if isinstance(s, dict) and s.get("property") == "freshness"), None)
    desc = doc.get("description")
    return {
        "name": str(doc.get("name") or ""), "version": str(doc.get("version") or ""), "status": str(doc.get("status") or ""),
        "domain": str(doc.get("domain") or ""), "owner": contracts.owner_of(doc) or "", "team": contracts.team_of(doc) or "",
        "purpose": contracts.purpose(doc) or "", "limitations": str(desc.get("limitations") or "") if isinstance(desc, dict) else "",
        "support": [{"at": i, "channel": str(s.get("channel") or ""), "url": str(s.get("url") or "")}
                    for i, s in enumerate(doc.get("support") or []) if isinstance(s, dict)],
        "freshness": {"value": str(fresh.get("value") if fresh.get("value") is not None else ""), "unit": str(fresh.get("unit") or "h")} if fresh else None,
        "tables": [{
            "name": str(t.get("name") or ""), "description": str(t.get("description") or ""),
            "rules": [_rule(r, i) for i, r in enumerate(t.get("quality") or [])],
            "columns": [{"was": str(p["name"]), "name": str(p["name"]), "type": p.get("logicalType") or "", "warehouse_type": str(p.get("physicalType") or ""),
                         "description": str(p.get("description") or ""), "required": bool(p.get("required")), "unique": bool(p.get("unique")),
                         "key": bool(p.get("primaryKey")), "sensitivity": str(p.get("classification") or ""),
                         "rules": [_rule(r, i) for i, r in enumerate(p.get("quality") or [])]} for p in contracts.properties(t)],
        } for t in contracts.tables(doc)],
    }


# ---- putting it back ---------------------------------------------------------------------------------------

def _set(holder: Any, key: str, value: Any, was: Any) -> None:
    """Change one field, only when the form did."""
    if value == was:
        return
    if value in (None, "", False):
        holder.pop(key, None)
    else:
        holder[key] = value


def _number(value: Any) -> Any:
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError as exc:
            raise ContractError(f"{text or 'Nothing'} is not a number. A rule compares with a number") from exc


def _rules(holder: Any, wanted: list[dict[str, Any]], was: list[dict[str, Any]]) -> None:
    if wanted == was:
        return
    old = list(holder.get("quality") or [])
    out, kept = [], set()
    for w in wanted:
        at = w.get("at")
        known = isinstance(at, int) and 0 <= at < len(old)
        if known:
            kept.add(at)
        if known and (w.get("locked") or w == was[at]):
            out.append(old[at])
            continue
        if w.get("locked"):
            continue
        if w.get("metric") not in contracts.METRICS or w.get("operator") not in contracts.OPERATORS:
            raise ContractError("A rule needs something to measure and a comparison")
        rule = old[at] if known else {"type": "library"}
        for k in [k for k in rule if k in RULE_KEYS]:
            del rule[k]
        rule["metric"] = w["metric"]
        rule[w["operator"]] = _number(w.get("value"))
        if w["metric"] == "rowCount":
            rule.pop("unit", None)
        else:
            rule["unit"] = w.get("unit") or "rows"
        if w["metric"] == "invalidValues":
            had = (rule.get("arguments") or {}).get("validValues") or []
            values = [next((h for h in had if str(h) == v), v) for v in (str(x).strip() for x in w.get("valid") or []) if v]
            if not values and not (rule.get("arguments") or {}).get("pattern"):
                raise ContractError("List the values that are allowed")
            if values:
                rule.setdefault("arguments", {})["validValues"] = values
        elif "arguments" in rule:
            del rule["arguments"]
        out.append(rule)
    out += [r for i, r in enumerate(old) if i not in kept and was[i].get("locked")]  # never lost by accident
    if out:
        holder["quality"] = out
    else:
        holder.pop("quality", None)


def _people(doc: Any, form: dict[str, Any], was: dict[str, Any]) -> None:
    owner = str(form.get("owner") or "").strip()
    if owner != was["owner"]:
        team = doc.get("team")
        members = team.get("members") if isinstance(team, dict) else team
        mine = None
        if isinstance(members, list):
            named = [x for x in members if isinstance(x, dict)]
            mine = next((x for x in named if was["owner"] and str(x.get("username") or x.get("name") or "") == was["owner"]), None)
        if mine is not None and owner:
            mine["username" if mine.get("username") or not mine.get("name") else "name"] = owner
        elif mine is not None:
            members.remove(mine)
        elif owner:
            entry = {"username": owner, "role": "owner"}
            if isinstance(members, list):
                members.insert(0, entry)
            elif isinstance(team, dict):
                team["members"] = [entry]
            else:
                doc["team"] = [entry]
        elif isinstance(team, str):
            del doc["team"]
        if doc.get("team") == []:
            del doc["team"]
    group = str(form.get("team") or "").strip()
    if group != was["team"]:
        props = doc.get("customProperties")
        if not isinstance(props, list):
            props = doc["customProperties"] = []
        mine = [p for p in props if isinstance(p, dict) and p.get("property") in ("eltmo.team", "datakiln.team")]
        if mine and group:
            mine[0]["value"] = group
        elif group:
            props.append({"property": "eltmo.team", "value": group})
        else:
            for p in mine:
                props.remove(p)
            if isinstance(doc.get("team"), dict):
                doc["team"].pop("name", None)


def _columns(table: Any, wanted: list[dict[str, Any]], was: list[dict[str, Any]]) -> None:
    if wanted == was:
        return
    old = {str(p["name"]): p for p in table.get("properties") or [] if isinstance(p, dict) and p.get("name")}
    before = {c["was"]: c for c in was}
    out = []
    for w in wanted:
        name = str(w.get("name") or "").strip()
        if not name:
            raise ContractError("Every column needs a name")
        prior = before.get(str(w.get("was") or ""))
        prop = old[prior["was"]] if prior else {"name": name}
        b = prior or {"name": name, "type": "", "description": "", "required": False, "unique": False, "key": False, "sensitivity": "", "rules": []}
        _set(prop, "name", name, b["name"])
        for field, key in (("type", "logicalType"), ("description", "description"), ("required", "required"),
                           ("unique", "unique"), ("key", "primaryKey"), ("sensitivity", "classification")):
            value = w.get(field, b[field])
            _set(prop, key, value.strip() if isinstance(value, str) else value, b[field])
        if prior and w.get("type") != b["type"]:
            prop.pop("physicalType", None)  # it said the old type
        _rules(prop, w.get("rules") or [], b["rules"])
        out.append(prop)
    table["properties"] = out


def apply(text: str, form: dict[str, Any]) -> str:
    """The file with the form's changes in it."""
    import io

    was = read(text)
    if form == was:
        return text
    y, doc = _load(text)
    for key in ("version", "status", "domain"):
        _set(doc, key, str(form.get(key, was[key]) or "").strip(), was[key])
    for key in ("purpose", "limitations"):
        value = str(form.get(key, was[key]) or "").strip()
        if value == was[key].strip():
            continue
        if not isinstance(doc.get("description"), dict):
            doc["description"] = {"purpose": was["purpose"]} if was["purpose"] else {}
        _set(doc["description"], "usage" if key == "purpose" and not doc["description"].get("purpose") and doc["description"].get("usage") else key, value, None)
        if not value:
            doc["description"].pop(key, None)
    if doc.get("description") == {}:
        del doc["description"]
    _people(doc, form, was)

    support = form.get("support", was["support"])
    if support != was["support"]:
        old = [s for s in doc.get("support") or [] if isinstance(s, dict)]
        slots = {w["at"]: s for w, s in zip(was["support"], old)}
        out = []
        for w in support:
            channel, url = str(w.get("channel") or "").strip(), str(w.get("url") or "").strip()
            if not channel and not url:
                continue
            entry = slots.get(w.get("at"), {})
            _set(entry, "channel", channel, None)
            _set(entry, "url", url, None)
            out.append(entry)
        _set(doc, "support", out, None)
        if not out:
            doc.pop("support", None)

    fresh = form.get("freshness", was["freshness"])
    if fresh != was["freshness"]:
        slas = doc.get("slaProperties")
        slas = slas if isinstance(slas, list) else []
        mine = next((s for s in slas if isinstance(s, dict) and s.get("property") == "freshness"), None)
        value = str((fresh or {}).get("value") or "").strip()
        if not value:
            if mine is not None:
                slas.remove(mine)
        else:
            entry = mine if mine is not None else {"property": "freshness"}
            entry["value"], entry["unit"] = _number(value), str((fresh or {}).get("unit") or "h")
            if mine is None:
                slas.append(entry)
        if slas:
            doc["slaProperties"] = slas
        else:
            doc.pop("slaProperties", None)

    tables = [t for t in doc.get("schema") or [] if isinstance(t, dict)]
    wanted = form.get("tables") or was["tables"]
    if len(wanted) != len(tables):
        raise ContractError("Tables are added and removed in the file")
    for table, w, b in zip(tables, wanted, was["tables"]):
        _set(table, "description", str(w.get("description") or "").strip(), b["description"])
        _rules(table, w.get("rules") or [], b["rules"])
        _columns(table, w.get("columns") or [], b["columns"])
    buf = io.StringIO()
    y.dump(doc, buf)
    return buf.getvalue()
