"""Secrets: kept encrypted in the app database, or read from an external vault by reference.

Warehouse passwords and keys entered on the Connections page are stored encrypted in the app
database, and profiles.yml only names them: `password: "{{ env_var('ELTMO_SECRET_P1_PROD_PASSWORD') }}"`.
dbt gets the value as an environment variable at run time, so profiles.yml (and git) never
holds the secret.

Any secret value (a connection field, an environment's secret variable, or a stored secret) can
instead be a reference to an external vault, read when it is needed and cached for five minutes:

* `${vault:secret/data/dbt/prod#password}`   HashiCorp Vault (KV v1 or v2), VAULT_ADDR + VAULT_TOKEN
                                             (or VAULT_ROLE_ID/VAULT_SECRET_ID for AppRole), VAULT_NAMESPACE
* `${aws-sm:prod/warehouse#password}`        AWS Secrets Manager (boto3 and the usual AWS credentials);
                                             without `#key` the whole secret string
* `${azure-kv:my-vault/warehouse-password}`  Azure Key Vault (azure-identity and azure-keyvault-secrets)
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from . import config, store, vault

REF = re.compile(r"^\$\{(vault|aws-sm|azure-kv):([^}#]+)(?:#([^}]+))?\}$")
PREFIX = "ELTMO_SECRET_"
OLD_PREFIX = "DATAKILN_SECRET_"  # secrets saved before the rename, and the profiles.yml files that name them
TTL = 300
_cache: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


class SecretError(ValueError):
    pass


def is_ref(value: Any) -> bool:
    return isinstance(value, str) and bool(REF.match(value.strip()))


def resolve(value: Any) -> Any:
    """The value itself, or what a ${...} reference points to."""
    if not is_ref(value):
        return value
    ref = value.strip()
    with _lock:
        hit = _cache.get(ref)
        if hit and hit[0] > time.time():
            return hit[1]
    kind, path, key = REF.match(ref).groups()  # type: ignore[union-attr]
    if kind == "vault":
        out = _hashicorp(path.strip(), key)
    elif kind == "aws-sm":
        out = _aws(path.strip(), key)
    else:
        out = _azure(path.strip(), key)
    with _lock:
        _cache[ref] = (time.time() + TTL, out)
    return out


def clear_cache() -> None:
    with _lock:
        _cache.clear()


# ---- HashiCorp Vault -------------------------------------------------------------------------

def _vault_request(url: str, token: str | None, data: dict | None = None) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Vault-Token"] = token
    ns = config.env("ELTMO_VAULT_NAMESPACE") or os.environ.get("VAULT_NAMESPACE")
    if ns:
        headers["X-Vault-Namespace"] = ns
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raise SecretError(f"Vault answered {exc.code} for {url.split('/v1/', 1)[-1]}") from exc
    except urllib.error.URLError as exc:
        raise SecretError(f"Could not reach Vault: {exc.reason}") from exc


_vault_login: dict[str, tuple[float, str]] = {}


def _vault_token(addr: str) -> str:
    token = config.env("ELTMO_VAULT_TOKEN") or os.environ.get("VAULT_TOKEN")
    if token:
        return token
    role = os.environ.get("VAULT_ROLE_ID") or config.env("ELTMO_VAULT_ROLE_ID")
    secret = os.environ.get("VAULT_SECRET_ID") or config.env("ELTMO_VAULT_SECRET_ID")
    if role and secret:
        cached = _vault_login.get(addr)
        if cached and cached[0] > time.time():
            return cached[1]
        auth = _vault_request(f"{addr}/v1/auth/approle/login", None, {"role_id": role, "secret_id": secret})["auth"]
        _vault_login[addr] = (time.time() + max(60, int(auth.get("lease_duration") or 600) - 30), auth["client_token"])
        return auth["client_token"]
    raise SecretError("Set VAULT_TOKEN (or VAULT_ROLE_ID and VAULT_SECRET_ID) to read secrets from Vault")


def _hashicorp(path: str, key: str | None) -> str:
    addr = (config.env("ELTMO_VAULT_ADDR") or os.environ.get("VAULT_ADDR") or "").rstrip("/")
    if not addr:
        raise SecretError("Set VAULT_ADDR to read secrets from Vault")
    doc = _vault_request(f"{addr}/v1/{path.lstrip('/')}", _vault_token(addr))
    data = doc.get("data") or {}
    if isinstance(data.get("data"), dict) and "metadata" in data:  # KV version 2
        data = data["data"]
    key = key or "value"
    if key not in data:
        raise SecretError(f"Vault secret {path} has no key {key!r}")
    return str(data[key])


# ---- AWS Secrets Manager and Azure Key Vault --------------------------------------------------

def _aws(name: str, key: str | None) -> str:
    try:
        import boto3  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SecretError("Install boto3 on the server to read AWS Secrets Manager") from exc
    try:
        value = boto3.client("secretsmanager").get_secret_value(SecretId=name)["SecretString"]
    except Exception as exc:  # noqa: BLE001
        raise SecretError(f"AWS Secrets Manager: {exc}") from exc
    if not key:
        return value
    try:
        return str(json.loads(value)[key])
    except (ValueError, KeyError) as exc:
        raise SecretError(f"AWS secret {name} has no key {key!r}") from exc


def _azure(path: str, key: str | None) -> str:
    vault_name, _, secret = path.partition("/")
    if not secret:
        raise SecretError("Write Azure Key Vault references as ${azure-kv:<vault name>/<secret name>}")
    try:
        from azure.identity import DefaultAzureCredential  # type: ignore[import-not-found]
        from azure.keyvault.secrets import SecretClient  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SecretError("Install azure-identity and azure-keyvault-secrets to read Azure Key Vault") from exc
    try:
        client = SecretClient(vault_url=f"https://{vault_name}.vault.azure.net", credential=DefaultAzureCredential())
        value = client.get_secret(secret).value or ""
    except Exception as exc:  # noqa: BLE001
        raise SecretError(f"Azure Key Vault: {exc}") from exc
    if key:
        try:
            return str(json.loads(value)[key])
        except (ValueError, KeyError) as exc:
            raise SecretError(f"Azure secret {secret} has no key {key!r}") from exc
    return value


# ---- the app's own secret store ---------------------------------------------------------------

def var_name(project_id: int, target: str, field: str) -> str:
    return PREFIX + re.sub(r"[^A-Z0-9]", "_", f"P{project_id}_{target}_{field}".upper())


def put(name: str, value: str) -> None:
    """Store a secret (encrypted), or a ${...} reference to one."""
    store.set_secret(name, value if is_ref(value) else vault.encrypt(value))


def env_for(project: dict[str, Any] | int) -> dict[str, str]:
    """Environment variables with every stored secret of a project, for dbt and connections. Each is given
    under both prefixes, so a profiles.yml that still names the old one gets the value saved last."""
    pid = project if isinstance(project, int) else project.get("id")
    if pid is None:
        return {}
    saved = {}
    for prefix in (OLD_PREFIX, PREFIX):  # the new name last: it was saved later
        for name, value in store.secrets_with_prefix(f"{prefix}P{pid}_").items():
            saved[name.removeprefix(prefix)] = value
    out = {}
    for name, value in saved.items():
        try:
            secret = str(resolve(value) if is_ref(value) else (vault.decrypt(value) or ""))
        except SecretError:
            secret = ""  # dbt then fails with a clear authentication error; the UI shows the cause
        out[PREFIX + name] = out[OLD_PREFIX + name] = secret
    return out


def check(value: str) -> None:
    """Raise SecretError if a reference can't be read now (used when saving)."""
    if is_ref(value):
        resolve(value)
