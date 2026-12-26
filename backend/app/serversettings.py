"""Server settings an admin changes in the app: sign-in, single sign-on, email, backups, limits.

Each of them also has an environment variable, and everything still reads them through config.env(). What an
admin saved here wins; a setting nobody saved comes from the variable, then from its default. So an install that
was set up with variables keeps working, and nothing has to be moved.

Only what Eltmo needs before it can open its database (address of the database, encryption key, data folder), what
belongs to one machine (runner pools, capacity) and what protects the server from its own admins (private network
calls, upload command, content security policy) stays a variable.

Saved values are rows `server:<NAME>` of the settings table, as JSON; secrets are encrypted (vault.py).

Locked out? ELTMO_IGNORE_SAVED_SETTINGS=true makes the server ignore everything saved here (except that sign-in is
required), so the variables and the password form count again. On the server's command line
`python -m app.serversettings clear <NAME>` removes one saved value.
"""
from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import config

PREFIX = "server:"
TTL = 5.0  # seconds until another replica or runner sees a change
AUTH = "ELTMO_AUTH"


class SettingError(ValueError):
    pass


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "text"  # text | secret | int | bool | choice | cron | url | emails
    default: str = ""
    hint: str = ""
    placeholder: str = ""
    low: int = 0
    high: int = 0
    options: tuple[tuple[str, str], ...] = ()


ROLE_OPTIONS = (("consumer", "Consumer"), ("viewer", "Viewer"), ("steward", "Data steward"), ("developer", "Developer"))

SECTIONS: dict[str, tuple[str, str, tuple[Field, ...]]] = {
    "oidc": ("Single sign-on", "Google, Okta, Microsoft Entra ID, Keycloak or any other OpenID Connect provider.", (
        Field("ELTMO_OIDC_ISSUER", "Issuer address", "url", placeholder="https://accounts.google.com",
              hint="Okta: https://your-company.okta.com. Entra ID: https://login.microsoftonline.com/your-tenant-id/v2.0"),
        Field("ELTMO_OIDC_CLIENT_ID", "Client ID"),
        Field("ELTMO_OIDC_CLIENT_SECRET", "Client secret", "secret"),
        Field("ELTMO_OIDC_NAME", "Name on the button", default="Single sign-on", placeholder="Okta"),
        Field("ELTMO_OIDC_ALLOWED_DOMAINS", "Allowed email domains", placeholder="example.com",
              hint="Comma-separated. Empty: everyone your provider lets in."),
        Field("ELTMO_OIDC_SCOPES", "Scopes", default="openid email profile"),
    )),
    "github": ("GitHub sign-in", "People sign in with their GitHub account, through an OAuth app you create on GitHub.", (
        Field("ELTMO_GITHUB_CLIENT_ID", "Client ID"),
        Field("ELTMO_GITHUB_CLIENT_SECRET", "Client secret", "secret"),
        Field("ELTMO_GITHUB_ORG", "Organization", placeholder="your-company",
              hint="Only its members can sign in. Without one, GitHub sign-in creates no new accounts."),
    )),
    "access": ("Who gets in", "", (
        Field("ELTMO_PASSWORD_LOGIN", "People can sign in with a username and password", "bool", default="true",
              hint="Turn it off once single sign-on works. A test sign-in as an admin has to succeed first."),
        Field("ELTMO_ALLOW_SIGNUP", "New people", "choice", options=(
            ("", "Automatic: single sign-on yes, GitHub only with an organization"),
            ("true", "Anyone who can sign in gets an account"), ("false", "Only people an admin added"))),
        Field("ELTMO_DEFAULT_ROLE", "Role of new people", "choice", default="viewer", options=ROLE_OPTIONS),
        Field("ELTMO_ADMIN_EMAILS", "Always admins", "emails", placeholder="ana@example.com, li@example.com",
              hint="These emails become admins when they first sign in with single sign-on or GitHub."),
        Field("ELTMO_SESSION_HOURS", "Sign people out after (hours)", "int", default="12", low=1, high=8760),
        Field("ELTMO_TOKEN_MAX_DAYS", "Longest life of an API token (days)", "int", default="0", high=3650, hint="0: no limit."),
    )),
    "email": ("Email", "The mail server Eltmo sends alerts through.", (
        Field("ELTMO_SMTP_HOST", "Mail server", placeholder="smtp.example.com"),
        Field("ELTMO_SMTP_PORT", "Port", "int", default="587", low=1, high=65535, hint="465 uses TLS from the start."),
        Field("ELTMO_SMTP_STARTTLS", "Encrypt the connection (STARTTLS)", "bool", default="true"),
        Field("ELTMO_SMTP_USER", "Username"),
        Field("ELTMO_SMTP_PASSWORD", "Password", "secret"),
        Field("ELTMO_SMTP_FROM", "From", default="eltmo@localhost", placeholder="eltmo@example.com"),
    )),
    "backups": ("Backup settings", "", (
        Field("ELTMO_BACKUP_SCHEDULE", "Schedule", "cron", default="0 3 * * *", hint="Cron, in UTC. Write off for no automatic backups."),
        Field("ELTMO_BACKUP_KEEP", "Backups to keep", "int", default="14", low=1, high=1000),
        Field("ELTMO_BACKUP_MAX_AGE_HOURS", "Warn when the last good one is older than (hours)", "int", default="26", low=1, high=8760),
        Field("ELTMO_BACKUP_INCLUDE_WORKSPACES", "Also back up developers' working folders", "bool", default="false",
              hint="So that edits nobody committed yet survive too."),
    )),
    "queries": ("Queries and reports", "", (
        Field("ELTMO_SQL_MAX_ROWS", "Most rows a query on the SQL page returns", "int", default="10000", low=10, high=1_000_000),
        Field("ELTMO_SQL_TIMEOUT", "Stop a query after (seconds)", "int", default="60", low=1, high=3600),
        Field("ELTMO_REPORTS_CACHE_SECONDS", "Reuse a report's numbers for (seconds)", "int", default="300", high=86400, hint="0: always ask the warehouse."),
    )),
    "system": ("Updates and monitoring", "", (
        Field("ELTMO_UPDATE_CHECK", "Look for new versions of Eltmo", "bool", default="true"),
        Field("ELTMO_QUEUE_TIMEOUT_MINUTES", "Give up on a run no runner picked up after (minutes)", "int", default="30", low=1, high=1440),
        Field("ELTMO_METRICS_TOKEN", "Token for Prometheus", "secret", hint="Prometheus sends it as a bearer token to /api/metrics."),
    )),
}
FIELDS: dict[str, Field] = {f.name: f for _, _, fields in SECTIONS.values() for f in fields}
NAMES = frozenset(FIELDS) | {AUTH}

# a stored secret is only ever sent where it was entered for: change one of these and it has to be typed again
_SECRET_FOR = {"ELTMO_OIDC_CLIENT_SECRET": ("ELTMO_OIDC_ISSUER", "ELTMO_OIDC_CLIENT_ID"),
               "ELTMO_GITHUB_CLIENT_SECRET": ("ELTMO_GITHUB_CLIENT_ID",),
               "ELTMO_SMTP_PASSWORD": ("ELTMO_SMTP_HOST",)}
_PROOF = {"oidc": ("ELTMO_OIDC_ISSUER", "ELTMO_OIDC_CLIENT_ID", "ELTMO_OIDC_CLIENT_SECRET", "ELTMO_OIDC_ALLOWED_DOMAINS", "ELTMO_OIDC_SCOPES"),
          "github": ("ELTMO_GITHUB_CLIENT_ID", "ELTMO_GITHUB_CLIENT_SECRET", "ELTMO_GITHUB_ORG")}
_PROOF_SHARED = ("ELTMO_ADMIN_EMAILS", "ELTMO_ALLOW_SIGNUP")
_CAN_LOCK_OUT = {n for names in _PROOF.values() for n in names} | set(_PROOF_SHARED) | {"ELTMO_PASSWORD_LOGIN"}

# ---- reading ---------------------------------------------------------------------------------------

_lock = threading.Lock()
_cache: tuple[str, float, dict[str, str]] | None = None


def _load() -> dict[str, str]:
    from . import store, vault

    out: dict[str, str] = {}
    for key, raw in store.settings_like(PREFIX).items():
        name = key.removeprefix(PREFIX)
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if value and name in FIELDS and FIELDS[name].kind == "secret":
            value = vault.decrypt(value)
            if value is None:  # another key, or a runner that holds none: as if it were not saved
                continue
        if isinstance(value, str):
            out[name] = value
    return out


def _snapshot() -> dict[str, str]:
    global _cache
    where = config.database_url() or str(config.db_path())
    held = _cache
    if held and held[0] == where and held[1] > time.monotonic():
        return held[2]
    with _lock:
        held = _cache
        if held and held[0] == where and held[1] > time.monotonic():
            return held[2]
        try:
            values = _load()
        except Exception as exc:  # noqa: BLE001
            if held and held[0] == where:
                return held[2]  # the database is away for a moment: go on with what is known
            if "no such table" in str(exc) or "does not exist" in str(exc):
                return {}  # a new database, before its first migration
            raise
        _cache = (where, time.monotonic() + TTL, values)
        return values


def forget() -> None:
    global _cache
    _cache = None


def ignored() -> bool:
    return (config.server_env("ELTMO_IGNORE_SAVED_SETTINGS") or "").strip().lower() in ("1", "true", "yes", "on")


def saved(name: str) -> str | None:
    """What an admin saved for a setting ("" when they emptied it), or None when nothing is saved."""
    if name == AUTH:  # never quietly open an install whose admin turned sign-in on
        return _snapshot().get(name)
    if ignored():
        return None
    try:
        return _snapshot().get(name)
    except Exception:  # noqa: BLE001 - no database: the variables still work
        return None


# ---- changing ---------------------------------------------------------------------------------------

def _clean(field: Field, value: Any) -> str:
    if isinstance(value, bool):
        value = "true" if value else "false"
    value = str(value).strip()
    if any(ord(c) < 32 for c in value) or len(value) > 4000:
        raise SettingError(f"{field.label}: use one line of text")
    if field.kind == "bool":
        if value.lower() not in ("true", "false"):
            raise SettingError(f"{field.label}: choose on or off")
        return value.lower()
    if field.kind == "choice" and value not in dict(field.options):
        raise SettingError(f"{field.label}: choose one of the options")
    if not value:
        return ""
    if field.kind == "int":
        try:
            number = int(value)
        except ValueError:
            raise SettingError(f"{field.label}: enter a whole number") from None
        if not field.low <= number <= field.high:
            raise SettingError(f"{field.label}: enter a number from {field.low} to {field.high}")
        return str(number)
    if field.kind == "url":
        import urllib.parse

        parts = urllib.parse.urlsplit(value)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if not parts.hostname or parts.username or parts.query or parts.fragment or parts.scheme != "https" and not (local and parts.scheme == "http"):
            raise SettingError(f"{field.label}: enter an https:// address")
        return value.rstrip("/")
    if field.kind == "cron" and value.lower() != "off":
        from croniter import croniter

        if not croniter.is_valid(value):
            raise SettingError(f"{field.label}: that is not a cron schedule. Example: 0 3 * * * (every day at 3:00 UTC)")
    if field.kind == "emails":
        emails = [e.strip() for e in value.split(",") if e.strip()]
        if any(e.count("@") != 1 or " " in e for e in emails):
            raise SettingError(f"{field.label}: enter email addresses, separated by commas")
        return ", ".join(emails)
    return value


def preview(changes: dict[str, Any]) -> tuple[dict[str, str | None], Callable[[str], str]]:
    """Checked changes (None: back to the server's value), and a lookup of every setting as it would be."""
    clean: dict[str, str | None] = {}
    for name, value in changes.items():
        if name not in FIELDS:
            raise SettingError(f"{name} is not a setting that can be changed here")
        clean[name] = None if value is None else _clean(FIELDS[name], value)
    now = _snapshot()

    def after(name: str) -> str:
        value = clean[name] if name in clean else now.get(name)
        if value is None:
            value = config.server_env(name)
        return value or FIELDS[name].default

    def before(name: str) -> str:
        value = now.get(name)
        return (config.server_env(name) if value is None else value) or FIELDS[name].default

    for secret, owners in _SECRET_FOR.items():
        moved = next((o for o in owners if after(o) and after(o) != before(o) and before(o)), None)
        if moved and secret not in clean and after(secret):
            raise SettingError(f"Enter the {FIELDS[secret].label.lower()} again: the saved one belongs to the previous {FIELDS[moved].label.lower()}")
    return clean, after


def save(changes: dict[str, Any]) -> list[str]:
    """Save, or with None go back to the server's value. Returns the names that were sent."""
    from . import store, vault

    forget()  # decide on what is stored now, not on what another replica changed a moment ago
    clean, after = preview(changes)
    if _CAN_LOCK_OUT & set(clean) and after("ELTMO_PASSWORD_LOGIN") == "false" and not any(proven(p, after) for p in _PROOF):
        raise SettingError(
            "Password sign-in can only be off while a test sign-in as an admin has worked with exactly these single sign-on settings. "
            "Turn password sign-in on, save your changes, press Test sign-in, then turn it off")
    rows: dict[str, str | None] = {}
    for name, value in clean.items():
        stored = vault.encrypt(value) if value and FIELDS[name].kind == "secret" else value
        rows[PREFIX + name] = None if value is None else json.dumps(stored)
    store.put_settings(rows)
    forget()
    return sorted(clean)


def turn_on_sign_in() -> None:
    from . import store

    store.put_settings({PREFIX + AUTH: json.dumps("on")})
    forget()


# ---- did a sign-in through a provider work? ------------------------------------------------------------

def _proof_key(provider: str) -> str:
    return f"sign_in_test:{provider}"


def _fingerprint(provider: str, get: Callable[[str], str]) -> str:
    parts = [get(n) for n in (*_PROOF[provider], *_PROOF_SHARED)] + [config.public_url()]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _current(name: str) -> str:
    return config.env(name) or FIELDS[name].default


def record_sign_in(provider: str, result: dict[str, Any], only_if_new: bool = False) -> None:
    """Remember how a sign-in went with the settings in force. `result`: ok, detail, username, email, role, groups."""
    from . import store

    print_ = _fingerprint(provider, _current)
    if only_if_new:
        last = _last(provider)
        if last and last.get("ok") and last.get("fingerprint") == print_ and last.get("user_id") == result.get("user_id"):
            return
    store.set_setting(_proof_key(provider), json.dumps({**result, "fingerprint": print_, "at": store.now()}))


def _last(provider: str) -> dict[str, Any] | None:
    from . import store

    try:
        return json.loads(store.get_setting(_proof_key(provider)) or "null")
    except ValueError:
        return None


def proven(provider: str, get: Callable[[str], str]) -> bool:
    """An admin got in through this provider with exactly these settings, and is still an active admin."""
    from . import store

    last = _last(provider)
    if not last or not last.get("ok") or last.get("role") != "admin" or last.get("fingerprint") != _fingerprint(provider, get):
        return False
    if not get(_PROOF[provider][0]):
        return False
    if last.get("user_id"):
        user = store.get_user(last["user_id"])
        return bool(user and user["role"] == "admin" and not user.get("disabled"))
    return True


def last_test(provider: str) -> dict[str, Any] | None:
    last = _last(provider)
    if not last:
        return None
    current = last.pop("fingerprint", None) == _fingerprint(provider, _current)
    return {**last, "current": current}


# ---- showing ------------------------------------------------------------------------------------------

def _show(field: Field, stored: dict[str, str]) -> dict[str, Any]:
    server = config.server_env(field.name)
    mine = stored.get(field.name)
    value = (server if mine is None else mine) or field.default
    if field.kind == "bool":
        value = "false" if value.strip().lower() in ("false", "off", "0", "no") else "true"
    out: dict[str, Any] = {
        "name": field.name, "label": field.label, "kind": field.kind, "hint": field.hint, "placeholder": field.placeholder,
        "options": [{"value": v, "label": label} for v, label in field.options],
        "source": "app" if mine is not None else "server" if server else "default", "on_server": bool(server)}
    if field.kind == "secret":
        return {**out, "value": "", "is_set": bool(value)}
    if field.kind == "choice" and value not in dict(field.options):  # such as admin for new people, set by variable
        out["options"].append({"value": value, "label": value})
    return {**out, "value": value}


def describe() -> dict[str, Any]:
    """Everything the settings pages show. Of a secret only whether there is one."""
    forget()
    stored = _snapshot()
    return {"ignored": ignored(),
            "sections": {key: {"title": title, "about": about, "fields": [_show(f, stored) for f in fields]}
                         for key, (title, about, fields) in SECTIONS.items()}}


# ---- on the server's command line ------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    from . import store

    if argv == ["list"]:
        for name in sorted(_snapshot()):
            print(name)
        return 0
    if len(argv) == 2 and argv[0] == "clear" and argv[1] in NAMES:
        store.put_settings({PREFIX + argv[1]: None})
        forget()
        print(f"{argv[1]} is no longer saved in the app; the server's variable or the default counts again.")
        return 0
    print("usage: python -m app.serversettings list | clear <NAME>\nNames: " + ", ".join(sorted(NAMES)), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
