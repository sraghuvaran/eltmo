"""Rolling back a release: a pull request that undoes it, and keeping what was undone from coming back.

Nothing here changes an environment's branch directly. `open_pull_requests` puts the opposite of a release on a new
branch, cut from the environment's branch as it is now, and opens a pull request into it, so the usual review and
checks apply. It can undo only that release, or that release and everything after it. Where the same change is
still on the branches below (Staging, for a Production release), it opens a pull request there too.

Code goes back; data does not. Rows that jobs wrote, tables that models built and snapshots stay as they are until
something builds them again. `data_notes` says what that means for the files at hand.

A change that was undone in Production but is still in Staging would return with the next promotion. `holds` finds
those, and promoting or merging then asks first (`check`). It compares contents, not history, so it holds whether
pull requests are merged, squashed or rebased.
"""
from __future__ import annotations

import logging
import re
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from . import environments, git_ops, store
from .git_ops import GitError

log = logging.getLogger("eltmo.rollbacks")
SCOPES = ("only", "since")
_INCREMENTAL = re.compile(r"materialized\s*=\s*['\"]incremental['\"]")


class BringsBack(GitError):
    """Moving this code would return something that was rolled back. The person can say they mean it."""


# ---- git ---------------------------------------------------------------------------------------------

def repo(project: dict[str, Any], env: dict[str, Any], *branches: str) -> Path:
    """The environment's checkout, with its own branch and the given ones fetched."""
    root = git_ops.repo_root(environments.deploy_view(project, env))
    if not root or not env.get("branch"):
        raise GitError(f"{env['name']} has no git branch, so there is nothing to roll back")
    for branch in dict.fromkeys([env["branch"], *branches]):
        git_ops.fetch_recent(root, branch, 10)
    return root


def _rev(root: Path, what: str) -> str:
    return git_ops.git(["rev-parse", "--verify", "--quiet", f"{what}^{{commit}}"], root).strip()


def _tree(root: Path, commit: str) -> str:
    """The tree of a commit (a tree is its own)."""
    return git_ops.git(["rev-parse", f"{commit}^{{tree}}"], root).strip()


def _has(root: Path, commit: str) -> bool:
    try:
        return bool(_rev(root, commit))
    except GitError:
        return False


def _is_ancestor(root: Path, old: str, new: str) -> bool:
    try:
        git_ops.git(["merge-base", "--is-ancestor", old, new], root)
        return True
    except GitError:
        return False


def _merge_tree(root: Path, ours: str, theirs: str) -> tuple[str | None, list[str]]:
    """The tree two commits merge to as GitHub would do it, or the files they conflict in. Touches no checkout."""
    res = subprocess.run(["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", ours, theirs], cwd=root,
                         capture_output=True, text=True, timeout=120)
    lines = res.stdout.split("\n")
    if res.returncode == 0:
        return lines[0].strip(), []
    if res.returncode == 1:
        return None, sorted({ln for ln in lines[1:] if ln.strip()})
    raise GitError(res.stderr.strip() or "git could not compare the two versions")


Blob = tuple[str, str]  # mode and id
_ABSENT = "0" * 40


def _changed(root: Path, old: str, new: str) -> dict[str, tuple[Blob | None, Blob | None]]:
    """Path -> what it was and what it became. A renamed file counts as one removed and one added: small models look
    so alike that git would pair unrelated ones."""
    parts = git_ops.git(["diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", f"{old}^{{tree}}", f"{new}^{{tree}}"], root).split("\0")
    out: dict[str, tuple[Blob | None, Blob | None]] = {}
    for meta, path in zip(parts[::2], parts[1::2]):
        mode0, mode1, id0, id1, _ = meta.lstrip(":").split(" ")
        out[path] = (None if id0 == _ABSENT else (mode0, id0), None if id1 == _ABSENT else (mode1, id1))
    return out


def _blobs(root: Path, tree: str) -> dict[str, Blob]:
    out: dict[str, Blob] = {}
    for line in git_ops.git(["ls-tree", "-r", "-z", tree], root).split("\0"):
        if line:
            meta, _, path = line.partition("\t")
            mode, _, sha = meta.split(" ")
            out[path] = (mode, sha)
    return out


def _merge_file(root: Path, ours: str, base: str, theirs: str) -> str | None:
    """Three versions of a file merged into a new blob, or None when their lines collide."""
    with tempfile.TemporaryDirectory() as tmp:
        names = [Path(tmp) / n for n in ("ours", "base", "theirs")]
        for name, sha in zip(names, (ours, base, theirs)):
            name.write_bytes(subprocess.run(["git", "cat-file", "blob", sha], cwd=root, capture_output=True, check=True, timeout=60).stdout)
        res = subprocess.run(["git", "merge-file", "-p", "-q", *map(str, names)], capture_output=True, timeout=60)
        if res.returncode != 0:  # the number of conflicts, or an error for a binary file
            return None
        names[0].write_bytes(res.stdout)
        return git_ops.git(["hash-object", "-w", "--no-filters", str(names[0])], root).strip()


def undo(root: Path, old: str, new: str, onto: str) -> tuple[str | None, list[str]]:
    """The code at `onto` without the change that went from `old` to `new`: its tree, or the files where later
    changes are in the way. File by file on contents, so the branches' histories do not matter."""
    here = _blobs(root, onto)
    edits: dict[str, Blob | None] = {}
    conflicts = []
    for path, (was, became) in _changed(root, old, new).items():
        now = here.get(path)
        if now == was:
            continue
        if now == became:
            edits[path] = was
        elif now and was and became and (merged := _merge_file(root, now[1], became[1], was[1])):
            if merged != now[1]:
                edits[path] = (now[0], merged)
        else:
            conflicts.append(path)
    if conflicts:
        return None, sorted(conflicts)
    if not edits:
        return _tree(root, onto), []
    with tempfile.TemporaryDirectory() as tmp:
        index = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git_ops.git(["read-tree", _tree(root, onto)], root, extra_env=index)
        for start in range(0, len(edits), 200):
            args = []
            for path, blob in list(edits.items())[start:start + 200]:
                args += ["--cacheinfo", f"{blob[0]},{blob[1]},{path}"] if blob else ["--force-remove", path]
            git_ops.git(["update-index", "--add", *args], root, extra_env=index)
        return git_ops.git(["write-tree"], root, extra_env=index).strip(), []


def _names(root: Path, old: str, new: str) -> list[str]:
    return [p for p in git_ops.git(["diff", "--name-only", "--no-renames", "-z", old, new], root).split("\0") if p]


def _show(root: Path, tree: str, path: str) -> str:
    try:
        return git_ops.git(["show", f"{tree}:{path}"], root)
    except (GitError, UnicodeDecodeError):
        return ""


# ---- what a roll back would do -----------------------------------------------------------------------

def _list(names: list[str], most: int = 6) -> str:
    more = f" and {len(names) - most} more" if len(names) > most else ""
    return ", ".join(names[:most]) + more


def data_notes(root: Path, head: str, tree: str) -> list[str]:
    """What rolling the code back leaves as it is in the warehouse, for the files it changes."""
    from .releases import _files, classify_files

    files = _files(root, head, tree)
    kinds = classify_files(files)
    empty: dict[str, list[str]] = {"added": [], "changed": [], "removed": []}
    models, seeds, snapshots, loads, jobs = (kinds.get(k, empty) for k in ("model", "seed", "snapshot", "pipeline", "job"))
    notes = []
    growing = sorted(Path(f["path"]).stem for f in files if f["status"] == "M" and f["path"].endswith(".sql")
                     and (_INCREMENTAL.search(_show(root, tree, f["path"])) or _INCREMENTAL.search(_show(root, head, f["path"]))))
    rebuilt = [m for m in [*models["changed"], *models["added"], *seeds["changed"], *seeds["added"]] if m not in growing]
    if rebuilt:
        notes.append(f"{_list(rebuilt)}: today's rows stay until a job builds this again.")
    if growing:
        notes.append(f"{_list(growing)}: incremental, so rows already written stay even after a normal run. Run with full refresh to correct them.")
    if gone := [*models["removed"], *seeds["removed"]]:
        notes.append(f"{_list(gone)}: no longer built, but what is in the warehouse stays until someone drops it.")
    if snaps := [n for b in snapshots.values() for n in b]:
        notes.append(f"{_list(snaps)}: snapshot rows already recorded stay.")
    if pipelines := [n for b in loads.values() for n in b]:
        notes.append(f"{_list(pipelines)}: rows these pipelines already loaded stay.")
    if changed_jobs := [n for b in jobs.values() for n in b]:
        notes.append(f"{_list(changed_jobs)}: these jobs go back to how they were, or are paused if the release added them.")
    return notes


def _later(rel: dict[str, Any]) -> list[dict[str, Any]]:
    """The releases of the same environment that came after this one, oldest first."""
    rows = store.list_releases(rel["project_id"], [rel["environment_id"]], since=rel["released_at"], limit=500)
    return [r for r in reversed(rows) if (r["released_at"], r["id"]) > (rel["released_at"], rel["id"])]


def called(rel: dict[str, Any]) -> str:
    """A release by what it brought: two of them on one day have the same title."""
    if rel.get("edited"):
        return rel["title"]
    changes = [e["title"] for e in (rel.get("data") or {}).get("entries") or []]
    return f"“{changes[0]}”" + (f" and {len(changes) - 1} more" if len(changes) > 1 else "") if changes else rel["title"]


def _others(project: dict[str, Any], env: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The environments with a branch of their own below this one (nearest first) and above it."""
    envs = [e for e in store.list_environments(project["id"]) if e["kind"] != "development" and e.get("branch")]
    at = next((i for i, e in enumerate(envs) if e["id"] == env["id"]), 0)
    other = [e for e in envs if e["branch"] != env["branch"]]
    return [e for e in reversed(envs[:at]) if e in other], [e for e in envs[at + 1:] if e in other]


def _option(root: Path, head: str, old: str, new: str) -> dict[str, Any]:
    from .releases import _files, classify_files

    tree, conflicts = undo(root, old, new, head)
    if not tree:
        return {"ok": False, "tree": None, "conflicts": conflicts, "files": {}, "paths": 0, "notes": []}
    files = _files(root, head, tree)
    return {"ok": bool(files), "tree": tree, "conflicts": [], "files": classify_files(files), "paths": len(files),
            "notes": data_notes(root, head, tree)}


def preview(project: dict[str, Any], rel: dict[str, Any]) -> dict[str, Any]:
    """What rolling a release back would change, on its own and together with everything after it."""
    env = store.get_environment(rel["environment_id"])
    if not env:
        raise GitError("The environment no longer exists")
    old, new = rel.get("from_sha"), rel["to_sha"]
    if not old:
        raise GitError(f"This is the first version Eltmo saw in {env['name']}, so there is nothing to go back to")
    below, above = _others(project, env)
    root = repo(project, env, *(e["branch"] for e in [*below, *above]))
    head = _rev(root, f"origin/{env['branch']}")
    if not (_has(root, old) and _has(root, new) and _is_ancestor(root, new, head)):
        raise GitError(f"This version is no longer part of {env['branch']}, so it cannot be rolled back from here")
    later = _later(rel)
    only = _option(root, head, old, new)
    if only["conflicts"]:
        only["in_the_way"] = [{"id": r["id"], "title": called(r)} for r in later
                              if r.get("from_sha") and _has(root, r["from_sha"]) and _has(root, r["to_sha"])
                              and set(_names(root, r["from_sha"], r["to_sha"])) & set(only["conflicts"])]
    since = _option(root, head, old, head) if new != head and _is_ancestor(root, old, head) else None
    return {"release": {"id": rel["id"], "title": called(rel)}, "environment": {"id": env["id"], "name": env["name"], "branch": env["branch"]},
            "head": head, "only": only, "since": since, "later": [{"id": r["id"], "title": called(r)} for r in later],
            "below": [{"id": e["id"], "name": e["name"], **_state(root, e, old, new)} for e in below],
            "above": [e["name"] for e in above if _state(root, e, old, new)["state"] == "there"]}


def _state(root: Path, env: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    """Whether another environment's branch still has the change: there, gone, or unclear (its files changed since)."""
    head = f"origin/{env['branch']}"
    tree, conflicts = undo(root, old, new, head)
    if not tree:
        return {"state": "unclear", "conflicts": conflicts}
    return {"state": "gone" if tree == _tree(root, head) else "there", "conflicts": []}


# ---- opening the pull requests -----------------------------------------------------------------------

def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.")


def _pull_request(project: dict[str, Any], env: dict[str, Any], root: Path, tree: str, rel_id: int, title: str, body: str) -> dict[str, Any]:
    from . import github_flow

    head = _rev(root, f"origin/{env['branch']}")
    branch = git_ops.valid_branch(f"rollback/{_slug(env['branch'])}-release-{rel_id}-{secrets.token_hex(3)}")
    commit = git_ops.git(["-c", "user.name=Eltmo", "-c", "user.email=eltmo@localhost", "commit-tree", tree, "-p", head, "-m", title], root).strip()
    git_ops.git(["push", "--quiet", "origin", f"{commit}:refs/heads/{branch}"], root, network=True, timeout=180)
    try:
        pr = github_flow.create_pr(project, title, body, env["branch"], head=branch)
    except GitError as exc:
        raise GitError(f"The branch {branch} is on GitHub, but the pull request could not be opened: {exc}") from exc
    return {"environment": env["name"], "branch": branch, "number": pr.get("number"), "url": pr.get("url") or pr.get("compare_url"),
            "manual": bool(pr.get("manual"))}


def _body(project: dict[str, Any], rel: dict[str, Any], env: dict[str, Any], option: dict[str, Any], later: list[dict[str, Any]], reason: str) -> str:
    lines = [f"Rolls back **{rel['title']}** in {env['name']}" + (f", and the {len(later)} release{'s' if len(later) != 1 else ''} after it" if later else "") + "."]
    if reason:
        lines += ["", f"**Why:** {reason}"]
    changes = [e["title"] for r in [rel, *later] for e in (r.get("data") or {}).get("entries") or []]
    if changes:
        lines += ["", "Undoes:", "", *[f"* {t}" for t in changes[:40]]]
    lines += ["", "**This puts the code back, not the data.** Merging runs nothing by itself, except jobs set to run when the branch changes."]
    lines += ["", *[f"* {n}" for n in option["notes"]]] if option["notes"] else []
    return "\n".join(lines)


def _refuse_second(project: dict[str, Any], rel: dict[str, Any]) -> None:
    from . import github_flow

    before = by_release(project["id"]).get(rel["id"])
    number = ((before or {}).get("pull") or {}).get("number")
    if not before or before["state"] != "open" or not number:
        return
    try:
        still_open = any(p["number"] == number for p in github_flow.list_prs(project, "open")["pulls"])
    except GitError:
        return
    if still_open:
        raise GitError(f"Pull request #{number} already rolls this release back. Merge or close it first")


def open_pull_requests(project: dict[str, Any], rel: dict[str, Any], scope: str, below: bool, reason: str, username: str | None) -> dict[str, Any]:
    """Open the pull request that undoes a release, and one for each lower environment that still has the change."""
    from . import github_flow

    if scope not in SCOPES:
        raise GitError("Choose to roll back only this release, or this release and everything after it")
    if not git_ops.has_git_access(github_flow.repo_of(project)):
        raise GitError("Eltmo has no way to push to GitHub yet. Ask an admin to add the deploy key or connect the GitHub App in Settings")
    _refuse_second(project, rel)
    plan = preview(project, rel)
    option = plan[scope]
    env = store.get_environment(rel["environment_id"])
    assert env
    if not option or not option["ok"]:
        if option and option["conflicts"]:
            raise GitError(f"Later changes touch the same lines ({_list(option['conflicts'])}), so this release cannot be undone on its own. "
                           "Roll back the later release first, or roll back this one and everything after it.")
        raise GitError(f"{env['name']} no longer has this change, so there is nothing to roll back")
    lower, _ = _others(project, env)
    root = repo(project, env)
    old, new = rel["from_sha"], rel["to_sha"] if scope == "only" else plan["head"]
    later = _later(rel) if scope == "since" else []
    title = f"Roll back {rel['title']}" + (" and everything after it" if later else "")
    reason = reason.strip()[:2000]
    main = _pull_request(project, env, root, option["tree"], rel["id"], title, _body(project, rel, env, option, later, reason))
    data: dict[str, Any] = {"title": title, "name": called(rel) + (" and everything after it" if later else ""), "reason": reason, "paths": _names(root, old, new)[:2000], "pull": main, "below": [],
                            "releases": [rel["id"], *(r["id"] for r in later)]}
    # recorded before the other environments are tried: this pull request exists whatever happens next
    row = store.create_rollback(project_id=project["id"], environment_id=env["id"], release_id=rel["id"], scope=scope,
                                from_sha=old, to_sha=new, data=data, opened_by=username, opened_at=store.now())
    for e in lower if below else []:
        try:
            tree, conflicts = undo(root, old, new, f"origin/{e['branch']}")
            if not tree:
                data["below"].append({"environment": e["name"], "problem": f"{e['name']} has newer changes to the same lines ({_list(conflicts)}). Undo it there by hand."})
            elif tree != _tree(root, f"origin/{e['branch']}"):
                text = _body(project, rel, e, {"notes": data_notes(root, _rev(root, f"origin/{e['branch']}"), tree)}, later, reason)
                text += f"\n\nThis is the same change being rolled back in {env['name']}, so it does not return with the next promotion."
                data["below"].append(_pull_request(project, e, root, tree, rel["id"], f"{title}, in {e['name']}", text))
        except GitError as exc:
            data["below"].append({"environment": e["name"], "problem": str(exc)})
    store.update_rollback(row["id"], data=data)
    return {**row, "data": data}


# ---- keeping it from coming back ---------------------------------------------------------------------

def settle(project: dict[str, Any], env: dict[str, Any], root: Path, head: str) -> list[dict[str, Any]]:
    """Note which rollbacks have reached the environment's branch, and which undone changes are back on it.
    Returns the rollbacks in force."""
    active = []
    for r in store.list_rollbacks(project["id"], env["id"]):
        if r["returned_at"] or not (_has(root, r["from_sha"]) and _has(root, r["to_sha"])):
            continue
        tree, _ = undo(root, r["from_sha"], r["to_sha"], head)
        undone = tree == _tree(root, head)
        if not r["done_at"]:
            if undone:
                r.update(done_at=store.now(), done_sha=head)
                store.update_rollback(r["id"], done_at=r["done_at"], done_sha=head)
        elif not undone:
            # its lines changed so much that git cannot tell: then it is back once someone chose to send it again
            moved = set(_names(root, r["done_sha"], head)) & set(r["data"].get("paths") or []) if r["allowed"] else set()
            if tree or moved:
                store.update_rollback(r["id"], returned_at=store.now())
                continue
        if r["done_at"]:
            active.append(r)
    return active


_held: dict[int, tuple[tuple, list[dict[str, Any]]]] = {}  # environment id -> the last answer, for the Deploy page that asks every few seconds


def holds(project: dict[str, Any], env: dict[str, Any], root: Path, after: str) -> list[dict[str, Any]]:
    """The rollbacks that would be reversed if the environment's code became `after` (a commit or tree)."""
    head = _rev(root, f"origin/{env['branch']}")

    def question() -> tuple:  # the answer only changes with one of these
        return head, _tree(root, after), tuple((r["id"], r["done_at"], r["allowed"], r["returned_at"]) for r in store.list_rollbacks(project["id"], env["id"]))

    last = _held.get(env["id"])
    if last and last[0] == question():
        return last[1]
    out = _find_holds(project, env, root, head, after)
    _held[env["id"]] = (question(), out)
    return out


def _find_holds(project: dict[str, Any], env: dict[str, Any], root: Path, head: str, after: str) -> list[dict[str, Any]]:
    out = []
    for r in settle(project, env, root, head):
        differ = sorted(set(_names(root, head, after)) & set(r["data"].get("paths") or []))
        if not differ:
            continue
        tree, _ = undo(root, r["from_sha"], r["to_sha"], after)
        if tree != _tree(root, after):
            out.append({**r, "differ": differ})
    return out


def _refuse(env: dict[str, Any], held: list[dict[str, Any]], source: str) -> BringsBack:
    names = _list([r["data"]["name"] for r in held], 3)
    files = _list(sorted({Path(p).name for r in held for p in r["differ"]}))
    pulls = [f"#{b['number']} into {b['environment']}" for r in held for b in r["data"].get("below") or [] if b.get("number")]
    fix = f"Merge the pull request that undoes it there too ({', '.join(pulls)})" if pulls else f"Undo it in {source} too"
    return BringsBack(f"This would bring back what was rolled back from {env['name']}: {names} ({files}). "
                      f"{fix}, or send it again if it has been fixed.")


def check_promotion(project: dict[str, Any], lower: dict[str, Any], upper: dict[str, Any], allow: bool) -> set[str]:
    """Stop a promotion that would return a rolled back change, unless the person said to. Returns the files it may return."""
    if not store.list_rollbacks(project["id"], upper["id"]):
        return set()
    env = store.get_environment(upper["id"])
    assert env
    root = repo(project, env, lower["branch"])
    held = holds(project, env, root, f"origin/{lower['branch']}")
    return _allowed(env, held, lower["name"], allow)


def check_merge(project: dict[str, Any], env: dict[str, Any], number: int, head: str, allow: bool) -> None:
    """The same for merging any pull request into the environment, on what the merge would really result in."""
    if head.startswith("rollback/") or not store.list_rollbacks(project["id"], env["id"]):
        return
    root = repo(project, env)
    try:
        git_ops.git(["fetch", "--quiet", "origin", f"refs/heads/{head}"], root, network=True, timeout=60)
    except GitError:  # from a fork
        git_ops.git(["fetch", "--quiet", "origin", f"refs/pull/{number}/head"], root, network=True, timeout=60)
    tree, _ = _merge_tree(root, _rev(root, f"origin/{env['branch']}"), _rev(root, "FETCH_HEAD"))
    if tree:  # else GitHub refuses the merge because of the conflict
        _allowed(env, holds(project, env, root, tree), "the branch it comes from", allow)


def _allowed(env: dict[str, Any], held: list[dict[str, Any]], source: str, allow: bool) -> set[str]:
    if held and not allow:
        raise _refuse(env, held, source)
    for r in held:
        store.update_rollback(r["id"], allowed=True)
    return {p for r in held for p in r["differ"]}


def by_release(project_id: int) -> dict[int, dict[str, Any]]:
    """For the Releases page: the latest rollback of each release, if any."""
    out: dict[int, dict[str, Any]] = {}
    for r in store.list_rollbacks(project_id):
        state = "returned" if r["returned_at"] else "done" if r["done_at"] else "open"
        for rid in r["data"].get("releases") or [r["release_id"]]:
            out.setdefault(rid, {"id": r["id"], "state": state, "by": r["opened_by"], "at": r["done_at"] or r["opened_at"],
                                 "reason": r["data"].get("reason") or "", "pull": r["data"].get("pull"), "below": r["data"].get("below") or []})
    return out
