"""dbt vars and environment variables: validation, layering and secret handling.

A run's variables come from layers, lowest to highest priority:

dbt vars (``--vars``)           environment  <  your personal vars (IDE only)  <  the step's / ad hoc run's vars
environment variables           app host  <  project secrets  <  environment  <  your personal vars (IDE only)
                                <  the job's own variables (jobs only)  <  an ad hoc run's one-off variables

dbt vars are merged key by key (a higher layer overrides only the keys it sets). Variables
marked secret are stored encrypted, shown masked, and hidden from run logs.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterable

import yaml

from . import config, vault

MASK = "********"
VAR_OK = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
RESERVED_PREFIXES = config.PREFIXES
# these would let a variable change how the runner itself starts programs
RESERVED = {"PATH", "HOME", "USER", "SHELL", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "LD_PRELOAD",
            "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "DBT_PROFILES_DIR", "DBT_PROJECT_DIR"}
AUTO_SECRET_PREFIX = "DBT_ENV_SECRET_"  # dbt itself hides these in its logs
MIN_SECRET_LEN = 4  # shorter values would mask unrelated text in logs


class VarsError(ValueError):
    pass


def clean_env_vars(raw: Iterable[dict[str, Any]] | None, existing: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Validate a list of {name, value, secret}; secrets are encrypted, and a masked value keeps the stored one."""
    old_secrets = {v["name"]: v["value"] for v in existing or [] if v.get("secret")}
    out, seen = [], set()
    for item in raw or []:
        name = (item.get("name") or "").strip()
        if not name:
            continue
        if (not VAR_OK.match(name) or name.upper().startswith(RESERVED_PREFIXES) or name.upper() in RESERVED):
            raise VarsError(f"{name!r} is not a valid variable name (letters, numbers, _; not ELTMO_* or DATAKILN_*)")
        if name in seen:
            raise VarsError(f"{name} is listed twice")
        seen.add(name)
        secret = bool(item.get("secret")) or name.startswith(AUTO_SECRET_PREFIX)
        value = item.get("value")
        value = "" if value is None else str(value)
        if secret:
            value = old_secrets.get(name) if value == MASK else vault.encrypt(value)
        out.append({"name": name, "value": value or "", "secret": secret})
    return out


def mask_env_vars(items: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [{**v, "value": MASK if v.get("secret") and v.get("value") else v.get("value", "")} for v in items or []]


def env_dict(items: list[dict[str, Any]] | None) -> dict[str, str]:
    """name -> plain value (secrets decrypted; a ${vault:...} reference is resolved later by the runner)."""
    return {v["name"]: (vault.decrypt(v["value"]) or "") if v.get("secret") else v.get("value", "")
            for v in items or []}


def secret_names(items: list[dict[str, Any]] | None) -> list[str]:
    return [v["name"] for v in items or [] if v.get("secret")]


# ---- dbt vars ----------------------------------------------------------------------------------

def parse_dbt_vars(text: str | None, label: str = "dbt vars") -> dict[str, Any]:
    text = (text or "").strip()
    if not text:
        return {}
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise VarsError(f"{label} are not valid YAML: {exc}") from exc
    if not isinstance(parsed, dict):
        raise VarsError(f"{label} must be a mapping, e.g. {{start_date: '2024-01-01'}}")
    return parsed


def merge_dbt_vars(*layers: str | None) -> str | None:
    """The --vars value for the layers, lowest priority first. One layer is passed through unchanged."""
    given = [layer.strip() for layer in layers if layer and layer.strip()]
    if not given:
        return None
    if len(given) == 1:
        return given[0]
    merged: dict[str, Any] = {}
    for layer in given:
        merged.update(parse_dbt_vars(layer))
    return json.dumps(merged, default=str)


# ---- hiding secrets from output ------------------------------------------------------------------

def scrubber(values: Iterable[str]) -> Callable[[str], str]:
    """A function that replaces every secret value (and each line of a multi-line one) with ********."""
    needles: set[str] = set()
    for value in values:
        value = value or ""
        if len(value.strip()) < MIN_SECRET_LEN:
            continue
        needles.add(value)
        needles.add(json.dumps(value)[1:-1])  # as it appears inside JSON log lines
        if "\n" in value:
            needles.update(p.strip() for p in value.splitlines() if len(p.strip()) >= 8)
    ordered = sorted((n for n in needles if n), key=len, reverse=True)
    if not ordered:
        return lambda text: text
    pattern = re.compile("|".join(re.escape(n) for n in ordered))
    return lambda text: pattern.sub(MASK, text)
