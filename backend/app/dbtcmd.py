"""Turn a typed dbt command ("dbt build --select +orders --full-refresh") into the arguments of a run.

The text is never given to a shell. It is split into words, the subcommand must be one Eltmo
supports, and every flag must be on the list below; anything else (--project-dir, --profiles-dir,
shell operators, other programs) is refused. The result goes through the same path as the Run form,
so limits, roles, targets, the workspace lock and secret scrubbing all still apply.
"""
from __future__ import annotations

import shlex
from typing import Any

from . import runner

MAX_LEN = 4000
ALIASES = {"list": "ls"}
TWO_WORD = {"docs": "generate", "source": "freshness"}

# flag -> (field in the run request, kind)   kind: "words" many values, "one" a single value, "bool" no value
FLAGS: dict[str, tuple[str, str]] = {
    "--select": ("select", "words"), "-s": ("select", "words"), "--models": ("select", "words"),
    "--model": ("select", "words"), "-m": ("select", "words"),
    "--exclude": ("exclude", "words"), "--selector": ("selector", "one"),
    "--target": ("target", "one"), "-t": ("target", "one"),
    "--vars": ("vars", "one"), "--threads": ("threads", "one"),
    "--full-refresh": ("full_refresh", "bool"), "-f": ("full_refresh", "bool"),
    "--fail-fast": ("fail_fast", "bool"), "-x": ("fail_fast", "bool"),
    "--empty": ("empty", "bool"),
    "--args": ("macro_args", "one"), "--limit": ("limit", "one"), "--inline": ("inline", "one"),
}
# which commands each flag may follow
SELECT_CMDS = runner.SELECTABLE
ALLOWED = {
    "select": SELECT_CMDS, "exclude": SELECT_CMDS, "selector": SELECT_CMDS,
    "target": set(runner.COMMANDS) - {"deps", "clean"}, "vars": set(runner.COMMANDS) - {"deps", "clean"},
    "threads": runner.THREADED, "full_refresh": {"build", "run", "seed", "clone"},
    "fail_fast": {"build", "run", "test", "seed", "snapshot", "retry"}, "empty": runner.EMPTY_OK,
    "macro_args": {"run-operation"}, "limit": {"show"}, "inline": {"show"},
}


class CommandError(ValueError):
    pass


def _no_shell(text: str) -> None:
    """Shell operators outside quotes mean the person is trying to chain or redirect: say so plainly."""
    lex = shlex.shlex(text, posix=True, punctuation_chars=True)
    lex.whitespace_split = False
    try:
        toks = list(lex)
    except ValueError:
        toks = []  # unbalanced quotes are reported by the normal parser
    for tok in toks:
        if tok and all(c in "();<>|&" for c in tok):
            raise CommandError(f"`{tok}` is not allowed. This box runs one dbt command at a time: no pipes, "
                               "redirects, `&&` or `;`.")
    if "`" in text or "$(" in text:
        raise CommandError("Command substitution is not allowed. Only dbt commands run here.")


def spec() -> dict[str, Any]:
    """What the command bar offers for autocomplete."""
    cmds = []
    for name in runner.COMMANDS:
        flags = sorted({f for f, (field, _) in FLAGS.items() if name in ALLOWED.get(field, set())})
        cmds.append({"name": name, "flags": flags, "selectable": name in SELECT_CMDS})
    return {"commands": cmds, "flags": {f: kind for f, (_, kind) in FLAGS.items()}}


def parse(text: str) -> dict[str, Any]:
    """Parse into {"command": str, ...run request fields}. Raises CommandError with a helpful message."""
    if len(text) > MAX_LEN:
        raise CommandError("That command is too long")
    if "\n" in text.strip() or "\r" in text:
        raise CommandError("Enter one dbt command at a time")
    _no_shell(text)
    try:
        words = shlex.split(text)
    except ValueError as exc:
        raise CommandError(f"Check the quotes in your command: {exc}") from exc
    if words and words[0] in ("dbt", "dbt.exe"):
        words = words[1:]
    if not words:
        raise CommandError("Type a dbt command, for example: build --select +orders")
    first = words[0]
    if first.startswith("-"):
        raise CommandError("Start with a dbt command such as build, run, seed or test")
    command = ALIASES.get(first, first)
    rest = words[1:]
    if command in TWO_WORD:
        if rest and rest[0] == TWO_WORD[command]:
            command = f"{command} {rest[0]}"
            rest = rest[1:]
        else:
            raise CommandError(f"Use `dbt {command} {TWO_WORD[command]}`")
    if command not in runner.COMMANDS:
        raise CommandError(f"`{first}` is not a dbt command, so it cannot run here. Only dbt commands are allowed "
                           "(no installs or shell commands). Available: " + ", ".join(runner.COMMANDS))
    out: dict[str, Any] = {"command": command}
    i = 0
    positional: list[str] = []
    while i < len(rest):
        tok = rest[i]
        i += 1
        if not tok.startswith("-"):
            positional.append(tok)
            continue
        flag, eq, val = tok.partition("=") if tok.startswith("--") else (tok, "", "")
        if flag not in FLAGS:
            raise CommandError(f"The option {flag} isn't supported. Supported for `{command}`: "
                               + (", ".join(spec_flags(command)) or "none"))
        field, kind = FLAGS[flag]
        if command not in ALLOWED.get(field, set()):
            raise CommandError(f"{flag} doesn't apply to `dbt {command}`")
        if kind == "bool":
            if eq:
                raise CommandError(f"{flag} doesn't take a value")
            out[field] = True
            continue
        vals = [val] if eq else []
        if kind == "words":
            while i < len(rest) and not rest[i].startswith("-"):
                vals.append(rest[i])
                i += 1
        elif not eq:
            if i >= len(rest):
                raise CommandError(f"{flag} needs a value")
            vals.append(rest[i])
            i += 1
        if not vals or not all(vals):
            raise CommandError(f"{flag} needs a value")
        joined = " ".join(vals)
        if field in ("threads", "limit"):
            if not joined.isdigit():
                raise CommandError(f"{flag} must be a number")
            out[field] = int(joined)
        else:
            out[field] = (out.get(field, "") + " " + joined).strip() if field in ("select", "exclude") else joined
    if command == "run-operation":
        if len(positional) != 1:
            raise CommandError("Give the macro name, e.g. run-operation grant_select --args '{role: analyst}'")
        out["macro"] = positional[0]
    elif positional:
        raise CommandError(f"Unexpected `{positional[0]}`. Put node names after --select, e.g. {command} --select {positional[0]}")
    if command == "show" and not (out.get("select") or out.get("inline")):
        raise CommandError("show needs --select <model> or --inline \"select ...\"")
    return out


def spec_flags(command: str) -> list[str]:
    return sorted({f for f, (field, _) in FLAGS.items() if command in ALLOWED.get(field, set())})
