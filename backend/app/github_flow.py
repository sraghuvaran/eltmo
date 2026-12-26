"""Pull requests and promotion between environment branches, through the GitHub REST API.

Everything runs under the signed-in person's own GitHub token, so GitHub enforces what they may
do: branch protection, required reviews and required checks all apply to a merge made here.
CI/CD itself (GitHub Actions) is configured in the customer's repository; this module only reads
its check runs and shows them on the pull request.
"""
from __future__ import annotations

import re
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import auth, git_ops, github_access, rollbacks, store
from .git_ops import GitError

MERGE_METHODS = ("squash", "merge", "rebase")
ENV_ORDER = {"development": 0, "staging": 1, "production": 2}

MERGE_STATE = {
    "clean": ("ready", "Ready to merge"),
    "unstable": ("ready", "Some non-required checks are failing"),
    "has_hooks": ("ready", "Ready to merge"),
    "blocked": ("blocked", "Blocked by branch protection: required reviews or checks are missing"),
    "behind": ("behind", "The branch is behind its base. Update it before merging"),
    "dirty": ("conflict", "Merge conflicts with the base branch"),
    "draft": ("blocked", "This is a draft pull request"),
    "unknown": ("unknown", "GitHub is still working out whether this can merge"),
}


def _token(project: dict[str, Any] | None = None) -> str:
    repo = None
    if project is not None:
        try:
            repo = repo_of(project)
        except GitError:
            repo = None
    token = git_ops.api_token(repo)
    if not token:
        raise GitError("Eltmo cannot reach GitHub's API for this repository yet. Ask an admin to connect the "
                       "GitHub App in Settings, or connect your own GitHub account in Account")
    return token


def repo_of(project: dict[str, Any]) -> tuple[str, str]:
    root = git_ops.repo_root(project)
    if not root:
        raise GitError("This project is not in a git repository")
    try:
        remote = git_ops.git(["config", "--get", "remote.origin.url"], root).strip()
    except GitError as exc:
        raise GitError("The project has no origin remote") from exc
    gh = git_ops.github_repo(remote)
    if not gh:
        raise GitError("The origin remote is not a GitHub repository")
    return gh


_pr_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}
PR_TTL = 15.0  # seconds: the Deploy page asks for the same lists many times a minute


def _api(project: dict[str, Any], method: str, path: str, body: dict | None = None, query: dict | None = None) -> Any:
    if method != "GET":  # a write (open, merge, close...) makes every cached read and fetch stale
        _pr_cache.clear()
        git_ops.invalidate_fetches()
    owner, repo = repo_of(project)
    url = f"/repos/{owner}/{repo}{path}"
    if query:
        url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
    try:
        return git_ops._github(_token(project), method, url, body)
    except GitError as exc:
        raise GitError(_explain(str(exc), owner, repo)) from exc
    finally:
        if method != "GET":  # and once more: a page may have read the old state while the write was on its way
            _pr_cache.clear()
            git_ops.invalidate_fetches()


def _explain(msg: str, owner: str, repo: str) -> str:
    """GitHub answers 404 (not 401/403) when the credential cannot see a private repository, and a deploy
    key only works for git over SSH, never for the REST API. Say what to do about it."""
    low = msg.lower()
    if not ("not found" in low or "bad credentials" in low or "resource not accessible" in low):
        return msg
    ssh = bool(github_access.ssh_env(owner, repo))
    who = f"{owner}/{repo}"
    first = (f"{msg}\n\nEltmo can push to {who} with its deploy key, but a deploy key cannot open or merge pull "
             "requests. " if ssh else f"{msg}\n\n")
    return (first + f"The GitHub credential Eltmo used cannot see {who} (GitHub reports a private repository "
            "you cannot access as 'Not Found'). Fix it one of two ways: an admin connects the GitHub App in "
            f"Settings and installs it on {who}, or you connect your own GitHub account under Account with a "
            f"token that has access to {who} (fine-grained: Contents and Pull requests read/write).")


def _try(fn: Callable[[], Any], default: Any) -> Any:
    try:
        return fn()
    except GitError:
        return default


def _user(u: dict[str, Any] | None) -> dict[str, Any] | None:
    return {"login": u.get("login"), "avatar": u.get("avatar_url")} if u else None


def info(project: dict[str, Any]) -> dict[str, Any]:
    r = _api(project, "GET", "")
    perms = r.get("permissions") or {}
    methods = [m for m, key in (("squash", "allow_squash_merge"), ("merge", "allow_merge_commit"),
                                ("rebase", "allow_rebase_merge")) if r.get(key, True)]
    return {"owner": r["owner"]["login"], "repo": r["name"], "default_branch": r["default_branch"],
            "url": r["html_url"], "merge_methods": methods or list(MERGE_METHODS),
            "delete_branch_on_merge": bool(r.get("delete_branch_on_merge")),
            "can_push": bool(perms.get("push") or perms.get("admin")), "private": bool(r.get("private"))}


def environment_branches(project: dict[str, Any]) -> list[dict[str, Any]]:
    envs = [e for e in store.list_environments(project["id"]) if e.get("branch")]
    # list_environments already returns them in promotion order
    return [{"id": e["id"], "name": e["name"], "kind": e["kind"], "branch": e["branch"]} for e in envs]


def default_base(project: dict[str, Any], head: str | None, fallback: str) -> str:
    """The branch a new pull request should target: the development environment's branch, else
    the first environment branch other than the head, else the repository default."""
    envs = environment_branches(project)
    for env in envs:
        if env["branch"] != head:
            return env["branch"]
    return fallback


def options(project: dict[str, Any], head: str | None) -> dict[str, Any]:
    """What the New pull request form needs: the base branches to offer, the default one, repo settings."""
    meta = info(project)
    envs = environment_branches(project)
    root = git_ops.repo_root(project)
    remote = []
    if root:
        remote = git_ops.branches(project)["remote_only"] + git_ops.branches(project)["local"]
    names = sorted({*remote, *(e["branch"] for e in envs), meta["default_branch"]} - {head})
    return {**meta, "environments": envs, "bases": names,
            "default_base": default_base(project, head, meta["default_branch"]),
            "reviewers": _try(lambda: [c["login"] for c in _api(project, "GET", "/assignees", query={"per_page": 100})], [])}


_OPENED_BY = re.compile(r"_Opened in (?:Eltmo|DataKiln) by ([^._\n][^_\n]*?)(?: \(GitHub: [^)]*\))?\._")


def opened_by(body: str | None) -> str | None:
    """The Eltmo user who opened a pull request that GitHub shows as opened by the Eltmo app."""
    m = _OPENED_BY.search(body or "")
    return m.group(1).strip() if m else None


def list_prs(project: dict[str, Any], state: str = "open", page: int = 1) -> dict[str, Any]:
    if state not in ("open", "closed", "all"):
        raise GitError("state must be open, closed or all")
    try:
        ckey = (repo_of(project), state, page, hash(_token(project)))
    except GitError:
        ckey = None
    hit = _pr_cache.get(ckey) if ckey else None
    if hit and time.time() - hit[0] < PR_TTL:
        return hit[1]
    rows = _api(project, "GET", "/pulls", query={"state": state, "per_page": 30, "page": page, "sort": "updated",
                                                  "direction": "desc"})
    out = []
    for p in rows:
        out.append({
            "number": p["number"], "title": p["title"], "state": "merged" if p.get("merged_at") else p["state"],
            "draft": bool(p.get("draft")), "author": _user(p.get("user")), "head": p["head"]["ref"],
            "head_sha": p["head"].get("sha"), "base": p["base"]["ref"], "created": p["created_at"], "updated": p["updated_at"], "url": p["html_url"],
            "reviewers": [r["login"] for r in p.get("requested_reviewers") or []],
            "labels": [{"name": label["name"], "color": label["color"]} for label in p.get("labels") or []],
            "auto_merge": bool(p.get("auto_merge")), "opened_by": opened_by(p.get("body")),
        })
    result = {"pulls": out, "page": page, "has_more": len(rows) == 30}
    if ckey:
        _pr_cache[ckey] = (time.time(), result)
    return result


def _checks(project: dict[str, Any], sha: str) -> dict[str, Any]:
    """Check runs (GitHub Actions and other apps) and commit statuses (Eltmo CI) for a commit."""
    items: list[dict[str, Any]] = []
    runs = _try(lambda: _api(project, "GET", f"/commits/{sha}/check-runs", query={"per_page": 100}), {})
    for c in runs.get("check_runs", []):
        items.append({"name": c["name"], "source": (c.get("app") or {}).get("name") or "check",
                      "status": c["status"], "conclusion": c.get("conclusion"), "url": c.get("html_url"),
                      "summary": (c.get("output") or {}).get("title"), "started": c.get("started_at"),
                      "completed": c.get("completed_at")})
    combined = _try(lambda: _api(project, "GET", f"/commits/{sha}/status"), {})
    contexts = {s["context"] for s in combined.get("statuses", [])}
    for s in combined.get("statuses", []):
        if s["context"].startswith("DataKiln CI") and s["context"].replace("DataKiln CI", "Eltmo CI", 1) in contexts:
            continue  # our check is reported under both names; show it once
        state = s["state"]
        items.append({"name": s["context"], "source": "status", "status": "completed" if state != "pending" else "in_progress",
                      "conclusion": {"success": "success", "failure": "failure", "error": "failure",
                                     "pending": None}.get(state), "url": s.get("target_url"),
                      "summary": s.get("description"), "started": s.get("created_at"), "completed": s.get("updated_at")})
    bad = ("failure", "timed_out", "cancelled", "action_required", "startup_failure")
    failing = sum(1 for i in items if i["conclusion"] in bad)
    running = sum(1 for i in items if i["status"] != "completed")
    verdict = "failing" if failing else "running" if running else "passing" if items else "none"
    return {"items": items, "verdict": verdict, "failing": failing, "running": running, "total": len(items)}


def _reviews(project: dict[str, Any], number: int) -> list[dict[str, Any]]:
    """Each reviewer's latest decisive review."""
    latest: dict[str, dict[str, Any]] = {}
    for r in _api(project, "GET", f"/pulls/{number}/reviews", query={"per_page": 100}):
        login = (r.get("user") or {}).get("login")
        if not login or r["state"] == "PENDING":
            continue
        if r["state"] == "COMMENTED" and login in latest and latest[login]["state"] != "COMMENTED":
            continue
        latest[login] = {"login": login, "avatar": r["user"].get("avatar_url"), "state": r["state"],
                         "body": r.get("body") or "", "submitted": r.get("submitted_at")}
    return list(latest.values())


def _conversation(project: dict[str, Any], number: int) -> list[dict[str, Any]]:
    out = []
    for c in _try(lambda: _api(project, "GET", f"/issues/{number}/comments", query={"per_page": 100}), []):
        out.append({"id": c["id"], "kind": "comment", "author": _user(c.get("user")), "body": c.get("body") or "",
                    "created": c["created_at"], "url": c["html_url"]})
    for c in _try(lambda: _api(project, "GET", f"/pulls/{number}/comments", query={"per_page": 100}), []):
        out.append({"id": c["id"], "kind": "review_comment", "author": _user(c.get("user")), "body": c.get("body") or "",
                    "created": c["created_at"], "url": c["html_url"], "path": c.get("path"), "line": c.get("line")})
    for r in _try(lambda: _api(project, "GET", f"/pulls/{number}/reviews", query={"per_page": 100}), []):
        if r.get("body") and r["state"] != "PENDING":
            out.append({"id": r["id"], "kind": "review", "state": r["state"], "author": _user(r.get("user")),
                        "body": r["body"], "created": r.get("submitted_at"), "url": r.get("html_url")})
    return sorted(out, key=lambda c: c["created"] or "")


def get_pr(project: dict[str, Any], number: int, can_admin_env: Callable[[dict[str, Any]], bool] | None = None) -> dict[str, Any]:
    p = _api(project, "GET", f"/pulls/{number}")
    # GitHub works out mergeability in the background: ask once more if it hasn't yet
    if p.get("state") == "open" and p.get("mergeable") is None:
        p = _api(project, "GET", f"/pulls/{number}")
    files = [{"filename": f["filename"], "status": f["status"], "additions": f["additions"], "deletions": f["deletions"],
              "patch": (f.get("patch") or "")[:20000]} for f in _try(lambda: _api(project, "GET", f"/pulls/{number}/files", query={"per_page": 100}), [])]
    checks = _checks(project, p["head"]["sha"])
    reviews = _reviews(project, number)
    state = p["mergeable_state"] if p.get("mergeable_state") in MERGE_STATE else "unknown"
    kind, text = MERGE_STATE[state]
    if p.get("draft"):
        kind, text = MERGE_STATE["draft"]
    if p["state"] != "open":
        kind, text = ("merged" if p.get("merged") else "closed"), ("Merged" if p.get("merged") else "Closed without merging")
    env = next((e for e in store.list_environments(project["id"]) if e.get("branch") == p["base"]["ref"]
                and e["kind"] != "development"), None)
    gate = None
    if env and can_admin_env and not can_admin_env(env):
        gate = f"Merging into {p['base']['ref']} deploys to {env['name']}. Ask someone with the {env.get('merge_role') or ('admin' if env['kind'] == 'production' else 'developer')} role there to merge."
    meta = info(project)
    return {
        "number": p["number"], "title": p["title"], "body": p.get("body") or "", "state": "merged" if p.get("merged") else p["state"],
        "draft": bool(p.get("draft")), "author": _user(p.get("user")), "opened_by": opened_by(p.get("body")),
        "head": p["head"]["ref"], "head_sha": p["head"]["sha"],
        "head_repo": (p["head"].get("repo") or {}).get("full_name"), "base": p["base"]["ref"], "url": p["html_url"],
        "created": p["created_at"], "updated": p["updated_at"], "commits": p.get("commits"), "additions": p.get("additions"),
        "deletions": p.get("deletions"), "changed_files": p.get("changed_files"), "labels": [label["name"] for label in p.get("labels") or []],
        "requested_reviewers": [r["login"] for r in p.get("requested_reviewers") or []],
        "reviews": reviews,
        "review_decision": ("changes_requested" if any(r["state"] == "CHANGES_REQUESTED" for r in reviews)
                            else "approved" if any(r["state"] == "APPROVED" for r in reviews) else "none"),
        "files": files, "checks": checks, "conversation": _conversation(project, number),
        "mergeable": p.get("mergeable"), "merge_state": state, "merge_kind": kind, "merge_text": text,
        "merge_methods": meta["merge_methods"], "delete_branch_on_merge": meta["delete_branch_on_merge"],
        "environment": {"id": env["id"], "name": env["name"], "kind": env["kind"]} if env else None,
        "required_approvals": required_approvals(project, p["base"]["ref"]),
        "can_approve": bool(auth.user_github_token(auth.current_user())) and (p.get("user") or {}).get("login") != _own_login(),
        "merge_gate": gate, "actions_url": f"{meta['url']}/actions?query=branch%3A{urllib.parse.quote(p['head']['ref'])}",
    }


def _deploy_key_only(owner: str, repo: str, exc: Exception) -> bool:
    """True when the REST API is out of reach (no credential, or one that cannot see the repo) but a deploy
    key can still push over SSH. GitHub's own "new pull request" page then finishes the job."""
    msg = str(exc).lower()
    unreachable = "not found" in msg or "cannot reach github's api" in msg or "bad credentials" in msg
    return unreachable and bool(github_access.ssh_env(owner, repo))


def _compare_fallback(project: dict[str, Any], owner: str, repo: str, head: str, base: str | None,
                      pushed: bool) -> dict[str, Any]:
    """Looker-style: no API access, so hand back GitHub's compare page for the person to finish the PR."""
    if not base:
        envs = [e["branch"] for e in environment_branches(project) if e["branch"] != head]
        base = envs[0] if envs else "main"
    base = git_ops.valid_branch(base)
    q = urllib.parse.quote
    url = f"{github_access.web_url()}/{owner}/{repo}/compare/{q(base, safe='')}...{q(head, safe='/')}?expand=1"
    return {"created": False, "manual": True, "compare_url": url, "base": base, "head": head, "pushed": pushed,
            "message": f"Your branch is on GitHub. Eltmo connects with a deploy key, which cannot open pull requests, "
                       f"so finish it on GitHub: {url}"}


def create_pr(project: dict[str, Any], title: str, body: str, base: str | None, head: str | None = None,
              draft: bool = False, reviewers: list[str] | None = None) -> dict[str, Any]:
    """Open a pull request. Without a head it is the branch the person is on, pushed first if needed."""
    owner, repo = repo_of(project)
    pushed = False
    via_app = bool(github_access.installation_token(owner, repo))
    if not head:
        st = git_ops.status(project)
        head = st["branch"]
        if st.get("ahead") or not st.get("upstream"):
            if not git_ops.has_git_access((owner, repo)):
                raise GitError("Eltmo has no way to push to GitHub yet. Ask an admin to add the deploy key or "
                               "connect the GitHub App in Settings")
            git_ops.push(project)
            pushed = True
    git_ops.valid_branch(head)
    try:
        meta = info(project)
    except GitError as exc:
        if _deploy_key_only(owner, repo, exc):
            return _compare_fallback(project, owner, repo, head, base, pushed)
        raise
    base = git_ops.valid_branch(base) if base else default_base(project, head, meta["default_branch"])
    if base == head:
        raise GitError("Choose a base branch other than the branch you are on")
    if via_app:
        who = auth.current_user()
        name = who.get("name") or who.get("username")
        if name:  # GitHub shows the app as the author; say who it really is (no @, which would notify)
            gh = f" (GitHub: {who['github_login']})" if who.get("github_login") else ""
            body = (body or "").rstrip() + f"\n\n_Opened in Eltmo by {name}{gh}._"
    pr = _api(project, "POST", "/pulls", {"title": (title or head).strip(), "body": body or "", "head": head,
                                          "base": base, "draft": draft})
    out: dict[str, Any] = {"url": pr["html_url"], "number": pr["number"], "created": True, "base": base,
                           "head": head, "pushed": pushed}
    if reviewers:
        try:
            request_reviewers(project, pr["number"], reviewers)
        except GitError as exc:
            out["reviewer_error"] = str(exc)
    return out


def request_reviewers(project: dict[str, Any], number: int, reviewers: list[str]) -> dict[str, Any]:
    names = [r.strip().lstrip("@") for r in reviewers if r.strip()]
    if not names:
        raise GitError("Choose at least one reviewer")
    _api(project, "POST", f"/pulls/{number}/requested_reviewers", {"reviewers": names})
    return {"requested": names}


def required_approvals(project: dict[str, Any], base: str) -> int:
    """How many approving reviews GitHub requires on `base` (rulesets, else classic branch protection)."""
    best = 0
    try:
        for rule in _api(project, "GET", f"/rules/branches/{urllib.parse.quote(base, safe='')}") or []:
            if rule.get("type") == "pull_request":
                best = max(best, int((rule.get("parameters") or {}).get("required_approving_review_count") or 0))
    except (GitError, TypeError, ValueError):
        pass
    try:
        prot = _api(project, "GET", f"/branches/{urllib.parse.quote(base, safe='')}/protection/required_pull_request_reviews")
        best = max(best, int((prot or {}).get("required_approving_review_count") or 0))
    except (GitError, TypeError, ValueError):
        pass
    return best


def _own_login() -> str | None:
    return (auth.current_user() or {}).get("github_login")


def review(project: dict[str, Any], number: int, event: str, body: str) -> dict[str, Any]:
    event = event.upper()
    if event == "APPROVE":
        # GitHub records the review under whoever owns the token. The shared token belongs to the person who
        # connected the repo (usually the PR's author), so an approval sent with it would be refused or, worse,
        # mean the wrong person. Approvals therefore always use the signed-in person's own GitHub account.
        if not auth.user_github_token(auth.current_user()):
            raise GitError("To approve, connect your own GitHub account in Account. Eltmo would otherwise send "
                           "the approval as the shared GitHub token's owner, and GitHub does not let the author of a "
                           "pull request approve it.")
        pr = _api(project, "GET", f"/pulls/{number}")
        if _own_login() and (pr.get("user") or {}).get("login") == _own_login():
            raise GitError("This pull request was opened with your GitHub account, and GitHub does not let you approve "
                           "your own pull request. Ask a teammate with write access to approve it.")
    if event not in ("APPROVE", "REQUEST_CHANGES", "COMMENT"):
        raise GitError("event must be approve, request_changes or comment")
    if event != "APPROVE" and not body.strip():
        raise GitError("Write a comment to go with this review")
    _api(project, "POST", f"/pulls/{number}/reviews", {"event": event, **({"body": body} if body.strip() else {})})
    return {"ok": True}


def comment(project: dict[str, Any], number: int, body: str) -> dict[str, Any]:
    if not body.strip():
        raise GitError("Write a comment")
    c = _api(project, "POST", f"/issues/{number}/comments", {"body": body})
    return {"id": c["id"], "url": c["html_url"]}


def set_state(project: dict[str, Any], number: int, state: str) -> dict[str, Any]:
    if state not in ("open", "closed"):
        raise GitError("state must be open or closed")
    _api(project, "PATCH", f"/pulls/{number}", {"state": state})
    return {"state": state}


def update_branch(project: dict[str, Any], number: int) -> dict[str, Any]:
    """Merge the base branch into the pull request's branch on GitHub."""
    _api(project, "PUT", f"/pulls/{number}/update-branch", {})
    return {"ok": True}


def _merge_hint(message: str, base: str) -> str:
    """GitHub's refusal to merge, in words that say what to do next."""
    low = message.lower()
    if "approving review" in low or "review is required" in low:
        return (f"GitHub needs an approving review before this can merge into {base} (a rule on that branch). "
                "GitHub does not let the person who opened a pull request approve it, so ask a teammate with "
                "write access to approve it on GitHub, then press Merge again. If you may bypass the rule, you "
                "can also merge it on GitHub.")
    if "status check" in low:
        return f"GitHub is waiting for required checks to pass before this can merge into {base}. ({message})"
    if "not mergeable" in low or "merge conflict" in low:
        return f"This pull request has conflicts with {base}. Resolve them on GitHub or in the Git page, then merge."
    return message


def merge_pr(project: dict[str, Any], number: int, method: str, title: str | None, message: str | None,
             delete_branch: bool, can_admin_env: Callable[[dict[str, Any]], bool] | None = None,
             bring_back: bool = False) -> dict[str, Any]:
    p = _api(project, "GET", f"/pulls/{number}")
    if p["state"] != "open":
        raise GitError("This pull request is not open")
    meta = info(project)
    # The app's token often belongs to a repo admin, who may bypass branch rules, so GitHub alone would let this
    # through without a review. Enforce the required approvals here too.
    need = required_approvals(project, p["base"]["ref"])
    if need:
        got = [r for r in _reviews(project, number) if r["state"] == "APPROVED" and r["login"] != (p.get("user") or {}).get("login")]
        if len(got) < need:
            raise GitError(f"{p['base']['ref']} needs {need} approving review{'s' if need > 1 else ''} before it can merge; "
                           f"this pull request has {len(got)}. Ask a teammate to approve it (Approve button, signed in "
                           "with their own GitHub account) and merge again.")
    if method not in meta["merge_methods"]:
        raise GitError(f"This repository does not allow {method} merges. Allowed: {', '.join(meta['merge_methods'])}")
    base, head = p["base"]["ref"], p["head"]["ref"]
    env = next((e for e in store.list_environments(project["id"]) if e.get("branch") == base and e["kind"] != "development"), None)
    if env and can_admin_env and not can_admin_env(env):
        from .environments import merge_role
        raise GitError(f"Merging into {base} deploys to {env['name']}; only {merge_role(env)}s may merge there "
                       "(set under Environments, Who may merge)")
    if env:
        rollbacks.check_merge(project, env, number, head, allow=bring_back)
    body: dict[str, Any] = {"merge_method": method, "sha": p["head"]["sha"]}
    if title and method != "rebase":
        body["commit_title"] = title
    if message and method != "rebase":
        body["commit_message"] = message
    try:
        res = _api(project, "PUT", f"/pulls/{number}/merge", body)
    except GitError as exc:
        raise GitError(_merge_hint(str(exc), base)) from exc
    out: dict[str, Any] = {"merged": bool(res.get("merged")), "sha": res.get("sha"), "message": res.get("message"),
                           "branch_deleted": False, "environment": env["name"] if env else None,
                           "environment_id": env["id"] if env else None}
    if delete_branch and out["merged"] and (p["head"].get("repo") or {}).get("full_name") == f"{meta['owner']}/{meta['repo']}":
        protected = {meta["default_branch"], *(e["branch"] for e in environment_branches(project))}
        if head not in protected and not meta["delete_branch_on_merge"]:
            try:
                _api(project, "DELETE", f"/git/refs/heads/{urllib.parse.quote(head, safe='/')}")
                out["branch_deleted"] = True
            except GitError:
                pass
        elif meta["delete_branch_on_merge"] and head not in protected:
            out["branch_deleted"] = True
    return out


# ---- promoting between environments ---------------------------------------------------------------

def promotion_paths(project: dict[str, Any]) -> list[dict[str, Any]]:
    """Environment-to-environment steps in order: development to staging to production (skipping
    environments that share a branch)."""
    envs = environment_branches(project)
    seen: list[dict[str, Any]] = []
    for e in envs:
        if not any(s["branch"] == e["branch"] for s in seen):
            seen.append(e)
    return [{"from": a, "to": b} for a, b in zip(seen, seen[1:])]


def _env_pair(project: dict[str, Any], from_id: int, to_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    envs = {e["id"]: e for e in store.list_environments(project["id"])}
    a, b = envs.get(from_id), envs.get(to_id)
    if not a or not b:
        raise GitError("Environment not found")
    if not a.get("branch") or not b.get("branch"):
        raise GitError("Both environments need a git branch before changes can be promoted between them")
    if a["branch"] == b["branch"]:
        raise GitError(f"{a['name']} and {b['name']} use the same branch ({a['branch']}), so there is nothing to promote")
    return a, b


def promote_preview(project: dict[str, Any], from_id: int, to_id: int) -> dict[str, Any]:
    a, b = _env_pair(project, from_id, to_id)
    owner, repo = repo_of(project)
    cmp = _api(project, "GET", f"/compare/{urllib.parse.quote(b['branch'], safe='')}...{urllib.parse.quote(a['branch'], safe='')}")
    existing = []
    for head in (a["branch"], promote_branch(a, b)):
        existing = existing or _api(project, "GET", "/pulls", query={"state": "open", "head": f"{owner}:{head}", "base": b["branch"]})
    return {
        "from": {"id": a["id"], "name": a["name"], "kind": a["kind"], "branch": a["branch"]},
        "to": {"id": b["id"], "name": b["name"], "kind": b["kind"], "branch": b["branch"]},
        "ahead": cmp["ahead_by"], "behind": cmp["behind_by"], "files": len(cmp.get("files") or []),
        "commits": [{"sha": c["sha"][:7], "subject": c["commit"]["message"].split("\n")[0],
                     "author": (c.get("author") or {}).get("login") or c["commit"]["author"]["name"],
                     "date": c["commit"]["author"]["date"]} for c in (cmp.get("commits") or [])[-30:]],
        "existing": {"number": existing[0]["number"], "url": existing[0]["html_url"], "title": existing[0]["title"],
                     "head": existing[0]["head"]["ref"]} if existing else None,
        "url": cmp["html_url"], "merge_base": (cmp.get("merge_base_commit") or {}).get("sha"),
    }


def promote_branch(a: dict[str, Any], b: dict[str, Any]) -> str:
    return f"promote/{a['branch']}-to-{b['branch']}"


def _sha(project: dict[str, Any], branch: str) -> str:
    return _api(project, "GET", f"/git/ref/heads/{urllib.parse.quote(branch, safe='/')}")["object"]["sha"]


def _files(project: dict[str, Any], commit: str) -> tuple[str, dict[str, str]]:
    """A commit's tree sha and its files (path -> blob sha)."""
    tree = _api(project, "GET", f"/git/commits/{commit}")["tree"]["sha"]
    listing = _api(project, "GET", f"/git/trees/{tree}", query={"recursive": "1"})
    return tree, {e["path"]: e["sha"] for e in listing.get("tree") or [] if e.get("type") == "blob"}


def _promote_head(project: dict[str, Any], a: dict[str, Any], b: dict[str, Any], merge_base: str | None,
                  may_undo: set[str] | None = None) -> str:
    """The branch a promote pull request comes from. Usually the lower environment's own branch. When the
    upper branch changed files since the two last shared a commit (its last promote was squashed or rebased
    on GitHub), a plain pull request would conflict even though the code already matches. Then it is a
    promote branch: the lower branch's code exactly, with the upper branch recorded as merged. A change
    made only on the upper branch (a hotfix) would be undone that way, so that is refused instead, except in the
    files `may_undo`: those were rolled back there and the person chose to send them again."""
    if not merge_base:
        return a["branch"]
    a_sha, b_sha = _sha(project, a["branch"]), _sha(project, b["branch"])
    _, base = _files(project, merge_base)
    _, upper = _files(project, b_sha)
    changed = {p for p in set(base) | set(upper) if base.get(p) != upper.get(p)}
    if not changed:
        return a["branch"]  # the upper branch only gained merge commits: a plain pull request merges cleanly
    a_tree, lower = _files(project, a_sha)
    undone = sorted(p for p in changed if lower.get(p) == base.get(p) and lower.get(p) != upper.get(p)
                    and p not in (may_undo or ()))
    if undone:
        more = f" and {len(undone) - 5} more" if len(undone) > 5 else ""
        raise GitError(f"{b['name']} has changes that {a['name']} does not ({', '.join(undone[:5])}{more}). "
                       f"Bring them into {a['branch']} first, so promoting does not undo them.")
    commit = _api(project, "POST", "/git/commits", {
        "message": (f"Promote {a['name']} to {b['name']}\n\n{b['branch']} was merged with squash or rebase before, "
                    f"so its history differs from {a['branch']} although its changes are already there. "
                    f"This takes {a['branch']} as it is."),
        "tree": a_tree, "parents": [a_sha, b_sha]})
    name = promote_branch(a, b)
    try:
        _api(project, "PATCH", f"/git/refs/heads/{name}", {"sha": commit["sha"], "force": True})
    except GitError:
        _api(project, "POST", "/git/refs", {"ref": f"refs/heads/{name}", "sha": commit["sha"]})
    return name


def promote(project: dict[str, Any], from_id: int, to_id: int, title: str | None, body: str | None,
            reviewers: list[str] | None = None, bring_back: bool = False) -> dict[str, Any]:
    """Open a pull request that carries one environment's branch into the next one. What was rolled back in the
    upper one and is still in the lower one goes along only with `bring_back`."""
    again = rollbacks.check_promotion(project, *_env_pair(project, from_id, to_id), allow=bring_back)
    try:
        prev = promote_preview(project, from_id, to_id)
    except GitError as exc:
        owner, repo = repo_of(project)
        if _deploy_key_only(owner, repo, exc):
            a, b = _env_pair(project, from_id, to_id)
            return _compare_fallback(project, owner, repo, a["branch"], b["branch"], False)
        raise
    a, b = prev["from"], prev["to"]
    if not prev["ahead"] and not again:
        raise GitError(f"{b['name']} already has everything from {a['name']}")
    head = _promote_head(project, a, b, prev["merge_base"], again) if prev["behind"] else a["branch"]
    old = prev["existing"]
    if old and old["head"] == head:
        return {**old, "created": False, "already_open": True}
    if old:  # a pull request that would conflict: replace it with one that merges cleanly
        _api(project, "PATCH", f"/pulls/{old['number']}", {"state": "closed"})
    lines = "\n".join(f"- {c['subject']} ({c['sha']}, {c['author']})" for c in prev["commits"])
    text = (body or "").strip() or f"Promotes {prev['ahead']} commit{'s' if prev['ahead'] != 1 else ''} from `{a['branch']}` ({a['name']}) to `{b['branch']}` ({b['name']}).\n\n{lines}"
    pr = create_pr(project, title or f"Promote {a['name']} to {b['name']}", text, b["branch"], head=head,
                   reviewers=reviewers)
    if old:
        pr["replaced"] = old["number"]
    return {**pr, "title": title or f"Promote {a['name']} to {b['name']}", "created": True}


# ---- promoting one feature ----------------------------------------------------------------------------
# A promote above moves a whole branch. Here a feature that was merged into the lower branch gets its own
# pull request into the upper one: a branch cut from the upper branch's head with only that feature's file
# changes. It is built from the merged pull request, so it works whether or not the feature branch still exists.

_SKIP_HEADS = ("promote/", "release/")
_features_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}


def release_branch(head: str) -> str:
    return "release/" + re.sub(r"[^A-Za-z0-9._/-]+", "-", head).strip("/-")[:80]


def _pr_files(project: dict[str, Any], number: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(1, 31):
        rows = _api(project, "GET", f"/pulls/{number}/files", query={"per_page": 100, "page": page})
        out += rows
        if len(rows) < 100:
            break
    return out


def _feature_steps(files: list[dict[str, Any]], base: dict[str, str], upper: dict[str, str]
                   ) -> tuple[list[tuple[str, str | None]], list[str]]:
    """What a feature's file changes come to on the upper branch: (path, new blob or None to delete) to apply,
    and the paths whose upper-branch version is neither the feature's nor the one the feature started from."""
    apply: list[tuple[str, str | None]] = []
    conflicts: list[str] = []

    def put(path: str, new: str | None, start: str | None) -> None:
        cur = upper.get(path)
        if cur == new:
            return  # already the same there
        if cur == start:
            apply.append((path, new))
        else:
            conflicts.append(path)

    for f in files:
        path, status = f["filename"], f.get("status")
        if status == "removed":
            put(path, None, base.get(path))
        elif status == "renamed" and f.get("previous_filename"):
            put(f["previous_filename"], None, base.get(f["previous_filename"]))
            put(path, f["sha"], base.get(path))
        else:
            put(path, f["sha"], base.get(path))
    return apply, conflicts


def promote_features(project: dict[str, Any], from_id: int, to_id: int) -> dict[str, Any]:
    """Features merged into the lower environment's branch that the upper one does not have yet."""
    a, b = _env_pair(project, from_id, to_id)
    key = (project["id"], a["branch"], b["branch"], _sha(project, a["branch"]), _sha(project, b["branch"]))
    hit = _features_cache.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    _, upper = _files(project, key[4])
    _, lower = _files(project, key[3])
    merged = [p for p in _api(project, "GET", "/pulls", query={"state": "closed", "base": a["branch"], "per_page": 40,
                                                                "sort": "updated", "direction": "desc"})
              if p.get("merged_at") and not p["head"]["ref"].startswith(_SKIP_HEADS)][:20]
    merged.sort(key=lambda p: p["merged_at"])
    waiting: list[dict[str, Any]] = []
    done = 0
    touched: dict[str, list[int]] = {}
    for p in merged:
        files = _pr_files(project, p["number"])
        if not files:
            continue
        # present when every changed path already matches on the upper branch (conflicts are for the button).
        # A path the upper branch holds exactly as the lower one does now has this feature and any later ones.
        pending = False
        paths = []
        for f in files:
            paths.append(f["filename"])
            if f.get("status") == "removed":
                pending = pending or (f["filename"] in upper and upper[f["filename"]] != lower.get(f["filename"]))
            else:
                have = upper.get(f["filename"])
                pending = pending or (have != f["sha"] and have != lower.get(f["filename"]))
        if not pending:
            done += 1
            continue
        waiting.append({"number": p["number"], "title": p["title"], "head": p["head"]["ref"], "url": p["html_url"],
                        "merged_at": p["merged_at"], "author": _user(p.get("user")), "files": len(files),
                        "after": sorted({n for path in paths for n in touched.get(path, [])})})
        for path in paths:
            touched.setdefault(path, []).append(p["number"])
    existing = _api(project, "GET", "/pulls", query={"state": "open", "base": b["branch"], "per_page": 50})
    for w in waiting:
        pr = next((e for e in existing if e["head"]["ref"] == release_branch(w["head"])), None)
        w["open_pr"] = {"number": pr["number"], "url": pr["html_url"]} if pr else None
    out = {"from": a["name"], "to": b["name"], "features": waiting, "already_in": done}
    _features_cache[key] = (time.time(), out)
    return out


def promote_feature(project: dict[str, Any], from_id: int, to_id: int, number: int, title: str | None,
                    body: str | None, reviewers: list[str] | None = None) -> dict[str, Any]:
    """Open a pull request into the upper branch that carries just this merged feature."""
    a, b = _env_pair(project, from_id, to_id)
    p = _api(project, "GET", f"/pulls/{number}")
    if not p.get("merged_at") or p["base"]["ref"] != a["branch"]:
        raise GitError(f"Pull request #{number} was not merged into {a['branch']} ({a['name']})")
    name = release_branch(p["head"]["ref"])
    old = _api(project, "GET", "/pulls", query={"state": "open", "head": f"{repo_of(project)[0]}:{name}", "base": b["branch"]})
    if old:
        return {"url": old[0]["html_url"], "number": old[0]["number"], "created": False, "already_open": True,
                "head": name, "base": b["branch"]}
    files = _pr_files(project, number)
    if not files:
        raise GitError(f"Pull request #{number} changed no files")
    b_sha = _sha(project, b["branch"])
    b_tree, upper = _files(project, b_sha)
    mb = (_api(project, "GET", f"/compare/{p['base']['sha']}...{p['head']['sha']}").get("merge_base_commit") or {}).get("sha")
    base = _files(project, mb)[1] if mb else {}
    apply, conflicts = _feature_steps(files, base, upper)
    if conflicts:
        more = f" and {len(conflicts) - 6} more" if len(conflicts) > 6 else ""
        raise GitError(
            f"#{number} can't go to {b['name']} on its own: {', '.join(conflicts[:6])}{more} differ{'s' if len(conflicts) == 1 else ''} "
            f"in {b['name']} from where this feature started. Another feature in {a['name']} that {b['name']} "
            f"does not have changed {'it' if len(conflicts) == 1 else 'them'} first. Send that feature first, or promote all of {a['name']}.")
    if not apply:
        raise GitError(f"{b['name']} already has everything from #{number}")
    head_tree = _api(project, "GET", f"/git/commits/{p['head']['sha']}")["tree"]["sha"]
    modes = {e["path"]: e["mode"] for e in _api(project, "GET", f"/git/trees/{head_tree}", query={"recursive": "1"}).get("tree") or []
             if e.get("type") == "blob"}
    entries = [{"path": path, "mode": modes.get(path, "100644"), "type": "blob", "sha": sha} for path, sha in apply]
    tree = _api(project, "POST", "/git/trees", {"base_tree": b_tree, "tree": entries})
    heading = (title or p["title"]).strip()
    commit = _api(project, "POST", "/git/commits", {
        "message": f"{heading}\n\nFeature from {a['name']} (#{number}), sent to {b['name']} on its own.",
        "tree": tree["sha"], "parents": [b_sha]})
    try:
        _api(project, "PATCH", f"/git/refs/heads/{name}", {"sha": commit["sha"], "force": True})
    except GitError:
        _api(project, "POST", "/git/refs", {"ref": f"refs/heads/{name}", "sha": commit["sha"]})
    listing = "\n".join(f"- `{path}`{' (removed)' if sha is None else ''}" for path, sha in apply[:40])
    text = (body or "").strip() or (f"Sends #{number} (\"{p['title']}\") from `{a['branch']}` ({a['name']}) to `{b['branch']}` ({b['name']}) on its own, "
                                      f"without the other features waiting in {a['name']}.\n\n{listing}")
    pr = create_pr(project, heading, text, b["branch"], head=name, reviewers=reviewers)
    _features_cache.clear()
    return {**pr, "title": heading, "files": len(apply), "created": True}


# ---- example GitHub Actions workflow ----------------------------------------------------------------

def workflow_template(project: dict[str, Any]) -> str:
    """An example workflow for the customer's own repository. Eltmo never runs it: GitHub does."""
    envs = environment_branches(project)
    branches = [e["branch"] for e in envs if e["kind"] != "development"] or ["main"]
    root = git_ops.repo_root(project)
    sub = "."
    if root:
        try:
            sub = str(Path(project["path"]).resolve().relative_to(root.resolve())) or "."
        except ValueError:
            pass
    deploys = "\n".join(
        f"""  deploy-{e['kind']}:
    if: github.event_name == 'push' && github.ref == 'refs/heads/{e['branch']}'
    runs-on: ubuntu-latest
    environment: {e['name']}   # add required reviewers in GitHub > Settings > Environments
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: {{ python-version: '3.11' }}
      - run: pip install dbt-core dbt-postgres   # swap in your adapter
      - run: dbt deps && dbt build --target {e['name']}
        working-directory: {sub}
        env:
          DBT_PROFILES_DIR: ${{{{ github.workspace }}}}/{sub}
          DBT_PASSWORD: ${{{{ secrets.DBT_{e['kind'].upper()}_PASSWORD }}}}
"""
        for e in envs if e["kind"] != "development")
    return f"""# Example dbt CI/CD workflow. GitHub runs this in your repository: Eltmo only shows its
# results on pull requests. Adjust the adapter, secrets and targets to your setup.
name: dbt CI

on:
  pull_request:
    branches: [{', '.join(branches)}]
  push:
    branches: [{', '.join(branches)}]

jobs:
  check:
    if: github.event_name == 'pull_request'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: {{ fetch-depth: 0 }}
      - uses: actions/setup-python@v5
        with: {{ python-version: '3.11' }}
      - run: pip install dbt-core dbt-postgres   # swap in your adapter
      - run: dbt deps && dbt parse
        working-directory: {sub}
        env:
          DBT_PROFILES_DIR: ${{{{ github.workspace }}}}/{sub}
          DBT_PASSWORD: ${{{{ secrets.DBT_CI_PASSWORD }}}}
      # Build only what the pull request changed (and what it needs), if you store production's state:
      # - run: dbt build --select +state:modified+ --state prod-state
{deploys}"""


def install_workflow(project: dict[str, Any]) -> dict[str, Any]:
    root = git_ops.repo_root(project)
    if not root:
        raise GitError("This project is not in a git repository")
    target = root / ".github" / "workflows" / "dbt-ci.yml"
    if target.exists():
        raise GitError(".github/workflows/dbt-ci.yml already exists in the repository")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(workflow_template(project))
    return {"path": ".github/workflows/dbt-ci.yml"}
