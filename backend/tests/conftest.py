"""Shared test settings."""
import pytest


@pytest.fixture(autouse=True)
def _shared_database_allowed(monkeypatch):
    # most tests make staging and production on the sample project's one DuckDB file; the rule that
    # each environment has its own database is tested on its own (test_deploys)
    monkeypatch.setenv("ELTMO_ALLOW_SHARED_DATABASE", "on")


@pytest.fixture(autouse=True)
def _jobs_editable_in_the_app(monkeypatch):
    # most tests create staging and production jobs through the API; jobs as files is tested in test_jobfiles
    monkeypatch.setenv("ELTMO_JOBS_FROM_FILES", "off")


@pytest.fixture(autouse=True)
def _open_setup_allowed(monkeypatch):
    # TestClient browses "testserver", not localhost; the setup rules for public servers are tested in test_security
    monkeypatch.setenv("ELTMO_ALLOW_OPEN_SETUP", "true")


@pytest.fixture(autouse=True)
def _no_load_summaries_from_another_test():
    # summaries are kept by run id, and every test starts counting its runs at 1 again
    from app import ingest_health

    ingest_health._cache.clear()


@pytest.fixture(autouse=True)
def _no_health_from_another_test():
    # health is kept for a few seconds by project id, and every test's first project is number 1
    from app import entity_health

    entity_health.invalidate()
