"""Telling the people behind governance: owners, consumers and readers.

Alert channels tell a team. This tells the persons who are named: an owner, the contact of a contract consumer,
someone who queried a model. Every attempt has an outcome (emailed, or why not), so a page never says that
somebody was told when nobody was.

Names come from YAML and sign-up forms, so mail only goes to accounts of this install and to addresses in the same
company domains; an outside address is reported, not mailed.
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import alerts, config, governance, store

log = logging.getLogger("eltmo.people")
_ADDRESS = re.compile(r"^[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+$")
# sharing one of these says nothing about working together
_PUBLIC_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
                "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "gmx.de", "mail.com", "zoho.com"}
MAX_MAILS = 200


class Directory:
    """Who the accounts and teams of this install are, read once for a batch of names."""

    def __init__(self) -> None:
        self.users = [u for u in store.list_users() if not u.get("disabled") and u.get("provider") != "service"]
        self.teams = {t["name"].lower(): {m["id"] for m in t["members"]} for t in store.list_teams()}
        self.domains = {u["email"].rsplit("@", 1)[-1].lower() for u in self.users if "@" in (u.get("email") or "")} - _PUBLIC_MAIL

    def find(self, who: str) -> list[dict[str, Any]]:
        """The accounts a name stands for: a username, an email address, a full name or a team."""
        text = who.strip().lower()
        hit = [u for u in self.users if text in ((u.get("username") or "").lower(), (u.get("email") or "").lower())]
        if hit:
            return hit
        if text in self.teams:
            return [u for u in self.users if u["id"] in self.teams[text]]
        named = [u for u in self.users if (u.get("name") or "").strip().lower() == text]
        return named if len(named) == 1 else []

    def addresses(self, who: str) -> tuple[list[str], str]:
        """Where to write to somebody, or why that is not possible."""
        users = self.find(who)
        if users:
            mails = sorted({u["email"] for u in users if _ADDRESS.match(u.get("email") or "")})
            return mails, "" if mails else "no email address on the account"
        if _ADDRESS.match(who.strip()):
            if who.strip().rsplit("@", 1)[-1].lower() in self.domains:
                return [who.strip()], ""
            return [], "the address is outside your organization"
        return [], "not an account, team or email address"


def is_me(user: dict[str, Any] | None, who: str | None, teams: set[str] | None = None) -> bool:
    """Whether an owner or steward written in a file means this person (or, with ``teams``, one of their teams)."""
    text = (who or "").strip().lower()
    if not user or not text:
        return False
    names = {str(user.get(k) or "").strip().lower() for k in ("username", "email", "name")} - {""}
    return any(part.strip() in names or part.strip() in (teams or set()) for part in [text, *text.split(",")])


def tell(project_id: int, people: list[dict[str, Any]], subject: str, body: str, link: str = "") -> list[dict[str, Any]]:
    """Email each of ``people`` (``who``, or ``email`` when their address is known, plus anything else) and return them with ``told`` and, when they were not,
    ``reason``. Never raises."""
    out = [dict(p) for p in people]
    if not governance.settings(project_id)["email_people"]:
        return [{**p, "told": False, "reason": "emailing people is turned off on the Governance page"} for p in out]
    if not config.env("ELTMO_SMTP_HOST"):
        return [{**p, "told": False, "reason": "email is not set up"} for p in out]
    book = Directory()
    targets: dict[str, str | None] = {}  # address -> what went wrong
    for p in out:
        mails, reason = book.addresses(str(p.get("email") or p.get("who") or ""))
        p["_to"], p["reason"] = mails, reason
        for a in mails:
            targets.setdefault(a.lower(), None)
    text = body + (f"\n\n{link}" if link else "") + "\n\nYou get this because you own, use or signed up for this data in Eltmo."

    def one(address: str) -> str | None:
        try:
            alerts._email([address], subject, text)
        except Exception as exc:  # noqa: BLE001 - one address failing must not stop the others
            log.warning("could not email %s: %s", address, exc)
            return str(exc)[:200]
        return None

    order = list(targets)
    if len(order) > MAX_MAILS:
        targets.update({a: "too many people to email at once" for a in order[MAX_MAILS:]})
        order = order[:MAX_MAILS]
    if order:
        targets[order[0]] = one(order[0])  # when the mail server is down, find out once
        rest = order[1:]
        if targets[order[0]] and "Could not send email" in (targets[order[0]] or "") and rest:
            targets[rest[0]] = one(rest[0])
            if targets[rest[0]]:
                targets.update({a: targets[rest[0]] for a in rest[1:]})
                rest = []
            else:
                rest = rest[1:]
        with ThreadPoolExecutor(max_workers=5) as pool:
            targets.update(zip(rest, pool.map(one, rest)))
    for p in out:
        mails = [a.lower() for a in p.pop("_to")]
        sent = [a for a in mails if targets[a] is None]
        p["told"] = bool(sent)
        if sent:
            p.pop("reason", None)
        elif mails:
            p["reason"] = targets[mails[0]]
    return out
