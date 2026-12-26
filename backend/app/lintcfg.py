"""Team configuration and plain-language help for SQLFluff.

The rules live in the project's own `.sqlfluff` (and `.sqlfluffignore`), committed to the repo, so every
developer, CI run and job lints the same way and changes to the rules go through review like code.
This module reads and writes those files for the in-app editor, validates them with SQLFluff itself,
and explains each rule code in words a person can act on.
"""
from __future__ import annotations

import configparser
import functools
import io
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

CONFIG = ".sqlfluff"
IGNORE = ".sqlfluffignore"
TEMPLATERS = ("jinja", "dbt", "raw", "placeholder")
KEYWORD_CASES = ("lower", "upper", "consistent", "capitalise")
DOCS = "https://docs.sqlfluff.com/en/stable/reference/rules.html#sqlfluff.rules.sphinx.Rule_"

# code -> (what it means, how to fix it). Anything not listed falls back to its group below.
RULE_HELP: dict[str, tuple[str, str]] = {
    "AL01": ("A table alias is written with or without AS, against the team's choice.", "Add AS before the table alias (or drop it, if your config prefers implicit aliases)."),
    "AL02": ("A column alias is written with or without AS, against the team's choice.", "Write `expr AS name`."),
    "AL03": ("An expression in the select list has no alias, so its output column gets an unclear name.", "Give it a name: `count(*) AS order_count`."),
    "AL04": ("Two tables in the same query share an alias, so references to it are ambiguous.", "Rename one of the aliases."),
    "AL05": ("A table alias is defined but never used.", "Remove the alias, or use it in the query."),
    "AL06": ("An alias is too short or too long to be readable.", "Pick a descriptive alias."),
    "AL07": ("A table is aliased to a different name; this team avoids aliasing.", "Use the table name directly."),
    "AL08": ("Two columns in the select list end up with the same name.", "Give one of them a different alias."),
    "AL09": ("A column is aliased to its own name, which does nothing.", "Remove the redundant `AS name`."),
    "AM01": ("DISTINCT is combined with GROUP BY, which already makes rows unique.", "Remove DISTINCT."),
    "AM02": ("UNION on its own does not say whether duplicates are kept.", "Write UNION ALL (keep duplicates, faster) or UNION DISTINCT."),
    "AM03": ("ORDER BY mixes columns with and without an explicit ASC/DESC.", "Add ASC or DESC to every column in ORDER BY."),
    "AM04": ("The query uses SELECT *, so its output columns are not explicit.", "List the columns you need."),
    "AM05": ("A JOIN is written without INNER, LEFT, etc.", "Write INNER JOIN, LEFT JOIN, and so on."),
    "AM06": ("GROUP BY or ORDER BY mixes column names with position numbers.", "Use names everywhere, or numbers everywhere."),
    "AM07": ("The two sides of a set operation (UNION) select a different number of columns.", "Make both sides select the same columns."),
    "CP01": ("Keywords such as SELECT or FROM are written in inconsistent or unwanted case.", "Use the team's keyword case (set in Rules, default lower). Autofix handles this."),
    "CP02": ("Column and table names mix upper and lower case.", "Pick one case for identifiers. Autofix handles this."),
    "CP03": ("Function names mix upper and lower case.", "Pick one case for functions. Autofix handles this."),
    "CP04": ("Literals such as NULL, TRUE and FALSE mix upper and lower case.", "Pick one case. Autofix handles this."),
    "CP05": ("Data type names such as INT or VARCHAR mix upper and lower case.", "Pick one case. Autofix handles this."),
    "CV01": ("Both != and <> are used for not-equal.", "Use one form everywhere (usually `!=`)."),
    "CV02": ("COALESCE is preferred to the database-specific IFNULL or NVL.", "Replace IFNULL/NVL with COALESCE."),
    "CV03": ("The last item of the select list has (or lacks) a trailing comma, against the team's choice.", "Add or remove the final comma."),
    "CV04": ("COUNT(1) or COUNT(0) is used instead of COUNT(*).", "Use COUNT(*) for all rows."),
    "CV05": ("NULL is compared with = or !=, which is never true in SQL.", "Use IS NULL or IS NOT NULL."),
    "CV06": ("A statement is missing or has an inconsistent terminating semicolon.", "End the statement with a semicolon (dbt models usually have none, so exclude this rule)."),
    "CV07": ("A whole query is wrapped in unnecessary brackets.", "Remove the outer brackets."),
    "CV08": ("RIGHT JOIN is used; it is harder to read than LEFT JOIN.", "Swap the table order and use LEFT JOIN."),
    "CV09": ("A word on the team's blocked list is used.", "Replace it, or edit blocked_words in the config."),
    "CV10": ("String quotes are mixed (single and double).", "Use the same quote style throughout."),
    "CV11": ("Casts are written in mixed styles (CAST() and ::).", "Use one cast style."),
    "JJ01": ("Jinja tags such as {{ ref('x') }} have uneven spacing inside the braces.", "Write one space inside each brace: `{{ ref('x') }}`. Autofix handles this."),
    "LT01": ("Spaces are missing, doubled, or in the wrong place around an operator or comma.", "Fix the spacing. Autofix handles this."),
    "LT02": ("Indentation is wrong for this line.", "Re-indent to match the nesting. Autofix handles this."),
    "LT03": ("An operator is at the wrong end of a line.", "Move the operator to the start (or end) of the line, per the team's choice."),
    "LT04": ("A comma is at the wrong end of a line.", "Move the comma consistently to the start or end of the line."),
    "LT05": ("A line is longer than the team's maximum (max_line_length).", "Break the line, or raise max_line_length in Rules."),
    "LT06": ("A function name is separated from its brackets by a space.", "Write `count(*)`, not `count (*)`."),
    "LT07": ("A CTE's closing bracket is not on its own line.", "Put the closing bracket on a new line."),
    "LT08": ("There is no blank line after a CTE.", "Add a blank line between CTEs."),
    "LT09": ("Several select targets share one line.", "Put each selected column on its own line."),
    "LT10": ("SELECT DISTINCT is not on the same line as SELECT.", "Keep SELECT and DISTINCT on one line."),
    "LT11": ("Set operators such as UNION ALL are not on their own line.", "Put UNION ALL alone on a line between the queries."),
    "LT12": ("The file does not end with exactly one newline.", "End the file with a single newline. Autofix handles this."),
    "LT13": ("The file starts with blank lines or whitespace.", "Remove leading blank lines."),
    "LT14": ("A clause keyword (FROM, WHERE...) is not on its own line.", "Start the clause on a new line."),
    "LT15": ("There are too many blank lines in a row.", "Keep at most the allowed number of blank lines."),
    "RF01": ("A column or table reference points at something not in the query.", "Check the spelling, or add the missing table to FROM/JOIN."),
    "RF02": ("A column reference in a multi-table query is not qualified with its table.", "Write `orders.id`, not just `id`."),
    "RF03": ("References mix qualified and unqualified columns in one query.", "Qualify all columns, or none."),
    "RF04": ("An identifier uses a reserved keyword as its name.", "Rename it."),
    "RF05": ("An identifier has special characters, so it needs quoting.", "Rename it to letters, digits and underscores."),
    "RF06": ("Identifiers are quoted when they do not need to be.", "Remove the quotes."),
    "ST01": ("ELSE NULL does nothing: CASE returns NULL by default.", "Delete `ELSE NULL`."),
    "ST02": ("A simple CASE could be written as COALESCE.", "Use COALESCE(a, b)."),
    "ST03": ("A CTE is defined but never used.", "Delete the CTE, or select from it."),
    "ST04": ("A nested CASE could be flattened.", "Merge the inner WHEN branches into the outer CASE."),
    "ST05": ("A subquery is used in FROM or JOIN; CTEs read better.", "Move the subquery to a WITH clause."),
    "ST06": ("Select-list columns are not ordered simple-to-complex.", "Put plain columns first, then calculated ones."),
    "ST07": ("JOIN ... USING is used; the team prefers explicit ON.", "Rewrite with ON a.id = b.id."),
    "ST08": ("DISTINCT wraps its column in brackets, which does nothing extra.", "Write `distinct a`, not `distinct(a)`."),
    "ST09": ("The left side of a join condition is not in the order the tables appear.", "Write the earlier table first."),
    "ST10": ("A condition compares a constant with a constant.", "Remove or fix the comparison."),
    "ST11": ("A joined table is never used in the query.", "Remove the join."),
    "ST12": ("Two semicolons in a row.", "Remove the extra semicolon."),
    "TQ01": ("A name beginning with sp_ is used for a stored procedure.", "Pick another prefix."),
    "PRS": ("SQLFluff could not understand this SQL (a parse error), so no style rules ran on the broken part.", "Fix the syntax at this spot. If the SQL is valid for your warehouse, check the dialect in Rules."),
    "TMP": ("The Jinja templating failed, so the file could not be turned into SQL.", "Check the {{ }} and {% %} blocks, macros and variables. With the dbt templater, check the connection."),
    "LXR": ("SQLFluff could not read a piece of this file as SQL.", "Look for odd characters or an unclosed quote or comment."),
}
GROUP_HELP = {
    "AL": ("An aliasing rule: how tables and columns are renamed in the query.", "Follow the message, or relax this rule in Rules."),
    "AM": ("An ambiguity rule: the SQL could mean more than one thing.", "Make the intent explicit."),
    "CP": ("A capitalisation rule.", "Autofix can apply the team's case."),
    "CV": ("A convention rule: one preferred way to write something.", "Rewrite it the preferred way."),
    "JJ": ("A Jinja style rule.", "Tidy the template tags. Autofix can do this."),
    "LT": ("A layout rule about spacing, line breaks and indentation.", "Autofix can usually fix this."),
    "RF": ("A reference rule about how columns and tables are named.", "Follow the message."),
    "ST": ("A structure rule: a simpler way to write the query exists.", "Follow the message."),
    "TQ": ("A T-SQL rule.", "Follow the message."),
}
UNFIXABLE_NOTE = "This one needs a human; SQLFluff cannot fix it automatically."


def help_for(code: str | None, fixable: bool = False) -> dict[str, str]:
    code = code or ""
    why, fix = RULE_HELP.get(code) or RULE_HELP.get(code[:3]) or GROUP_HELP.get(code[:2]) or (
        "A SQLFluff style rule.", "Follow the message, or relax this rule in Rules.")
    if not fixable and "Autofix" in fix:
        fix = fix.replace(" Autofix handles this.", "").replace("Autofix can usually fix this.", "Fix it by hand.")
    return {"explain": why, "hint": fix + ("" if fixable else " " + UNFIXABLE_NOTE),
            "docs": DOCS + code if re.match(r"^[A-Z]{2}\d{2}$", code) else ""}


@functools.lru_cache(maxsize=1)
def _catalog_for(exe: str) -> tuple[dict[str, Any], ...]:
    out = subprocess.run([exe, "rules"], capture_output=True, text=True, timeout=60).stdout
    rules: list[dict[str, Any]] = []
    for line in out.splitlines():
        m = re.match(r"^([A-Z]{2}\d{2}): \[([\w.]+)\] (.*?)\s*$", line)
        if m:
            rules.append({"code": m[1], "name": m[2], "summary": m[3], "group": m[1][:2]})
    return tuple(rules)


def catalog(exe: str) -> list[dict[str, Any]]:
    """Every rule SQLFluff knows, with our explanation and fix hint."""
    return [{**r, **help_for(r["code"], fixable=True)} for r in _catalog_for(exe)]


# ---- the config file ------------------------------------------------------------------------------

def _parser(text: str) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None, delimiters=("=",), comment_prefixes=("#", ";"),
                                   inline_comment_prefixes=None, strict=False)
    cp.optionxform = str  # type: ignore[assignment,method-assign]
    cp.read_string(text)
    return cp


def _list(value: str | None) -> list[str]:
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def parse(text: str) -> dict[str, Any]:
    """The form's view of a .sqlfluff file. Anything the form does not know stays in the raw text."""
    cp = _parser(text)
    top = cp["sqlfluff"] if cp.has_section("sqlfluff") else {}
    kw = "sqlfluff:rules:capitalisation.keywords"
    return {
        "dialect": top.get("dialect", ""), "templater": top.get("templater", "jinja"),
        "max_line_length": int(top.get("max_line_length") or 80),
        "tab_space_size": int(cp.get("sqlfluff:indentation", "tab_space_size", fallback="4") or 4),
        "keyword_case": cp.get(kw, "capitalisation_policy", fallback="consistent"),
        "exclude_rules": _list(top.get("exclude_rules")), "rules": _list(top.get("rules")),
    }


def apply(text: str, s: dict[str, Any]) -> str:
    """Write the form's values into the file, keeping every other section and key."""
    cp = _parser(text)

    def put(section: str, key: str, value: Any) -> None:
        if not cp.has_section(section):
            cp.add_section(section)
        if value in (None, "", []):
            cp.remove_option(section, key)
        else:
            cp.set(section, key, ",".join(value) if isinstance(value, list) else str(value))

    put("sqlfluff", "dialect", s.get("dialect"))
    put("sqlfluff", "templater", s.get("templater") or "jinja")
    put("sqlfluff", "max_line_length", s.get("max_line_length"))
    put("sqlfluff", "exclude_rules", s.get("exclude_rules") or [])
    put("sqlfluff", "rules", s.get("rules") or [])
    put("sqlfluff:indentation", "tab_space_size", s.get("tab_space_size"))
    put("sqlfluff:rules:capitalisation.keywords", "capitalisation_policy", s.get("keyword_case"))
    if (s.get("templater") or "jinja") == "jinja" and not cp.has_option("sqlfluff:templater:jinja", "apply_dbt_builtins"):
        put("sqlfluff:templater:jinja", "apply_dbt_builtins", "True")
    out = io.StringIO()
    cp.write(out)
    return out.getvalue().strip() + "\n"


def check_settings(s: dict[str, Any], exe: str, dialects: set[str]) -> None:
    if s.get("dialect") and s["dialect"] not in dialects:
        raise ValueError(f"Unknown SQL dialect {s['dialect']!r}")
    if (s.get("templater") or "jinja") not in TEMPLATERS:
        raise ValueError(f"The templater is one of {', '.join(TEMPLATERS)}")
    if s.get("keyword_case") and s["keyword_case"] not in KEYWORD_CASES:
        raise ValueError(f"Keyword case is one of {', '.join(KEYWORD_CASES)}")
    for key, lo, hi in (("max_line_length", 20, 1000), ("tab_space_size", 1, 16)):
        if s.get(key) is not None and not lo <= int(s[key]) <= hi:
            raise ValueError(f"{key.replace('_', ' ').capitalize()} is between {lo} and {hi}")
    known = {r["code"] for r in _catalog_for(exe)}
    groups = {r["group"] for r in _catalog_for(exe)} | {"all", "core", "aliasing", "ambiguous", "capitalisation",
                                                         "convention", "jinja", "layout", "references",
                                                         "structure", "tsql"}
    for key in ("exclude_rules", "rules"):
        for code in s.get(key) or []:
            if code not in known and code not in groups and not re.match(r"^[a-z]+(\.[a-z_]+)?$", code):
                raise ValueError(f"{code!r} is not a SQLFluff rule")


def validate_text(text: str, exe: str, cwd: str, env: dict[str, str]) -> None:
    """Let SQLFluff itself judge the file: lint a one-line query with it. Raises ValueError on a bad config."""
    try:
        _parser(text)
    except configparser.Error as exc:
        raise ValueError(f"The file is not valid config text: {exc}") from exc
    probe = re.sub(r"(?m)^templater\s*=\s*dbt\s*$", "templater = jinja", text)  # the dbt templater needs a warehouse
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / CONFIG).write_text(probe)
        extra = [] if re.search(r"(?m)^dialect\s*=", probe) else ["--dialect", "ansi"]
        res = subprocess.run([exe, "lint", "-", "--config", str(Path(tmp) / CONFIG), "--format", "json", "--nofail", *extra],
                             input="select 1 as a\n", capture_output=True, text=True, cwd=cwd, env=env, timeout=60)
    err = "\n".join(ln for ln in res.stderr.splitlines() if ln.strip() and "WARNING" not in ln)
    if res.returncode not in (0, 1) or ("rror" in err and not res.stdout.strip().startswith("[")):
        raise ValueError("SQLFluff did not accept this config: " + (err.splitlines()[-1][:300] if err else "unknown error"))


@functools.lru_cache(maxsize=1)
def dialects(exe: str) -> tuple[str, ...]:
    out = subprocess.run([exe, "dialects"], capture_output=True, text=True, timeout=60).stdout
    return tuple(m[1] for m in re.finditer(r"(?m)^(\w+):", out))
