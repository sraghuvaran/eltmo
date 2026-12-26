"""Ingestion with dlt (dlthub): extract and load pipelines that live in the dbt project's repo.

A pipeline is a Python file in the project's `ingest/` folder that builds a dlt pipeline, for
example::

    pipeline = dlt.pipeline(pipeline_name="github", dataset_name="raw_github")
    pipeline.run(github_source())

The file leaves out `destination=`: Eltmo runs it with the destination and credentials of
the connection the run uses (the developer's development target, or the staging or production
environment's target in a job), so the same code loads each environment's own database. Source
secrets (API tokens and the like) come from the environment's variables, named the dlt way,
such as SOURCES__GITHUB__ACCESS_TOKEN.

dlt keeps each pipeline's state and schema in a folder per workspace or environment
(data_dir/dlt/...). The schema lists the tables a pipeline loaded, which links the pipeline to
the dbt sources that read them in lineage, and can be turned into dbt sources and staging models.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

from . import artifacts, config, connections, files, runner, store

FOLDER = "ingest"
NAME_OK = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
NODE_PREFIX = "dlt."
TEMPLATES = ("rest_api", "sql_database", "python")


class IngestError(ValueError):
    pass


# ---- discovery --------------------------------------------------------------------------------

def folder(view: dict[str, Any]) -> Path:
    return Path(view["path"]) / FOLDER


def _literal(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def parse(path: Path) -> dict[str, Any] | None:
    """What a pipeline file declares: its pipeline and dataset names (when written as literals),
    a description from the module docstring, and whether it hard-codes a destination."""
    try:
        text = path.read_text()
    except (UnicodeDecodeError, OSError) as exc:
        return {"error": f"Could not parse {path.name}: {exc}"}
    return parse_source(text, path.name)


def parse_source(text: str, filename: str = "pipeline.py") -> dict[str, Any] | None:
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return {"error": f"Could not parse {filename}: {exc}"}
    found = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_pipeline = (isinstance(func, ast.Attribute) and func.attr == "pipeline"
                       and isinstance(func.value, ast.Name) and func.value.id == "dlt") or \
                      (isinstance(func, ast.Name) and func.id == "pipeline")
        if is_pipeline:
            found = {kw.arg: kw.value for kw in node.keywords if kw.arg}
            break
    if found is None:
        return None
    doc = (ast.get_docstring(tree) or "").strip()
    return {
        "secrets": _secret_keys(tree),
        "pipeline_name": _literal(found.get("pipeline_name")),
        "dataset": _literal(found.get("dataset_name")),
        "source": doc.splitlines()[0].rstrip(".") if doc else None,
        "description": doc,
        "hardcoded_destination": "destination" in found,
    }


def _secret_keys(tree: ast.AST) -> list[str]:
    """dlt keys the file reads by literal name: dlt.secrets["sources.x.token"], dlt.secrets.get(...),
    dlt.config[...]. Each is set in the environment as SOURCES__X__TOKEN."""
    found: list[str] = []

    def is_store(node: ast.AST) -> str | None:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "dlt" \
                and node.attr in ("secrets", "config"):
            return node.attr
        return None

    for node in ast.walk(tree):
        key = None
        if isinstance(node, ast.Subscript) and is_store(node.value):
            key = _literal(node.slice)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" \
                and is_store(node.func.value) and node.args:
            key = _literal(node.args[0])
        if key and key not in found:
            found.append(key)
    return found


def env_name(key: str) -> str:
    return key.replace(".", "__").upper()


def settings(view: dict[str, Any], name: str) -> dict[str, Any]:
    """Per-pipeline settings from ingest/pipelines.yml:

        github:
          timeout_minutes: 90     # stop the run after this long
          memory_mb: 4096         # memory limit for the pipeline's process
          requirements: reqs/github.txt   # default: ingest/<name>.requirements.txt, else ingest/requirements.txt
    """
    out: dict[str, Any] = {"timeout_minutes": None, "memory_mb": None, "requirements": None, "error": None}
    root = folder(view)
    cfg: dict[str, Any] = {}
    cfg_file = root / "pipelines.yml"
    if cfg_file.exists():
        try:
            data = yaml.safe_load(cfg_file.read_text()) or {}
            cfg = (data.get(name) or {}) if isinstance(data, dict) else {}
            if not isinstance(cfg, dict):
                cfg = {}
        except (yaml.YAMLError, OSError) as exc:
            out["error"] = f"Could not read ingest/pipelines.yml: {exc}"
    for key in ("timeout_minutes", "memory_mb"):
        if cfg.get(key) not in (None, ""):
            try:
                out[key] = int(cfg[key]) or None  # 0 means no limit
                if out[key] is not None and out[key] < 0:
                    raise ValueError
            except (TypeError, ValueError):
                out["error"] = f"pipelines.yml: {name}.{key} must be a whole number"
    if cfg.get("requirements"):
        path = (root / str(cfg["requirements"])).resolve()
        if root.resolve() in path.parents and path.is_file():
            out["requirements"] = path.relative_to(root.resolve()).as_posix()
        else:
            out["error"] = f"pipelines.yml: requirements file {cfg['requirements']} does not exist in ingest/"
        return out
    for rel in (f"{name}.requirements.txt", "requirements.txt"):
        if (root / rel).is_file():
            out["requirements"] = rel
            break
    return out


def venvs_dir() -> Path:
    return config.data_dir() / "dlt-venvs"


def state_dir(view: dict[str, Any]) -> Path:
    """dlt's working folder for this workspace or environment (DLT_DATA_DIR)."""
    ws = re.sub(r"[^\w.-]", "_", str(view.get("workspace") or "main"))
    return config.data_dir() / "dlt" / str(view["id"]) / ws


def _incremental(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Where each incremental resource will continue from (dlt keeps it in the pipeline state)."""
    out = []
    for source, sdata in (state.get("sources") or {}).items():
        for resource, rdata in ((sdata or {}).get("resources") or {}).items():
            for cursor, inc in ((rdata or {}).get("incremental") or {}).items():
                if isinstance(inc, dict):
                    out.append({"source": source, "resource": resource, "cursor": cursor,
                                "last_value": None if inc.get("last_value") is None else str(inc["last_value"]),
                                "initial_value": None if inc.get("initial_value") is None else str(inc["initial_value"])})
    return out


def loaded_schema(view: dict[str, Any], pipeline_name: str) -> dict[str, Any]:
    """Tables and columns the pipeline loaded last, from dlt's own schema files."""
    pdir = state_dir(view) / "pipelines" / pipeline_name
    out: dict[str, Any] = {"tables": [], "dataset": None, "destination": None, "loaded_at": None,
                           "incremental": []}
    state = pdir / "state.json"
    if state.exists():
        try:
            data = json.loads(state.read_text())
            out["dataset"] = data.get("dataset_name")
            out["destination"] = data.get("destination_type") or data.get("destination")
            out["incremental"] = _incremental(data)
        except (OSError, ValueError):
            pass
        from datetime import datetime, timezone

        out["loaded_at"] = datetime.fromtimestamp(state.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    for file in sorted((pdir / "schemas").glob("*.schema.json")):
        try:
            schema = json.loads(file.read_text())
        except (OSError, ValueError):
            continue
        for name, table in (schema.get("tables") or {}).items():
            if name.startswith("_dlt_"):
                continue
            cols = [{"name": c, "type": spec.get("data_type")} for c, spec in (table.get("columns") or {}).items()]
            if not cols:
                continue  # declared but never loaded
            out["tables"].append({"name": name, "parent": table.get("parent"), "columns": cols,
                                  "description": table.get("description")})
    return out


def _tables_of(schema: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for name, table in (schema.get("tables") or {}).items():
        if name.startswith("_dlt_"):
            continue
        cols = [{"name": c, "type": spec.get("data_type")} for c, spec in (table.get("columns") or {}).items()]
        if cols:  # a table that was declared but never loaded has no columns
            out.append({"name": name, "parent": table.get("parent"), "columns": cols, "description": table.get("description")})
    return out


def loaded_schema_any(view: dict[str, Any], pipeline_name: str) -> dict[str, Any]:
    """`loaded_schema`, or, when this workspace or environment never ran the pipeline itself, what dlt
    recorded in the warehouse: the newest schema versions in `<dataset>._dlt_version` and the last good load
    in `<dataset>._dlt_loads`. The data is there whoever loaded it, so a contract can still be drafted and checked."""
    out = loaded_schema(view, pipeline_name)
    if out["tables"]:
        return out
    try:
        dataset = get(view, pipeline_name).get("dataset")
    except IngestError:
        return out
    if not dataset or not NAME_OK.match(dataset):
        return out
    try:
        res = connections.query(view, f'select schema_name, schema from "{dataset}"._dlt_version order by inserted_at desc',
                                (), limit=200, portable=True)
        seen: set[str] = set()
        for row in res["rows"]:
            name, text = row["schema_name"], row["schema"]
            if name in seen:
                continue
            seen.add(name)
            try:
                out["tables"] += _tables_of(json.loads(text) if isinstance(text, str) else text or {})
            except ValueError:
                continue
        loads = connections.query(view, f'select max(inserted_at) as at from "{dataset}"._dlt_loads where status = 0',
                                  (), limit=1, portable=True)
        at = loads["rows"][0]["at"] if loads["rows"] else None
        if at is not None:
            from datetime import datetime, timezone

            if isinstance(at, str):
                at = datetime.fromisoformat(at)
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            out["loaded_at"] = at.isoformat(timespec="seconds")
        out["dataset"] = dataset
        out["from_warehouse"] = True
    except Exception:  # noqa: BLE001 - never ran anywhere, or the warehouse cannot be read: nothing is known
        return out
    return out


def _env_names(view: dict[str, Any]) -> list[str]:
    try:
        return list(runner.dbt_env(view, None))
    except Exception:  # noqa: BLE001 - a missing connection must not hide the pipelines
        return []


def _last_runs(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for run in store.list_runs(view["id"], 300, workspace=view.get("workspace") or "main"):
        if run["command"].startswith("dlt run "):
            out.setdefault(run["command"][8:].strip(), run)
    return out


def discover(view: dict[str, Any], with_runs: bool = True) -> list[dict[str, Any]]:
    root = folder(view)
    if not root.is_dir():
        return []
    runs = _last_runs(view) if with_runs else {}
    out = []
    for path in sorted(root.glob("*.py")):
        if path.name.startswith("_") or not NAME_OK.match(path.stem):
            continue
        info = parse(path)
        if info is None:
            continue
        name = path.stem
        pipeline_name = (info or {}).get("pipeline_name") or name
        loaded = loaded_schema(view, pipeline_name)
        cfg = settings(view, name)
        env_have = set(_env_names(view)) if with_runs else set()
        out.append({
            "secrets": [{"key": k, "env": env_name(k), "present": env_name(k) in env_have}
                        for k in info.get("secrets", [])] if with_runs else [],
            "settings": cfg, "incremental": loaded["incremental"],
            "name": name, "path": f"{FOLDER}/{path.name}", "pipeline_name": pipeline_name,
            "dataset": info.get("dataset") or loaded["dataset"], "source": info.get("source") or name,
            "description": info.get("description") or "", "error": info.get("error"),
            "hardcoded_destination": info.get("hardcoded_destination", False),
            "tables": loaded["tables"], "loaded_at": loaded["loaded_at"],
            "loaded_destination": loaded["destination"], "last_run": runs.get(name),
        })
    return out


def get(view: dict[str, Any], name: str) -> dict[str, Any]:
    if not NAME_OK.match(name or ""):
        raise IngestError("Pipeline names are lower_snake_case")
    for p in discover(view, with_runs=False):
        if p["name"] == name:
            if p.get("error"):
                raise IngestError(p["error"])
            return p
    env = view.get("environment") or {}
    if str(view.get("workspace")).startswith("env:"):  # a job: it runs merged code, not somebody's workspace
        where = f"the branch {env['branch']}" if env.get("branch") else "the project's main branch"
        raise IngestError(f"There is no dlt pipeline {FOLDER}/{name}.py on {where}, the code {env.get('name') or 'this'} jobs run. "
                          "Merge the pipeline's files there, then run the job again")
    raise IngestError(f"There is no dlt pipeline {FOLDER}/{name}.py in this project")


# ---- destination: the dbt connection, in dlt's terms -----------------------------------------------

def destination_env(view: dict[str, Any], target: str | None = None) -> tuple[dict[str, str], dict[str, Any]]:
    """Environment variables that point dlt at the warehouse of the project's dbt target.

    Returns (env vars, summary for display). Secrets are only ever passed as environment variables.
    """
    out = connections.resolve(view, target or view.get("target"))
    wtype = out.get("type")
    env: dict[str, str] = {}
    summary = {"type": wtype, "target": out.get("_target")}
    if wtype == "duckdb":
        path = str(out.get("path") or "")
        if path.startswith("md:"):
            env["DESTINATION_TYPE"] = "motherduck"
            env["DESTINATION__MOTHERDUCK__CREDENTIALS__DATABASE"] = path[3:].split("?")[0] or "my_db"
            if out.get("motherduck_token"):
                env["DESTINATION__MOTHERDUCK__CREDENTIALS__PASSWORD"] = str(out["motherduck_token"])
            summary["where"] = path
        else:
            if not path or path == ":memory:":
                raise IngestError("dlt needs a DuckDB file to load into; this target is in memory")
            if not Path(path).is_absolute():
                path = str((Path(view["path"]) / path).resolve())
            env["DESTINATION_TYPE"] = "duckdb"
            env["DESTINATION__DUCKDB__CREDENTIALS"] = path
            summary["where"] = path
    elif wtype in ("postgres", "redshift"):
        if wtype == "redshift" and (out.get("method") or "database") == "iam":
            raise IngestError("dlt loads into Redshift with a database user and password; this target signs in "
                              "with IAM. Add a password connection for loading, or set DESTINATION__REDSHIFT__"
                              "CREDENTIALS in the environment's secrets.")
        user = quote(str(out.get("user") or ""), safe="")
        password = quote(str(out.get("password") or out.get("pass") or ""), safe="")
        host = out.get("host") or "localhost"
        port = int(out.get("port") or (5439 if wtype == "redshift" else 5432))
        db = quote(str(out.get("dbname") or out.get("database") or ""), safe="")
        dsn = f"{wtype if wtype == 'redshift' else 'postgresql'}://{user}{':' + password if password else ''}@{host}:{port}/{db}"
        if out.get("sslmode"):
            dsn += f"?sslmode={quote(str(out['sslmode']))}"
        env["DESTINATION_TYPE"] = wtype
        env[f"DESTINATION__{wtype.upper()}__CREDENTIALS"] = dsn
        summary["where"] = f"{host}:{port}/{out.get('dbname') or out.get('database')}"
    elif wtype == "bigquery":
        env["DESTINATION_TYPE"] = "bigquery"
        method = out.get("method") or "oauth"
        if method == "service-account-json":
            info = out.get("keyfile_json")
            if not isinstance(info, dict):
                raise IngestError("keyfile_json must be the service account key as a mapping")
            env["DESTINATION__BIGQUERY__CREDENTIALS"] = json.dumps(info)
        elif method == "service-account":
            key = Path(str(out.get("keyfile") or "")).expanduser()
            if not key.is_absolute():
                key = Path(view["path"]) / key
            try:
                env["DESTINATION__BIGQUERY__CREDENTIALS"] = key.read_text()
            except OSError as exc:
                raise IngestError(f"Could not read the service account key file: {exc}") from exc
        elif method == "oauth":  # application default credentials, like dbt
            env["DESTINATION__BIGQUERY__CREDENTIALS__PROJECT_ID"] = str(out.get("project") or "")
        else:
            raise IngestError(f"BigQuery sign-in {method!r} is not supported for dlt; use oauth or a service account")
        if out.get("location"):
            env["DESTINATION__BIGQUERY__LOCATION"] = str(out["location"])
        summary["where"] = f"project {out.get('project')}"
    elif wtype == "snowflake":
        pre = "DESTINATION__SNOWFLAKE__CREDENTIALS__"
        auth = out.get("authenticator") or "snowflake"
        if auth == "externalbrowser":
            raise IngestError("dlt cannot sign in to Snowflake through a browser on the server; use a password, "
                              "a key pair or an OAuth token for loading")
        env["DESTINATION_TYPE"] = "snowflake"
        env.update({pre + "HOST": str(out.get("account") or ""), pre + "USERNAME": str(out.get("user") or ""),
                    pre + "DATABASE": str(out.get("database") or "")})
        for key, name in (("warehouse", "WAREHOUSE"), ("role", "ROLE")):
            if out.get(key):
                env[pre + name] = str(out[key])
        if auth == "oauth":
            env[pre + "AUTHENTICATOR"] = "oauth"
            env[pre + "TOKEN"] = str(out.get("token") or "")
        elif out.get("private_key_path"):
            key = Path(str(out["private_key_path"])).expanduser()
            if not key.is_absolute():
                key = Path(view["path"]) / key
            try:
                env[pre + "PRIVATE_KEY"] = key.read_text()
            except OSError as exc:
                raise IngestError(f"Could not read the Snowflake private key file: {exc}") from exc
            if out.get("private_key_passphrase"):
                env[pre + "PRIVATE_KEY_PASSPHRASE"] = str(out["private_key_passphrase"])
        else:
            env[pre + "PASSWORD"] = str(out.get("password") or out.get("pass") or "")
        summary["where"] = f"{out.get('account')}/{out.get('database')}"
    elif wtype == "databricks":
        pre = "DESTINATION__DATABRICKS__CREDENTIALS__"
        env["DESTINATION_TYPE"] = "databricks"
        env.update({pre + "SERVER_HOSTNAME": str(out.get("host") or "").replace("https://", "").rstrip("/"),
                    pre + "HTTP_PATH": str(out.get("http_path") or ""), pre + "CATALOG": str(out.get("catalog") or "")})
        if out.get("token"):
            env[pre + "ACCESS_TOKEN"] = str(out["token"])
        else:
            env[pre + "CLIENT_ID"] = str(out.get("client_id") or "")
            env[pre + "CLIENT_SECRET"] = str(out.get("client_secret") or "")
        summary["where"] = f"{out.get('host')} catalog {out.get('catalog')}"
    else:
        raise IngestError(f"dlt pipelines load into PostgreSQL, DuckDB, Redshift, BigQuery, Snowflake or Databricks; "
                          f"target {out.get('_target')!r} is {wtype!r}")
    return env, summary


def python_executable() -> str:
    return config.env("ELTMO_DLT_PYTHON") or sys.executable


def dlt_version() -> str | None:
    if config.env("ELTMO_DLT_PYTHON"):
        return None  # another interpreter: we can't tell without running it
    try:
        from importlib.metadata import version

        return version("dlt")
    except Exception:  # noqa: BLE001
        return None


def overview(view: dict[str, Any]) -> dict[str, Any]:
    try:
        _, dest = destination_env(view)
        dest_error = None
    except (IngestError, connections.ConnectionError_) as exc:
        dest, dest_error = None, str(exc)
    return {"folder": FOLDER, "pipelines": discover(view), "destination": dest, "destination_error": dest_error,
            "dlt_version": dlt_version(), "templates": list(TEMPLATES),
            "read_only": bool(view.get("read_only"))}


# ---- running -----------------------------------------------------------------------------------------

LAUNCHER = Path(__file__).with_name("dlt_launch.py")


def test_state_dir(view: dict[str, Any]) -> Path:
    return config.data_dir() / "dlt-test" / str(view["id"]) / re.sub(r"[^\w.-]", "_", str(view.get("workspace") or "main"))


RESOURCE_OK = re.compile(r"^[A-Za-z_][\w.-]{0,127}$")
REFRESH_MODES = ("drop_resources", "drop_data", "drop_sources")


async def start(view: dict[str, Any], name: str, user: dict[str, Any] | None = None, source: str = "app",
                job_run_id: int | None = None, target: str | None = None, test: bool = False,
                resources: list[str] | None = None, limit: int | None = None, refresh: str | None = None) -> int:
    """Run a pipeline. With test=True it loads into a throwaway DuckDB file instead of the warehouse
    (ELTMO_TEST_MODE=1 is set so the code can load a small sample), and nothing else is touched.

    The IDE can narrow a run: `resources` loads only those resources, `limit` stops each resource
    after that many pages of items, and `refresh` resets the selected resources' tables and incremental
    state first (never in a test, which always starts empty)."""
    pipeline = get(view, name)
    resources = [r.strip() for r in (resources or []) if r and r.strip()]
    if any(not RESOURCE_OK.match(r) for r in resources):
        raise IngestError("Resource names can only use letters, digits, _ . and -")
    if limit is not None and not 0 < int(limit) <= 100_000:
        raise IngestError("The page limit must be between 1 and 100000")
    if refresh and refresh not in REFRESH_MODES:
        raise IngestError(f"Refresh must be one of {', '.join(REFRESH_MODES)}")
    if refresh and test:
        raise IngestError("A test load always starts empty; refresh only applies to a real run")
    cfg = pipeline["settings"]
    if cfg.get("error"):
        raise IngestError(cfg["error"])
    if test:
        tdir = test_state_dir(view)
        db = tdir / f"{name}.duckdb"
        shutil.rmtree(tdir / "pipelines" / pipeline["pipeline_name"], ignore_errors=True)
        db.unlink(missing_ok=True)
        tdir.mkdir(parents=True, exist_ok=True)
        env = {"DESTINATION_TYPE": "duckdb", "DESTINATION__DUCKDB__CREDENTIALS": str(db), "ELTMO_TEST_MODE": "1"}
        dest = {"target": "test (throwaway DuckDB file)"}
        data_dir = tdir
    else:
        env, dest = destination_env(view, target)
        env["ELTMO_TEST_MODE"] = "0"
        data_dir = state_dir(view)
    root = folder(view)
    env.update({
        "DLT_DATA_DIR": str(data_dir),
        "RUNTIME__DLTHUB_TELEMETRY": "false",
        "PYTHONUNBUFFERED": "1",
        # pipelines can import shared modules: `import _common` or `from ingest import common`
        "PYTHONPATH": os.pathsep.join(p for p in (str(root), str(Path(view["path"])), os.environ.get("PYTHONPATH")) if p),
        "ELTMO_PIPELINE": name,
        "ELTMO_TARGET": str(dest.get("target") or ""),
        "ELTMO_DLT_VENVS": str(venvs_dir()),
    })
    if resources:
        env["ELTMO_RESOURCES"] = ",".join(resources)
    if limit:
        env["ELTMO_ROW_LIMIT"] = str(int(limit))
    if refresh:
        env["ELTMO_REFRESH"] = refresh
    central = (view.get("_env_packages") or "").strip()
    if central:
        env["ELTMO_ENV_PACKAGES"] = central
    if cfg.get("timeout_minutes"):
        env["ELTMO_RUN_TIMEOUT_MIN"] = str(cfg["timeout_minutes"])
    env = config.under_all_names(env)  # pipelines, and runners that are a version behind, may read an older name
    data_dir.mkdir(parents=True, exist_ok=True)
    cmd = ["python", "-u", str(LAUNCHER), "--venvs", str(venvs_dir())]
    if central:
        cmd += ["--packages-env", "ELTMO_ENV_PACKAGES"]
    if cfg.get("requirements"):
        cmd += ["--requirements", str(root / cfg["requirements"])]
    if cfg.get("memory_mb"):
        cmd += ["--memory-mb", str(cfg["memory_mb"])]
    cmd.append(str(root / f"{name}.py"))
    return await runner.start_process(
        view, f"dlt {'test' if test else 'run'} {name}", cmd, kind="dlt", cwd=str(root),
        extra_env=env, user=user, source=source, job_run_id=job_run_id)


async def install_requirements(view: dict[str, Any], name: str, user: dict[str, Any] | None = None) -> int:
    """Build the pipeline's own Python environment now (its requirements plus the environment's central
    packages), so the first run does not wait for pip and install errors show up on their own."""
    pipeline = get(view, name)
    cfg = pipeline["settings"]
    if cfg.get("error"):
        raise IngestError(cfg["error"])
    central = (view.get("_env_packages") or "").strip()
    if not cfg.get("requirements") and not central:
        raise IngestError("This pipeline has no requirements file yet; add one in the Requirements tab first")
    root = folder(view)
    venvs_dir().mkdir(parents=True, exist_ok=True)
    env = {"PYTHONUNBUFFERED": "1"}
    cmd = ["python", "-u", str(LAUNCHER), "--venvs", str(venvs_dir()), "--install-only"]
    if central:
        env["ELTMO_ENV_PACKAGES"] = central
        cmd += ["--packages-env", "ELTMO_ENV_PACKAGES"]
    if cfg.get("requirements"):
        cmd += ["--requirements", str(root / cfg["requirements"])]
    return await runner.start_process(view, f"dlt install {name}", cmd, kind="dlt", cwd=str(root),
                                      extra_env=env, user=user, source="app")


async def install_packages(view: dict[str, Any], user: dict[str, Any] | None = None) -> int:
    """Install the environment's central packages now, on the runner pool its runs use, so the
    first pipeline run does not wait for pip."""
    if not (view.get("_env_packages") or "").strip():
        raise IngestError("This environment has no central packages to install")
    venvs_dir().mkdir(parents=True, exist_ok=True)
    env = {"ELTMO_ENV_PACKAGES": view["_env_packages"].strip(), "PYTHONUNBUFFERED": "1"}
    name = (view.get("environment") or {}).get("name") or "development"
    cmd = ["python", "-u", str(LAUNCHER), "--venvs", str(venvs_dir()), "--packages-env", "ELTMO_ENV_PACKAGES",
           "--install-only"]
    return await runner.start_process(view, f"dlt packages {name}", cmd, kind="dlt", cwd=view["path"],
                                      extra_env=env, user=user, source="app")


# ---- lineage -----------------------------------------------------------------------------------------

def graph_extras(view: dict[str, Any], manifest: dict[str, Any] | None) -> tuple[dict[str, dict], list[dict]]:
    """Pipeline nodes, and nodes for loaded tables no dbt source reads yet, with their edges:
    pipeline -> dbt source (or raw table)."""
    pipelines = discover(view, with_runs=True)
    if not pipelines:
        return {}, []
    sources = [(uid, n) for uid, n in artifacts.all_nodes(manifest or {}).items() if n.get("resource_type") == "source"]
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    for p in pipelines:
        uid = NODE_PREFIX + p["name"]
        last = p.get("last_run")
        nodes[uid] = {
            "unique_id": uid, "name": p["name"], "label": p["source"], "resource_type": "dlt_pipeline",
            "description": p["description"] or f"dlt pipeline {p['path']}", "schema": p["dataset"],
            "path": p["path"], "materialized": f"dlt → {p['dataset'] or '?'}", "tags": [], "column_count": 0,
            "relation_name": None, "source_name": None,
            "last_run": {"status": last["status"], "run_id": last["id"]} if last else None,
        }
        dataset = (p["dataset"] or "").lower()
        if not dataset:
            continue
        tables = {t["name"].lower() for t in p["tables"]}
        declared = set()
        for suid, s in sources:
            if (s.get("schema") or "").lower() != dataset:
                continue
            ident = (s.get("identifier") or s.get("name") or "").lower()
            if tables and ident not in tables:
                continue
            declared.add(ident)
            edges.append({"source": uid, "target": suid})
        for t in p["tables"]:
            if t["name"].lower() in declared or t.get("parent"):
                continue
            tuid = f"{uid}.{t['name']}"
            nodes[tuid] = {
                "unique_id": tuid, "name": t["name"], "resource_type": "raw_table", "schema": p["dataset"],
                "description": "Loaded by dlt; no dbt source reads it yet.", "path": p["path"],
                "materialized": f"{p['dataset']} · not a dbt source", "tags": [], "relation_name": None,
                "column_count": len(t["columns"]), "source_name": None,
            }
            edges.append({"source": uid, "target": tuid})
    return nodes, edges


def column_tables(view: dict[str, Any], manifest: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Loaded tables with their columns, and the dbt source (if any) that reads each one, for
    column-level lineage: dlt column -> dbt source column -> model columns."""
    out = []
    nodes = artifacts.all_nodes(manifest or {})
    sources = [(uid, n) for uid, n in nodes.items() if n.get("resource_type") == "source"]
    for p in discover(view, with_runs=False):
        dataset = (p["dataset"] or "").lower()
        for t in p["tables"]:
            if t.get("parent"):
                continue
            uid = f"{NODE_PREFIX}{p['name']}.{t['name']}"
            src = next((suid for suid, n in sources if dataset and (n.get("schema") or "").lower() == dataset
                        and (n.get("identifier") or n.get("name") or "").lower() == t["name"].lower()), None)
            out.append({
                "uid": uid, "source_uid": src, "columns": [c["name"].lower() for c in t["columns"]],
                "types": {c["name"].lower(): c.get("type") for c in t["columns"]},
                "node": {"unique_id": uid, "name": t["name"], "resource_type": "raw_table", "schema": p["dataset"],
                         "description": f"Loaded by dlt pipeline {p['name']}", "path": p["path"],
                         "materialized": f"{p['dataset']} · dlt", "tags": [], "relation_name": None,
                         "column_count": len(t["columns"]), "source_name": p["name"], "database": None},
            })
    return out


def column_stamp(view: dict[str, Any]) -> tuple:
    """Changes when a pipeline loads a different set of columns (to refresh cached column lineage)."""
    return tuple((p["name"], tuple((t["name"], len(t["columns"])) for t in p["tables"]))
                 for p in discover(view, with_runs=False))


# ---- scaffolding --------------------------------------------------------------------------------------

def _template(template: str, name: str, dataset: str, description: str, base_url: str) -> str:
    title = description or {"rest_api": "A REST API", "sql_database": "A SQL database",
                            "python": "Custom Python source"}[template]
    head = f'''"""{title}.

dlt pipeline run by Eltmo. It loads into the {dataset} schema of the warehouse of the
environment it runs in: Eltmo sets the destination and its credentials, so the
pipeline names no destination. Put secrets in the environment's variables, named the dlt way (see below).
Run it from the Ingestion page, the IDE, or as a step of a job before dbt builds.
"""
import dlt
'''
    if template == "rest_api":
        return head + f'''from dlt.sources.rest_api import rest_api_source

# Docs: https://dlthub.com/docs/dlt-ecosystem/verified-sources/rest_api
# For an API that needs a token, add the secret SOURCES__{name.upper()}__TOKEN to the environment,
# then add to the client:  "auth": {{"type": "bearer", "token": dlt.secrets["sources.{name}.token"]}}
source = rest_api_source({{
    "client": {{
        "base_url": "{base_url or 'https://pokeapi.co/api/v2/'}",
    }},
    "resource_defaults": {{
        "write_disposition": "replace",
        "endpoint": {{"params": {{"limit": 100}}}},
    }},
    "resources": [
        "pokemon",
        "berry",
    ],
}})

if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="{name}", dataset_name="{dataset}", progress="log")
    print(pipeline.run(source))
'''
    if template == "sql_database":
        return head + f'''from dlt.sources.sql_database import sql_database

# Docs: https://dlthub.com/docs/dlt-ecosystem/verified-sources/sql_database
# Add the secret SOURCES__{name.upper()}__CREDENTIALS to the environment, for example
# postgresql://user:password@host:5432/app_db (needs SQLAlchemy and the database's driver).
source = sql_database(
    credentials=dlt.secrets["sources.{name}.credentials"],
    table_names=["customers", "orders"],  # leave out to load every table
)

if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="{name}", dataset_name="{dataset}", progress="log")
    print(pipeline.run(source, write_disposition="replace"))
'''
    return head + f'''

@dlt.resource(name="events", primary_key="id", write_disposition="merge")
def events(updated_at=dlt.sources.incremental("updated_at", initial_value="2024-01-01T00:00:00Z")):
    """Yield rows (dicts) or pages of rows. dlt infers the table's columns and types."""
    # Replace with calls to your system, e.g. requests.get(...).json(), reading only rows
    # changed since updated_at.last_value.
    yield [
        {{"id": 1, "name": "signup", "updated_at": "2024-01-02T10:00:00Z"}},
        {{"id": 2, "name": "purchase", "updated_at": "2024-01-03T12:30:00Z"}},
    ]


if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="{name}", dataset_name="{dataset}", progress="log")
    print(pipeline.run(events()))
'''


def create(view: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    name = (spec.get("name") or "").strip()
    if not NAME_OK.match(name):
        raise IngestError("Name the pipeline in lower_snake_case, e.g. github_issues")
    template = spec.get("template") or "rest_api"
    if template not in TEMPLATES:
        raise IngestError(f"Template must be one of {', '.join(TEMPLATES)}")
    dataset = (spec.get("dataset") or f"raw_{name}").strip()
    if not NAME_OK.match(dataset):
        raise IngestError("The dataset (schema) name is lower_snake_case, e.g. raw_github")
    base_url = (spec.get("base_url") or "").strip()
    if base_url and not re.match(r"^https?://[^\s\"']+$", base_url):
        raise IngestError("The base URL must start with https:// (or http://)")
    description = re.sub(r'["\\\n]', " ", (spec.get("description") or "").strip())[:200]
    rel = f"{FOLDER}/{name}.py"
    if files.safe_path(view, rel).exists():
        raise IngestError(f"{rel} already exists")
    files.write(view, rel, _template(template, name, dataset, description, base_url))
    gitignore = files.safe_path(view, f"{FOLDER}/.gitignore")
    if not gitignore.exists():
        gitignore.write_text("# local dlt secrets: in Eltmo, use the environment's variables instead\n"
                             ".dlt/secrets.toml\n")
    _starter_files(view, name)
    return {"path": rel, "name": name}


_README = """# ingest/

dlt pipelines that load raw data into the warehouse before dbt runs. dbt ignores this folder
(it only reads the paths in dbt_project.yml), so it does not change how the dbt project builds.

- One pipeline per `<name>.py`. Do not name a destination: Eltmo points the pipeline at the
  warehouse of the dbt target the run uses, so the same code loads into dev, stage and prod.
- `pipelines.yml`: timeouts, memory limits and requirements per pipeline.
- `requirements.txt` (or `<name>.requirements.txt`): Python packages a pipeline needs.
- `lib/`: shared helpers you can import from any pipeline.
- Keep secrets out of git: set them as the environment's variables in Eltmo.
- Declare the tables a pipeline loads as dbt sources (Ingestion > Generate dbt sources) to get lineage
  from the pipeline through the source to your models.
"""

_PIPELINES_YML = """# Per-pipeline limits. Uncomment and edit.
# <pipeline_name>:
#   timeout_minutes: 90
#   memory_mb: 4096
#   requirements: reqs/<pipeline_name>.txt
"""


def _starter_files(view: dict[str, Any], name: str) -> None:
    """The first pipeline also leaves a README and a commented pipelines.yml, so the folder explains itself."""
    for rel, text in ((f"{FOLDER}/README.md", _README), (f"{FOLDER}/pipelines.yml", _PIPELINES_YML.replace("<pipeline_name>", name))):
        target = files.safe_path(view, rel)
        if not target.exists():
            files.write(view, rel, text)


def delete(view: dict[str, Any], name: str) -> dict[str, str]:
    """Remove a pipeline's file. Tables it already loaded stay in the warehouse."""
    p = get(view, name)
    files.delete(view, p["path"])
    return {"path": p["path"], "name": name}


def generate_dbt(view: dict[str, Any], name: str, staging: bool = True) -> dict[str, Any]:
    """Write dbt sources (and, optionally, staging models) for the tables a pipeline loaded."""
    p = get(view, name)
    loaded = loaded_schema(view, p["pipeline_name"])
    tables = [t for t in loaded["tables"] if not t.get("parent")]
    if not tables:
        raise IngestError("Run the pipeline first: its tables are known once it has loaded data")
    dataset = p["dataset"] or loaded["dataset"]
    model_paths = artifacts.project_file(view["path"]).get("model-paths", ["models"])
    base = f"{model_paths[0]}/staging/{name}"
    written, skipped = [], []
    # a dbt source that already reads this schema is reused, not declared twice
    existing = sorted({n.get("source_name") for n in artifacts.all_nodes(artifacts.manifest(view) or {}).values()
                       if n.get("resource_type") == "source" and (n.get("schema") or "").lower() == (dataset or "").lower()})
    source_name = existing[0] if existing else name
    src_rel = f"{base}/_{name}__sources.yml"
    src = {"version": 2, "sources": [{
        "name": name, "description": p["description"].splitlines()[0] if p["description"] else f"Loaded by dlt ({p['path']}).",
        "schema": dataset, "loader": "dlt", "meta": {"dlt_pipeline": p["path"]},
        "tables": [{"name": t["name"], **({"description": t["description"]} if t.get("description") else {}),
                    "columns": [{"name": c["name"], **({"data_type": c["type"]} if c.get("type") else {})}
                                for c in t["columns"]]} for t in tables],
    }]}
    if existing:
        skipped.append(f"source {source_name} (already declared)")
    elif files.safe_path(view, src_rel).exists():
        skipped.append(src_rel)
    else:
        files.write(view, src_rel, yaml.safe_dump(src, sort_keys=False))
        written.append(src_rel)
    if staging:
        for t in tables:
            rel = f"{base}/stg_{name}__{t['name']}.sql"
            if files.safe_path(view, rel).exists():
                skipped.append(rel)
                continue
            cols = [c["name"] for c in t["columns"] if not c["name"].startswith("_dlt_") or c["name"] == "_dlt_load_id"]
            body = ",\n".join(f"        {c}" for c in cols)
            files.write(view, rel, f"with source as (\n    select * from {{{{ source('{source_name}', '{t['name']}') }}}}\n)\n\n"
                                   f"select\n{body}\nfrom source\n")
            written.append(rel)
    return {"written": written, "skipped": skipped, "source": source_name}
