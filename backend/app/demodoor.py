"""The front door of a public demo (docs/public-demo.md): a small program that keeps the demo cheap.

Search engines and scanners visit every public address all day. If each visit woke the app, the server would hold its
memory all month. So this program, which holds about 20 MB, listens instead: it shows the first page itself, starts
the app when somebody presses "Look around", passes connections on to it, and stops it when no visitor has done
anything for a while.

With ELTMO_PUBLIC_DEMO_BUDGET (dollars a month) it also adds up what the server costs, at Railway's prices, and closes
the demo until the next month when the amount is reached. The sum is kept in /data, which has to be a volume. If it
cannot be kept or read, the demo stays closed: a limit that forgets is no limit.

Standard library only, and it is run as a file (``python -I demodoor.py``), so that it stays small."""
import asyncio
import json
import os
import signal
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

PORT = int(os.environ.get("PORT") or 8000)
APP_PORT = int(os.environ.get("ELTMO_PUBLIC_DEMO_APP_PORT") or 8001)  # only on this machine
LIVE = Path(os.environ.get("ELTMO_PUBLIC_DEMO_DIR") or "/tmp/eltmo-public-demo")
VISIT = LIVE.with_name(LIVE.name + ".visit")  # the app touches it when a visitor asks for something
STATE = Path(os.environ.get("ELTMO_PUBLIC_DEMO_STATE") or "/data")
IDLE = 600  # seconds without a visitor until the app stops
CONNECTIONS = 200
TICK, SAVE = 5, 30  # seconds between measurements, and between writing them down

# https://docs.railway.com/pricing/plans, December 2026
MONTH = 30 * 86400
PER_GB_SECOND, PER_CPU_SECOND, PER_GB_SENT = 10 / MONTH, 20 / MONTH, 0.05
LAST = 0.20  # dollars past the budget at which even this program ends
PAGE = os.sysconf("SC_PAGE_SIZE")
CLOCK = os.sysconf("SC_CLK_TCK")


def say(text: str) -> None:
    print(f"demo: {text}", file=sys.stderr, flush=True)


def month_of(today: date, first_day: int) -> str:
    """The day the current billing month began, as text."""
    if today.day >= first_day:
        return today.replace(day=first_day).isoformat()
    year, month = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    return date(year, month, first_day).isoformat()


class Meter:
    """What this server has cost since the billing month began."""

    def __init__(self, budget: float | None, first_day: int, folder: Path) -> None:
        self.budget, self.first_day, self.file = budget, min(max(first_day, 1), 28), folder / "demo-spend.json"
        self.dollars, self.sent, self.broken = 0.0, 0, ""
        self.month, self.app_pid = self._now(), 0
        self.at, self.cpu, self.saved = time.monotonic(), self._cpu(), 0.0
        if budget is None:
            return
        if not os.path.ismount(folder):
            self.broken = f"{folder} is not a volume, so the budget would be forgotten at every restart"
            return
        try:
            if self.file.exists():
                kept = json.loads(self.file.read_text())
                if date.fromisoformat(kept["month"]).isoformat() == self.month:
                    self.dollars = float(kept["dollars"])
            self.dollars += 0.3 * 30 * PER_GB_SECOND + 10 * PER_CPU_SECOND  # starting, and what the last stop did not write down
            self.save()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.broken = f"the sum in {self.file} cannot be used ({exc})"

    def _now(self) -> str:
        return month_of(datetime.now(timezone.utc).date(), self.first_day)

    def _cpu(self) -> float:
        """Processor seconds of this program, of the app, and of the programs both have started and that have ended."""
        t = os.times()
        mine = t.user + t.system + t.children_user + t.children_system
        try:
            f = Path(f"/proc/{self.app_pid}/stat").read_text().rsplit(")", 1)[1].split()
            mine += sum(int(x) for x in f[11:15]) / CLOCK
        except (OSError, IndexError):  # it is not running; once it has ended it counts as a child
            pass
        return mine

    @staticmethod
    def _memory() -> int:
        """Bytes held by every process; again the container's own count when that is higher (it includes cached files)."""
        held = 0
        for p in Path("/proc").iterdir():
            if p.name.isdigit():
                try:
                    held += int((p / "statm").read_text().split()[1]) * PAGE
                except (OSError, IndexError):
                    pass
        try:
            held = max(held, int(Path("/sys/fs/cgroup/memory.current").read_text()))
        except (OSError, ValueError):
            pass
        return held

    def tick(self) -> None:
        now, cpu = time.monotonic(), self._cpu()
        self.dollars += (now - self.at) * self._memory() / 1e9 * PER_GB_SECOND
        self.dollars += max(cpu - self.cpu, 0) * PER_CPU_SECOND + self.sent / 1e9 * PER_GB_SENT
        self.at, self.cpu, self.sent = now, cpu, 0
        if self._now() != self.month:
            self.month, self.dollars = self._now(), 0.0
        if now - self.saved >= SAVE:
            self.save()

    def save(self) -> None:
        if self.budget is None or self.broken:
            return
        try:
            fresh = self.file.with_suffix(".new")
            fresh.write_text(json.dumps({"month": self.month, "dollars": round(self.dollars, 6)}))
            fresh.replace(self.file)
            self.saved = time.monotonic()
        except OSError as exc:
            self.broken = f"the sum cannot be written to {self.file} ({exc})"

    def closed(self) -> bool:
        return bool(self.broken) or (self.budget is not None and self.dollars >= self.budget)


# ---- pages -------------------------------------------------------------------------------------------------

_SHELL = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Try Eltmo</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f3f5f1;color:#1d2b24;font:15px/1.5 Inter,system-ui,sans-serif}
main{box-sizing:border-box;width:min(380px,calc(100vw - 32px));background:#fff;border-radius:16px;padding:24px}
b{font-size:17px}h1{font-size:24px;margin:12px 0 8px}p{margin:0 0 16px;color:#5a6760}small{color:#5a6760}a{color:#13694a}
button{width:100%%;border:0;border-radius:99px;padding:11px;margin-bottom:12px;background:#123d2f;color:#fff;font:600 15px Inter,system-ui,sans-serif;cursor:pointer}
button:disabled{opacity:.6;cursor:default}</style></head><body><main><b>Eltmo</b>%s</main></body></html>"""

DOOR = _SHELL % """<h1>Try Eltmo</h1><p>Look around the dbt project of a made-up shop: its tables, lineage, tests and daily runs.
Query the data and make charts. You need no account.</p><button id="go">Look around</button>
<small id="say" role="status">Changing code and running jobs is off here. What you type into queries is kept for a few hours, so leave private data out.</small>
<script>
const go=document.getElementById('go'),say=document.getElementById('say'),H={'X-Requested-With':'eltmo'}
go.onclick=async()=>{go.disabled=true;go.textContent='Starting...';say.textContent='The demo was asleep. This takes about ten seconds.'
 const post=p=>fetch(p,{method:'POST',headers:H}).catch(()=>null)
 await post('/demo/start')
 for(let i=0;i<60;i++){await new Promise(r=>setTimeout(r,1000))
  const me=await fetch('/api/auth/me').then(r=>r.ok?r.json():null).catch(()=>null)
  if(me&&me.public_demo){const r=me.user?{ok:true}:await post('/api/auth/demo')
   if(r&&r.ok){location.reload();return}
   if(r&&r.status===429){say.textContent='Many people opened the demo from your network. Try again later.';break}}}
 if(say.textContent.startsWith('The demo'))say.textContent='The demo did not start. Try again in a minute.'
 go.disabled=false;go.textContent='Look around'}
</script>"""

CLOSED = _SHELL % """<h1>The demo is closed for now</h1><p>It has used up what we spend on it this month, and opens again next month.</p>
<p>You can <a href="https://github.com/sraghuvaran/eltmo">run Eltmo yourself</a>. It is free and open source.</p>"""


def reply(status: str, body: str, kind: str = "text/html; charset=utf-8") -> bytes:
    data = body.encode()
    head = (f"HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {len(data)}\r\nConnection: close\r\n"
            "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\n"
            "Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'\r\n\r\n")
    return head.encode() + data


# ---- the door ------------------------------------------------------------------------------------------------

class Door:
    def __init__(self, meter: Meter, command: list[str]) -> None:
        self.meter, self.command = meter, command
        self.app: asyncio.subprocess.Process | None = None
        self.ready, self.open = False, 0
        self.pipes: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        if self.app or self.meter.closed():
            return
        VISIT.touch()
        self.app = await asyncio.create_subprocess_exec(*self.command)
        self.meter.app_pid = self.app.pid
        asyncio.create_task(self._watch(self.app))

    async def _watch(self, app: asyncio.subprocess.Process) -> None:
        asyncio.create_task(self._wait_ready(app))
        code = await app.wait()
        say(f"the app has stopped ({code})")
        if self.app is app:
            self.app, self.ready = None, False
        for w in list(self.pipes):
            w.close()

    async def _wait_ready(self, app: asyncio.subprocess.Process) -> None:
        while self.app is app and app.returncode is None:
            try:
                r, w = await asyncio.open_connection("127.0.0.1", APP_PORT)
                w.write(b"GET /api/ready HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                line = await asyncio.wait_for(r.readline(), 5)
                w.close()
                if b" 200 " in line:
                    self.ready = True
                    say("the app is open")
                    return
            except (OSError, asyncio.TimeoutError):
                pass
            await asyncio.sleep(0.3)

    async def stop(self) -> None:
        app = self.app
        if not app or app.returncode is not None:
            return
        self.ready = False
        app.terminate()
        try:
            await asyncio.wait_for(app.wait(), 8)
        except asyncio.TimeoutError:
            app.kill()
            await app.wait()

    async def visit(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.open += 1
        try:
            if self.open > CONNECTIONS:
                self._send(w, reply("503 Service Unavailable", "Busy", "text/plain"))
                return
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 15)
            if self.ready:
                await self._pass_on(head, r, w)
            else:
                self._send(w, await self._answer(head))
            await w.drain()
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            self.open -= 1
            w.close()

    def _send(self, w: asyncio.StreamWriter, data: bytes) -> None:
        self.meter.sent += len(data)
        w.write(data)

    async def _answer(self, head: bytes) -> bytes:
        """While the app is not running."""
        method, _, rest = head.split(b"\r\n", 1)[0].decode("latin-1").partition(" ")
        path = rest.split(" ")[0].split("?")[0]
        if path in ("/api/ready", "/api/health"):
            return reply("200 OK", '{"ok":true}', "application/json")
        closed = self.meter.closed()
        if method == "POST" and path == "/demo/start" and not closed:
            await self.start()
            return reply("202 Accepted", "{}", "application/json")
        if path.startswith("/api/") or method not in ("GET", "HEAD"):
            return reply("503 Service Unavailable", '{"detail":"The demo is asleep. Reload the page"}', "application/json")
        if path == "/robots.txt":
            return reply("200 OK", "User-agent: *\nDisallow: /\n", "text/plain")
        if "." in path.rsplit("/", 1)[-1] and not path.startswith("/p/"):
            return reply("404 Not Found", "", "text/plain")
        page = reply("200 OK", CLOSED if closed else DOOR)
        return page.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n" if method == "HEAD" else page

    async def _pass_on(self, head: bytes, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        ar, aw = await asyncio.open_connection("127.0.0.1", APP_PORT)
        self.pipes |= {w, aw}

        async def copy(src: asyncio.StreamReader, dst: asyncio.StreamWriter, count: bool) -> None:
            while data := await src.read(65536):
                if count:
                    self.meter.sent += len(data)
                dst.write(data)
                await dst.drain()
            if dst.can_write_eof():
                dst.write_eof()

        aw.write(head)
        up = asyncio.create_task(copy(r, aw, False))
        try:
            await copy(ar, w, True)  # the app ends a quiet connection by itself
        finally:
            up.cancel()
            await asyncio.gather(up, return_exceptions=True)
            aw.close()
            self.pipes -= {w, aw}

    async def keep_watch(self) -> None:
        told = False
        while True:
            await asyncio.sleep(TICK)
            self.meter.tick()
            if self.meter.closed():
                if not told:
                    say(f"closed: {self.meter.broken or f'{self.meter.dollars:.2f} dollars used this month'}")
                    told = True
                await self.stop()
                if self.meter.budget is not None and self.meter.dollars >= self.meter.budget + LAST:
                    say("even this page has become too expensive; ending. Redeploy next month")
                    return
                continue
            told = False
            if self.ready and time.time() - VISIT.stat().st_mtime > IDLE:
                say(f"nobody is here, stopping the app ({self.meter.dollars:.3f} dollars this month)")
                await self.stop()


async def main() -> None:
    budget = (os.environ.get("ELTMO_PUBLIC_DEMO_BUDGET") or "").strip()
    meter = Meter(float(budget) if budget else None, int(os.environ.get("ELTMO_PUBLIC_DEMO_BUDGET_DAY") or 1), STATE)
    door = Door(meter, sys.argv[1:] or [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                                        "--port", str(APP_PORT), "--proxy-headers"])
    server = await asyncio.start_server(door.visit, "0.0.0.0", PORT)
    say(f"the door is open on port {PORT}" + (f"; {meter.dollars:.3f} of {budget} dollars used this month" if budget else ""))
    watch = asyncio.create_task(door.keep_watch())
    done = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, done.set)
    await asyncio.wait([watch, asyncio.create_task(done.wait())], return_when=asyncio.FIRST_COMPLETED)
    server.close()
    await door.stop()
    meter.tick()
    meter.save()


if __name__ == "__main__":
    asyncio.run(main())
