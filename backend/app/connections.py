"""Warehouse connections: manage dbt profiles.yml outputs and open direct connections.

Each warehouse type is an adapter in app/warehouses (PostgreSQL, DuckDB, Amazon Redshift,
Google BigQuery, Snowflake, Databricks). This module reads and writes profiles.yml and hands the rendered output
to the right adapter.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from jinja2.exceptions import SecurityError
from jinja2.sandbox import ImmutableSandboxedEnvironment

from . import artifacts, config, secrets_store, store, warehouses

SUPPORTED_TYPES = tuple(warehouses.ADAPTERS)
# Masked in the API for every output, including warehouse types without an adapter yet.
SECRET_FIELDS = {"pass", "password", "token", "private_key", "private_key_passphrase", "refresh_token",
                 "client_secret", "keyfile_json"} | {f for a in warehouses.ADAPTERS.values() for f in a.secret_fields}
MASK = warehouses.MASK

# Fields the UI offers per warehouse type
FIELDS: dict[str, list[dict[str, Any]]] = {
    t: [f.to_dict() for f in a.fields] for t, a in warehouses.ADAPTERS.items()
}

ConnectionError_ = warehouses.WarehouseError


def profile_name(project: dict[str, Any]) -> str:
    return artifacts.project_file(project["path"]).get("profile") or Path(project["path"]).name


def profiles_dir(project: dict[str, Any]) -> Path:
    """The folder dbt reads profiles.yml from for this project."""
    if project.get("profiles_dir"):
        return Path(project["profiles_dir"]).expanduser()
    if (Path(project["path"]) / "profiles.yml").exists():
        return Path(project["path"])
    env = os.environ.get("DBT_PROFILES_DIR")
    if env and (Path(env) / "profiles.yml").exists():
        return Path(env)
    home = Path.home() / ".dbt"
    if (home / "profiles.yml").exists():
        return home
    return managed_profiles_dir(project)


def managed_profiles_dir(project: dict[str, Any]) -> Path:
    path = config.data_dir() / "profiles" / str(project["id"])
    path.mkdir(parents=True, exist_ok=True)
    return path


def _read_profiles(path: Path) -> dict[str, Any]:
    return artifacts.read_yaml(path / "profiles.yml") or {}


def _write_profiles(pdir: Path, data: dict[str, Any]) -> None:
    """Write profiles.yml readable by the server's user only: it can hold passwords and keys."""
    pdir.mkdir(parents=True, exist_ok=True)
    file = pdir / "profiles.yml"
    if not file.exists():
        os.close(os.open(file, os.O_WRONLY | os.O_CREAT, 0o600))
    file.write_text(yaml.safe_dump(data, sort_keys=False))


def _mask(output: dict[str, Any]) -> dict[str, Any]:
    return {k: (MASK if k in SECRET_FIELDS and v else v) for k, v in output.items()}


# inside a service account key (BigQuery keyfile_json), only these parts are secret
_KEY_SECRETS = ("private_key", "private_key_id")


def _plain(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and "{{" not in value


def _plaintext_secrets(output: dict[str, Any]) -> list[str]:
    """Secret fields whose value sits in profiles.yml itself, not behind env_var() or a vault reference."""
    return [k for k, v in output.items() if k in SECRET_FIELDS and (
        _plain(v) or (isinstance(v, dict) and any(_plain(v.get(p)) for p in _KEY_SECRETS)))]


def _secure(project: dict[str, Any], target: str, output: dict[str, Any]) -> list[str]:
    """Move an output's secret values into the encrypted store; profiles.yml keeps only env_var() names."""
    moved = []
    for key in _plaintext_secrets(output):
        if isinstance(output[key], dict):
            inner = dict(output[key])
            for part in _KEY_SECRETS:
                if _plain(inner.get(part)):
                    var = secrets_store.var_name(project["id"], target, f"{key}_{part}")
                    secrets_store.put(var, inner[part])
                    inner[part] = "{{ env_var('" + var + "') }}"
            output[key] = inner
        else:
            var = secrets_store.var_name(project["id"], target, key)
            secrets_store.put(var, output[key])
            output[key] = "{{ env_var('" + var + "') }}"
        moved.append(key)
    return moved


def profile_targets(project: dict[str, Any]) -> list[str]:
    """The target names defined in the project's profile (empty when there is no profile yet)."""
    profile = _read_profiles(profiles_dir(project)).get(profile_name(project)) or {}
    return list((profile.get("outputs") or {}))


def pick_target(project: dict[str, Any], explicit: str | None = None) -> str | None:
    """The --target to pass to dbt. A target the caller asked for by name must exist in the profile
    (error lists the valid ones); a stale stored target (renamed or hand-typed) falls back to the
    profile's own default instead of breaking every run."""
    targets = profile_targets(project)
    if explicit:
        if targets and explicit not in targets:
            raise ConnectionError_(f"The profile {profile_name(project)!r} has no target {explicit!r}. "
                                   f"Valid targets: {', '.join(targets)}.")
        return explicit
    stored = project.get("target")
    if stored and (not targets or stored in targets):
        return stored
    return None


def profiles_source(project: dict[str, Any]) -> tuple[str, str]:
    """Which profiles.yml dbt reads, and why: (kind, human reason)."""
    pdir = profiles_dir(project)
    if project.get("profiles_dir"):
        if pdir == managed_profiles_dir(project):
            return "managed", "Created and kept by Eltmo (the project has no profiles.yml of its own)."
        return "setting", "The profiles folder set in Settings."
    if (Path(project["path"]) / "profiles.yml").exists():
        return "project", "profiles.yml committed in the dbt project folder."
    if os.environ.get("DBT_PROFILES_DIR") and pdir == Path(os.environ["DBT_PROFILES_DIR"]):
        return "env", "The DBT_PROFILES_DIR variable on the server."
    if pdir == Path.home() / ".dbt":
        return "home", "~/.dbt/profiles.yml on the server."
    return "managed", "Created and kept by Eltmo (the project has no profiles.yml of its own)."


def overview(project: dict[str, Any], envs: list[dict[str, Any]], jobs: list[dict[str, Any]]) -> dict[str, Any]:
    """Where the profile comes from and which target every environment and job uses."""
    pdir = profiles_dir(project)
    name = profile_name(project)
    data = _read_profiles(pdir)
    profile = data.get(name) or {}
    targets = list((profile.get("outputs") or {}))
    default = profile.get("target") or (targets[0] if len(targets) == 1 else None)
    kind, reason = profiles_source(project)
    warnings: list[str] = []
    if not (pdir / "profiles.yml").exists():
        warnings.append(f"There is no profiles.yml in {pdir} yet. Add a connection to create one.")
    elif not profile:
        warnings.append(f"dbt_project.yml asks for the profile {name!r}, but profiles.yml only has: "
                        f"{', '.join(data) or 'nothing'}. Add it below, or change 'profile:' in dbt_project.yml.")
    elif not targets:
        warnings.append(f"The profile {name!r} has no outputs (targets).")
    stored = project.get("target")
    if stored and targets and stored not in targets:
        warnings.append(f"The project's target setting {stored!r} is not in the profile, so runs use the "
                        f"profile default ({default}) instead. Valid targets: {', '.join(targets)}.")

    if default and targets and default not in targets:
        warnings.append(f"The profile's default target {default!r} is not one of its targets "
                        f"({', '.join(targets)}). Pick a real one under Advanced: edit profiles.yml.")
    fallback = stored if stored and (not targets or stored in targets) else None

    def usage(kind_: str, label: str, target: str | None, extra: str = "",
              inherited: list[tuple[str | None, str]] | None = None) -> dict[str, Any]:
        """A run's --target comes from the first of: its own, what it inherits (environment, then the
        project setting), the profile default."""
        used, source = target, "set"
        if not used:
            for value, why in inherited or []:
                if value:
                    used, source = value, why
                    break
        if not used:
            used, source = default, "profile default"
        return {"kind": kind_, "name": label, "extra": extra, "target": target, "effective": used,
                "source": source, "valid": bool(used) and (not targets or used in targets)}

    env_by_id = {e["id"]: e for e in envs}
    dev = next((e for e in envs if e.get("kind") == "development"), {})
    # the Development environment's connection wins over the project setting, in Develop as in its jobs
    rows = [usage("project", "Developer workspaces", None, "dev", [(dev.get("target"), "environment"), (stored, "project setting")])]
    for e in envs:
        rows.append(usage("environment", e["name"], e.get("target"), e.get("branch") or "",
                          [(fallback, "project setting")]))
    for j in jobs:
        env = env_by_id.get(j.get("environment_id")) or {}
        rows.append(usage("job", j["name"], j.get("target"), env.get("name", ""),
                          [(env.get("target"), "environment"), (fallback, "project setting")]))
    return {"profile": name, "profile_source": "dbt_project.yml 'profile:'" if artifacts.project_file(project["path"]).get("profile") else "project folder name",
            "profiles_dir": str(pdir), "file": str(pdir / "profiles.yml"), "file_exists": (pdir / "profiles.yml").exists(),
            "source": kind, "source_reason": reason, "profiles_in_file": list(data), "targets": targets,
            "default_target": default, "warnings": warnings, "usage": rows}


def _mask_deep(value: Any) -> Any:
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in SECRET_FIELDS and isinstance(v, dict):
                out[k] = {ik: (MASK if ik in _KEY_SECRETS and _plain(iv) else iv) for ik, iv in v.items()}
            elif k in SECRET_FIELDS and _plain(v):
                out[k] = MASK
            else:
                out[k] = _mask_deep(v)
        return out
    return value


def _restore_deep(new: Any, old: Any) -> Any:
    """Put stored values back where the editor left the mask."""
    if isinstance(new, dict):
        old = old if isinstance(old, dict) else {}
        return {k: (old.get(k, v) if v == MASK else _restore_deep(v, old.get(k))) for k, v in new.items()}
    return new


def read_profile_text(project: dict[str, Any]) -> str:
    """profiles.yml as text with plain-text secrets replaced by the mask."""
    data = _read_profiles(profiles_dir(project))
    return yaml.safe_dump(_mask_deep(data), sort_keys=False) if data else ""


def check_profile_text(project: dict[str, Any], text: str) -> tuple[dict[str, Any], list[str], list[str]]:
    """Parse edited profiles.yml and check it: valid YAML, the project's profile present, a valid default
    target, and every output carrying the fields its adapter needs. Returns (data with masked secrets
    restored, errors, warnings)."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        new = yaml.safe_load(text) if text.strip() else {}
    except yaml.YAMLError as exc:
        return {}, [f"That is not valid YAML: {exc}"], warnings
    if not isinstance(new, dict):
        return {}, ["profiles.yml must be a mapping of profile names"], warnings
    new = _restore_deep(new, _read_profiles(profiles_dir(project)))
    wanted = profile_name(project)
    if wanted not in new:
        errors.append(f"The profile {wanted!r} (from dbt_project.yml) is missing. Profiles in the file: "
                      f"{', '.join(new) or 'none'}.")
    for pname, prof in new.items():
        if not isinstance(prof, dict) or not isinstance(prof.get("outputs"), dict) or not prof["outputs"]:
            errors.append(f"Profile {pname!r} needs an 'outputs' mapping with at least one target.")
            continue
        t = prof.get("target")
        if t and t not in prof["outputs"]:
            errors.append(f"Profile {pname!r}: default target {t!r} is not one of its outputs "
                          f"({', '.join(prof['outputs'])}).")
        if not t:
            warnings.append(f"Profile {pname!r} has no default 'target:'; dbt uses 'default' and fails if it is missing.")
        for tname, out in prof["outputs"].items():
            label = f"{pname}.{tname}"
            if not isinstance(out, dict) or not out.get("type"):
                errors.append(f"Target {label} needs a 'type' (e.g. postgres, duckdb).")
                continue
            if out["type"] not in SUPPORTED_TYPES:
                warnings.append(f"Target {label}: type {out['type']!r} is not checked by Eltmo (dbt still runs it).")
                continue
            try:
                warehouses.get(out["type"]).normalize({k: v for k, v in out.items() if k != "type"}, {})
            except warehouses.WarehouseError as exc:
                errors.append(f"Target {label}: {exc}")
    if wanted in new and isinstance(new[wanted], dict) and project.get("target") \
            and project["target"] not in (new[wanted].get("outputs") or {}):
        warnings.append(f"The project's target setting {project['target']!r} is not in this profile; "
                        "runs would use the profile default.")
    return new, errors, warnings


def dbt_debug(project: dict[str, Any], data: dict[str, Any], target: str, timeout: int = 90) -> dict[str, Any]:
    """Run `dbt debug` for one target of an edited (not yet saved) profile, in a private temp folder."""
    import shutil
    import subprocess
    import tempfile

    from . import runner

    from . import dbtver
    exe = dbtver.executable(project) or runner.find_executable("dbt")
    if not exe:
        return {"ran": False, "ok": None, "output": "dbt is not installed on this server, so the connection was not tried."}
    tmp = Path(tempfile.mkdtemp(prefix="dk-profile-"))
    try:
        os.chmod(tmp, 0o700)
        (tmp / "profiles.yml").write_text(yaml.safe_dump(data, sort_keys=False))
        os.chmod(tmp / "profiles.yml", 0o600)
        env = {k: v for k, v in os.environ.items() if not k.startswith(config.PREFIXES)}
        env.update(env_vars(project))
        env["DBT_PROFILES_DIR"] = str(tmp)
        cmd = [exe, "debug", "--profiles-dir", str(tmp), "--target", target, "--project-dir", str(project["path"])]
        try:
            proc = subprocess.run(cmd, cwd=project["path"], env=env, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"ran": True, "ok": False, "output": f"dbt debug did not finish in {timeout}s."}
        out = re.sub(r"\x1b\[[0-9;]*m", "", proc.stdout + proc.stderr)
        for value in env_vars(project).values():
            if value and len(value) > 3:
                out = out.replace(value, MASK)
        return {"ran": True, "ok": proc.returncode == 0, "output": out[-4000:]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_profile(project: dict[str, Any], text: str, debug_target: str | None = None) -> dict[str, Any]:
    data, errors, warnings = check_profile_text(project, text)
    result: dict[str, Any] = {"ok": not errors, "errors": errors, "warnings": warnings, "debug": None}
    if debug_target and not errors:
        outputs = (data.get(profile_name(project)) or {}).get("outputs") or {}
        if debug_target not in outputs:
            result["errors"].append(f"Cannot try {debug_target!r}: it is not a target of this profile.")
            result["ok"] = False
        else:
            result["debug"] = dbt_debug(project, data, debug_target)
            if result["debug"]["ok"] is False:
                result["ok"] = False
                result["errors"].append(f"dbt debug failed for target {debug_target!r}.")
    return result


def save_profile_text(project: dict[str, Any], text: str, debug_target: str | None = None) -> list[str]:
    """Replace profiles.yml with edited text after checking it (and, if asked, running dbt debug).
    Masked values keep the stored secret; secrets typed in plain text move into the encrypted store.
    Returns the secrets moved. Refuses to save on any error."""
    result = check_profile(project, text, debug_target)
    if not result["ok"]:
        detail = (result["debug"] or {}).get("output") or ""
        raise ConnectionError_("Not saved. " + " ".join(result["errors"]) + (f"\n{detail}" if detail else ""))
    new, _, _ = check_profile_text(project, text)
    pdir = profiles_dir(project)
    moved: list[str] = []
    mine = new.get(profile_name(project)) or {}
    if project.get("id") is not None:
        for tname, out in (mine.get("outputs") or {}).items():
            moved += [f"{tname}.{k}" for k in _secure(project, tname, out)]
    _write_profiles(pdir, new)
    return moved


def list_connections(project: dict[str, Any]) -> dict[str, Any]:
    pdir = profiles_dir(project)
    name = profile_name(project)
    profile = _read_profiles(pdir).get(name) or {}
    outputs = profile.get("outputs") or {}
    return {
        "profiles_dir": str(pdir),
        "profile": name,
        "default_target": profile.get("target"),
        "active_target": project.get("target") or profile.get("target"),
        "connections": [
            {"name": k, "type": v.get("type"), "supported": v.get("type") in SUPPORTED_TYPES, "fields": _mask(v),
             # secrets typed straight into profiles.yml, which "Secure secrets" moves to the encrypted store
             "plaintext_secrets": _plaintext_secrets(v),
             "vault_refs": [f for f, val in v.items() if f in SECRET_FIELDS and secrets_store.is_ref(val)]}
            for k, v in outputs.items()
        ],
        "field_spec": FIELDS,
        "types": [a.describe() for a in warehouses.ADAPTERS.values()],
    }


def upsert_connection(project: dict[str, Any], target: str, spec: dict[str, Any], make_default: bool,
                      copy_from: str | None = None) -> Path:
    """Add or update one output in the project's profile. Returns the profiles dir used. With
    copy_from, secrets left blank are taken from that connection (stored again under this one), so
    a copy pointing at another database needs no password typed again."""
    adapter = warehouses.get(spec.get("type"))
    if not target or not target.replace("_", "").replace("-", "").isalnum():
        raise ConnectionError_("Target name must be letters, numbers, '-' or '_'")
    pdir = profiles_dir(project)
    data = _read_profiles(pdir)
    name = profile_name(project)
    profile = data.setdefault(name, {})
    outputs = profile.setdefault("outputs", {})
    existing = outputs.get(target) or {}
    if copy_from and not existing:
        source = outputs.get(copy_from)
        if not source:
            raise ConnectionError_(f"There is no connection called {copy_from!r} to copy")
        env = env_vars({**project, "target": copy_from})  # the source's own secrets
        existing = {k: _render(v, env) for k, v in source.items() if k in SECRET_FIELDS}
    for key, value in spec.items():
        if key in SECRET_FIELDS and isinstance(value, str) and secrets_store.is_ref(value):
            secrets_store.check(value)  # a vault reference must be readable now
    out = adapter.normalize(spec, existing)
    if project.get("id") is not None:
        _secure(project, target, out)
    outputs[target] = out
    if make_default or not profile.get("target"):
        profile["target"] = target
    _write_profiles(pdir, data)
    return pdir


def secure_all(project: dict[str, Any]) -> dict[str, list[str]]:
    """Move every plaintext secret of the project's profile into the encrypted store."""
    pdir = profiles_dir(project)
    data = _read_profiles(pdir)
    outputs = (data.get(profile_name(project)) or {}).get("outputs") or {}
    moved = {target: _secure(project, target, out) for target, out in outputs.items()}
    moved = {k: v for k, v in moved.items() if v}
    if moved:
        _write_profiles(pdir, data)
    return moved


def secrets_for_target(project: dict[str, Any], target: str | None) -> dict[str, str]:
    """The stored secrets a run needs: the project's, but only those of the run's own target, so a
    dev run never carries the production password (each secret belongs to the longest-matching target)."""
    secrets = secrets_store.env_for(project)
    target = target or _read_profiles(profiles_dir(project)).get(profile_name(project), {}).get("target")
    targets = list(((_read_profiles(profiles_dir(project)).get(profile_name(project)) or {}).get("outputs") or {}))
    if not target or target not in targets:
        return secrets
    prefixes = [f"{p}P{project['id']}_" for p in (secrets_store.PREFIX, secrets_store.OLD_PREFIX)]

    def owner(name: str) -> str | None:
        best = None
        for t in targets:
            tag = re.sub(r"[^A-Z0-9]", "_", t.upper()) + "_"
            if name.startswith(tuple(p + tag for p in prefixes)) and (best is None or len(t) > len(best)):
                best = t
        return best

    return {n: v for n, v in secrets.items() if owner(n) in (None, target)}


def env_vars(project: dict[str, Any]) -> dict[str, str]:
    """Environment variables dbt and direct connections need: the project's stored secrets, then the
    environment's variables and the developer's own credentials, with vault references read."""
    if "_secrets" in project:  # a runner VM: the web app read the right ones when it queued the run
        out = dict(project["_secrets"])
    else:
        out = secrets_for_target(project, project.get("target"))
    for name, value in (project.get("_env_vars") or {}).items():
        try:
            out[name] = str(secrets_store.resolve(value))
        except secrets_store.SecretError:
            out[name] = ""
    return out


def delete_connection(project: dict[str, Any], target: str) -> None:
    pdir = profiles_dir(project)
    data = _read_profiles(pdir)
    profile = data.get(profile_name(project)) or {}
    outputs = profile.get("outputs") or {}
    if target in outputs:
        default = profile.get("target") or project.get("target")
        used = [f"environment {e['name']}" for e in store.list_environments(project["id"]) if e.get("target") == target]
        used += [f"job {j['name']}" for j in store.list_jobs(project["id"]) if j.get("target") == target]
        if used:
            raise ConnectionError_(f"{target} is still used by {', '.join(used)}. Give them another connection first")
        if target == default and len(outputs) > 1:
            raise ConnectionError_(f"{target} is the default connection. Make another one the default first")
        del outputs[target]
        _write_profiles(pdir, data)


# ---- resolving and connecting ----------------------------------------------

# Developers write profiles.yml and the web server renders it, so a template gets no Python and none of the app's secrets.
_jinja = ImmutableSandboxedEnvironment()
_jinja.filters["as_number"] = lambda v: float(v) if "." in str(v) else int(v)
_jinja.filters["as_bool"] = lambda v: str(v).lower() in ("true", "1", "yes")


def _render(value: Any, extra_env: dict[str, str] | None = None) -> Any:
    if isinstance(value, dict):
        return {k: _render(v, extra_env) for k, v in value.items()}
    if secrets_store.is_ref(value):
        return secrets_store.resolve(value)
    if isinstance(value, str) and "{{" in value:
        from . import runner

        env = {**runner.without_app_secrets(os.environ), **(extra_env or {})}
        try:
            rendered = _jinja.from_string(value).render(
                env_var=lambda name, default=None: env.get(name, default if default is not None else ""))
        except SecurityError as exc:
            raise ConnectionError_("profiles.yml uses a template that is not allowed here. Use env_var() only") from exc
        return int(rendered) if rendered.isdigit() else rendered
    return value


def resolve(project: dict[str, Any], target: str | None = None) -> dict[str, Any]:
    """The fully rendered output dbt would use for this project and target."""
    data = _read_profiles(profiles_dir(project))
    profile = data.get(profile_name(project))
    if not profile:
        raise ConnectionError_(f"No profile named {profile_name(project)!r} in {profiles_dir(project)}/profiles.yml")
    target = target or project.get("target") or profile.get("target")
    output = (profile.get("outputs") or {}).get(target)
    if not output:
        raise ConnectionError_(f"Profile has no target {target!r}")
    env = env_vars({**project, "target": target})  # that target's own secrets, not the default's
    resolved = {k: _render(v, env) for k, v in output.items()}
    resolved["_target"] = target
    return resolved


def connect(project: dict[str, Any], target: str | None = None) -> tuple[Any, str]:
    """Open a DB-API connection to the project's warehouse. Returns (connection, type)."""
    conn, adapter, _ = _open(project, target)
    return conn, adapter.type


def _open(project: dict[str, Any], target: str | None = None,
          write: bool = False, create: bool = False) -> tuple[Any, warehouses.Adapter, dict[str, Any]]:
    out = resolve(project, target)
    if write or create:
        out["_writable"] = True
    if create:
        out["_create"] = True
    wtype = out.get("type")
    if wtype not in warehouses.ADAPTERS:
        raise ConnectionError_(f"Direct connections support {', '.join(SUPPORTED_TYPES)}, not {wtype!r}")
    adapter = warehouses.get(wtype)
    return adapter.connect(out, Path(project["path"])), adapter, out


def adapter_for(project: dict[str, Any], target: str | None = None) -> tuple[warehouses.Adapter, dict[str, Any]]:
    """The adapter and rendered output for a project's target, without connecting."""
    out = resolve(project, target)
    return warehouses.get(out.get("type")), out


def query(project: dict[str, Any], sql: str, params: tuple = (), limit: int = 1000,
          portable: bool = False, write: bool = False) -> dict[str, Any]:
    """Run one query on the project's warehouse.

    Set ``portable`` for SQL written in PostgreSQL syntax with %s parameters: it is
    translated to the warehouse's dialect. Otherwise the SQL must already be native.
    """
    conn, adapter, _ = _open(project, write=write)
    try:
        sql, args = adapter.prepare(sql, params, portable)
        cur = conn.cursor()
        cur.execute(sql, args)
        cols = [d[0] for d in cur.description or []]
        if adapter.lowercase_columns:
            cols = [str(c).lower() for c in cols]
        rows = cur.fetchmany(limit) if cols else []
        if write and hasattr(conn, "commit"):
            conn.commit()
        return {"columns": cols, "rows": [dict(zip(cols, r)) for r in rows]}
    finally:
        conn.close()


def test_connection(project: dict[str, Any], target: str | None = None) -> dict[str, Any]:
    """Test a connection. A DuckDB file that does not exist yet is created empty, so a new
    environment's database is ready before its first run."""
    try:
        out0 = resolve(project, target)
        # only a plain DuckDB file path is created; everything else is opened as before
        conn, adapter, out = _open(project, target, create=out0.get("type") == "duckdb")
        try:
            cur = conn.cursor()
            cur.execute(adapter.version_sql)
            version = cur.fetchone()[0]
        finally:
            conn.close()
        return {"ok": True, "type": adapter.type, "version": adapter.describe_version(version, out)}
    except Exception as exc:  # noqa: BLE001 - shown to the user as is
        return {"ok": False, "error": str(exc)}
