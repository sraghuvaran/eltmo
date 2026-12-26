"""Run logs live in files or object storage, with a pointer in the database; old database logs keep working."""
from __future__ import annotations

import pytest


@pytest.fixture()
def st(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    monkeypatch.delenv("ELTMO_LOG_STORE", raising=False)
    monkeypatch.delenv("ELTMO_LOG_DIR", raising=False)
    from app import db, store

    db._db = None
    store.init()
    store._log_refs.clear()
    with store.connect() as conn:
        conn.execute("INSERT INTO projects (name, path, created_at) VALUES ('p', '/tmp/p', ?)", (store.now(),))
    return store


def test_new_runs_log_to_a_file_and_follow_by_offset(st):
    rid = st.create_run(1, "dbt run")
    assert st._log_ref(rid) == f"file:0/{rid}.log"
    st.append_log(rid, "héllo ")
    st.append_log(rid, "wörld\n")
    status, text, off = st.run_log_chunk(rid, 0)
    assert (status, text) == ("running", "héllo wörld\n") and off == len("héllo wörld\n".encode())
    st.append_log(rid, "more\n")
    assert st.run_log_chunk(rid, off)[1:] == ("more\n", off + 5)
    assert st.run_log_chunk(rid, off + 5)[1] == ""
    st.finish_run(rid, "success", 0, 1.0)
    assert st.get_run(rid)["log"] == "héllo wörld\nmore\n"
    with st.connect() as conn:  # nothing in the database row
        assert conn.execute("SELECT log FROM runs WHERE id = ?", (rid,)).fetchone()["log"] == ""


def test_partial_character_waits_for_the_rest(tmp_path, st):
    from app import runlogs

    rid = st.create_run(1, "dbt run")
    ref = st._log_ref(rid)
    path = runlogs._file(ref)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as f:
        f.write("é".encode()[:1])
    assert runlogs.read_from(ref, 0) == ("", 0)
    with open(path, "ab") as f:
        f.write("é".encode()[1:])
    assert runlogs.read_from(ref, 0) == ("é", 2)


def test_old_database_logs_still_work_and_move(st, monkeypatch):
    with st.connect() as conn:
        rid = conn.insert("INSERT INTO runs (project_id, command, status, source, started_at, finished_at, log)"
                          " VALUES (1, 'dbt run', 'success', 'app', ?, ?, 'old log\n')", (st.now(), st.now()))
    assert st.get_run(rid)["log"] == "old log\n"
    assert st.run_log_since(rid, 3) == ("success", " log\n")
    st.append_log(rid, "tail\n")  # still appended in the database
    assert st.get_run(rid)["log"] == "old log\ntail\n"
    assert st.migrate_db_logs() == 1 and st.migrate_db_logs() == 0
    run = st.get_run(rid)
    assert run["log"] == "old log\ntail\n" and run["log_ref"].startswith("file:")
    with st.connect() as conn:
        assert conn.execute("SELECT log FROM runs WHERE id = ?", (rid,)).fetchone()["log"] == ""


def test_db_mode_keeps_logs_in_the_database(st, monkeypatch):
    monkeypatch.setenv("ELTMO_LOG_STORE", "db")
    rid = st.create_run(1, "dbt run")
    st.append_log(rid, "x\n")
    assert st.get_run(rid)["log"] == "x\n" and st.get_run(rid)["log_ref"] is None


def test_retention_deletes_log_files(st, tmp_path):
    from app import retention, runlogs

    rid = st.create_run(1, "dbt run")
    st.append_log(rid, "bye\n")
    st.finish_run(rid, "success", 0, 1.0)
    path = runlogs._file(st._log_ref(rid))
    assert path.exists()
    with st.connect() as conn:
        conn.execute("UPDATE runs SET finished_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (rid,))
    retention.save({"run_log_days": 30})
    retention.purge_app_data()
    assert not path.exists() and st.get_run(rid)["log"] == ""
    # whole runs
    rid2 = st.create_run(1, "dbt run")
    st.append_log(rid2, "x")
    st.finish_run(rid2, "success", 0, 1.0)
    p2 = runlogs._file(st._log_ref(rid2))
    with st.connect() as conn:
        conn.execute("UPDATE runs SET finished_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (rid2,))
    retention.save({"run_log_days": 0, "runs_days": 30})
    retention.purge_app_data()
    assert st.get_run(rid2) is None and not p2.exists()


def test_deleting_a_project_removes_its_logs(st):
    from app import runlogs

    rid = st.create_run(1, "dbt run")
    st.append_log(rid, "x")
    path = runlogs._file(st._log_ref(rid))
    st.delete_project(1)
    assert not path.exists()


def test_a_reference_cannot_leave_the_log_folder(st):
    from app import runlogs

    with pytest.raises(ValueError):
        runlogs._file("file:../../etc/passwd")


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body):
        self.objects[Key] = Body

    def list_objects_v2(self, Bucket, Prefix, **_):
        return {"Contents": [{"Key": k, "Size": len(v)} for k, v in self.objects.items() if k.startswith(Prefix)],
                "IsTruncated": False}

    def get_object(self, Bucket, Key):
        import io
        return {"Body": io.BytesIO(self.objects[Key])}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)


def test_object_storage_logs(st, monkeypatch):
    from app import runlogs

    fake = FakeS3()
    monkeypatch.setattr(runlogs, "_client", fake)
    monkeypatch.setenv("ELTMO_LOG_STORE", "s3")
    monkeypatch.setenv("ELTMO_LOG_S3_BUCKET", "b")
    rid = st.create_run(1, "dbt run")
    assert st._log_ref(rid) == f"s3:{rid}"
    st.append_log(rid, "one\n")
    st.append_log(rid, "two\n")  # grouped within the flush window
    status, text, off = st.run_log_chunk(rid, 0)
    assert text == "one\ntwo\n" and off == 8
    runlogs._last_flush.clear()
    st.append_log(rid, "three\n")
    st.finish_run(rid, "success", 0, 1.0)
    assert len(fake.objects) >= 2
    assert st.run_log_chunk(rid, off)[1:] == ("three\n", off + 6)
    assert st.get_run(rid)["log"] == "one\ntwo\nthree\n"
    st.delete_run_logs([rid])
    assert not fake.objects
