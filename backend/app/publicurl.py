"""The address people use to open Eltmo (sign-in redirects, GitHub App URLs, links in alerts).

An admin can set it in the app (setting `public_url`, first-run wizard or Settings). It wins over the
ELTMO_PUBLIC_URL environment variable, which stays as the starting value. Clearing it falls back to the
variable, then to http://localhost:8000.
"""
from __future__ import annotations

import urllib.parse
from typing import Any

from . import config, github_access, store

KEY = "public_url"


class PublicUrlError(ValueError):
    pass


def clean(value: str) -> str:
    value = (value or "").strip().rstrip("/")
    parts = urllib.parse.urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PublicUrlError("Enter the full address, for example https://eltmo.example.com")
    if parts.path or parts.query or parts.fragment or parts.username or parts.password:
        raise PublicUrlError("Enter only the address (scheme, host and optional port), without a path")
    return f"{parts.scheme}://{parts.netloc}"


def info() -> dict[str, Any]:
    saved = store.get_setting(KEY)
    env = (config.env("ELTMO_PUBLIC_URL") or "").rstrip("/") or None
    return {"value": config.public_url(), "source": "app" if saved else "env" if env else "default",
            "env_value": env}


def _affects() -> list[str]:
    """What registered the old address elsewhere and has to be updated by hand after a change."""
    from . import auth
    notes = []
    if github_access.app_status().get("configured"):
        notes.append("The GitHub App still has the old callback and webhook addresses. Edit it on GitHub, or disconnect and "
                     "connect it again in Settings.")
    if config.env("ELTMO_GITHUB_CLIENT_ID") or config.env("ELTMO_OIDC_CLIENT_ID"):
        uris = [auth.redirect_uri(p["id"]) for p in auth.providers() if p["id"] in ("github", "oidc")]
        notes.append("Add the new sign-in redirect address at your identity provider: " + ", ".join(uris or ["(see Users)"]) + ".")
    notes.append("Webhooks you registered on GitHub for pull-request checks point at the old address "
                 f"(new: {config.public_url()}/api/github/webhook).")
    if config.public_url().startswith("https://"):
        notes.append("Sign-in cookies are now marked secure, so open Eltmo over https.")
    notes.append("Links in alerts and emails use the new address from now on.")
    return notes


def set_url(value: str | None) -> dict[str, Any]:
    new = clean(value) if value and value.strip() else None
    old = config.public_url()
    store.set_setting(KEY, new)
    out = info()
    out["changed"] = out["value"] != old
    out["notes"] = _affects() if out["changed"] else []
    return out
