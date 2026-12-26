"""Runtime settings, read from environment variables."""
from __future__ import annotations

import os
from pathlib import Path


# The app was called dbt Studio, then DataKiln, and is now Eltmo. Every setting is read under all
# three names, newest first, so an install keeps working without touching its settings.
PREFIXES = ("ELTMO_", "DATAKILN_", "DBT_STUDIO_")
IMAGE_PREFIX = "ELTMO_IMAGE_"


def names(name: str) -> list[str]:
    """A setting's name under every name the app has had, newest first (just the name when it is not ours)."""
    for prefix in PREFIXES:
        if name.startswith(prefix):
            return [p + name.removeprefix(prefix) for p in PREFIXES]
    return [name]


def env(name: str, default: str | None = None) -> str | None:
    """A setting: what an admin saved in the app (serversettings.py lists what can be), else the server's variable."""
    from . import publicdemo, serversettings

    newest = names(name)[0]
    if publicdemo.enabled():
        decided, value = publicdemo.setting(newest)
        if decided:
            return value if value is not None else default
        return server_env(name, default)
    if newest in serversettings.NAMES:
        saved = serversettings.saved(newest)
        if saved is not None:
            return saved or default
    return server_env(name, default)


def server_env(name: str, default: str | None = None) -> str | None:
    """A variable of the server, whichever of its names it is set under; the newest name wins and an empty value counts as unset."""
    found = names(name)
    if len(found) > 1:  # the image's own defaults (Dockerfile) come last, so a setting under any name beats them
        found.append(IMAGE_PREFIX + found[0].removeprefix(PREFIXES[0]))
    for candidate in found:
        value = os.environ.get(candidate)
        if value not in (None, ""):
            return value
    return default


def under_all_names(values: dict[str, str]) -> dict[str, str]:
    """The same variables under every name the app has had, for programs that may still read an older one."""
    return {n: v for name, v in values.items() for n in names(name)}


def data_dir() -> Path:
    """Where the app keeps its database and cloned repositories: the home folder's .eltmo, .datakiln or
    .dbt-studio, whichever exists already. A public demo has a scratch folder of its own."""
    from . import publicdemo

    if publicdemo.enabled():
        return publicdemo.live_dir()
    folders = [Path.home() / name for name in (".eltmo", ".datakiln", ".dbt-studio")]
    default = next((f for f in folders if f.exists()), Path.home() / ".eltmo")
    path = Path(env("ELTMO_DATA_DIR") or default).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / "studio.db"


def repos_dir() -> Path:
    path = data_dir() / "repos"
    path.mkdir(parents=True, exist_ok=True)
    return path


def database_url() -> str | None:
    """PostgreSQL URL for the app's own data; SQLite in the data folder when unset."""
    return env("ELTMO_DATABASE_URL")


def auth_enabled() -> bool:
    """Sign-in is required unless ELTMO_AUTH=none (single-user local mode, the default)."""
    return (env("ELTMO_AUTH") or "none").strip().lower() not in ("", "none", "off", "false", "0")


def is_local_install() -> bool:
    """True when the app is only meant to be opened on this machine (public address is localhost)."""
    from urllib.parse import urlsplit
    host = (urlsplit(public_url()).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def public_url() -> str:
    """The URL people use to open the app, for OAuth redirects (e.g. https://dbt.example.com)."""
    try:
        from . import store
        saved = store.get_setting("public_url")  # set in the app (first-run wizard or Settings); wins over the variable
    except Exception:
        saved = None
    return (saved or env("ELTMO_PUBLIC_URL") or "http://localhost:8000").rstrip("/")


def workspaces_dir() -> Path:
    path = data_dir() / "workspaces"
    path.mkdir(parents=True, exist_ok=True)
    return path


_KINDS = {"dev": "development", "development": "development", "stage": "staging", "staging": "staging",
          "stg": "staging", "prod": "production", "production": "production"}


def locked_environment() -> str | None:
    """The one environment this install is locked to (ELTMO_ENVIRONMENT=development|staging|production, or an environment's name such as qa), or
    None for a full install with an environment picker. A locked install shows and serves only that
    environment, so a company can run the same image three times (Dev, Staging, Prod) as separate installs."""
    raw = (env("ELTMO_ENVIRONMENT") or "").strip().lower()
    # development / staging / production (or dev, stage, prod), or the name of any environment, e.g. qa
    return _KINDS.get(raw) or raw or None
