"""The public demo's front door (app/demodoor.py): it starts the app for people, not for robots, and keeps to a budget."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import pytest

from app import demodoor

APP = """
import http.server, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header('Content-Length', '7'); self.end_headers(); self.wfile.write(b'the app')
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()
"""


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def door(tmp_path):
    started = []

    def run(**env):
        port, app = _port(), _port()
        (tmp_path / "app.py").write_text(APP)
        started.append(subprocess.Popen(
            [sys.executable, "-I", demodoor.__file__, sys.executable, str(tmp_path / "app.py"), str(app)],
            env={**os.environ, "PORT": str(port), "ELTMO_PUBLIC_DEMO_APP_PORT": str(app),
                 "ELTMO_PUBLIC_DEMO_DIR": str(tmp_path / "live"), "ELTMO_PUBLIC_DEMO_STATE": str(tmp_path), **env}))

        def call(path, method="GET"):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
            try:
                with urllib.request.urlopen(req, timeout=10) as res:
                    return res.status, res.read().decode()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read().decode()

        for _ in range(100):
            try:
                call("/api/ready")
                return call
            except OSError:
                time.sleep(0.05)
        raise AssertionError("the door did not open")

    yield run
    for p in started:
        p.terminate()
        p.wait(15)


def test_the_app_starts_for_a_person_and_not_for_a_robot(door):
    call = door()
    assert "Look around" in call("/")[1] and "Look around" in call("/p/1/catalog/model.shop.orders")[1]
    assert call("/wp-login.php")[0] == 404 and call("/api/projects")[0] == 503 and call("/x", "POST")[0] == 503
    assert "Disallow: /" in call("/robots.txt")[1]
    assert call("/demo/start", "POST")[0] == 202
    for _ in range(100):
        if call("/")[1] == "the app":
            break
        time.sleep(0.1)
    assert call("/api/projects") == (200, "the app")


def test_a_budget_that_cannot_be_kept_keeps_the_demo_closed(door):
    call = door(ELTMO_PUBLIC_DEMO_BUDGET="1.5")  # the folder is not a volume
    assert "closed for now" in call("/")[1]
    assert call("/demo/start", "POST")[0] == 503


def _meter(tmp_path, monkeypatch, budget=1.5):
    monkeypatch.setattr(os.path, "ismount", lambda p: True)
    return demodoor.Meter(budget, 17, tmp_path)


def test_the_sum_survives_a_restart_and_starts_again_next_month(tmp_path, monkeypatch):
    m = _meter(tmp_path, monkeypatch)
    m.at -= 3600
    m.sent = 10_000_000_000
    m.tick()
    assert 0.5 < m.dollars < 0.6 and not m.closed()
    m.dollars = 1.5
    m.save()
    assert _meter(tmp_path, monkeypatch).closed()
    monkeypatch.setattr(demodoor.Meter, "_now", lambda self: "2031-01-17")
    assert not _meter(tmp_path, monkeypatch).closed()


@pytest.mark.parametrize("text", ["", "{}", '{"month": 1}', "[]"])
def test_a_damaged_sum_closes_the_demo(tmp_path, monkeypatch, text):
    (tmp_path / "demo-spend.json").write_text(text)
    assert _meter(tmp_path, monkeypatch).closed()


def test_a_gigabyte_and_a_processor_cost_what_railway_says(tmp_path, monkeypatch):
    m = _meter(tmp_path, monkeypatch)
    monkeypatch.setattr(m, "_memory", lambda: 1_000_000_000)
    before, m.at = m.dollars, m.at - 86400
    monkeypatch.setattr(m, "_cpu", lambda: m.cpu + 86400)
    m.tick()
    assert m.dollars - before == pytest.approx(1.0, abs=0.01)  # 30 dollars a month
    m.save()
    assert json.loads(Path(m.file).read_text())["dollars"] == pytest.approx(m.dollars, abs=1e-5)


def test_the_billing_month():
    assert demodoor.month_of(date(2026, 12, 17), 17) == "2026-12-17"
    assert demodoor.month_of(date(2027, 1, 16), 17) == "2026-12-17"
    assert demodoor.month_of(date(2026, 3, 1), 17) == "2026-02-17"
