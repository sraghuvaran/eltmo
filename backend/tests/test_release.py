"""A release is one number in four places: version.py, CHANGELOG.md, the Helm chart, and the git tag
(scripts/release.sh). These tests keep the first three together and keep the changelog honest."""
from __future__ import annotations

from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from app import migrations, version

ROOT = Path(__file__).resolve().parents[2]


def test_changelog_leads_with_this_version():
    entries = version.changelog()
    assert entries, "CHANGELOG.md is missing or has no '## [x.y.z] - date' sections"
    assert entries[0]["version"] == version.VERSION
    assert entries[0]["date"]
    for e in entries:
        assert set(e["flags"]) <= set(version.KNOWN_FLAGS), e


def test_helm_chart_follows_the_release():
    chart = yaml.safe_load((ROOT / "deploy/helm/eltmo/Chart.yaml").read_text())
    assert chart["appVersion"] == version.VERSION and chart["version"] == version.VERSION


def _number(v: str) -> tuple[int, ...]:
    return tuple(int(n) for n in v.split("."))


def _unreleased() -> dict:
    """What is merged but not released yet, read like a release."""
    text = version.changelog_path().read_text(encoding="utf-8")
    entries = version.parse_changelog(text.replace("## [Unreleased]", "## [999.0.0]", 1))
    return next((e for e in entries if e["version"] == "999.0.0"), {"flags": []})


def test_a_release_with_migrations_says_so():
    entries = {e["version"]: e for e in version.changelog()}
    for m in migrations.MIGRATIONS:
        assert m.since, f"migration {m.number} needs `since` (the first release that has it)"
        # until its release is cut, a migration is announced under Unreleased
        entry = _unreleased() if _number(m.since) > _number(version.VERSION) else entries.get(m.since)
        assert entry, f"CHANGELOG.md has no section for {m.since}, which introduced migration {m.number}"
        assert "needs-migration" in entry["flags"], f"{m.since} has migration {m.number}: add 'Flags: needs-migration'"
        if not m.compatible:
            assert "breaking" in entry["flags"], f"migration {m.number} is not backward compatible: flag {m.since} 'breaking'"


def test_changelog_is_in_the_image():
    assert "COPY CHANGELOG.md" in (ROOT / "Dockerfile").read_text()


def test_upgrade_page_data(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.setenv("ELTMO_AUTH", "none")
    monkeypatch.setenv("ELTMO_SCHEDULER", "off")
    monkeypatch.setenv("ELTMO_BACKUP_SCHEDULE", "off")
    monkeypatch.setenv("ELTMO_UPDATE_CHECK", "off")
    from app import db, main

    db._db = None
    with TestClient(main.app) as c:
        data = c.get("/api/upgrade").json()
    assert data["version"] == version.VERSION
    assert data["schema"]["current"] == data["schema"]["latest"] == migrations.latest()
    assert data["schema"]["pending"] == 0 and data["update_available"] is False
    assert data["latest"] == {"disabled": True}
    assert data["changelog"][0]["version"] == version.VERSION
    assert data["previous_version"] is None
    db._db = None


def test_newer_release_detection():
    from app import upgrade

    assert upgrade.is_newer("0.3.1", "0.3.0") and upgrade.is_newer("v0.10.0", "0.9.9")
    assert not upgrade.is_newer("0.3.0", "0.3.0") and not upgrade.is_newer(None, "0.3.0") and not upgrade.is_newer("junk", "0.3.0")
