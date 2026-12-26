"""AI: whether it is on, whose provider and key it uses, who may use which feature, and what it used.

Off until an admin turns it on. While it is off, nothing is sent to any provider, for anyone.

* One connection for the whole installation: provider, model and key, set by an admin (the AI page).
* A project can follow it, turn AI off for itself, or bring its own connection (project Settings). The switch of the
  installation always wins: off there is off everywhere.
* The key is stored encrypted and never given back. Changing where it is sent (provider or address) forgets it, so
  nobody can have a key they do not know sent to a server of their own.
* What is sent is described in aitasks. Requests and answers are not stored, only the number of tokens.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from . import access, aiprovider, limits, secrets_store, store, vault

FEATURES = {
    "failures": "Explain failed runs",
    "develop": "Write and explain code in Develop",
    "docs": "Draft descriptions in the Catalog",
    "explore": "Ask questions in Explore and of data products",
    "sql": "Write queries on the SQL page",
    "products": "Draft data products",
}
MIN_ROLES = ("consumer", "viewer", "steward", "developer", "admin")
MODES = ("inherit", "off", "own")
_GLOBAL, _GLOBAL_KEY = "ai:global", "AI_KEY_GLOBAL"  # not ELTMO_SECRET_*: those are handed to dbt
_CONNECTION = ("provider", "model", "base_url", "place")


class AIError(ValueError):
    pass


class AIOff(AIError):
    """AI, or this feature, is not available to this person here."""


@dataclass(frozen=True)
class Access:
    """A person may use a feature, with this connection."""
    connection: aiprovider.Connection
    project_id: int
    username: str | None
    feature: str
    own: bool


def _project_key(project_id: int) -> str:
    return f"AI_KEY_P{project_id}"


def _load(key: str) -> dict[str, Any]:
    try:
        found = json.loads(store.get_setting(key) or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _global() -> dict[str, Any]:
    found = _load(_GLOBAL)
    return {"enabled": False, "provider": "", "model": "", "base_url": "", "place": "", "min_role": "consumer", "monthly_tokens": 0,
            **found, "features": {**dict.fromkeys(FEATURES, True), **{k: bool(v) for k, v in (found.get("features") or {}).items() if k in FEATURES}}}


def _project(project_id: int) -> dict[str, Any]:
    return {"mode": "inherit", "provider": "", "model": "", "base_url": "", "place": "", "monthly_tokens": 0, **_load(f"ai:project:{project_id}")}


def _stored_key(name: str) -> str | None:
    return store.secrets_with_prefix(name).get(name)


# ---- a connection --------------------------------------------------------------------------------------

def _clean_connection(body: dict[str, Any], old: dict[str, Any]) -> dict[str, str]:
    out = {k: str(body[k] if body.get(k) is not None else old.get(k) or "").strip() for k in _CONNECTION}
    kind = aiprovider.PROVIDERS.get(out["provider"])
    if out["provider"] and not kind:
        raise AIError("Pick one of the providers")
    if not kind:
        return dict.fromkeys(_CONNECTION, "")
    if len(out["model"]) > 200:
        raise AIError("That is not the name of a model")
    if kind.get("address"):
        url = out["base_url"].rstrip("/")
        try:
            parts = urllib.parse.urlsplit(url)
            port_ok = parts.port is None or parts.port > 0
        except ValueError:
            raise AIError("Enter the address like https://llm.example.com/v1") from None
        if parts.scheme not in ("http", "https") or not parts.hostname or not port_ok or parts.query or parts.fragment:
            raise AIError("Enter the address like https://llm.example.com/v1")
        if parts.username or parts.password:
            raise AIError("Leave the name and password out of the address; use the key instead")
        out["base_url"] = url
    else:
        out["base_url"] = ""
    if kind.get("place"):
        out["place"] = out["place"].lower()
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?", out["place"]):  # it becomes part of the address
            raise AIError(f"Enter the {kind['place']}, like {kind['place_hint'].split(',')[0]}")
    else:
        out["place"] = ""
    return out


def _same_destination(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return all((a.get(k) or "") == (b.get(k) or "") for k in ("provider", "base_url", "place"))


def _check_key(key: str, references: bool) -> None:
    if secrets_store.is_ref(key):
        if not references:  # it could name any secret in the vault, and send it to an address of their choice
            raise AIError("Only an admin of the whole installation can use a key from a vault. Paste the key itself.")
        try:
            secrets_store.check(key)
        except secrets_store.SecretError as exc:
            raise AIError(str(exc)) from exc
    elif len(key) > 4000 or not key.isprintable() or not key.isascii():
        raise AIError("That is not an API key")


def _save_key(name: str, key: str | None, old: dict[str, Any], new: dict[str, Any], references: bool) -> None:
    """None leaves the key as it is, unless it would now go somewhere else."""
    key = key.strip() if key is not None else None
    if key:
        _check_key(key, references)
        secrets_store.put(name, key)
    elif key == "" or not _same_destination(old, new):
        store.delete_secret(name)


def _read_key(name: str) -> str:
    value = _stored_key(name)
    if not value:
        return ""
    try:
        return str(secrets_store.resolve(value) if secrets_store.is_ref(value) else (vault.decrypt(value) or ""))
    except secrets_store.SecretError as exc:
        raise AIError(f"The AI key could not be read: {exc}") from exc


def _missing(conn: dict[str, Any], has_key: bool) -> str | None:
    kind = aiprovider.PROVIDERS.get(conn.get("provider") or "")
    if not kind:
        return "Pick a provider"
    if not has_key and not kind.get("key_optional"):
        return "Enter the API key"
    return None if conn.get("model") else "Pick a model"


def draft(body: dict[str, Any], project_id: int | None) -> aiprovider.Connection:
    """What is on the form, to test it or list its models before it is saved. The stored key is only used when it would
    go where it already goes."""
    old = _global() if project_id is None else _project(project_id)
    conn = _clean_connection(body, old)
    if not conn["provider"]:
        raise AIError("Pick a provider")
    key = str(body.get("key") or "").strip()
    if key:
        _check_key(key, project_id is None)
        key = str(secrets_store.resolve(key))
    elif _same_destination(old, conn):
        key = _read_key(_GLOBAL_KEY if project_id is None else _project_key(project_id))
    if not key and not aiprovider.PROVIDERS[conn["provider"]].get("key_optional"):
        raise AIError("Enter the API key")
    return aiprovider.Connection(conn["provider"], conn["model"], key, conn["base_url"], conn["place"])


# ---- settings ---------------------------------------------------------------------------------------------

def _tokens(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10 ** 12:
        raise AIError("The monthly limit is a number of tokens; 0 is no limit")
    return value


def month_start() -> str:
    return datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def settings() -> dict[str, Any]:
    conf, has_key = _global(), bool(_stored_key(_GLOBAL_KEY))
    return {**conf, "has_key": has_key, "missing": _missing(conf, has_key), "providers": aiprovider.PROVIDERS, "feature_names": FEATURES,
            "used_this_month": store.ai_tokens(month_start())}


def save(body: dict[str, Any]) -> dict[str, Any]:
    old = _global()
    new = {**old, **_clean_connection(body, old)}
    if body.get("enabled") is not None:
        new["enabled"] = bool(body["enabled"])
    if body.get("features") is not None:
        new["features"] = {**old["features"], **{k: bool(v) for k, v in body["features"].items() if k in FEATURES}}
    if body.get("min_role") is not None:
        if body["min_role"] not in MIN_ROLES:
            raise AIError("Pick who may use AI")
        new["min_role"] = body["min_role"]
    if body.get("monthly_tokens") is not None:
        new["monthly_tokens"] = _tokens(body["monthly_tokens"])
    _save_key(_GLOBAL_KEY, body.get("key"), old, new, True)
    # Turning it on without a connection is fine: projects can bring their own
    store.set_setting(_GLOBAL, json.dumps(new))
    return settings()


def _called(conf: dict[str, Any]) -> str:
    """What people call this provider: its name, or the host of an address the team typed."""
    if conf["provider"] == "custom":
        return urllib.parse.urlsplit(conf["base_url"]).hostname or ""
    return aiprovider.PROVIDERS[conf["provider"]]["label"]


def project_settings(project_id: int) -> dict[str, Any]:
    conf, top = _project(project_id), _global()
    has_key = bool(_stored_key(_project_key(project_id)))
    shared = _missing(top, bool(_stored_key(_GLOBAL_KEY)))
    return {**conf, "has_key": has_key, "missing": _missing(conf, has_key), "providers": aiprovider.PROVIDERS,
            "enabled": top["enabled"],
            "shared": None if shared else {"provider": _called(top), "model": top["model"]},
            "used_this_month": store.ai_tokens(month_start(), project_id)}


def save_project(project_id: int, body: dict[str, Any]) -> dict[str, Any]:
    old = _project(project_id)
    new = {**old, **_clean_connection(body, old)}
    if body.get("mode") is not None:
        if body["mode"] not in MODES:
            raise AIError("Pick how this project uses AI")
        new["mode"] = body["mode"]
    if body.get("monthly_tokens") is not None:
        new["monthly_tokens"] = _tokens(body["monthly_tokens"])
    _save_key(_project_key(project_id), body.get("key"), old, new, False)
    store.set_setting(f"ai:project:{project_id}", json.dumps(new))
    return project_settings(project_id)


def usage(project_id: int | None = None) -> list[dict[str, Any]]:
    """This calendar month, per person, feature and model."""
    names = {p["id"]: p["name"] for p in store.list_projects()}
    return [{**r, "project": names.get(r["project_id"]), "feature_name": FEATURES.get(r["feature"], r["feature"])}
            for r in store.ai_usage(month_start(), project_id)]


# ---- using it ----------------------------------------------------------------------------------------------

def _connection_of(project_id: int) -> tuple[dict[str, Any], str, bool] | None:
    """(connection, name of its key, the project's own), or None when AI is off or not set up here."""
    top = _global()
    if not top["enabled"]:
        return None
    mine = _project(project_id)
    if mine["mode"] == "off":
        return None
    own = mine["mode"] == "own"
    conf, key = (mine, _project_key(project_id)) if own else (top, _GLOBAL_KEY)
    return None if _missing(conf, bool(_stored_key(key))) else (conf, key, own)


def status(project_id: int, user: dict[str, Any] | None, env_id: int | None) -> dict[str, Any]:
    """What this person can use here, for the buttons in the app."""
    found, top = _connection_of(project_id), _global()
    role = access.project_role(user, project_id, env_id)
    if not found or not access.has(role, top["min_role"]):
        return {"enabled": False, "features": dict.fromkeys(FEATURES, False)}
    conf = found[0]
    needs = {"failures": "viewer", "develop": "developer", "docs": "developer", "products": "developer"}  # what the routes ask for
    return {"enabled": True, "features": {k: v and access.has(role, needs.get(k, "consumer")) for k, v in top["features"].items()},
            "model": conf["model"], "provider": _called(conf)}


def require(project_id: int, user: dict[str, Any] | None, env_id: int | None, feature: str) -> Access:
    top, found = _global(), _connection_of(project_id)
    if not found:
        raise AIOff("AI is turned off here, or not set up yet. An admin can change that on the AI page.")
    if not top["features"][feature]:
        raise AIOff(f"An admin has turned this AI feature off ({FEATURES[feature]}).")
    if not access.has(access.project_role(user, project_id, env_id), top["min_role"]):
        raise AIOff(f"An admin lets people with the {top['min_role']} role or higher use AI.")
    conf, key, own = found
    cap = conf["monthly_tokens"]
    if cap and store.ai_tokens(month_start(), project_id if own else None) >= cap:
        raise limits.LimitError(f"The AI limit of {cap:,} tokens for this month is used up. An admin can raise it.")
    return Access(aiprovider.Connection(conf["provider"], conf["model"], _read_key(key), conf["base_url"], conf["place"]),
                  project_id, (user or {}).get("username"), feature, own)


def record(who: Access, status_: str, input_tokens: int, output_tokens: int) -> None:
    store.add_ai_usage(who.project_id, who.username, who.feature, who.connection.provider, who.connection.model, who.own,
                       status_, input_tokens, output_tokens)
