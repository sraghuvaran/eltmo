"""Encryption at rest for secrets the app stores (users' GitHub tokens, the shared GitHub token).

The key comes from ELTMO_SECRET_KEY. Without it, a random key is created once in the
data folder (secret.key, readable by the server's user only). Set the variable in any
shared deployment, and keep it the same across restarts and replicas.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets as _secrets
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from . import config

PREFIX = "enc:v1:"


@lru_cache(maxsize=4)
def _fernet(material: str) -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(material.encode()).digest())
    return Fernet(key)


_isolated = False


class IsolatedError(RuntimeError):
    """This process holds pool keys only, never the master key."""


def isolate() -> None:
    """Called by a runner that was given pool keys and no ELTMO_SECRET_KEY: it can read the
    payloads of its own pools and nothing else (stored secrets read as missing)."""
    global _isolated
    _isolated = True


def _material() -> str:
    env_key = config.env("ELTMO_SECRET_KEY")
    if env_key:
        return env_key
    if _isolated:
        raise IsolatedError("this runner holds pool keys only, not the master key")
    path = config.data_dir() / "secret.key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(_secrets.token_urlsafe(48))
    return path.read_text().strip()


def encrypt(value: str | None) -> str | None:
    if not value:
        return None
    return PREFIX + _fernet(_material()).encrypt(value.encode()).decode()


def decrypt(value: str | None) -> str | None:
    if not value:
        return None
    if not value.startswith(PREFIX):
        return value  # stored before encryption was added
    try:
        return _fernet(_material()).decrypt(value[len(PREFIX):].encode()).decode()
    except (InvalidToken, IsolatedError):
        return None  # the key changed: treat as missing so the user can sign in again


# ---- per-pool keys: what a runner VM needs instead of the master key ---------------------------
# A run for a runner pool is encrypted with that pool's key, derived from the master key. A
# runner VM is given only its pool's key (ELTMO_POOL_KEY_<POOL>), so a dev VM can't read the
# secrets that travel to the prod pool, and can't read anything stored under the master key.

POOL_PREFIX = "enc:pool1:"


def _pool_var(pool: str) -> str:
    return "ELTMO_POOL_KEY_" + pool.upper().replace("-", "_")


def pool_key(pool: str) -> str:
    """The key to give the runners of a pool (needs the master key)."""
    mac = hmac.new(_material().encode(), b"datakiln-pool-key:" + pool.encode(), hashlib.sha256)
    return "dkp1_" + mac.hexdigest()


def _pool_material(pool: str) -> str:
    given = config.env(_pool_var(pool))
    return given.strip() if given else pool_key(pool)


def has_pool_key(pool: str) -> bool:
    return bool(config.env(_pool_var(pool)))


def encrypt_for_pool(pool: str, value: str) -> str:
    return POOL_PREFIX + _fernet(_pool_material(pool)).encrypt(value.encode()).decode()


def decrypt_for_pool(pool: str, value: str | None) -> str | None:
    if not value:
        return None
    if not value.startswith(POOL_PREFIX):
        return decrypt(value)  # queued by an older app version
    try:
        return _fernet(_pool_material(pool)).decrypt(value[len(POOL_PREFIX):].encode()).decode()
    except (InvalidToken, IsolatedError):
        return None
