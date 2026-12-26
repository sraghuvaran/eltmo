"""Git workflow for developers: branches, changes, diffs, commits, push, pull and pull requests.

Works on any project that lives in a git repository (cloned by the app or an existing
checkout). For GitHub over HTTPS, a personal access token from Settings is sent as an
HTTP header for each network command; it is never written to the repository config.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import auth, config, github_access, store, vault

GITHUB_URL = re.compile(r"github\.com[:/](?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$")


class GitError(ValueError):
    pass


def github_token() -> str | None:
    """The signed-in user's own GitHub token, else the shared token from Settings."""
    return auth.user_github_token(auth.current_user()) or vault.decrypt(store.get_setting("github_token"))


def _identity() -> tuple[str | None, str | None]:
    user = auth.current_user()
    if user.get("id"):
        email = user.get("email") or (f"{user['github_login']}@users.noreply.github.com"
                                      if user.get("github_login") else None)
        return user.get("name") or user.get("username"), email
    return store.get_setting("git_author_name"), store.get_setting("git_author_email")


def _repo_for(args: list[str], cwd: str | Path | None) -> tuple[str, str] | None:
    """Which GitHub repository a network command is about: a URL among its arguments (clone, ls-remote),
    else the origin remote of the checkout it runs in."""
    for arg in args:
        m = GITHUB_URL.search(arg) if "github.com" in arg else None
        if m:
            return m["owner"], m["repo"]
    if cwd:
        try:
            res = subprocess.run(["git", "config", "--get", "remote.origin.url"], cwd=cwd, capture_output=True,
                                 text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        return github_repo(res.stdout.strip() or None)
    return None


def api_token(repo: tuple[str, str] | None = None) -> str | None:
    """Token for GitHub's API: the connected GitHub App on this repository first, else the person's own
    token, else the shared one."""
    if repo:
        token = github_access.installation_token(*repo)
        if token:
            return token
    return github_token()


def network_setup(args: list[str], cwd: str | Path | None) -> tuple[list[str], dict[str, str]]:
    """Config flags and environment for a command that talks to the remote. A deploy key for the repository
    wins (git goes over SSH); then the GitHub App; then a personal or shared token over HTTPS."""
    repo = _repo_for(args, cwd)
    if repo:
        ssh = github_access.ssh_env(*repo)
        if ssh:
            return ["-c", "url.git@github.com:.insteadOf=https://github.com/"], ssh
    token = api_token(repo)
    if not token:
        return [], {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"], {}


def has_git_access(repo: tuple[str, str] | None) -> bool:
    return bool((repo and (github_access.ssh_env(*repo) or github_access.installation_token(*repo))) or github_token())


_NO_CREDS = re.compile(r"could not read (?:Username|Password)|terminal prompts disabled|Authentication failed|Invalid username or password|"
                       r"Permission to .* denied|HTTP Basic: Access denied", re.I)


def _friendly(msg: str) -> str:
    """Git's raw 'terminal prompts disabled' means no GitHub credentials: say how to fix it."""
    if msg and _NO_CREDS.search(msg):
        return (f"{msg}\n\nGitHub did not accept Eltmo's credentials for this repository. "
                "Connect your GitHub account under Account (it needs access to the repository), "
                "or ask an admin to set the GitHub token.")
    return msg


def _env() -> dict[str, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    name, email = _identity()
    if name:
        env["GIT_AUTHOR_NAME"] = env["GIT_COMMITTER_NAME"] = name
    if email:
        env["GIT_AUTHOR_EMAIL"] = env["GIT_COMMITTER_EMAIL"] = email
    return env


def git(args: list[str], cwd: str | Path | None, network: bool = False, timeout: int = 120,
        extra_env: dict[str, str] | None = None) -> str:
    net_args, net_env = network_setup(args, cwd) if network else ([], {})
    cmd = ["git", *net_args, *args]
    try:
        res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                             env={**_env(), **net_env, **(extra_env or {})})
    except FileNotFoundError as exc:
        raise GitError("git is not installed on the server") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} timed out") from exc
    if args and args[0] == "push":
        invalidate_fetches()
    if res.returncode != 0:
        msg = (res.stderr or res.stdout).strip()
        raise GitError(_friendly(_scrub(msg)) or f"git {args[0]} failed")
    return res.stdout


_fetched: dict[tuple[str, str], float] = {}
_fetched_lock = threading.Lock()


def fetch_recent(root: str | Path, branch: str, max_age: float = 20, timeout: int = 60) -> None:
    """`git fetch origin <branch>`, skipped when the same fetch finished less than max_age seconds ago.
    Pages that only read (Deploy, Git status) reload often; each fetch is a network round trip to GitHub."""
    key = (str(root), branch)
    with _fetched_lock:
        if time.monotonic() - _fetched.get(key, -1e9) < max_age:
            return
    # the full refspec, so origin/<branch> moves even in a checkout that was cloned with a single branch
    git(["fetch", "--quiet", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}"], root, network=True, timeout=timeout)
    with _fetched_lock:
        _fetched[key] = time.monotonic()


def invalidate_fetches() -> None:
    """Something changed on the remote (a push, a merge): the next read must fetch again."""
    with _fetched_lock:
        _fetched.clear()


def _scrub(text: str) -> str:
    return re.sub(r"(basic|token)\s+[A-Za-z0-9+/=_-]{12,}", r"\1 ***", text, flags=re.I)


_roots: dict[str, Path] = {}


def repo_root(project: dict[str, Any]) -> Path | None:
    """The folder of the repository the project is in. Nearly every request asks, so git is asked only once for as
    long as that repository is there and no other one starts between it and the project."""
    path = Path(project["path"])
    real = path.resolve()
    nearest = next((p for p in (real, *real.parents) if (p / ".git").exists()), None)
    if not nearest:
        return None
    root = _roots.get(str(path))
    if root and root.resolve() == nearest:
        return root
    try:
        root = Path(git(["rev-parse", "--show-toplevel"], project["path"]).strip())
    except GitError:
        return None
    _roots[str(path)] = root
    return root


def _root(project: dict[str, Any]) -> Path:
    root = repo_root(project)
    if not root:
        raise GitError("This project is not in a git repository")
    return root


def valid_branch(name: str) -> str:
    name = name.strip()
    if not name or name.startswith("-"):
        raise GitError("Enter a branch name")
    try:
        git(["check-ref-format", "--branch", name], None)
    except GitError as exc:
        raise GitError(f"'{name}' is not a valid branch name") from exc
    return name


def github_repo(remote_url: str | None) -> tuple[str, str] | None:
    if not remote_url:
        return None
    m = GITHUB_URL.search(remote_url)
    return (m.group("owner"), m.group("repo")) if m else None


def status(project: dict[str, Any]) -> dict[str, Any]:
    root = repo_root(project)
    if not root:
        return {"is_repo": False}
    # every page asks for this, so it is few commands: one gives the branch, its upstream, the stashes and the files
    lines = git(["status", "--porcelain=v1", "--branch", "--untracked-files=all"], root).splitlines()
    branch, upstream, ahead, behind = _branch_line(lines[0])
    try:
        remote = git(["remote", "get-url", "origin"], root).strip()
    except GitError:
        remote = None
    files = []
    project_rel = Path(project["path"]).resolve().relative_to(root.resolve())
    for line in lines[1:]:
        code, path = line[:2], line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip('"')
        files.append({
            "path": path,
            "project_path": str(Path(path).relative_to(project_rel)) if Path(path).is_relative_to(project_rel) else None,
            "status": _status_label(code),
            "staged": code[0] not in (" ", "?"),
        })
    log = []
    try:
        log_out = git(["log", "-15", "--format=%h%x1f%s%x1f%an%x1f%cI"], root)
    except GitError:
        log_out = ""  # no commits yet
    for line in log_out.splitlines():
        sha, subject, author, when = line.split("\x1f")
        log.append({"sha": sha, "subject": subject, "author": author, "date": when})
    gh = github_repo(remote)
    conflicts = [f["path"] for f in files if f["status"] == "conflict"]
    return {
        "is_repo": True,
        "operation": operation(root),
        "conflicts": conflicts,
        "stash_count": _stash_count(root),
        "root": str(root),
        "branch": branch,
        "remote": _scrub(remote) if remote else None,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
        "files": files,
        "log": log,
        "github": {"owner": gh[0], "repo": gh[1]} if gh else None,
        "can_push": bool(remote),
        "has_token": has_git_access(gh),
    }


def _branch_line(line: str) -> tuple[str, str | None, int, int]:
    """(branch, upstream, ahead, behind) from the first line of `git status --porcelain --branch`:
    ``## main...origin/main [ahead 1, behind 2]``. A branch name cannot hold two dots or a space."""
    head = line.removeprefix("## ")
    if head.startswith("HEAD (no branch)"):
        return "HEAD", None, 0, 0
    head = head.removeprefix("No commits yet on ")
    names, _, track = head.partition(" [")
    branch, _, upstream = names.partition("...")
    if track.startswith("gone"):  # the branch it follows was deleted on the remote
        return branch, None, 0, 0
    count = {word: int(n) for word, n in re.findall(r"(ahead|behind) (\d+)", track)}
    return branch, upstream or None, count.get("ahead", 0), count.get("behind", 0)


def git_dir(root: Path) -> Path:
    """The repository's .git folder. In a linked worktree .git is a file, and git is asked."""
    plain = root / ".git"
    return plain if plain.is_dir() else Path(git(["rev-parse", "--absolute-git-dir"], root).strip())


def _stash_count(root: Path) -> int:
    if (root / ".git").is_dir() and not (root / ".git" / "refs" / "stash").exists() \
            and not (root / ".git" / "logs" / "refs" / "stash").exists():
        return 0
    return len(_lines(git(["stash", "list"], root)))


CONFLICT_CODES = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def operation(root: Path) -> str | None:
    """'merge' or 'rebase' while one is stopped for conflicts, else None."""
    gd = git_dir(root)
    if (gd / "MERGE_HEAD").exists():
        return "merge"
    if (gd / "rebase-merge").exists() or (gd / "rebase-apply").exists():
        return "rebase"
    return None


def changes(project: dict[str, Any]) -> dict[str, str]:
    """Light git status for the Develop file tree: project-relative path -> modified/added/deleted/renamed/conflict."""
    root = repo_root(project)
    if not root:
        return {}
    rel = Path(project["path"]).resolve().relative_to(root.resolve())
    out: dict[str, str] = {}
    try:
        lines = git(["status", "--porcelain=v1", "--untracked-files=all", "--", str(rel) if str(rel) != "." else "."], root).splitlines()
    except GitError:
        return {}
    for line in lines:
        code, path = line[:2], line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip('"')
        pp = Path(path)
        if str(rel) != "." and not pp.is_relative_to(rel):
            continue
        out[str(pp.relative_to(rel))] = _status_label(code)
    return out


def _status_label(code: str) -> str:
    if code == "??":
        return "added"
    if code in CONFLICT_CODES:
        return "conflict"
    c = code.strip()[:1]
    return {"M": "modified", "A": "added", "D": "deleted", "R": "renamed", "U": "conflict"}.get(c, "modified")


def branches(project: dict[str, Any]) -> dict[str, Any]:
    root = _root(project)
    current, local, remote = "HEAD", [], []
    for line in git(["for-each-ref", "--format=%(HEAD)%(refname)", "refs/heads", "refs/remotes/origin"], root).splitlines():
        ref = line[1:]
        if name := ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else "":
            local.append(name)
            current = name if line[0] == "*" else current
        elif (name := ref.removeprefix("refs/remotes/origin/")) != "HEAD":
            remote.append(name)
    protected = protected_branches(project, root)
    return {"current": current, "local": local, "remote_only": sorted(set(remote) - set(local)),
            "protected": {b: why for b, why in protected.items() if b in local}}


def fetch(project: dict[str, Any]) -> str:
    root = _root(project)
    try:  # projects added before 0.4 were cloned with one branch only: ask for all of them from now on
        specs = git(["config", "--get-all", "remote.origin.fetch"], root).split()
        if not any("*" in s for s in specs):
            git(["remote", "set-branches", "origin", "*"], root)
    except GitError:
        pass  # no origin: the fetch below says so
    return git(["fetch", "--prune", "origin"], root, network=True)


def switch(project: dict[str, Any], branch: str) -> str:
    branch = valid_branch(branch)
    root = _root(project)
    local = git(["branch", "--format=%(refname:short)"], root).split()
    if branch in local:
        return git(["switch", branch], root)
    return git(["switch", "--track", f"origin/{branch}"], root)


def create_branch(project: dict[str, Any], name: str, base: str | None = None) -> str:
    name = valid_branch(name)
    args = ["switch", "-c", name]
    if base:
        args.append(valid_branch(base))
    return git(args, _root(project))


def diff(project: dict[str, Any], path: str) -> dict[str, Any]:
    root = _root(project)
    target = (root / path).resolve()
    if not target.is_relative_to(root.resolve()):
        raise GitError("Path is outside the repository")
    tracked = bool(git(["ls-files", "--", path], root).strip())
    if tracked:
        text = git(["diff", "HEAD", "--", path], root)
    else:
        content = target.read_text(errors="replace") if target.is_file() else ""
        text = "".join(f"+{line}\n" for line in content.splitlines())
    return {"path": path, "diff": text, "new_file": not tracked}


def discard(project: dict[str, Any], path: str) -> None:
    root = _root(project)
    target = (root / path).resolve()
    if not target.is_relative_to(root.resolve()):
        raise GitError("Path is outside the repository")
    if git(["ls-files", "--", path], root).strip():
        git(["restore", "--staged", "--worktree", "--", path], root)
    elif target.is_file():
        target.unlink()


def commit(project: dict[str, Any], message: str, paths: list[str] | None) -> str:
    if not message.strip():
        raise GitError("Write a commit message")
    root = _root(project)
    stuck = [f["path"] for f in status(project)["files"] if f["status"] == "conflict"]
    if stuck:
        raise GitError(f"Resolve the conflicts in {stuck[0]}{' and others' if len(stuck) > 1 else ''} before committing")
    if paths:
        for p in paths:
            if not (root / p).resolve().is_relative_to(root.resolve()):
                raise GitError("Path is outside the repository")
        git(["add", "-A", "--", *paths], root)
    else:
        git(["add", "-A"], root)
    try:
        git(["diff", "--cached", "--quiet"], root)
        raise GitError("Nothing to commit")
    except GitError as exc:
        if str(exc) == "Nothing to commit":
            raise
    try:
        return git(["commit", "-m", message], root)
    except GitError as exc:
        if "Please tell me who you are" in str(exc) or "empty ident" in str(exc):
            raise GitError("Set your Git name and email in Settings before committing") from exc
        raise


def push(project: dict[str, Any], force: bool = False) -> str:
    root = _root(project)
    branch = git(["rev-parse", "--abbrev-ref", "HEAD"], root).strip()
    flags = ["--force-with-lease"] if force else []
    net_args, net_env = network_setup(["push", "origin"], root)
    res = subprocess.run(["git", *net_args, "push", "-u", *flags, "origin", branch], cwd=root, capture_output=True,
                         text=True, timeout=180, env={**_env(), **net_env})
    if res.returncode != 0:
        raise GitError(_friendly(_scrub(res.stderr.strip())) or "push failed")
    return _scrub(res.stderr + res.stdout)


def pull(project: dict[str, Any]) -> str:
    return git(["pull", "--ff-only"], _root(project), network=True)


def ls_remote_branches(url: str) -> list[str]:
    out = git(["ls-remote", "--heads", "--", url], None, network=True, timeout=60)
    return sorted(line.split("refs/heads/", 1)[1] for line in out.splitlines() if "refs/heads/" in line)


def github_api_url() -> str:
    """Where the GitHub REST API lives: api.github.com, or ELTMO_GITHUB_API_URL (GitHub Enterprise Server,
    or a stand-in server in tests)."""
    return (config.env("ELTMO_GITHUB_API_URL") or "https://api.github.com").rstrip("/")


def _github(token: str, method: str, path: str, body: dict | None = None) -> dict[str, Any]:
    req = urllib.request.Request(
        github_api_url() + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "User-Agent": "eltmo", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            raw = res.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        try:
            data = json.loads(detail)
            detail = data.get("message", detail)
            if data.get("errors"):
                detail += ": " + "; ".join(e.get("message", str(e)) for e in data["errors"])
        except ValueError:
            pass
        raise GitError(f"GitHub: {detail}") from exc


# ---- keeping a branch up to date, conflicts, stash, branch clean-up ----------------------------------

def _default_branch(root: Path) -> str | None:
    try:
        return git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], root).strip().removeprefix("origin/")
    except GitError:
        for name in ("main", "master"):
            try:
                git(["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{name}"], root)
                return name
            except GitError:
                continue
    return None


def compare(project: dict[str, Any], base: str) -> dict[str, Any]:
    """How far the current branch is from origin/<base>: commits only here (ahead) and only there (behind)."""
    root = _root(project)
    base = valid_branch(base)
    counts = git(["rev-list", "--left-right", "--count", f"HEAD...origin/{base}"], root).split()
    return {"base": base, "ahead": int(counts[0]), "behind": int(counts[1])}


def sync(project: dict[str, Any], base: str, strategy: str = "merge") -> dict[str, Any]:
    """Bring origin/<base> into the current branch by merging it or rebasing onto it.

    Stops on conflicts and reports the files, leaving the merge or rebase open so they can be
    resolved (and then continued or aborted)."""
    root = _root(project)
    base = valid_branch(base)
    if strategy not in ("merge", "rebase"):
        raise GitError("strategy must be merge or rebase")
    if operation(root):
        raise GitError(f"A {operation(root)} is already in progress. Continue or abort it first.")
    git(["fetch", "--prune", "origin"], root, network=True)
    if not _lines(git(["branch", "-r", "--list", f"origin/{base}"], root)):
        raise GitError(f"origin/{base} was not found")
    args = ["merge", "--no-edit", f"origin/{base}"] if strategy == "merge" else ["rebase", f"origin/{base}"]
    try:
        out = git(args, root)
    except GitError as exc:
        op = operation(root)
        conflicts = [f["path"] for f in status(project)["files"] if f["status"] == "conflict"]
        if op and conflicts:
            return {"ok": False, "operation": op, "conflicts": conflicts,
                    "output": f"{len(conflicts)} file{'s have' if len(conflicts) != 1 else ' has'} conflicts. Resolve them, then continue."}
        text = str(exc)
        if "unstaged changes" in text or "uncommitted changes" in text or "would be overwritten" in text:
            raise GitError("You have uncommitted changes. Commit or stash them first, then sync again.") from exc
        raise
    return {"ok": True, "operation": None, "conflicts": [], "output": out.strip() or "Already up to date."}


def finish_operation(project: dict[str, Any]) -> dict[str, Any]:
    """Continue the merge or rebase that stopped for conflicts, once every conflict is resolved."""
    root = _root(project)
    op = operation(root)
    if not op:
        raise GitError("There is no merge or rebase in progress")
    left = [f["path"] for f in status(project)["files"] if f["status"] == "conflict"]
    if left:
        raise GitError(f"{len(left)} file{'s are' if len(left) != 1 else ' is'} still in conflict: {', '.join(left[:5])}")
    try:
        if op == "merge":
            git(["commit", "--no-edit"], root)
        else:
            git(["rebase", "--continue"], root, extra_env={"GIT_EDITOR": "true"})
    except GitError:
        more = [f["path"] for f in status(project)["files"] if f["status"] == "conflict"]
        if operation(root) and more:
            return {"ok": False, "operation": operation(root), "conflicts": more,
                    "output": "The next commit has conflicts too."}
        raise
    return {"ok": True, "operation": None, "conflicts": [], "output": f"{op.capitalize()} complete."}


def abort_operation(project: dict[str, Any]) -> str:
    root = _root(project)
    op = operation(root)
    if not op:
        raise GitError("There is no merge or rebase in progress")
    git([op, "--abort"], root)
    return f"Cancelled the {op}; your branch is back as it was."


MARKER = re.compile(r"^(<{7}|={7}|>{7}|\|{7})(?: (.*))?$")


def parse_conflicts(text: str) -> list[dict[str, Any]]:
    """Split a file with conflict markers into plain text and conflict blocks."""
    segments: list[dict[str, Any]] = []
    buf: list[str] = []
    lines = text.splitlines(keepends=True)
    i = 0
    n = 0
    while i < len(lines):
        m = MARKER.match(lines[i].rstrip("\r\n"))
        if not (m and m.group(1) == "<" * 7):
            buf.append(lines[i])
            i += 1
            continue
        block: dict[str, Any] = {"type": "conflict", "id": n, "ours_label": m.group(2) or "current",
                                 "theirs_label": "incoming", "ours": "", "base": None, "theirs": ""}
        part, acc, j, closed = "ours", [], i + 1, False
        while j < len(lines):
            mm = MARKER.match(lines[j].rstrip("\r\n"))
            if mm and mm.group(1) == "|" * 7 and part == "ours":
                block["ours"], acc, part = "".join(acc), [], "base"
            elif mm and mm.group(1) == "=" * 7 and part in ("ours", "base"):
                block[part], acc, part = "".join(acc), [], "theirs"
            elif mm and mm.group(1) == ">" * 7 and part == "theirs":
                block["theirs"], block["theirs_label"] = "".join(acc), mm.group(2) or "incoming"
                closed = True
                break
            else:
                acc.append(lines[j])
            j += 1
        if not closed:  # a stray marker: keep it as text
            buf.append(lines[i])
            i += 1
            continue
        if buf:
            segments.append({"type": "text", "text": "".join(buf)})
            buf = []
        segments.append(block)
        n += 1
        i = j + 1
    if buf:
        segments.append({"type": "text", "text": "".join(buf)})
    return segments


def has_markers(text: str) -> bool:
    return any(s["type"] == "conflict" for s in parse_conflicts(text))


def _repo_file(root: Path, path: str) -> Path:
    target = (root / path).resolve()
    if not target.is_relative_to(root.resolve()):
        raise GitError("Path is outside the repository")
    return target


def conflict(project: dict[str, Any], path: str) -> dict[str, Any]:
    root = _root(project)
    target = _repo_file(root, path)
    code = ""
    for line in git(["status", "--porcelain=v1", "--", path], root).splitlines():
        code = line[:2]
    if code not in CONFLICT_CODES:
        raise GitError(f"{path} has no conflict to resolve")
    kind = {"DU": "deleted by us", "UD": "deleted by them", "AA": "added by both", "UU": "changed by both",
            "AU": "added by us", "UA": "added by them", "DD": "deleted by both"}[code]
    if code in ("DU", "UD", "DD") or not target.is_file():
        return {"path": path, "kind": kind, "segments": [], "whole_file": True, "op": operation(root)}
    return {"path": path, "kind": kind, "segments": parse_conflicts(target.read_text(errors="replace")),
            "whole_file": False, "op": operation(root)}


def resolve_conflict(project: dict[str, Any], path: str, content: str | None = None,
                     side: str | None = None) -> dict[str, Any]:
    """Mark a conflicted file resolved with the content the person chose, or take one side whole."""
    root = _root(project)
    target = _repo_file(root, path)
    if side:
        if side not in ("ours", "theirs", "delete"):
            raise GitError("side must be ours, theirs or delete")
        if side == "delete":
            git(["rm", "--quiet", "--", path], root)
        else:
            try:
                git(["checkout", f"--{side}", "--", path], root)
                git(["add", "--", path], root)
            except GitError:  # that side deleted the file
                git(["rm", "--quiet", "--", path], root)
    else:
        if content is None:
            raise GitError("Send the resolved content")
        if has_markers(content):
            raise GitError("The file still has conflict markers (<<<<<<<, =======, >>>>>>>)")
        target.write_text(content)
        git(["add", "--", path], root)
    left = [f["path"] for f in status(project)["files"] if f["status"] == "conflict"]
    return {"remaining": left, "operation": operation(root)}


def stashes(project: dict[str, Any]) -> list[dict[str, Any]]:
    root = _root(project)
    out = []
    for i, line in enumerate(_lines(git(["stash", "list", "--format=%gs%x1f%cI"], root))):
        subject, _, when = line.partition("\x1f")
        out.append({"index": i, "message": subject, "date": when})
    return out


def stash_push(project: dict[str, Any], message: str = "") -> str:
    root = _root(project)
    if not git(["status", "--porcelain"], root).strip():
        raise GitError("There is nothing to stash")
    args = ["stash", "push", "--include-untracked"]
    if message.strip():
        args += ["-m", message.strip()[:200]]
    return git(args, root).strip()


def stash_apply(project: dict[str, Any], index: int, drop: bool) -> str:
    return git(["stash", "pop" if drop else "apply", f"stash@{{{int(index)}}}"], _root(project)).strip()


def stash_drop(project: dict[str, Any], index: int) -> str:
    return git(["stash", "drop", f"stash@{{{int(index)}}}"], _root(project)).strip()


def discard_all(project: dict[str, Any]) -> str:
    """Throw away every uncommitted change, including new files. Not for a merge in progress."""
    root = _root(project)
    if operation(root):
        raise GitError("Abort the merge or rebase instead")
    git(["reset", "--hard", "HEAD"], root)
    git(["clean", "-fd"], root)
    return "Discarded all uncommitted changes."


def protected_branches(project: dict[str, Any], root: Path | None = None) -> dict[str, str]:
    """Branches that must not be deleted from the app, with why."""
    root = root or _root(project)
    out: dict[str, str] = {}
    default = _default_branch(root)
    if default:
        out[default] = "the repository's default branch"
    for env in store.list_environments(project["id"]):
        if env.get("branch"):
            out[env["branch"]] = f"the branch of the {env['name']} environment"
    return out


def branch_details(project: dict[str, Any]) -> list[dict[str, Any]]:
    root = _root(project)
    current = git(["rev-parse", "--abbrev-ref", "HEAD"], root).strip()
    protected = protected_branches(project, root)
    default = _default_branch(root)
    merged: set[str] = set()
    if default:
        try:
            merged = {b.strip().removeprefix("origin/") for b in
                      git(["branch", "-a", "--merged", f"origin/{default}", "--format=%(refname:short)"], root).splitlines()}
        except GitError:
            pass
    fmt = "%(refname)%1f%(refname:short)%1f%(upstream:short)%1f%(upstream:track)%1f%(committerdate:iso-strict)%1f%(authorname)%1f%(subject)"
    rows: dict[str, dict[str, Any]] = {}
    for line in _lines(git(["for-each-ref", f"--format={fmt}", "refs/heads", "refs/remotes/origin"], root)):
        ref, short, upstream, track, when, author, subject = (line.split("\x1f") + [""] * 7)[:7]
        if ref.endswith("/HEAD"):
            continue
        is_remote = ref.startswith("refs/remotes/")
        name = short.removeprefix("origin/") if is_remote else short
        row = rows.setdefault(name, {"name": name, "local": False, "remote": False, "current": name == current,
                                     "protected": protected.get(name), "merged": name in merged and name != default,
                                     "upstream": None, "track": "", "date": when, "author": author, "subject": subject})
        if is_remote:
            row["remote"] = True
        else:
            row.update(local=True, upstream=upstream or None, track=track.strip("[]"), date=when,
                       author=author, subject=subject)
    return sorted(rows.values(), key=lambda r: r["date"], reverse=True)


def delete_branch(project: dict[str, Any], name: str, local: bool = True, remote: bool = False,
                  force: bool = False) -> str:
    root = _root(project)
    name = valid_branch(name)
    why = protected_branches(project, root).get(name)
    if why:
        raise GitError(f"{name} is {why}, so it can't be deleted here")
    current = git(["rev-parse", "--abbrev-ref", "HEAD"], root).strip()
    if local and name == current:
        raise GitError("That is the branch you are on. Switch to another branch first.")
    done = []
    if local and _lines(git(["branch", "--list", name], root)):
        try:
            git(["branch", "-D" if force else "-d", name], root)
        except GitError as exc:
            if "not fully merged" in str(exc):
                raise GitError(f"{name} has commits that were never merged. Delete it anyway to lose them.") from exc
            raise
        done.append("local")
    if remote:
        git(["push", "origin", "--delete", name], root, network=True, timeout=120)
        done.append("origin")
    if not done:
        raise GitError(f"{name} was not found")
    return f"Deleted {name} ({' and '.join(done)})."
