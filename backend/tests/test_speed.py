"""Things that keep pages fast, and that must not change what the pages show."""
import gzip
import json
import subprocess
import time
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from app import artifacts, compress, db, files, git_ops, ide, lineage, store


def _git(root, *args):
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=root, check=True, capture_output=True)


# ---- compression ----------------------------------------------------------------------------------

def _app(tmp_path):
    big = [{"n": i, "name": "a model"} for i in range(200)]
    (tmp_path / "x.js").write_text("plain" * 500)
    (tmp_path / "x.js.br").write_bytes(b"brotli")
    (tmp_path / "x.js.gz").write_bytes(gzip.compress(b"plain" * 500))
    (tmp_path / "y.js").write_text("only plain")
    app = Starlette(routes=[
        Route("/big", lambda r: JSONResponse(big, headers={"Vary": "Cookie"})),
        Route("/small", lambda r: JSONResponse({"ok": True})),
        Route("/text", lambda r: PlainTextResponse("x" * 5000)),
        Route("/lines", lambda r: StreamingResponse(iter([b'{"a": 1}\n' * 300, b'{"b": 2}\n']), media_type="application/json")),
        Mount("/assets", compress.BuiltAssets(directory=tmp_path))])
    app.add_middleware(compress.CompressJSON)
    return TestClient(app), big


def test_json_is_compressed_only_when_it_helps(tmp_path):
    client, big = _app(tmp_path)
    r = client.get("/big", headers={"Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip" and r.json() == big
    assert int(r.headers["content-length"]) < len(json.dumps(big)) / 5
    assert "Cookie" in r.headers["vary"] and "Accept-Encoding" in r.headers["vary"]
    for path in ("/small", "/text", "/lines"):  # too small, not JSON, sent in pieces
        assert "content-encoding" not in client.get(path, headers={"Accept-Encoding": "gzip"}).headers
    assert client.get("/lines", headers={"Accept-Encoding": "gzip"}).text.endswith('{"b": 2}\n')
    for refuses in ("identity", "gzip;q=0"):
        r = client.get("/big", headers={"Accept-Encoding": refuses})
        assert "content-encoding" not in r.headers and r.json() == big


def test_built_files_come_as_the_browser_takes_them(tmp_path):
    client, _ = _app(tmp_path)
    with client.stream("GET", "/assets/x.js", headers={"Accept-Encoding": "gzip, br"}) as r:
        assert r.headers["content-encoding"] == "br" and "javascript" in r.headers["content-type"]
        assert b"".join(r.iter_raw()) == b"brotli"
    r = client.get("/assets/x.js", headers={"Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip" and r.text == "plain" * 500
    r = client.get("/assets/x.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in r.headers and r.text == "plain" * 500
    assert client.get("/assets/y.js", headers={"Accept-Encoding": "br"}).text == "only plain"


# ---- app database connections -----------------------------------------------------------------------

class _FakeConn:
    def __init__(self):
        self.closed, self.dead, self.info = 0, False, self
        self.transaction_status = 0  # idle

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, sql):
                if conn.dead:
                    raise db.psycopg2.OperationalError("server closed the connection unexpectedly")
        return Cur()

    def rollback(self): pass
    def close(self): self.closed = 1


@pytest.fixture()
def pool(monkeypatch):
    opened = []
    monkeypatch.setattr(db.psycopg2, "connect", lambda *a, **k: opened.append(_FakeConn()) or opened[-1])
    return db._Pool(20, "postgresql://x"), opened


def test_connections_stay_open_between_requests(pool):
    p, opened = pool
    for _ in range(3):  # three pages that each use five connections at once
        held = [p.getconn() for _ in range(5)]
        for c in held:
            p.putconn(c)
    assert len(opened) == 5
    held = [p.getconn() for _ in range(20)]
    for c in held:
        p.putconn(c)
    assert sum(not c.closed for c in opened) == db._KEEP  # a rush does not keep every connection


def test_a_connection_the_server_dropped_is_replaced(pool, monkeypatch):
    p, opened = pool
    c = p.getconn()
    p.putconn(c)
    c.dead = True
    monkeypatch.setattr(db, "_CHECK_AFTER", 0.0)
    fresh = p.getconn()
    assert fresh is not c and c.closed and not fresh.dead


# ---- git ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line,want", [
    ("## main", ("main", None, 0, 0)),
    ("## feat/x...origin/feat/x", ("feat/x", "origin/feat/x", 0, 0)),
    ("## main...origin/main [ahead 2, behind 13]", ("main", "origin/main", 2, 13)),
    ("## main...origin/main [behind 1]", ("main", "origin/main", 0, 1)),
    ("## old...origin/old [gone]", ("old", None, 0, 0)),
    ("## HEAD (no branch)", ("HEAD", None, 0, 0)),
    ("## No commits yet on main", ("main", None, 0, 0)),
])
def test_branch_line(line, want):
    assert git_ops._branch_line(line) == want


def test_status_and_branches_of_a_real_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(git_ops, "has_git_access", lambda repo: False)
    monkeypatch.setattr(git_ops, "protected_branches", lambda project, root=None: {"main": "why"})
    monkeypatch.setattr(git_ops, "_identity", lambda: (None, None))
    origin, root = tmp_path / "origin", tmp_path / "work"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "a.sql").write_text("select 1")
    _git(origin, "add", ".")
    _git(origin, "commit", "-q", "-m", "one")
    _git(origin, "branch", "other")
    _git(tmp_path, "clone", "-q", str(origin), str(root))
    project = {"path": str(root), "id": 1}
    clean = git_ops.status(project)
    assert (clean["branch"], clean["upstream"], clean["ahead"], clean["files"], clean["stash_count"]) == ("main", "origin/main", 0, [], 0)
    _git(root, "checkout", "-q", "-b", "feat/x", "--track", "origin/main")
    (root / "b.sql").write_text("select 2")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "two")
    (root / "a.sql").write_text("select 3")
    _git(root, "stash")
    (root / "new file.sql").write_text("select 4")
    st = git_ops.status(project)
    assert (st["branch"], st["upstream"], st["ahead"], st["behind"], st["stash_count"]) == ("feat/x", "origin/main", 1, 0, 1)
    assert [(f["path"], f["status"]) for f in st["files"]] == [("new file.sql", "added")]
    assert git_ops.branches(project) == {"current": "feat/x", "local": ["feat/x", "main"], "remote_only": ["other"], "protected": {"main": "why"}}
    _git(root, "checkout", "-q", "--detach")
    assert git_ops.branches(project)["current"] == "HEAD" == git_ops.status(project)["branch"]


# ---- files --------------------------------------------------------------------------------------------

def test_file_tree_skips_packages_and_keeps_the_rest(tmp_path):
    for f in ("models/b.sql", "models/a/c.sql", "models/a.sql", "dbt_packages/p/models/x.sql", "target/run.sql", ".git/x.txt",
              ".agents/skills/s.md", "models/.hidden/x.sql", "models/.agents/x.md", "seeds/s.csv", "models/pic.png"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    (tmp_path / "macros").mkdir()
    project = {"path": str(tmp_path)}
    assert [f["path"] for f in files.tree(project)] == \
        [".agents/skills/s.md", "models/a/c.sql", "models/a.sql", "models/b.sql", "seeds/s.csv"]
    assert [f["path"] for f in ide.tree(project) if f["dir"]] == [".agents", ".agents/skills", "macros", "models", "models/a", "seeds"]


# ---- profiles, lineage -----------------------------------------------------------------------------------

def test_recent_profiles_match_the_list_of_each_node(tmp_path, monkeypatch):
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path))
    store.init()
    with store.connect() as conn:
        cols = {r[1]: r for r in conn.raw.execute("PRAGMA table_info(profiles)").fetchall()}
        pid = conn.insert("INSERT INTO projects (name, path, executable, created_at) VALUES (?, ?, ?, ?)", ("p", str(tmp_path), "dbt", store.now()))
        for i in range(12):
            row = {"project_id": pid, "unique_id": f"model.p.{i % 3}", "environment": ("Production", "Development")[i % 4 == 0], "columns": "[]"}
            for name, c in cols.items():
                if c[3] and c[4] is None and name not in row and not c[5]:
                    row[name] = 0 if "INT" in c[2] else store.now()
            conn.execute(f"INSERT INTO profiles ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
    for env in ("Production", "Development", "Nowhere"):
        got = store.recent_profiles(pid, env, 2)
        for uid in ("model.p.0", "model.p.1", "model.p.2"):
            assert got.get(uid, []) == store.list_profiles(pid, uid, 2, env)


def test_column_lineage_is_kept_for_each_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(lineage.ingest, "column_stamp", lambda p: ())
    monkeypatch.setattr(lineage.ingest, "column_tables", lambda p, m: [])
    lineage._column_cache.clear()
    made = []
    real = lineage._compute_column_graph
    monkeypatch.setattr(lineage, "_compute_column_graph", lambda *a: made.append(1) or real(*a))
    views = []
    for env in ("dev", "prod"):
        target = tmp_path / env / "target"
        target.mkdir(parents=True)
        src = {"resource_type": "source", "name": "raw", "schema": "s", "database": "d", "columns": {"id": {"name": "id"}, "a": {"name": "a"}}}
        mod = {"resource_type": "model", "name": "m", "schema": "s", "database": "d", "columns": {"id": {"name": "id"}, "b": {"name": "b"}},
               "compiled_code": 'with x as (select id, a from "d"."s"."raw") select id, a + 1 as b from x'}
        (target / "manifest.json").write_text(json.dumps({"metadata": {"adapter_type": "duckdb"}, "nodes": {"model.p.m": mod}, "sources": {"source.p.s.raw": src}}))
        views.append({"path": str(tmp_path / env), "id": None})
    for _ in range(3):
        for v in views:
            edges = {(e["source_column"], e["target_column"], e["transformation"]) for e in lineage.column_graph(v)["edges"]}
            assert edges == {("id", "id", "passthrough"), ("a", "b", "transformed")}
    assert len(made) == 2


def test_a_manifest_is_read_once_when_a_page_asks_for_it_several_times(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    path = tmp_path / "manifest.json"
    path.write_text('{"nodes": {}}')
    reads = []
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (reads.append(self), time.sleep(0.05), real(self, *a, **k))[2])
    with ThreadPoolExecutor(6) as ex:
        out = list(ex.map(lambda _: artifacts._load(path), range(6)))
    assert out == [{"nodes": {}}] * 6 and len(reads) == 1
