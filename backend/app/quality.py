"""Code quality: SQLFluff linting and formatting, and project checks.

Linting runs the `sqlfluff` command line (installed with the app, see requirements.txt). A
project's own `.sqlfluff` file is used when it has one. Without one, Eltmo lints with the
jinja templater and dbt's builtins (fast, no warehouse needed) in the dialect of the project's
warehouse. Projects that want exact compiled SQL can choose the dbt templater in their
`.sqlfluff`, which needs sqlfluff-templater-dbt and a working connection.

Project checks are rules in the spirit of dbt-project-evaluator, read straight from the
manifest so they need no package and no run: missing docs, tests, owners and primary keys,
sources without freshness, models that skip layers, hard-coded table names, and naming.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import artifacts, config, connections, lintcfg

DIALECTS = {"duckdb": "duckdb", "postgres": "postgres", "bigquery": "bigquery", "redshift": "redshift",
            "snowflake": "snowflake", "databricks": "databricks", "spark": "sparksql", "trino": "trino"}
MAX_FILES = 400


class LintError(ValueError):
    pass


def _exe() -> str:
    found = shutil.which("sqlfluff") or str(Path(sys.executable).with_name("sqlfluff"))
    if not Path(found).exists():
        raise LintError("SQLFluff is not installed on the server (pip install sqlfluff)")
    return found


def dialect(project: dict[str, Any]) -> str:
    try:
        wtype = connections.resolve(project, project.get("target")).get("type")
    except Exception:  # noqa: BLE001 - no connection yet
        wtype = (artifacts.artifact_status(project) or {}).get("adapter_type")
    return DIALECTS.get(wtype or "", "ansi")


def has_own_config(project: dict[str, Any]) -> bool:
    path = Path(project["path"])
    return any((path / name).exists() for name in (".sqlfluff", "setup.cfg", "tox.ini", "pyproject.toml")
               if name == ".sqlfluff" or _mentions_sqlfluff(path / name))


def _mentions_sqlfluff(path: Path) -> bool:
    try:
        return path.exists() and "sqlfluff" in path.read_text(errors="ignore")
    except OSError:
        return False


def _default_config(project: dict[str, Any]) -> Path:
    """A config for projects without one: jinja templater with dbt builtins."""
    root = Path(project["path"]).resolve()
    key = hashlib.sha1(str(root).encode()).hexdigest()[:12]  # each workspace has its own macro folders
    folder = config.data_dir() / "sqlfluff" / str(project["id"]) / key
    macro_dirs = [str(root / m) for m in artifacts.project_file(project["path"]).get("macro-paths") or ["macros"]
                  if (root / m).is_dir()]
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / ".sqlfluff"
    text = (
        "[sqlfluff]\n"
        f"dialect = {dialect(project)}\n"
        "templater = jinja\n"
        "max_line_length = 120\n"
        "# CV03 (trailing commas) and RF02 (qualified references) are noisy on dbt models\n"
        "exclude_rules = CV03, RF02, ST06\n\n"
        "[sqlfluff:templater:jinja]\n"
        "apply_dbt_builtins = True\n"
        + (f"load_macros_from_path = {','.join(macro_dirs)}\n" if macro_dirs else "") + "\n"
        "[sqlfluff:indentation]\n"
        "tab_space_size = 4\n\n"
        "[sqlfluff:rules:capitalisation.keywords]\n"
        "capitalisation_policy = lower\n"
    )
    if not file.exists() or file.read_text() != text:
        file.write_text(text)
    return file


def _macro_args(project: dict[str, Any]) -> list[str]:
    """Extra config that loads the project's macros, used when we fall back to the jinja templater."""
    root = Path(project["path"]).resolve()
    dirs = [str(root / m) for m in artifacts.project_file(project["path"]).get("macro-paths") or ["macros"]
            if (root / m).is_dir()]
    if not dirs:
        return []
    key = hashlib.sha1(str(root).encode()).hexdigest()[:12]
    folder = config.data_dir() / "sqlfluff" / str(project["id"]) / key
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / "macros.cfg"
    text = f"[sqlfluff:templater:jinja]\nload_macros_from_path = {','.join(dirs)}\n"
    if not file.exists() or file.read_text() != text:
        file.write_text(text)
    return ["--config", str(file)]


def _args(project: dict[str, Any]) -> list[str]:
    if has_own_config(project):
        cfg = Path(project["path"]) / ".sqlfluff"
        text = cfg.read_text(errors="ignore") if cfg.exists() else ""
        # a team file without a dialect still lints, in the warehouse's dialect
        return [] if re.search(r"(?m)^\s*dialect\s*=", text) or not cfg.exists() else ["--dialect", dialect(project)]
    return ["--config", str(_default_config(project))]


def _run(project: dict[str, Any], args: list[str], stdin: str | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    env = {**os.environ, "NO_COLOR": "1", **connections.env_vars(project),
           "DBT_PROFILES_DIR": str(connections.profiles_dir(project))}
    try:
        res = subprocess.run([_exe(), *args], cwd=project["path"], input=stdin, capture_output=True, text=True,
                             timeout=timeout, env=env)
        msg = (res.stderr or "") + (res.stdout or "")
        if "Requested templater" in msg and "not currently available" in msg:
            # The project's .sqlfluff names a templater that is not installed here (dbt-cloud, dbt). Use jinja
            # with dbt builtins instead of failing; --templater overrides the file's choice.
            res = subprocess.run([_exe(), *args, "--templater", "jinja", *_macro_args(project)], cwd=project["path"], input=stdin,
                                 capture_output=True, text=True, timeout=timeout, env=env)
        return res
    except subprocess.TimeoutExpired as exc:
        raise LintError(f"SQLFluff took longer than {timeout} seconds") from exc


def _rel(project: dict[str, Any], rel: str) -> str:
    root = Path(project["path"]).resolve()
    target = (root / rel).resolve()
    if not target.is_relative_to(root):
        raise LintError("That file is outside the project")
    if target.suffix != ".sql":
        raise LintError("SQLFluff lints .sql files")
    return str(target.relative_to(root))


def _violations(raw: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(raw or "[]")
    except ValueError as exc:
        raise LintError(f"SQLFluff did not return results: {raw[:300]}") from exc
    out = []
    for file in data:
        for v in file.get("violations") or []:
            out.append({
                "file": file.get("filepath"), "line": v.get("start_line_no"), "col": v.get("start_line_pos"),
                "end_line": v.get("end_line_no"), "end_col": v.get("end_line_pos"),
                "code": v.get("code"), "name": v.get("name"), "message": v.get("description"),
                "warning": bool(v.get("warning")), "fixable": bool(v.get("fixes")),
                **lintcfg.help_for(v.get("code"), bool(v.get("fixes"))),
            })
    return out


def lint_file(project: dict[str, Any], rel: str, content: str | None = None) -> dict[str, Any]:
    """Lint one model, from disk or from unsaved editor content."""
    rel = _rel(project, rel)
    if content is None:
        content = (Path(project["path"]) / rel).read_text()
    res = _run(project, ["lint", "-", "--stdin-filename", rel, "--format", "json", "--nofail", *_args(project)],
               stdin=content)
    problems = _violations(res.stdout)
    for p in problems:
        p["file"] = rel
    return {"file": rel, "violations": problems, "dialect": dialect(project), "own_config": has_own_config(project),
            "stderr": _errors(res.stderr)}


def _only(rules: list[str] | None) -> list[str]:
    rules = [r.strip().upper() for r in rules or [] if r.strip()]
    if any(not re.match(r"^[A-Z]{2,3}\d{0,2}$", r) for r in rules):
        raise LintError("Rule codes look like LT01")
    return ["--rules", ",".join(rules)] if rules else []


def fix_file(project: dict[str, Any], rel: str, content: str | None = None,
             rules: list[str] | None = None) -> dict[str, Any]:
    """Return the file with every fixable violation (or only the given rules) fixed. Nothing is written to disk."""
    rel = _rel(project, rel)
    if content is None:
        content = (Path(project["path"]) / rel).read_text()
    res = _run(project, ["fix", "-", "--stdin-filename", rel, *_only(rules), *_args(project)], stdin=content)
    fixed = res.stdout if res.stdout.strip() else content
    if res.returncode not in (0, 1) and not res.stdout.strip():
        raise LintError(_errors(res.stderr) or "SQLFluff could not fix this file")
    return {"file": rel, "content": fixed, "changed": fixed != content}


def model_files(project: dict[str, Any]) -> list[str]:
    root = Path(project["path"])
    paths = artifacts.project_file(project["path"]).get("model-paths") or ["models"]
    return [str(p.relative_to(root)) for folder in paths for p in sorted((root / folder).rglob("*.sql"))
            if "dbt_packages" not in p.parts][:MAX_FILES]


def lint_files(project: dict[str, Any], files: list[str]) -> dict[str, Any]:
    """Lint the given models. Returns violations grouped by file, worst first."""
    root = Path(project["path"])
    files = [f for f in files if (root / f).is_file() and f.endswith(".sql")][:MAX_FILES]
    if not files:
        return {"files": [], "total": 0, "checked": 0, "fixable": 0, "by_rule": [],
                "dialect": dialect(project), "own_config": has_own_config(project)}
    res = _run(project, ["lint", *files, "--format", "json", "--nofail", "--processes", "4", *_args(project)],
               timeout=600)
    by_file: dict[str, list[dict[str, Any]]] = {}
    for v in _violations(res.stdout):
        name = v["file"]
        if name and Path(name).is_absolute():
            name = str(Path(name).relative_to(root.resolve())) if Path(name).is_relative_to(root.resolve()) else name
        v["file"] = name
        by_file.setdefault(name, []).append(v)
    out = [{"file": f, "count": len(vs), "fixable": sum(1 for v in vs if v["fixable"]), "violations": vs}
           for f, vs in by_file.items()]
    out.sort(key=lambda x: (-x["count"], x["file"]))
    codes: dict[str, dict[str, Any]] = {}
    for vs in by_file.values():
        for v in vs:
            c = codes.setdefault(v["code"], {"code": v["code"], "count": 0, "fixable": 0, "name": v["name"],
                                             "explain": v["explain"], "hint": v["hint"], "docs": v["docs"]})
            c["count"] += 1
            c["fixable"] += 1 if v["fixable"] else 0
    return {"files": out, "total": sum(x["count"] for x in out), "checked": len(files),
            "fixable": sum(x["fixable"] for x in out), "by_rule": sorted(codes.values(), key=lambda x: -x["count"]),
            "dialect": dialect(project), "own_config": has_own_config(project)}


def lint_project(project: dict[str, Any]) -> dict[str, Any]:
    return lint_files(project, model_files(project))


def fix_project(project: dict[str, Any], rules: list[str] | None = None, files: list[str] | None = None) -> dict[str, Any]:
    """Apply SQLFluff's fixes to models on disk (the workspace). Review the result in Git before committing."""
    root = Path(project["path"])
    targets = [_rel(project, f) for f in files] if files else model_files(project)
    before = {f: (root / f).read_text() for f in targets if (root / f).is_file()}
    if before:
        res = _run(project, ["fix", *before, "--force", "--processes", "4", *_only(rules), *_args(project)], timeout=600)
        if res.returncode not in (0, 1) and _errors(res.stderr):
            raise LintError(_errors(res.stderr))
    changed = [f for f, text in before.items() if (root / f).read_text() != text]
    return {"changed": changed, "checked": len(before)}


def _errors(stderr: str) -> str:
    lines = [ln for ln in (stderr or "").splitlines() if ln.strip() and "WARNING" not in ln][:5]
    return "\n".join(lines)


# ---- project checks ---------------------------------------------------------------------------------------

RULES = {
    "undocumented_model": ("Documentation", "warn", "Model has no description"),
    "undocumented_source": ("Documentation", "info", "Source table has no description"),
    "untested_model": ("Testing", "warn", "Model has no tests"),
    "missing_primary_key": ("Testing", "warn", "No column has both unique and not_null tests"),
    "no_owner": ("Governance", "info", "Model has no owner (meta.owner or a group)"),
    "source_without_freshness": ("Freshness", "info", "Source table has no freshness check"),
    "direct_source_in_mart": ("Modeling", "warn", "Model outside staging reads a source directly"),
    "staging_reads_model": ("Modeling", "warn", "Staging model reads another model instead of one source"),
    "root_model": ("Modeling", "warn", "Model reads neither sources nor other models"),
    "hard_coded_reference": ("Modeling", "error", "SQL names a table directly instead of ref() or source()"),
    "staging_naming": ("Naming", "info", "Staging models should be named stg_..."),
    "public_without_contract": ("Governance", "info", "Public model has no enforced contract"),
}
_HARD = re.compile(r"\b(from|join)\s+(?!\{\{|\(|lateral\b|unnest\b|generate_series\b|values\b|range\b)"
                   r"([A-Za-z_\"`][\w\"`]*\.[A-Za-z_\"`][\w\"`.]*)", re.I)


def _layer(node: dict[str, Any]) -> str:
    parts = [p.lower() for p in Path(node.get("original_file_path") or "").parts]
    name = (node.get("name") or "").lower()
    if "staging" in parts or name.startswith("stg_"):
        return "staging"
    if "intermediate" in parts or name.startswith("int_"):
        return "intermediate"
    return "marts"


def _strip(sql: str) -> str:
    sql = re.sub(r"\{#.*?#\}", " ", sql, flags=re.S)
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"\{%.*?%\}", " ", sql, flags=re.S)


def checks(project: dict[str, Any]) -> dict[str, Any]:
    m = artifacts.manifest(project)
    if not m:
        return {"available": False, "findings": [], "summary": {}, "rules": RULES}
    root = (m.get("metadata") or {}).get("project_name")
    nodes = m.get("nodes") or {}
    models = {u: n for u, n in nodes.items() if n.get("resource_type") == "model" and n.get("package_name") == root}
    sources = {u: s for u, s in (m.get("sources") or {}).items() if s.get("package_name") == root}
    groups = m.get("groups") or {}
    tests_on: dict[str, set[str]] = {}
    keys: dict[str, dict[str, set[str]]] = {}
    for n in nodes.values():
        if n.get("resource_type") != "test":
            continue
        target = n.get("attached_node") or next(iter((n.get("depends_on") or {}).get("nodes") or []), None)
        if not target:
            continue
        name = (n.get("test_metadata") or {}).get("name") or "data_test"
        tests_on.setdefault(target, set()).add(name)
        col = n.get("column_name")
        if col and name in ("unique", "not_null"):
            keys.setdefault(target, {}).setdefault(col, set()).add(name)
        if name in ("unique_combination_of_columns", "expect_compound_columns_to_be_unique"):
            keys.setdefault(target, {}).setdefault("*", set()).update({"unique", "not_null"})
    findings: list[dict[str, Any]] = []

    def add(rule: str, uid: str, node: dict[str, Any], detail: str | None = None) -> None:
        category, severity, message = RULES[rule]
        findings.append({"rule": rule, "category": category, "severity": severity, "unique_id": uid,
                         "name": node.get("name"), "path": node.get("original_file_path"),
                         "message": detail or message})

    documented_cols = total_cols = 0
    for uid, n in models.items():
        cfg = n.get("config") or {}
        layer = _layer(n)
        parents = (n.get("depends_on") or {}).get("nodes") or []
        for c in (n.get("columns") or {}).values():
            total_cols += 1
            documented_cols += bool(c.get("description"))
        if not n.get("description"):
            add("undocumented_model", uid, n)
        if not tests_on.get(uid):
            add("untested_model", uid, n)
        elif not any(v >= {"unique", "not_null"} for v in keys.get(uid, {}).values()) \
                and cfg.get("materialized") != "ephemeral":
            add("missing_primary_key", uid, n)
        group = groups.get(f"group.{root}.{n.get('group')}") if n.get("group") else None
        if not ((n.get("meta") or {}).get("owner") or (cfg.get("meta") or {}).get("owner") or group):
            add("no_owner", uid, n)
        if not parents and "time_spine" not in (n.get("name") or ""):
            add("root_model", uid, n)
        if layer != "staging" and any(p.startswith("source.") for p in parents):
            add("direct_source_in_mart", uid, n,
                "Reads " + ", ".join(p.split(".", 2)[-1] for p in parents if p.startswith("source.")) + " directly")
        if layer == "staging" and any(p.startswith("model.") for p in parents):
            add("staging_reads_model", uid, n)
        if layer == "staging" and "staging" in [p.lower() for p in Path(n.get("original_file_path") or "").parts] \
                and not (n.get("name") or "").startswith(("stg_", "base_")):
            add("staging_naming", uid, n)
        hard = _HARD.search(_strip(n.get("raw_code") or ""))
        if hard:
            add("hard_coded_reference", uid, n, f"Names {hard.group(2)} directly; use ref() or source()")
        if n.get("access") == "public" and not (n.get("contract") or cfg.get("contract") or {}).get("enforced"):
            add("public_without_contract", uid, n)
    for uid, s in sources.items():
        if not s.get("description"):
            add("undocumented_source", uid, s)
        fresh = s.get("freshness") or {}
        if not (fresh.get("warn_after") or {}).get("count") and not (fresh.get("error_after") or {}).get("count"):
            add("source_without_freshness", uid, s)
    order = {"error": 0, "warn": 1, "info": 2}
    findings.sort(key=lambda f: (order[f["severity"]], f["category"], f["name"] or ""))
    n_models = len(models) or 1
    by_rule: dict[str, int] = {}
    for f in findings:
        by_rule[f["rule"]] = by_rule.get(f["rule"], 0) + 1
    return {
        "available": True,
        "summary": {
            "models": len(models), "sources": len(sources),
            "doc_coverage": round(100 * sum(1 for n in models.values() if n.get("description")) / n_models),
            "test_coverage": round(100 * sum(1 for u in models if tests_on.get(u)) / n_models),
            "column_doc_coverage": round(100 * documented_cols / total_cols) if total_cols else None,
            "errors": sum(1 for f in findings if f["severity"] == "error"),
            "warnings": sum(1 for f in findings if f["severity"] == "warn"),
            "infos": sum(1 for f in findings if f["severity"] == "info"),
        },
        "by_rule": [{"rule": r, "count": c, "category": RULES[r][0], "severity": RULES[r][1], "message": RULES[r][2]}
                    for r, c in sorted(by_rule.items(), key=lambda x: -x[1])],
        "findings": findings,
    }


# ---- the team's rules (.sqlfluff in the repo) -----------------------------------------------------------

def default_config_text(project: dict[str, Any]) -> str:
    """The starting rules for a project: what Eltmo lints with until the team writes its own."""
    root = Path(project["path"]).resolve()
    macros = [m for m in artifacts.project_file(project["path"]).get("macro-paths") or ["macros"]
              if (root / m).is_dir()]
    return (
        "[sqlfluff]\n"
        f"dialect = {dialect(project)}\n"
        "templater = jinja\n"
        "max_line_length = 120\n"
        "# CV03 (trailing commas), RF02 (qualified references) and ST06 (select order) are noisy on dbt models\n"
        "exclude_rules = CV03, RF02, ST06\n\n"
        "[sqlfluff:templater:jinja]\n"
        "apply_dbt_builtins = True\n"
        + (f"load_macros_from_path = {','.join(macros)}\n" if macros else "") + "\n"
        "[sqlfluff:indentation]\n"
        "tab_space_size = 4\n\n"
        "[sqlfluff:rules:capitalisation.keywords]\n"
        "capitalisation_policy = lower\n"
    )


def get_config(project: dict[str, Any]) -> dict[str, Any]:
    root = Path(project["path"])
    file, ignore = root / lintcfg.CONFIG, root / lintcfg.IGNORE
    text = file.read_text() if file.exists() else None
    shown = text if text is not None else default_config_text(project)
    try:
        form = lintcfg.parse(shown)
        form_error = None
    except (ValueError, Exception) as exc:  # noqa: BLE001 - a hand-edited file may not parse
        form, form_error = None, str(exc)
    exe = _exe()
    return {
        "exists": text is not None, "text": shown, "form": form, "form_error": form_error,
        "ignore": ignore.read_text() if ignore.exists() else "",
        "other_config": [n for n in ("setup.cfg", "tox.ini", "pyproject.toml")
                         if (root / n).exists() and _mentions_sqlfluff(root / n)],
        "dialects": list(lintcfg.dialects(exe)), "templaters": list(lintcfg.TEMPLATERS),
        "keyword_cases": list(lintcfg.KEYWORD_CASES), "rules": lintcfg.catalog(exe),
        "dialect": dialect(project), "default_text": default_config_text(project),
    }


def save_config(project: dict[str, Any], text: str | None = None, form: dict[str, Any] | None = None,
                ignore: str | None = None) -> dict[str, Any]:
    """Write .sqlfluff (from raw text, or from the form merged into the current file) after SQLFluff accepts it."""
    root = Path(project["path"])
    file = root / lintcfg.CONFIG
    exe = _exe()
    if text is None:
        base = file.read_text() if file.exists() else default_config_text(project)
        try:
            lintcfg.check_settings(form or {}, exe, set(lintcfg.dialects(exe)))
            text = lintcfg.apply(base, form or {})
        except (ValueError, KeyError) as exc:
            raise LintError(str(exc)) from exc
    if len(text) > 50_000:
        raise LintError("That config is too large")
    env = {**os.environ, "NO_COLOR": "1"}
    try:
        lintcfg.validate_text(text, exe, str(root), env)
    except ValueError as exc:
        raise LintError(str(exc)) from exc
    file.write_text(text if text.endswith("\n") else text + "\n")
    if ignore is not None:
        (root / lintcfg.IGNORE).write_text(ignore.strip() + "\n" if ignore.strip() else "")
        if not ignore.strip():
            (root / lintcfg.IGNORE).unlink(missing_ok=True)
    return get_config(project)


def reset_config(project: dict[str, Any]) -> dict[str, Any]:
    """Delete the project's .sqlfluff so Eltmo's defaults apply again."""
    (Path(project["path"]) / lintcfg.CONFIG).unlink(missing_ok=True)
    return get_config(project)
