"""Turn a failed run into something a person can act on.

A dbt run that fails leaves two kinds of evidence: per-node results in run_results.json (which
models and tests failed, and what was skipped because of them) and, when dbt never got as far as
running nodes, an error in the log (bad profile, unreachable warehouse, compile error). This module
reads both and returns a short headline, the failing nodes, the first error from the log, a plain
hint about the likely cause, and the select string that re-runs only what did not finish.
"""
from __future__ import annotations

import re
from typing import Any

FAILED = {"error", "fail", "runtime error"}
RERUNNABLE = {"build", "run", "test", "seed", "snapshot"}
_ERR_START = re.compile(
    r"^\s*(?:\d\d:\d\d:\d\d\s+)?(?:(?:Compilation|Database|Runtime|Parsing|Dependency|Validation|Governance) Error"
    r"|Encountered an error|Failed to run command|Could not find the|Stopped:|Error: Invalid value)", re.I)
_STAMP = re.compile(r"^\s*\d\d:\d\d:\d\d\s+")

_MISSING_MODULE = re.compile(r"ModuleNotFoundError: No module named '([A-Za-z_][\w.]*)'")


def missing_module(log: str | None) -> str | None:
    """The module a Python run could not import (a dlt pipeline missing a package), from its traceback.
    The last one wins: it is the import that finally stopped the run."""
    found = _MISSING_MODULE.findall(log or "")
    return found[-1].split(".")[0] if found else None


# (pattern, kind, hint) in priority order; the first that matches the error text wins
_HINTS: list[tuple[str, str, str]] = [
    (r"can't load plugin: sqlalchemy\.dialects:postgres\b",
     "connection_url", "The connection URL starts with postgres://, which SQLAlchemy 2 no longer accepts. Change it to postgresql://."),
    (r"password authentication failed|authentication failed|invalid (?:credentials|password)|access denied for user|incorrect username",
     "credentials", "The warehouse rejected the credentials. Check the connection's user and password (or vault reference) under Connections."),
    (r"could not connect|connection refused|timeout expired|name or service not known|could not translate host|network is unreachable|connection timed out",
     "connection", "dbt could not reach the warehouse. Check the host and port on the connection, and that the runner can reach it."),
    (r"permission denied|insufficient privileges|not authorized|access denied",
     "permission", "The warehouse user is missing a privilege. Grant it on the schema or table named in the error."),
    (r"could not find profile|profile .* not found|credentials in profile|profiles\.yml",
     "profile", "dbt has no usable connection for this target. Check the environment's connection and target name."),
    (r"(?:relation|table|view|schema|object) .{0,200}does not exist|not found: table|invalid object name|no such table",
     "missing_relation", "A table this model reads does not exist yet. Build its upstream models first, or rerun with the upstream (+) included."),
    (r"version of dbt is not supported with the|require-dbt-version|required version of dbt",
     "dbt_version", "The branch's dbt_project.yml asks for a different dbt version than the one installed. Edit require-dbt-version "
                    "on that branch, or change the installed version under Admin > Versions and upgrades."),
    (r"expects \d+ package\(s\)|run \"?dbt deps\"? to install package dependencies",
     "packages", "The project's dbt packages are not installed in this checkout. In a job, add a deps step before build; "
                 "in Develop, run deps."),
    (r"'elementary' is undefined|elementary\.[a-z_]+ is undefined",
     "reference", "This project has Elementary tests but the Elementary package is not installed. Open Packages, add Elementary, "
                  "then run dbt deps (or use Monitor > Observability > Set up Elementary)."),
    (r"depends on a (?:node|source) named|which was not found|unknown (?:macro|ref)|is undefined",
     "reference", "A ref, source or macro could not be resolved. Check the name and that the package is installed (dbt deps)."),
    (r"enforced contract that failed",
     "contract", "The model's columns no longer match its enforced contract. Add, rename or retype the columns in the model's YAML "
                 "so they match the SQL (the error lists which), or change the SQL back, then rerun."),
    (r"compilation error|jinja|syntax error|parser error|mismatched input|unexpected",
     "compile", "The SQL or Jinja has an error. Open the model in Develop and fix it, then rerun."),
    (r"duplicate key|unique constraint|not[ -]null|null value in column|violates",
     "data", "The data broke a constraint. Look at the failing rows under Data quality, or fix the upstream data."),
    (r"went over the \d+ minute limit|timed out|time ?out",
     "timeout", "The run took too long and was stopped. Raise the limit under Usage and limits, or make the slow model faster."),
    (r"could not find the '.*' executable",
     "executable", "The dbt executable is not installed on the runner. Check the project's dbt executable setting."),
]


def _name(uid: str) -> str:
    parts = uid.split(".")
    return parts[2] if len(parts) >= 3 else uid


def log_error(log: str | None) -> str | None:
    """The first error block in a dbt log: the error line and its indented detail."""
    if not log:
        return None
    lines = log.splitlines()
    for i, line in enumerate(lines):
        if not _ERR_START.search(line):
            continue
        block = [_STAMP.sub("", line).rstrip()]
        for j, nxt in enumerate(lines[i + 1:i + 25], i + 1):
            table = nxt.lstrip().startswith("|")
            if len(block) > 11 and not table:
                break
            if not nxt.strip():
                # a contract error goes on after a blank line, with the table of columns that do not match
                if len(block) > 1 and not (j + 1 < len(lines) and lines[j + 1].lstrip().startswith("|")):
                    break
                continue
            if _STAMP.match(nxt) and not nxt.startswith("  " * 2):
                if len(block) > 1 or not nxt.strip().lower().startswith(("compiled", "error")):
                    break
            block.append(_STAMP.sub("", nxt).rstrip())
        return "\n".join(block)[:1500]
    return None


def classify(text: str | None) -> tuple[str, str | None]:
    low = (text or "").lower()
    for pattern, kind, hint in _HINTS:
        if re.search(pattern, low):
            return kind, hint
    return "other", None


def _command(display: str) -> str:
    tokens = display.split()
    return tokens[1] if len(tokens) > 1 else ""


def summarize(run: dict[str, Any]) -> dict[str, Any] | None:
    """What went wrong in a run, or None when it did not fail."""
    if run.get("status") != "error":
        return None
    nodes = run.get("nodes") or []
    failed = [n for n in nodes if (n.get("status") or "").lower() in FAILED]
    skipped = [n for n in nodes if (n.get("status") or "").lower() == "skipped"]
    err = log_error(run.get("log"))
    text = " ".join(filter(None, [err, *(n.get("message") or "" for n in failed[:3])]))
    kind, hint = classify(text)
    if failed:
        names = ", ".join(f"{_name(n['unique_id'])} ({n.get('resource_type') or 'node'})" for n in failed[:3])
        more = f" and {len(failed) - 3} more" if len(failed) > 3 else ""
        headline = f"{len(failed)} failed: {names}{more}"
        if skipped:
            headline += f"; {len(skipped)} skipped because of it"
        top = "nodes"
    elif err:
        lines = [ln.strip() for ln in err.splitlines() if ln.strip() and not ln.strip().lower().startswith("encountered an error")]
        first = lines[0] if lines else err.splitlines()[0]
        if re.fullmatch(r"(?:\w+ )?Error:?", first) and len(lines) > 1:
            first = f"{first.rstrip(':')}: {lines[1]}"
        headline = f"dbt stopped before running any models. {first}"
        top = "startup"
    else:
        headline = "The run failed and dbt gave no error. Check the log below."
        top = "unknown"
    if kind == "other" and not failed and "Traceback (most recent call last)" in (run.get("log") or ""):
        kind, hint = classify(run.get("log"))
    module = missing_module(run.get("log"))
    if module and not failed:
        from .pkgmap import pip_name

        kind = "python_package"
        hint = (f"A Python package this pipeline needs is not installed. Add {pip_name(module)} to its requirements "
                "(Develop > the pipeline > Requirements) and press Install deps.")
        headline = f"The pipeline needs the Python module {module}, which is not installed"
        top = "startup"
    command = _command(run.get("command") or "")
    redo = [n for n in failed + skipped if n.get("resource_type") != "test"] if command != "test" else failed
    names = list(dict.fromkeys(_name(n["unique_id"]) for n in redo))
    return {
        "kind": kind, "scope": top, "headline": headline, "hint": hint, "log_error": err,
        "failed": [{"unique_id": n["unique_id"], "name": _name(n["unique_id"]), "resource_type": n.get("resource_type"),
                    "status": n.get("status"), "message": n.get("message"), "failures": n.get("failures")}
                   for n in failed],
        "skipped": len(skipped),
        "retry_select": " ".join(names) if command in RERUNNABLE and names else "",
        "command": command,
        "missing_module": module,
    }


def step_headline(run_id: int) -> str:
    """One line for a failed job step, used in the job's error and in alerts."""
    from . import store

    run = store.get_run(run_id)
    info = summarize(run) if run else None
    return info["headline"] if info else ""
