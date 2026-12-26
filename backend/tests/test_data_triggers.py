"""Jobs that start when their data arrives (dlt loads, dbt sources)."""
from __future__ import annotations

import pytest

from test_deploys import _done, client, fake_runs  # noqa: F401
from test_enterprise import H, _setup, repo  # noqa: F401


def _project(client, repo):
    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    return pid, f"/api/projects/{pid}"


def test_validation(client, repo):
    pid, base = _project(client, repo)
    body = {"name": "j", "steps": [{"command": "build"}]}
    bad = client.post(f"{base}/jobs", headers=H, json={**body, "data_triggers": [{"kind": "source", "source": "orders"}]})
    assert bad.status_code == 400 and "source_name.table_name" in bad.text
    bad = client.post(f"{base}/jobs", headers=H, json={**body, "data_triggers": [{"kind": "dlt", "pipeline": "Bad Name"}]})
    assert bad.status_code == 400
    bad = client.post(f"{base}/jobs", headers=H, json={**body, "data_triggers": [{"kind": "ftp"}]})
    assert bad.status_code == 400
    ok = client.post(f"{base}/jobs", headers=H, json={**body, "min_gap_minutes": 0, "data_triggers": [
        {"kind": "dlt", "pipeline": "pokeapi"}, {"kind": "dlt", "pipeline": "pokeapi"},
        {"kind": "source", "source": "raw.orders"}]})
    assert ok.status_code == 201, ok.text
    job = ok.json()
    assert job["data_triggers"] == [{"kind": "dlt", "pipeline": "pokeapi"}, {"kind": "source", "source": "raw.orders"}]
    assert job["min_gap_minutes"] == 0


def test_new_data_starts_the_job_once_and_waits_its_gap(client, repo, fake_runs, monkeypatch):
    from app import datatriggers

    pid, base = _project(client, repo)
    job = client.post(f"{base}/jobs", headers=H, json={
        "name": "When orders arrive", "steps": [{"command": "build"}], "min_gap_minutes": 10,
        "data_triggers": [{"kind": "source", "source": "raw.orders"}]}).json()
    marks = {"raw.orders": "max:2026-01-01"}
    monkeypatch.setattr(datatriggers, "current_mark", lambda view, trig: marks[trig["source"]])
    monkeypatch.setattr(datatriggers, "view_for", lambda project, env: {})

    def look():
        datatriggers._checked.clear()  # noqa: SLF001
        return client.portal.call(datatriggers.check_all)

    assert look() == []  # the first look only remembers
    assert look() == []  # nothing changed
    marks["raw.orders"] = "max:2026-01-02"
    started = look()
    assert len(started) == 1
    jr = _done(client, started[0])
    assert jr["trigger"] == "data" and "raw.orders" in jr["triggered_by"] and jr["status"] == "success"
    assert [s[0] for s in fake_runs] == ["build", "docs generate"]

    # more data right away: held back by the gap, picked up later (the mark was not moved)
    marks["raw.orders"] = "max:2026-01-03"
    assert look() == []
    client.put(f"/api/jobs/{job['id']}", headers=H, json={
        "name": "When orders arrive", "steps": [{"command": "build"}], "min_gap_minutes": 0,
        "data_triggers": [{"kind": "source", "source": "raw.orders"}]})
    again = look()
    assert len(again) == 1 and _done(client, again[0])["status"] == "success"
    assert look() == []


def test_dlt_pipeline_mark_follows_loads_with_rows(monkeypatch):
    from app import datatriggers, ingest_health

    runs = [{"id": 9, "status": "success"}, {"id": 8, "status": "error"}, {"id": 7, "status": "success"}]
    monkeypatch.setattr(ingest_health, "_runs_by_pipeline", lambda view: {"p": runs})
    monkeypatch.setattr(ingest_health, "_summary", lambda rid: {"rows": {"t": 0}} if rid == 9 else {"rows": {"t": 5}})
    assert datatriggers.pipeline_mark({}, "p") == "run:7"  # the newest load with no rows is no news
    monkeypatch.setattr(ingest_health, "_summary", lambda rid: None)  # a load that reported nothing counts
    assert datatriggers.pipeline_mark({}, "p") == "run:9"
    assert datatriggers.pipeline_mark({}, "other") is None
    monkeypatch.setattr(ingest_health, "_summary", lambda rid: {"rows": {}})  # summary line without counts
    assert datatriggers.pipeline_mark({}, "p") == "run:9"


def test_first_load_of_a_never_loaded_pipeline_fires(monkeypatch):
    from app import datatriggers

    marks = {}
    monkeypatch.setattr(datatriggers, "_mark_get", lambda k: marks.get(k))
    monkeypatch.setattr(datatriggers, "_mark_set", lambda k, m: marks.__setitem__(k, m))
    monkeypatch.setattr(datatriggers, "view_for", lambda p, e: {})
    cur = {"m": None}
    monkeypatch.setattr(datatriggers, "current_mark", lambda v, t: cur["m"])
    job = {"id": 1, "data_triggers": [{"kind": "dlt", "pipeline": "p"}]}
    assert datatriggers.look(job, {}, None) == []  # nothing loaded: baseline only
    datatriggers._checked.clear()
    cur["m"] = "run:5"
    assert [c[1] for c in datatriggers.look(job, {}, None)] == ["run:5"]


def test_source_mark_reads_loaded_at_or_counts(monkeypatch):
    from app import artifacts, connections, datatriggers

    manifest = {"sources": {"source.p.raw.orders": {"source_name": "raw", "name": "orders", "relation_name": '"db"."raw"."orders"',
                                                   "loaded_at_field": "_loaded_at"},
                            "source.p.raw.items": {"source_name": "raw", "name": "items", "relation_name": '"db"."raw"."items"'}}}
    seen = []
    monkeypatch.setattr(artifacts, "manifest", lambda view: manifest)
    monkeypatch.setattr(connections, "query", lambda view, sql, **kw: seen.append(sql) or {"rows": [{"m": "2026-02-01", "n": 7}]})
    assert datatriggers.source_mark({}, "raw.orders") == "max:2026-02-01"
    assert datatriggers.source_mark({}, "source.p.raw.items") == "count:7"
    assert 'MAX("_loaded_at")' in seen[0] and "COUNT(*)" in seen[1]
    with pytest.raises(ValueError):
        datatriggers.source_mark({}, "raw.nothing")
