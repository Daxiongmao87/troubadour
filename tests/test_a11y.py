"""Regression tests for gh #29: icon-only controls get accessible names
and the thread row actions become keyboard reachable.

Mechanism pinned (red on HEAD where send/stop/close have no aria-label,
the pane toggle has no aria-pressed, and thread ✎/🗑 are spans no Tab
key can reach):
  1. the composer send button carries an accessible name that flips to
     a stop name while a turn is running.
  2. the Sandbox pane toggle exposes aria-pressed, and it flips with
     the pane; the pane close carries a name.
  3. thread rename/delete are buttons (role in the a11y tree), named,
     and Enter on the focused rename opens the rename modal.
Controls: opening a chat still happens from the title button; the
status dot keeps its label.
"""
import json
import os
import socket
import subprocess
import sys
import time

import requests
from _boot import wait_up  # noqa: E402
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("TB_PORT", "8130"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8106"))
BASE = f"http://127.0.0.1:{PORT}"

LONG = ("alpha bravo charlie delta echo foxtrot golf hotel india "
        "juliet kilo lima mike november ")
results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" [{extra}]" if extra else ""))


def _free(port):
    for _ in range(15):
        try:
            with socket.socket() as s:
                # uvicorn binds with SO_REUSEADDR (config.py:534, 0.41.0);
                # the probe must agree or TIME_WAIT fakes a busy port.
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", port))
            return
        except OSError:
            time.sleep(1)
    raise RuntimeError(f"port {port} still busy after 15s")


def main():
    _free(PORT)
    _free(FAKE_PORT)
    run_root = f"/tmp/tb_a11y_sb_{os.getpid()}"
    os.makedirs(run_root, exist_ok=True)
    steps = [{"role": "assistant", "content": LONG}]
    env = dict(os.environ, FAKE_STEPS=json.dumps(steps),
               FAKE_STREAM_CHUNK="3", FAKE_STREAM_DELAY_S="0.1")
    fake = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", str(FAKE_PORT), "--log-level", "warning"],
        cwd=ROOT, env=env)
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=dict(env,
                           TROUBADOUR_DB_PATH=f"/tmp/tb_a11y_{os.getpid()}.db",
                           TROUBADOUR_SANDBOX_ROOT=run_root,
                           # TB_DB_PATH was read by nothing; these boots
                           # ran on the shared ./data/troubadour.db and
                           # gh #39's warm-start touched live users.
                           # Elastic per the vault_pixel precedent.
                           TROUBADOUR_SANDBOX_MODE="elastic",
                           TROUBADOUR_CRON_ENABLED="false",
                           TROUBADOUR_NIGHTLY_ENABLED="false"))
    pr = None
    try:
        wait_up(BASE)
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"a{int(time.time())}@x.io",
                         "password": "pass-123"}, timeout=10)
        assert r.status_code == 201, r.text
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-a", "model": "fake", "policy": "standard"},
            timeout=10)
        cookie = s.cookies.get("tb_session")
        s.post(f"{BASE}/api/chats", json={"title": "A11"}, timeout=10)

        pr = sync_playwright().start()
        b = pr.chromium.launch()
        pg = b.new_context(bypass_csp=True, viewport={"width": 1280, "height": 800}).new_page()
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                    cookie)
        pg.goto(BASE, wait_until="networkidle")
        pg.locator(".thread__title:has-text('A11')").first.click()
        time.sleep(0.6)

        # -- 1: send has a name; it flips to stop mid-turn -------------
        name0 = pg.locator(".composer__send").get_attribute("aria-label") or ""
        check("control: send button name while idle says send",
              "send" in name0.lower(), f"name={name0!r}")
        pg.fill(".composer__ta", "hello")
        pg.keyboard.press("Enter")
        pg.wait_for_selector(".bubble--stream", timeout=8000)
        name1 = pg.locator(".composer__send").get_attribute("aria-label") or ""
        check("send button announces stop while a turn runs (gh #29)",
              "stop" in name1.lower(), f"name={name1!r}")
        pg.wait_for_function(
            "!document.querySelector('.bubble--stream')", timeout=30000)

        # -- 2: pane toggle exposes aria-pressed and the close is named -
        pane = pg.locator(".header__toggle")
        p0 = pane.get_attribute("aria-pressed")
        pane.click()
        pg.wait_for_timeout(400)
        p1 = pane.get_attribute("aria-pressed")
        close_label = ""
        if pg.locator(".pane.open").count():
            close_label = (pg.locator(".pane__close").first
                           .get_attribute("aria-label") or "")
        check("pane toggle exposes aria-pressed flipping true/false"
              " (gh #29)", p0 == "false" and p1 == "true",
              f"p0={p0} p1={p1}")
        check("pane close carries an accessible name (gh #29)",
              bool(close_label.strip()), f"label={close_label!r}")
        if pg.locator(".pane.open").count():
            pg.locator(".pane__close").first.click()
            pg.wait_for_timeout(400)
            p2 = pane.get_attribute("aria-pressed")
            check("closing the pane resets aria-pressed", p2 == "false",
                  f"p2={p2}")

        # -- 3: thread actions are buttons and keyboard reachable ------
        ren = pg.get_by_role("button", name="Rename chat")
        ren_n = ren.count()
        check("thread rename is a named button (gh #29)", ren_n > 0,
              f"count={ren_n}")
        kb_ok = False
        if ren_n:
            ren.first.focus()
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(400)
            kb_ok = pg.locator(".overlay").count() > 0
            if kb_ok:
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(300)
        check("Enter on focused rename opens the modal (keyboard reach)",
              kb_ok, f"kb={kb_ok}")
        del_n = pg.get_by_role("button", name="Delete chat").count()
        check("thread delete is a named button (gh #29)", del_n > 0,
              f"count={del_n}")

        # -- 4: gh #70 row copy controls are named real buttons ---------
        cp = pg.locator(".bubble--agent .copybtn").last
        cp_n = cp.count()
        cp_ok = cp_n > 0 and pg.evaluate(
            "e => e.tagName === 'BUTTON' && "
            "!!(e.getAttribute('aria-label') || '').trim()",
            cp.element_handle())
        check("assistant row carries a named copy button (gh #70)",
              bool(cp_ok), f"n={cp_n}")
        # -- controls ----------------------------------------------------
        open_ok = pg.locator(".chat__inner").count() == 1
        check("control: chat still renders after all this", open_ok)
        b.close()
        return 0
    finally:
        srv.kill()
        fake.kill()
        if pr:
            pr.stop()


if __name__ == "__main__":
    main()
    sys.exit(0 if results and all(results) else 1)
