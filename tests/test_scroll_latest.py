"""gh #41 regression: jump-to-latest pill is position-driven, and chat
position survives teardown (pane toggle, tab switches, reload).

Pins:
  1. idle chat scrolled >1 viewport up shows the pill (no events sent);
  2. pane open/close keeps scrollTop (teardown must not persist 0);
  3. tab switches x3 restore the position, with a Feed TALLER than the
     viewport (draw() once wrote the Feed's scrollTop 0 over the chat's
     saved position when the Feed overflowed; short feeds hid it);
  3b. opening ANOTHER chat lands at that chat's bottom, not at the
     offset the previous chat was scrolled to (draw() wrote the old
     chat's scrollTop into the new chat's slot), and coming back
     restores the first chat's position;
  4. full reload restores it via sessionStorage;
  5. control: a live turn at the bottom stays pinned, no pill;
  6. control: scrolled less than a viewport (idle) shows no pill.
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
PORT = os.environ.get("TB_PORT", "8918")
BASE = f"http://127.0.0.1:{PORT}"
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8920"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8919"))
EMAIL = f"sl{int(time.time())}@x.io"
PASSWORD = "sl-pass-1"

RESULTS = []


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


def wait_for(pred, secs=15.0, step=0.3):
    end = time.time() + secs
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


ST = ("() => { const sc = document.querySelector('.content');"
      " return sc.scrollTop; }")


def set_st(pg, v):
    pg.evaluate("v => { const sc = document.querySelector('.content');"
                " sc.scrollTop = v; }", v)


async def send_ws(chat_id, cookie, text):
    url = f"{BASE.replace('http', 'ws')}/ws/chat/{chat_id}"
    async with websockets.connect(
            url, additional_headers={"Cookie": f"tb_session={cookie}"}) as w:
        await w.send(json.dumps({"type": "user_message", "text": text}))
        await asyncio.sleep(0.5)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="tb41-"))
    stub = write_stub(tmp)
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    threading.Thread(target=novnc.serve_forever, daemon=True).start()
    fake_env = dict(os.environ,
                    FAKE_STEPS=json.dumps([{"role": "assistant",
                                            "content": "pinned reply"}]))
    fake = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", str(FAKE_PORT), "--log-level", "warning"],
        cwd=str(ROOT), env=fake_env, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    db_path = tmp / "d.db"
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(db_path),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_SUBAGENT_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        sys.path.insert(0, str(ROOT))
        from scripts.release_smoke import STARTUP_POLL_S, STARTUP_WINDOW_S
        started = time.monotonic()
        while srv.poll() is None and time.monotonic() - started < STARTUP_WINDOW_S:
            try:
                if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(STARTUP_POLL_S)
        else:
            check("server boot", False, f"elapsed={time.monotonic() - started:.2f}s rc={srv.poll()}")
            raise SystemExit(1)
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-sl", "model": "fake", "policy": "standard",
            "vision": "off"}, timeout=10)

        os.environ.update({k: env[k] for k in env
                           if k.startswith("TROUBADOUR_")})
        os.environ["TROUBADOUR_DB_PATH"] = str(db_path)
        from server import db as dbmod
        store = dbmod.Store(str(db_path))
        # gh #48: boot lands on the anchored assistant chat now, so the
        # backlog under test belongs there; the one-shot greeting is
        # claimed (returning-user scenario) so it neither adds rows to
        # the measured chat nor consumes the scripted FakeLLM step.
        uid = store.get_user_by_email(EMAIL)["id"]
        store.claim_greeting(uid)
        chat_id = store.assistant_chat(uid)
        side = store.chat_create(uid, "Side chat", "side")["id"]
        for i in range(60):
            store.events_append(side, "user_message",
                                {"text": f"side line {i} " + "y" * 40})
            store.events_append(side, "assistant_message",
                                {"text": f"side reply {i}"})
        for i in range(12):   # a Feed that overflows the 900 px viewport
            store.feed_add(uid, "post", f"scroll feed {i}",
                           "a body long enough to be a real card " * 3)
        for i in range(60):
            store.events_append(chat_id, "user_message",
                                {"text": f"backlog line {i} " + "x" * 40})
            store.events_append(chat_id, "assistant_message",
                                {"text": f"reply {i}"})

        cookie = s.cookies.get("tb_session")
        with sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        cookie)
            pg.goto(BASE, wait_until="networkidle")
            ok = wait_for(lambda: pg.locator(".chat__inner .bubble").count()
                          >= 100)
            check("backlog rendered", ok,
                  f"bubbles={pg.locator('.chat__inner .bubble').count()}")

            # 1. idle pill while scrolled >1 viewport up (no events sent)
            set_st(pg, 3000)
            pg.wait_for_timeout(600)
            check("idle pill shows when scrolled >1 viewport up",
                  pg.evaluate("() => !document.querySelector('.newmsg')"
                              ".hidden"))
            pg.screenshot(path="/tmp/tb41-pill.png")

            # 6. control: scrolled less than a viewport -> no pill
            sh = pg.evaluate("() => document.querySelector('.content')"
                             ".scrollHeight")
            set_st(pg, sh - 1300)
            pg.wait_for_timeout(500)
            check("control: no pill within one viewport",
                  pg.evaluate("() => document.querySelector('.newmsg')"
                              ".hidden"))
            set_st(pg, 3000)
            pg.wait_for_timeout(500)

            # 2. pane open/close must not zero the position
            pg.locator(".header__toggle").click()
            pg.wait_for_timeout(700)
            pg.locator(".header__toggle").click()
            pg.wait_for_timeout(900)
            st = pg.evaluate(ST)
            check("pane toggle keeps chat position", abs(st - 3000) <= 80,
                  f"st={st}")

            # 3. tab switches x3 restore the position
            for _ in range(3):
                pg.locator(".tab[data-tab='feed']").click()
                pg.wait_for_timeout(300)
                pg.locator(".tab[data-tab='chat']").click()
                pg.wait_for_timeout(500)
            st = pg.evaluate(ST)
            check("tab switches x3 restore position (tall Feed)",
                  abs(st - 3000) <= 80,
                  f"st={st}")

            # 3b. another chat opens at ITS bottom; returning restores 3000
            pg.locator(".thread", has_text="Side chat").first.click()
            pg.wait_for_timeout(1500)
            gap = pg.evaluate("() => { const c = document.querySelector("
                              "'.content'); return c.scrollHeight - "
                              "c.clientHeight - c.scrollTop; }")
            check("opening another chat lands at its bottom",
                  gap <= 5, f"distance from bottom={gap}")
            pg.locator(".thread", has_text="Main Chat").first.click()
            pg.wait_for_timeout(1500)
            st = pg.evaluate(ST)
            check("returning to the first chat restores its position",
                  abs(st - 3000) <= 80, f"st={st}")

            # 4. full reload restores (sessionStorage)
            pg.reload(wait_until="networkidle")
            wait_for(lambda: pg.locator(".chat__inner .bubble").count()
                     >= 100)
            pg.wait_for_timeout(600)
            st = pg.evaluate(ST)
            check("reload restores position (sessionStorage)",
                  abs(st - 3000) <= 80, f"st={st}")

            # 5. control: live turn at the bottom stays pinned, no pill
            pg.evaluate("() => { const sc = document.querySelector("
                        "'.content'); sc.scrollTop = sc.scrollHeight; }")
            pg.wait_for_timeout(400)
            t = threading.Thread(target=lambda: asyncio.run(
                send_ws(chat_id, cookie, "bottom-pin-check")), daemon=True)
            t.start()
            ok = wait_for(lambda: pg.locator(
                ".bubble--agent:has-text('pinned reply')").count() >= 1)
            check("live reply arrives", ok)
            pg.wait_for_timeout(400)
            st = pg.evaluate(ST)
            at_bottom = pg.evaluate(
                "() => { const sc = document.querySelector('.content');"
                " return sc.scrollHeight - sc.scrollTop - sc.clientHeight;"
                " }")
            check("control: bottom stays pinned, no pill",
                  at_bottom < 60 and pg.evaluate(
                      "() => document.querySelector('.newmsg').hidden"),
                  f"dist={at_bottom}")
            br.close()
    finally:
        srv.terminate()
        fake.terminate()
        for child in (srv, fake):
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        novnc.shutdown()

    fails = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}" +
          (f" -> {fails}" if fails else ""))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
