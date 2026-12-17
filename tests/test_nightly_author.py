"""gh #42 regression: nightly engine turns are never user-authored bubbles.

Mechanism pinned: engine.submit_user_message gains a `source` axis;
nightly (and the cron scheduler) pass source="engine", which
  1. stores "source": "engine" on the user_message payload,
  2. skips the auto-title (a nightly prompt must not rename the chat),
  3. renders as a slim muted system row, never a .bubble--user,
  4. is excluded from future _build_prompt replays (agentcore.loop).
Controls: a real WS user turn still renders a .bubble--user AND still
appears in the next request's replay (proves checks 3/4 distinguish
origin, not "user turns never render").
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
import websockets
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = os.environ.get("TB_PORT", "8915")
BASE = f"http://127.0.0.1:{PORT}"
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8917"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8916"))
EMAIL = f"na{int(time.time())}@x.io"
PASSWORD = "na-pass-1"

RESULTS = []
BODIES: list = []
_LOCK = threading.Lock()


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{str(detail)[:110]}]"
                                                  if detail else ""))


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    """Records every request body; replies with one assistant message."""

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        try:
            body = json.loads(raw or b"{}")
        except Exception:
            body = {}
        with _LOCK:
            BODIES.append(body)
        out = {"choices": [{"message": {"role": "assistant",
                                        "content": "digest text"}}]}
        payload = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        # /__last -> the most recently recorded request body
        with _LOCK:
            data = json.dumps(BODIES[-1] if BODIES else {}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def write_stub(tmp):
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{NOVNC_PORT}" ;;\n'
        '  exec) cat >/dev/null; echo ok ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def wait_for(pred, secs=60.0, step=0.4):
    end = time.time() + secs
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def events(s, chat_id):
    return s.get(f"{BASE}/api/chats/{chat_id}/events?after=0",
                 timeout=10).json()


async def send_ws(chat_id, cookie, text):
    url = f"{BASE.replace('http', 'ws')}/ws/chat/{chat_id}"
    async with websockets.connect(
            url, additional_headers={"Cookie": f"tb_session={cookie}"}) as w:
        await w.send(json.dumps({"type": "user_message", "text": text}))
        await asyncio.sleep(0.5)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="tb42-"))
    stub = write_stub(tmp)
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    threading.Thread(target=novnc.serve_forever, daemon=True).start()
    db_path = tmp / "d.db"
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(db_path),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="true",
               TROUBADOUR_CRON_TICK_S="2",
               TROUBADOUR_SUBAGENT_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1")
    # server.db is imported here, not at module scope: server.config reads
    # the TROUBADOUR_* env at import time, and an earlier import pins the
    # memory root to its default path (gh #65 sweep receipt).
    sys.path.insert(0, str(ROOT))
    from server.db import ANCHOR_TITLE  # noqa: E402
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if srv.poll() is not None:
                raise RuntimeError(f"test server exited during startup (rc={srv.returncode})")
            try:
                if requests.get(f"{BASE}/", timeout=1).ok:
                    break
            except requests.RequestException:
                pass
            time.sleep(0.2)
        else:
            raise TimeoutError("test server did not become ready in 60 seconds")

        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-na", "model": "fake", "policy": "standard",
            "vision": "off"}, timeout=10)
        chat = s.post(f"{BASE}/api/chats", json={}, timeout=10).json()
        chat["id"]
        anchor_id = next(c["id"] for c in s.get(f"{BASE}/api/chats",
                                                timeout=10).json()
                         if c.get("kind") == "assistant")

        # gh #48: nightly runs on the anchored assistant chat, never on
        # "whichever chat was touched last" (the separate chat above is
        # the drift target this pins as inert).
        ok = wait_for(lambda: any(
            e["type"] == "user_message" and "Nightly review" in
            (e["payload"] or {}).get("text", "")
            for e in events(s, anchor_id)))
        check("nightly prompt turn ran", ok)
        ok = wait_for(lambda: any(
            e["type"] == "assistant_message"
            for e in events(s, anchor_id)))
        check("nightly turn completed", ok)

        evs = events(s, anchor_id)
        um = [e for e in evs if e["type"] == "user_message"]
        pl = (um[0]["payload"] if um else {}) or {}
        check("payload carries source=engine",
              pl.get("source") == "engine", json.dumps(pl)[:110])

        title = next((c["title"] for c in s.get(f"{BASE}/api/chats",
                                                timeout=10).json()
                      if c["id"] == anchor_id), None)
        # gh #64 owns the anchor's displayed name (server/db.ANCHOR_TITLE);
        # what this check guards is that a nightly turn does not rename it,
        # so it compares against the owner, not a literal it would drift.
        check("anchor not renamed by the nightly turn",
              title == ANCHOR_TITLE, str(title))

        # real user turn -> replay pin
        cookie = s.cookies.get("tb_session")
        asyncio.run(send_ws(anchor_id, cookie, "hi-there-42"))
        ok = wait_for(lambda: (lambda b: "hi-there-42" in json.dumps(b))(
            requests.get(f"http://127.0.0.1:{FAKE_PORT}/__last",
                         timeout=5).json()))
        check("real turn reached the LLM", ok)
        last = requests.get(f"http://127.0.0.1:{FAKE_PORT}/__last",
                            timeout=5).json()
        msgs = last.get("messages", [])
        users = [m.get("content", "") for m in msgs if m.get("role") == "user"]
        blob = "\n".join(str(u) for u in users)
        check("replay excludes the engine prompt", "idea.add" not in blob,
              blob[:110])
        check("control: real message still replayed",
              any("hi-there-42" in str(u) for u in users))

        with sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        cookie)
            pg.goto(BASE, wait_until="networkidle")
            pg.wait_for_timeout(800)
            n_user_prompt = pg.evaluate(
                "() => [...document.querySelectorAll('.bubble--user')]"
                ".filter(b => b.textContent.includes('idea.add')).length")
            check("UI: nightly prompt not a user bubble",
                  n_user_prompt == 0, f"count={n_user_prompt}")
            n_sys = pg.locator(".bubble--system:has-text('Nightly review')") \
                .count()
            check("UI: slim system row for the engine turn", n_sys >= 1,
                  f"count={n_sys}")
            check("control: real user bubble still renders",
                  pg.locator(".bubble--user:has-text('hi-there-42')")
                  .count() >= 1)
            pg.screenshot(path="/tmp/tb42-row.png")
            br.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait()
        fake.shutdown()
        novnc.shutdown()

    fails = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}" +
          (f" -> {fails}" if fails else ""))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
