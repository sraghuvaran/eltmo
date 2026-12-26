"""The IDE for Python files: dlt pipelines first, any other Python file too.

What the editor needs when a `.py` file is open, none of which involves dbt:

* ``analyze``: syntax errors and style problems (Ruff), Eltmo's own pipeline checks, the
  resources a pipeline declares, the secrets and config it reads (and whether this environment
  has them) and where its incremental state stands.
* ``format_source``: Ruff format plus import sorting.
* ``members``: names to complete after ``import x`` or ``dlt.``, read from the Python that will
  run the pipeline (its own environment when it has requirements).
* ``requirements``: the pipeline's requirements file, checked, and whether its environment is built.
* ``preview``: the rows and schema of the last test load, from the throwaway DuckDB file.
* ``runs``: this pipeline's recent runs.
"""
from __future__ import annotations

import ast
import functools
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import dlt_launch, files, ingest, store
from .pkgmap import PIP_NAMES, pip_name

MAX_SOURCE = 400_000
RUFF_TIMEOUT = 30
MEMBERS_TIMEOUT = 25
PIPELINE_PATH = re.compile(r"^ingest/([a-z_][a-z0-9_]*)\.py$")
MEMBER_OK = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$")
DOCS_RUFF = "https://docs.astral.sh/ruff/rules/"
# errors in the strict sense: the code cannot run, or names something that does not exist
ERROR_PREFIXES = ("E9", "F63", "F7", "F82", "F5", "DK1")


class PyError(ValueError):
    pass


# ---- Ruff -------------------------------------------------------------------------------------------

@functools.lru_cache(maxsize=1)
def _ruff_cmd() -> list[str] | None:
    for cmd in ([sys.executable, "-m", "ruff"], [shutil.which("ruff") or "ruff"]):
        try:
            out = subprocess.run([*cmd, "--version"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode == 0 and out.stdout.strip():
            return cmd
    return None


def ruff_version() -> str | None:
    cmd = _ruff_cmd()
    if not cmd:
        return None
    try:
        return subprocess.run([*cmd, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def own_ruff_config(view: dict[str, Any]) -> bool:
    """True when the project configures Ruff itself (then Ruff reads that and Eltmo adds nothing)."""
    root = Path(view["path"])
    for folder in (root, root / ingest.FOLDER):
        for name in ("ruff.toml", ".ruff.toml"):
            if (folder / name).is_file():
                return True
        pyproject = folder / "pyproject.toml"
        if pyproject.is_file():
            try:
                if "[tool.ruff" in pyproject.read_text():
                    return True
            except OSError:
                pass
    return False


def _ruff(view: dict[str, Any], args: list[str], path: str, source: str) -> subprocess.CompletedProcess:
    cmd = _ruff_cmd()
    if not cmd:
        raise PyError("Ruff is not installed on the server. Install it with: pip install ruff")
    defaults = [] if own_ruff_config(view) else ["--isolated", "--line-length", "120"]
    target = str(files.safe_path(view, path))
    try:
        return subprocess.run([*cmd, *args, *defaults, "--stdin-filename", target, "-"], input=source,
                              capture_output=True, text=True, timeout=RUFF_TIMEOUT, cwd=view["path"])
    except subprocess.TimeoutExpired as exc:
        raise PyError("Ruff took too long") from exc
    except OSError as exc:
        raise PyError(f"Could not start Ruff: {exc}") from exc


RUFF_HELP: dict[str, tuple[str, str]] = {
    "F401": ("An import is never used.", "Remove it, or use it. A name re-exported on purpose can be listed in __all__."),
    "F403": ("`from x import *` hides where names come from.", "Import the names you use."),
    "F811": ("A name is defined twice and the first definition is never used.", "Remove or rename one of them."),
    "F821": ("A name is used that was never defined, so this line fails when it runs.", "Define it, import it, or fix the spelling."),
    "F841": ("A variable is assigned and never used.", "Remove it, or use it (use `_` to ignore a value on purpose)."),
    "E402": ("An import is not at the top of the file.", "Move it above the code. Imports inside a function are fine."),
    "E711": ("Comparing to None with == or !=.", "Write `is None` or `is not None`."),
    "E712": ("Comparing to True or False with == or !=.", "Write `if x:` or `if not x:`."),
    "E722": ("A bare `except:` also catches Ctrl+C and exit.", "Catch `Exception`, or the error you expect."),
    "E741": ("A variable named l, O or I is easy to misread.", "Pick a clearer name."),
    "I001": ("The imports are not sorted and grouped.", "Run Format: it sorts them (standard library, third party, local)."),
    "W291": ("A line ends with spaces.", "Run Format to remove them."),
    "W293": ("A blank line contains spaces.", "Run Format to remove them."),
}


def _ruff_violations(view: dict[str, Any], path: str, source: str) -> list[dict[str, Any]]:
    rules = [] if own_ruff_config(view) else ["--select", "E4,E7,E9,F,W,I"]  # Ruff's defaults, plus whitespace and import order
    out = _ruff(view, ["check", "--output-format", "json", "--no-fix", "--quiet", *rules], path, source)
    try:
        items = json.loads(out.stdout or "[]")
    except ValueError as exc:
        raise PyError(f"Ruff failed: {(out.stderr or out.stdout).strip()[:300]}") from exc
    found = []
    for it in items:
        code = it.get("code") or "ruff"
        help_ = RUFF_HELP.get(code)
        loc, end = it.get("location") or {}, it.get("end_location") or {}
        fixable = bool(it.get("fix")) and code.startswith(("I", "W"))  # what Format fixes: import order and whitespace
        found.append({
            "line": loc.get("row", 1), "col": loc.get("column", 1),
            "end_line": end.get("row"), "end_col": end.get("column"),
            "code": code, "name": None, "message": it.get("message", ""),
            "warning": not code.startswith(ERROR_PREFIXES), "fixable": fixable,
            "explain": help_[0] if help_ else it.get("message", ""),
            "hint": help_[1] if help_ else ("Format fixes this automatically." if fixable else "See the rule's page for how to fix it."),
            "docs": it.get("url") or (DOCS_RUFF + code.lower() if re.match(r"^[A-Z]+\d+$", code) else None),
        })
    return found


def format_source(view: dict[str, Any], path: str, source: str) -> dict[str, Any]:
    """Ruff's formatter, after sorting the imports. Returns the new text and whether it changed."""
    _check_path(view, path)
    _check_size(source)
    try:
        ast.parse(source)
    except SyntaxError as exc:
        raise PyError(f"Fix the syntax error on line {exc.lineno} first: {exc.msg}") from exc
    sorted_ = _ruff(view, ["check", "--select", "I", "--fix", "--quiet", "--exit-zero"], path, source)
    text = sorted_.stdout if sorted_.returncode == 0 and sorted_.stdout else source
    formatted = _ruff(view, ["format", "--quiet"], path, text)
    if formatted.returncode != 0:
        raise PyError(f"Ruff could not format this file: {(formatted.stderr or '').strip()[:300]}")
    return {"content": formatted.stdout, "changed": formatted.stdout != source}


# ---- reading a pipeline file ------------------------------------------------------------------------

def _is(node: ast.AST, *chain: str) -> bool:
    """True for a dotted name such as dlt.sources.incremental, however it is imported (last parts match)."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    parts.reverse()
    return len(parts) >= len(chain) and tuple(parts[-len(chain):]) == chain


def _lit(node: ast.AST | None) -> Any:
    try:
        return ast.literal_eval(node) if node is not None else None
    except (ValueError, TypeError, SyntaxError):
        return None


def _decorator(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, ast.Call | None] | None:
    for dec in fn.decorator_list:
        call = dec if isinstance(dec, ast.Call) else None
        target = dec.func if call else dec
        for kind in ("resource", "transformer", "source"):
            if _is(target, kind) or _is(target, "dlt", kind):
                return kind, call
    return None


def resources_of(tree: ast.AST) -> list[dict[str, Any]]:
    """What the file can load: @dlt.resource / @dlt.transformer functions, @dlt.source functions,
    the resources named in a REST API config and the tables an sql_database source reads."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(item: dict[str, Any]) -> None:
        key = (item["kind"], item["name"])
        if key not in seen:
            seen.add(key)
            out.append(item)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            dec = _decorator(node)
            if not dec:
                continue
            kind, call = dec
            kw = {k.arg: k.value for k in call.keywords if k.arg} if call else {}
            name = _lit(kw.get("name")) or (_lit(call.args[0]) if call and call.args and kind != "source" else None) or node.name
            cursor = None
            for default in [*node.args.defaults, *node.args.kw_defaults]:
                if isinstance(default, ast.Call) and _is(default.func, "incremental") and default.args:
                    cursor = _lit(default.args[0])
            add({"name": str(name), "kind": kind, "function": node.name, "line": node.lineno,
                 "write_disposition": _lit(kw.get("write_disposition")), "primary_key": _lit(kw.get("primary_key")),
                 "incremental": cursor if isinstance(cursor, str) else None})
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if _lit(key) == "resources" and isinstance(value, ast.List):
                    for el in value.elts:
                        name = _lit(el) if isinstance(el, ast.Constant) else None
                        if isinstance(el, ast.Dict):
                            for k2, v2 in zip(el.keys, el.values):
                                if _lit(k2) == "name":
                                    name = _lit(v2)
                        if isinstance(name, str):
                            add({"name": name, "kind": "rest_api", "function": None, "line": el.lineno,
                                 "write_disposition": None, "primary_key": None, "incremental": None})
        elif isinstance(node, ast.Call) and _is(node.func, "sql_database"):
            for kw in node.keywords:
                if kw.arg == "table_names" and isinstance(kw.value, ast.List):
                    for el in kw.value.elts:
                        if isinstance(_lit(el), str):
                            add({"name": _lit(el), "kind": "table", "function": None, "line": el.lineno,
                                 "write_disposition": None, "primary_key": None, "incremental": None})
    out.sort(key=lambda r: r["line"])
    return out


def keys_of(tree: ast.AST, stem: str) -> list[dict[str, Any]]:
    """Secrets and config the file reads: dlt.secrets["a.b"], dlt.config.get("a.b") and function
    arguments that default to dlt.secrets.value / dlt.config.value (dlt injects those)."""
    found: dict[str, dict[str, Any]] = {}

    def store_of(node: ast.AST) -> str | None:
        if isinstance(node, ast.Attribute) and node.attr in ("secrets", "config") and _is(node, "dlt", node.attr):
            return node.attr
        return None

    def add(key: str, kind: str, line: int, alts: list[str] | None = None, via: str | None = None) -> None:
        if key not in found:
            found[key] = {"key": key, "env": ingest.env_name(key), "kind": "secret" if kind == "secrets" else "config",
                          "line": line, "alts": [ingest.env_name(a) for a in (alts or [])], "via": via}

    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and store_of(node.value) and isinstance(_lit(node.slice), str):
            add(_lit(node.slice), store_of(node.value) or "config", node.lineno)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" \
                and store_of(node.func.value) and node.args and isinstance(_lit(node.args[0]), str):
            add(_lit(node.args[0]), store_of(node.func.value) or "config", node.lineno)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _decorator(node):
            args = [*node.args.posonlyargs, *node.args.args]
            defaults = [None] * (len(args) - len(node.args.defaults)) + list(node.args.defaults)
            pairs = list(zip(args, defaults)) + list(zip(node.args.kwonlyargs, node.args.kw_defaults))
            for arg, default in pairs:
                if isinstance(default, ast.Attribute) and default.attr == "value" and store_of(default.value):
                    add(f"sources.{stem}.{arg.arg}", store_of(default.value) or "config", arg.lineno,
                        alts=[f"sources.{stem}.{node.name}.{arg.arg}", f"sources.{arg.arg}", arg.arg], via=node.name)
    return list(found.values())


def _toml_keys(path: Path) -> set[str]:
    """Dotted keys present in a dlt secrets.toml / config.toml (values are never read out)."""
    try:
        text = path.read_text()
        try:
            import tomllib
            data = tomllib.loads(text)
        except ImportError:
            import tomlkit
            data = tomlkit.parse(text).unwrap()
    except Exception:  # noqa: BLE001 - a broken toml file just means "not set there"
        return set()
    out: set[str] = set()

    def walk(prefix: str, node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(f"{prefix}.{k}" if prefix else str(k), v)
        elif prefix:
            out.add(prefix)

    walk("", data)
    return out


def key_status(view: dict[str, Any], keys: list[dict[str, Any]]) -> list[dict[str, Any]]:
    env_have = set(ingest._env_names(view))
    root = ingest.folder(view)
    tomls = {".dlt/secrets.toml": _toml_keys(root / ".dlt" / "secrets.toml"),
             ".dlt/config.toml": _toml_keys(root / ".dlt" / "config.toml")}
    out = []
    for k in keys:
        where = []
        if k["env"] in env_have or any(a in env_have for a in k["alts"]):
            where.append("environment variable")
        for name, present in tomls.items():
            cand = [k["key"], *[a.replace("__", ".").lower() for a in k["alts"]]]
            if any(c in present for c in cand):
                where.append(name)
        out.append({**k, "present": bool(where), "where": where})
    return out


# ---- analysis -----------------------------------------------------------------------------------------

def _check_path(view: dict[str, Any], path: str) -> str:
    path = (path or "").strip().lstrip("/")
    if not path.endswith(".py"):
        raise PyError("Only Python files can be checked here")
    files.safe_path(view, path)
    return path


def _check_size(source: str) -> None:
    if len(source) > MAX_SOURCE:
        raise PyError("That file is too large to check from the editor")


def _dk(line: int, code: str, message: str, hint: str, warning: bool = True, col: int = 1) -> dict[str, Any]:
    return {"line": line, "col": col, "end_line": None, "end_col": None, "code": code, "name": None, "message": message,
            "warning": warning, "fixable": False, "explain": message, "hint": hint, "docs": None}


def _call_line(tree: ast.AST, attr: str) -> int | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == attr:
            return node.lineno
    return None


def _local_modules(view: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for folder in (ingest.folder(view), Path(view["path"])):
        if folder.is_dir():
            out |= {p.stem for p in folder.glob("*.py")} | {p.name for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".")}
    return out


def missing_imports(view: dict[str, Any], name: str | None, tree: ast.AST, requirements: str) -> list[dict[str, Any]]:
    """Imports that nothing provides: not the standard library, not installed for this pipeline, not a file
    next to it, and not named in its requirements. Without this the first sign is ModuleNotFoundError mid-run."""
    roots: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                roots.setdefault(a.name.split(".")[0], node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            roots.setdefault(node.module.split(".")[0], node.lineno)
    implied = implied_imports(tree, name)
    for root, (line, _pip, _why) in implied.items():
        roots.setdefault(root, line)
    if not roots:
        return []
    have = {m["name"] for m in members(view, name, "")}
    if not have:
        return []  # could not ask the interpreter: say nothing rather than guess
    local = _local_modules(view)
    listed = set()
    for line in requirements.splitlines():
        m = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        if m and not line.lstrip().startswith("#"):
            listed.add(re.sub(r"[-_.]+", "_", m.group(1)).lower())
    out = []
    for root, line in roots.items():
        if root in have or root in local or re.sub(r"[-_.]+", "_", root).lower() in listed \
                or re.sub(r"[-_.]+", "_", re.split(r"[<>=!~\[ ;]", PIP_NAMES.get(root, root))[0]).lower() in listed:
            continue
        if root in implied:
            package, why = implied[root][1], implied[root][2]
            v = _dk(line, "DK108", f"{root} is not installed, and {why}",
                    f"Add {package} to the pipeline's requirements and press Install deps. Eltmo adds it for you with one click.")
        else:
            package = PIP_NAMES.get(root, root)
            v = _dk(line, "DK107", f"{root} is imported but not installed for this pipeline",
                    f"Add {package} to the pipeline's requirements (Requirements tab) and press Install deps, or the run stops with ModuleNotFoundError.")
        v["package"] = package
        out.append(v)
    return out


def implied_imports(tree: ast.AST, name: str | None) -> dict[str, tuple[int, str, str]]:
    """Packages that dlt imports on the script's behalf, so the script never names them. dlt's sql_database
    source needs SQLAlchemy and a database driver; without them the run dies inside dlt with a bare
    ModuleNotFoundError. Returns {module: (line, pip requirement, why)}."""
    out: dict[str, tuple[int, str, str]] = {}
    line = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = {a.name for a in node.names}
            if node.module.startswith("dlt.sources.sql_database") or (
                    node.module == "dlt.sources" and names & {"sql_database", "sql_table"}):
                line = line or node.lineno
        elif isinstance(node, ast.Import) and any(a.name.startswith("dlt.sources.sql_database") for a in node.names):
            line = line or node.lineno
    if not line:
        return out
    out["sqlalchemy"] = (line, "sqlalchemy>=2.0", "dlt's sql_database source needs it")
    text = " ".join(n.value.lower() for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    text += " " + (name or "").lower()
    for hints, module, pip in ((("postgres", "psql", "pg_"), "psycopg2", "psycopg2-binary"),
                               (("mysql", "mariadb"), "pymysql", "pymysql"),
                               (("mssql", "sqlserver"), "pymssql", "pymssql"),
                               (("oracle",), "oracledb", "oracledb")):
        if any(h in text for h in hints):
            out[module] = (line, pip, "the sql_database source needs this database driver")
    return out


def add_requirement(view: dict[str, Any], name: str, package: str | None = None, module: str | None = None) -> dict[str, Any]:
    """Append a package to the pipeline's requirements file (created if missing). Takes a pip requirement,
    or a module name from a ModuleNotFoundError, which is mapped to the package that provides it."""
    from packaging.requirements import InvalidRequirement, Requirement

    if not ingest.NAME_OK.match(name):
        raise PyError("That is not a pipeline name")
    spec = (package or "").strip()
    if not spec:
        root = (module or "").strip().split(".")[0]
        if not MEMBER_OK.match(root or "!"):
            raise PyError("Say which package or module to add")
        spec = pip_name(root)
    try:
        req = Requirement(spec)
    except InvalidRequirement as exc:
        raise PyError(f"{spec!r} is not a valid package requirement") from exc
    if req.url:
        raise PyError("Add packages by name and version, not by URL")
    info = requirements_info(view, name)
    key = re.sub(r"[-_.]+", "-", req.name).lower()
    for line in info["content"].splitlines():
        m = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        if m and not line.lstrip().startswith("#") and re.sub(r"[-_.]+", "-", m.group(1)).lower() == key:
            return {"path": info["path"], "added": False, "package": spec}
    text = info["content"]
    if text and not text.endswith("\n"):
        text += "\n"
    files.write(view, info["path"], text + spec + "\n")
    return {"path": info["path"], "added": True, "package": spec}


def pipeline_checks(tree: ast.AST, info: dict[str, Any] | None, keys: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mistakes that only matter to a pipeline Eltmo runs."""
    out: list[dict[str, Any]] = []
    if info is None:
        out.append(_dk(1, "DK101", "This file builds no dlt pipeline, so Eltmo does not list it as one",
                       "Call dlt.pipeline(pipeline_name=..., dataset_name=...) and pipeline.run(...). "
                       "A file that only holds helpers should start with an underscore: ingest/_common.py."))
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (_is(node.func, "dlt", "pipeline") or _is(node.func, "pipeline")):
            kws = {k.arg for k in node.keywords if k.arg}
            if "destination" in kws:
                out.append(_dk(node.lineno, "DK102", "destination= is set in code, so every environment loads into the same place",
                               "Remove it. Eltmo sets the destination from the connection the run uses (dev, staging or production)."))
            if "dataset_name" not in kws:
                out.append(_dk(node.lineno, "DK103", "No dataset_name: dlt will name the schema after the pipeline",
                               'Add dataset_name="raw_..." so the schema name is clear and the same in every environment.'))
            if "pipeline_name" not in kws and not node.args:
                out.append(_dk(node.lineno, "DK104", "No pipeline_name: dlt will use the script's name",
                               'Add pipeline_name="..." so its state does not change if the file is renamed.'))
            break
    if _call_line(tree, "run") is None:
        out.append(_dk(1, "DK105", "Nothing calls pipeline.run(...), so running this file loads no data",
                       "Add pipeline.run(source) under `if __name__ == \"__main__\":`."))
    for k in keys:
        if re.search(r"(password|token|secret|key)", k["key"], re.I) and k["kind"] == "config":
            out.append(_dk(k["line"], "DK106", f"{k['key']} looks like a secret but is read from dlt.config",
                           "Use dlt.secrets so the value stays encrypted and hidden in logs."))
    return out


def analyze(view: dict[str, Any], path: str, source: str) -> dict[str, Any]:
    """Everything the editor shows for an open Python file."""
    path = _check_path(view, path)
    _check_size(source)
    match = PIPELINE_PATH.match(path)
    name = match.group(1) if match and not match.group(1).startswith("_") else None
    version = ruff_version()
    out: dict[str, Any] = {
        "path": path, "pipeline": None, "violations": [], "resources": [], "keys": [], "incremental": [],
        "ruff": {"available": bool(version), "version": version, "own_config": own_ruff_config(view)},
        "requirements": None,
    }
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        end_col = getattr(exc, "end_offset", None)
        out["violations"].append({
            "line": exc.lineno or 1, "col": exc.offset or 1, "end_line": getattr(exc, "end_lineno", None), "end_col": end_col,
            "code": "E999", "name": "syntax-error", "message": f"Syntax error: {exc.msg}", "warning": False, "fixable": False,
            "explain": "Python cannot read this line, so the file will not run.", "hint": "Check for a missing bracket, quote or colon at or just before this line.",
            "docs": None})
        out["syntax_error"] = True
        if name:
            out["pipeline"] = _pipeline_state(view, name, None)
        return out
    info = ingest.parse_source(source, Path(path).name) if name else None
    keys = keys_of(tree, Path(path).stem)
    out["resources"] = resources_of(tree)
    out["keys"] = key_status(view, keys)
    if version:
        try:
            out["violations"] += _ruff_violations(view, path, source)
        except PyError as exc:
            out["ruff"]["error"] = str(exc)
    if name:
        out["violations"] += pipeline_checks(tree, info, keys)
        out["pipeline"] = _pipeline_state(view, name, info)
        out["incremental"] = out["pipeline"]["incremental"]
        out["requirements"] = requirements_info(view, name)
        try:
            out["violations"] += missing_imports(view, name, tree, out["requirements"]["content"])
        except PyError:
            pass
    out["violations"].sort(key=lambda v: (v["line"], v["col"] or 0))
    return out


def _pipeline_state(view: dict[str, Any], name: str, info: dict[str, Any] | None) -> dict[str, Any]:
    pipeline_name = (info or {}).get("pipeline_name") or name
    loaded = ingest.loaded_schema(view, pipeline_name)
    return {"name": name, "is_pipeline": bool(info) and "error" not in (info or {}), "pipeline_name": pipeline_name,
            "dataset": (info or {}).get("dataset") or loaded["dataset"], "incremental": loaded["incremental"],
            "loaded_at": loaded["loaded_at"], "settings": ingest.settings(view, name)}


# ---- requirements -------------------------------------------------------------------------------------

def _central_blob(view: dict[str, Any]) -> bytes | None:
    text = (view.get("_env_packages") or "").strip()
    return (text + "\n").encode() if text else None


def venv_status(view: dict[str, Any], name: str) -> dict[str, Any]:
    """Whether this pipeline's own Python environment is built on this server."""
    cfg = ingest.settings(view, name)
    blobs: list[bytes] = []
    central = _central_blob(view)
    if central:
        blobs.append(central)
    if cfg.get("requirements"):
        try:
            blobs.append((ingest.folder(view) / cfg["requirements"]).read_bytes())
        except OSError:
            pass
    if not blobs:
        return {"needed": False, "ready": True, "python": None, "digest": None}
    if ingest.config.env("ELTMO_DLT_PYTHON"):
        return {"needed": True, "ready": None, "python": None, "digest": None}  # another interpreter: unknown
    digest = dlt_launch.venv_digest(blobs)
    venv = ingest.venvs_dir() / digest
    ready = dlt_launch.is_ready(venv)
    return {"needed": True, "ready": ready, "digest": digest,
            "python": str(dlt_launch._venv_python(venv)) if ready else None}


def check_requirements(text: str) -> list[dict[str, Any]]:
    """Problems on each line of a requirements file: not a valid requirement, or not pinned."""
    from packaging.requirements import InvalidRequirement, Requirement

    problems: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.split(" #")[0].strip() if not raw.strip().startswith("#") else ""
        if not line or line.startswith(("-r ", "-c ", "--", "-e ", "-i ")):
            continue
        if re.match(r"^(git\+|https?://|\.|/)", line):
            problems.append({"line": i, "level": "warning", "message": "A direct URL or path is not repeatable on another machine",
                             "text": raw})
            continue
        try:
            req = Requirement(line)
        except InvalidRequirement as exc:
            problems.append({"line": i, "level": "error", "message": f"Not a valid requirement: {str(exc).splitlines()[0]}", "text": raw})
            continue
        key = re.sub(r"[-_.]+", "-", req.name).lower()
        if key in seen:
            problems.append({"line": i, "level": "error", "message": f"{req.name} is already listed on line {seen[key]}", "text": raw})
        seen[key] = i
        if key == "dlt":
            problems.append({"line": i, "level": "warning",
                             "message": "dlt comes with Eltmo. List it only to pin another version, or to add extras", "text": raw})
        elif not req.specifier and not req.url:
            problems.append({"line": i, "level": "warning",
                             "message": f"{req.name} has no version, so a new release can change what the pipeline does. Pin it, e.g. {req.name}==1.2.3 or {req.name}~=1.2",
                             "text": raw})
    return problems


def requirements_info(view: dict[str, Any], name: str) -> dict[str, Any]:
    if not ingest.NAME_OK.match(name or ""):
        raise PyError("Pipeline names are lower_snake_case")
    cfg = ingest.settings(view, name)
    root = ingest.folder(view)
    rel = cfg.get("requirements")
    default = f"{ingest.FOLDER}/{name}.requirements.txt"
    path = f"{ingest.FOLDER}/{rel}" if rel else default
    text, exists = "", False
    if rel:
        try:
            text, exists = (root / rel).read_text(), True
        except OSError:
            pass
    used_by = []
    if rel:
        for other in ingest.discover(view, with_runs=False):
            if other["settings"].get("requirements") == rel:
                used_by.append(other["name"])
    return {"path": path, "exists": exists, "content": text, "shared": len(used_by) > 1, "used_by": used_by or [name],
            "problems": check_requirements(text) if exists else [], "venv": venv_status(view, name),
            "central": (view.get("_env_packages") or "").strip(), "error": cfg.get("error"),
            "configured": bool(rel), "default_path": default}


# ---- completion data ----------------------------------------------------------------------------------

_MEMBERS_SCRIPT = r'''
import importlib, importlib.metadata as md, inspect, json, pkgutil, sys
mod, attr = sys.argv[1], sys.argv[2]
out = []
def kind_of(v):
    if inspect.ismodule(v): return "module"
    if inspect.isclass(v): return "class"
    if callable(v): return "function"
    return "variable"
def doc_of(v):
    try:
        d = inspect.getdoc(v) or ""
    except Exception:
        d = ""
    return d.strip().splitlines()[0][:160] if d.strip() else ""
def sig_of(v):
    try:
        return str(inspect.signature(v))[:200]
    except Exception:
        return ""
try:
    tops = set(sys.stdlib_module_names)
    for top in md.packages_distributions():
        tops.add(top)
    if not mod:
        out = [{"name": n, "kind": "module"} for n in sorted(tops) if not n.startswith("_")]
    elif mod.split(".")[0] in tops:
        obj = importlib.import_module(mod)
        for part in filter(None, attr.split(".")):
            try:
                obj = getattr(obj, part)
            except AttributeError:  # a submodule nothing imported yet, such as dlt.sources.rest_api
                if not inspect.ismodule(obj):
                    raise
                obj = importlib.import_module(obj.__name__ + "." + part)
        seen = set()
        if hasattr(obj, "__path__") and not attr:
            for info in pkgutil.iter_modules(obj.__path__):
                if not info.name.startswith("_"):
                    seen.add(info.name)
                    out.append({"name": info.name, "kind": "module"})
        for n in dir(obj):
            if n.startswith("_") or n in seen:
                continue
            try:
                v = getattr(obj, n)
            except Exception:
                continue
            if not inspect.ismodule(v) and getattr(v, "__module__", None) in ("typing", "typing_extensions"):
                continue  # typing names a module happens to import
            out.append({"name": n, "kind": kind_of(v), "doc": doc_of(v), "sig": sig_of(v) if callable(v) else ""})
except BaseException as exc:
    print("@@ERR@@" + type(exc).__name__ + ": " + str(exc)[:200])
    sys.exit(0)
print("@@JSON@@" + json.dumps(out[:600]))
'''

_members_cache: dict[tuple[str, str, str], list[dict[str, Any]]] = {}


def members(view: dict[str, Any], name: str | None, module: str, attr: str = "") -> list[dict[str, Any]]:
    """Public names of an installed module (or of an attribute path inside it), read by importing it
    in the Python that runs the pipeline. An empty module lists what can be imported."""
    if module and not MEMBER_OK.match(module):
        raise PyError("That is not a module name")
    if attr and not MEMBER_OK.match(attr):
        raise PyError("That is not an attribute name")
    python = ingest.python_executable()
    if name and ingest.NAME_OK.match(name):
        status = venv_status(view, name)
        if status.get("python"):
            python = status["python"]
    key = (python, module, attr)
    if key in _members_cache:
        return _members_cache[key]
    try:
        proc = subprocess.run([python, "-I", "-c", _MEMBERS_SCRIPT, module, attr], capture_output=True, text=True,
                              timeout=MEMBERS_TIMEOUT, cwd=str(ingest.folder(view)) if ingest.folder(view).is_dir() else None)
    except (subprocess.TimeoutExpired, OSError):
        return []
    text = proc.stdout or ""
    if "@@JSON@@" not in text:
        return []
    items = json.loads(text.rsplit("@@JSON@@", 1)[1].strip().splitlines()[0])
    if len(_members_cache) > 500:
        _members_cache.clear()
    _members_cache[key] = items
    return items


# ---- test load preview --------------------------------------------------------------------------------

def _json_safe(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, (bytes, bytearray)):
        return f"<{len(v)} bytes>"
    if isinstance(v, (list, tuple, dict)):
        try:
            text = json.dumps(v, default=str)
        except (TypeError, ValueError):
            text = str(v)
        return text if len(text) <= 500 else text[:500] + "…"
    text = str(v)
    return text if len(text) <= 500 else text[:500] + "…"


def _dlt_columns(view: dict[str, Any], pipeline_name: str) -> dict[str, dict[str, dict[str, Any]]]:
    """dlt's own view of each table's columns (data type, nullable, keys) from the test load's schema."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    pdir = ingest.test_state_dir(view) / "pipelines" / pipeline_name / "schemas"
    for file in sorted(pdir.glob("*.schema.json")):
        try:
            schema = json.loads(file.read_text())
        except (OSError, ValueError):
            continue
        for table, spec in (schema.get("tables") or {}).items():
            out[table] = {c: s for c, s in (spec.get("columns") or {}).items()}
    return out


def preview(view: dict[str, Any], name: str, table: str | None = None, limit: int = 100) -> dict[str, Any]:
    """Tables, schema and rows from the last test load of this pipeline (the throwaway DuckDB file)."""
    import duckdb

    pipeline = ingest.get(view, name)
    db = ingest.test_state_dir(view) / f"{name}.duckdb"
    if not db.exists():
        return {"available": False, "tables": [], "rows": None}
    limit = max(1, min(int(limit), 1000))
    con = duckdb.connect(str(db), read_only=True)
    try:
        schemas = [r[0] for r in con.execute(
            "SELECT schema_name FROM information_schema.schemata WHERE schema_name NOT IN ('information_schema', 'main', 'pg_catalog')").fetchall()]
        dataset = pipeline["dataset"] if pipeline["dataset"] in schemas else (schemas[0] if schemas else None)
        if dataset is None:
            return {"available": True, "tables": [], "rows": None, "ran_at": db.stat().st_mtime}
        dlt_cols = _dlt_columns(view, pipeline["pipeline_name"])
        tables = []
        for (tname,) in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = ? ORDER BY table_name", [dataset]).fetchall():
            if tname.startswith("_dlt_"):
                continue
            cols = con.execute("SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                               "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position", [dataset, tname]).fetchall()
            count = con.execute(f'SELECT count(*) FROM "{dataset}"."{tname}"').fetchone()[0]
            hints = dlt_cols.get(tname, {})
            tables.append({
                "name": tname, "rows": count, "parent": None,
                "columns": [{"name": c, "type": t, "nullable": n == "YES",
                             "primary_key": bool(hints.get(c, {}).get("primary_key")),
                             "unique": bool(hints.get(c, {}).get("unique")),
                             "dlt_type": hints.get(c, {}).get("data_type")} for c, t, n in cols],
            })
        for t in tables:  # nested tables are named parent__child
            for other in tables:
                if t["name"].startswith(other["name"] + "__"):
                    t["parent"] = other["name"]
                    break
        picked = next((t for t in tables if t["name"] == table), None) or next((t for t in tables if not t["parent"]), None) \
            or (tables[0] if tables else None)
        rows = None
        if picked:
            cur = con.execute(f'SELECT * FROM "{dataset}"."{picked["name"]}" LIMIT {limit}')
            rows = {"table": picked["name"], "columns": [d[0] for d in cur.description],
                    "rows": [[_json_safe(v) for v in r] for r in cur.fetchall()], "limit": limit,
                    "truncated": picked["rows"] > limit}
        return {"available": True, "dataset": dataset, "tables": tables, "rows": rows, "ran_at": db.stat().st_mtime}
    finally:
        con.close()


# ---- runs ---------------------------------------------------------------------------------------------

def runs(view: dict[str, Any], name: str, limit: int = 15) -> list[dict[str, Any]]:
    ingest.get(view, name)
    mine = {f"dlt run {name}", f"dlt test {name}", f"dlt install {name}"}
    out = []
    for run in store.list_runs(view["id"], 300, workspace=view.get("workspace") or "main"):
        if run["command"] in mine:
            out.append({k: run[k] for k in ("id", "command", "status", "started_at", "finished_at", "elapsed", "username")})
        if len(out) >= limit:
            break
    return out
