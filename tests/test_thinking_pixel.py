"""gh #38 visual gate: thinking blocks in the rendered chat page.

Drives the real UI (composer, Enter, Settings modal, reload) against
fake-stream/fake-json/fake-plain endpoints on a private port, and
inspects the rendered page:

- stored row renders as details.think above the reply, collapsed by
  the default policy, summary "Thought for 1s · 5 words", body text
  exactly the streamed reasoning;
- the transient .bubble--think bubble is replaced, never left
  beside the stored row (zero .bubble--stream nodes after the turn);
- reload shows exactly one thinking row per LLM call;
- Settings "Show reasoning" select round-trips: expanded renders
  the disclosure open, off renders no row and paints no live
  thinking bubble;
- negative controls: fake-plain turns render zero thinking rows
  (the row control is not vacuous) and the reply bubble is intact
  in every policy.

Screenshots land in /tmp (ephemeral, never committed).
"""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import test_thinking as tt  # Fake, OkHandler, REASON_A/REPLY_A, stub

BASE = f"http://127.0.0.1:{tt.PORT}"
EMAIL = f"pix38{int(time.time())}@x.io"
PASSWORD = "pix-pass-1"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail}]" if detail
                                                 else ""))


def drive_turn(pg, text):
    pg.fill(".composer__ta", text)
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".bubble--agent:not(.bubble--stream)",
                         timeout=30000)
    time.sleep(0.4)  # let the final WS frames land


def dom_state(pg):
    return pg.evaluate("""() => {
      const inner = document.querySelector('.chat__inner');
      const kids = [...inner.children].map(n => n.className);
      const think = inner.querySelector('details.think');
      return {
        kids,
        nThink: inner.querySelectorAll('details.think').length,
        nStream: inner.querySelectorAll('.bubble--stream').length,
        open: think ? think.open : null,
        summary: think
          ? (think.querySelector('summary span') || {}).textContent
          : null,
        nCopy: think ? think.querySelectorAll('summary button').length : 0,
        body: think ? think.querySelector('.think__body').textContent
                    : null,
        reply: inner.querySelector('.bubble--agent:not(.bubble--stream)'
                 )?.querySelector('.b__body')?.textContent,
      };
    }""")


def boot_server(tmp):
    stub = tt.write_stub(tmp)
    env = dict(os.environ, PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=str(tt.PORT),
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_CRON_ENABLED="false", SANDBOX_STATUS_TTL_S="0")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    for _ in range(80):
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code < 500:
                return srv
        except requests.ConnectionError:
            time.sleep(0.25)
    raise RuntimeError("server did not boot")


def run_ui(pg, s):
    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")

    # --- stream turn, default (collapsed) policy ----------------------
    pg.locator("button:has-text('New chat'), .newchat").first.click()
    time.sleep(0.4)
    drive_turn(pg, "pixel?")
    st = dom_state(pg)
    check("row: exactly one thinking disclosure", st["nThink"] == 1,
          str(st["kids"]))
    check("row: collapsed by default policy", st["open"] is False,
          str(st["open"]))
    # The label text is read from the summary's span: since gh #70
    # the copy control lives in the summary row, so the summary's
    # whole textContent also carries the button's own "Copy". The
    # expectation is the label unchanged plus a check that the row
    # carries the copy control - not the label text alone.
    check("row: summary label", st["summary"] == "Thought for 1s · 5 words",
          str(st["summary"]))
    check("row: summary carries the copy control", st["nCopy"] == 1,
          str(st["nCopy"]))
    check("row: body is the streamed reasoning", st["body"] == tt.REASON_A,
          str(st["body"])[:80])
    ki = st["kids"]
    check("row: disclosure sits directly above the reply",
          "think" in " ".join(ki)
          and ki.index(next(k for k in ki if "think" in k and
                            "bubble" not in k))
          == next(i for i, k in enumerate(ki)
                  if "bubble--agent" in k and "stream" not in k) - 1,
          str(ki))
    check("row: reply bubble intact (control)",
          st["reply"] == "The answer is forty-two.", str(st["reply"])[:60])
    check("live bubbles fully replaced after the turn", st["nStream"] == 0,
          str(st["kids"]))
    pg.screenshot(path="/tmp/tb38_collapsed.png")

    pg.locator("details.think > summary").click()
    time.sleep(0.2)
    st = dom_state(pg)
    check("click expands and reveals full text",
          st["open"] is True and st["body"] == tt.REASON_A,
          str(st["open"]))
    pg.screenshot(path="/tmp/tb38_expanded.png")

    pg.set_viewport_size({"width": 375, "height": 720})
    time.sleep(0.3)
    pg.screenshot(path="/tmp/tb38_mobile.png")
    pg.set_viewport_size({"width": 1280, "height": 800})

    # --- reload: one stored row, no leftover live bubbles -------------
    pg.reload(wait_until="networkidle")
    time.sleep(0.5)
    st = dom_state(pg)
    check("reload: one stored row, collapsed, no live bubbles",
          st["nThink"] == 1 and st["open"] is False and st["nStream"] == 0,
          str(st))

    # --- Settings: control exists and round-trips ----------------------
    pg.locator(".nav__item:has-text('Settings'), button:has-text"
               "('Settings')").first.click()
    time.sleep(0.4)
    sel = pg.locator("#set-reason")
    check("settings: Show reasoning select exists, value collapsed",
          sel.count() == 1 and sel.input_value() == "collapsed",
          sel.input_value() if sel.count() else "missing")
    sel.select_option("expanded")
    pg.locator("button:has-text('Save')").first.click()
    time.sleep(0.5)
    pg.keyboard.press("Escape")
    pg.reload(wait_until="networkidle")

    pg.locator("button:has-text('New chat'), .newchat").first.click()
    time.sleep(0.4)
    drive_turn(pg, "expanded?")
    st = dom_state(pg)
    check("policy expanded: disclosure renders open",
          st["open"] is True and st["nThink"] == 1, str(st["open"]))
    pg.screenshot(path="/tmp/tb38_expanded_policy.png")

    # --- policy off: no row, no live bubble ----------------------------
    pg.locator(".nav__item:has-text('Settings'), button:has-text"
               "('Settings')").first.click()
    time.sleep(0.4)
    pg.locator("#set-reason").select_option("off")
    pg.locator("button:has-text('Save')").first.click()
    time.sleep(0.4)
    pg.keyboard.press("Escape")
    pg.reload(wait_until="networkidle")
    pg.locator("button:has-text('New chat'), .newchat").first.click()
    time.sleep(0.4)
    drive_turn(pg, "off?")
    st = dom_state(pg)
    check("policy off: no disclosure row", st["nThink"] == 0, str(st))
    check("policy off: reply still renders (control)",
          st["reply"] == "The answer is forty-two.", str(st["reply"])[:60])
    pg.screenshot(path="/tmp/tb38_off.png")

    # --- negative control: endpoint without reasoning ------------------
    r = s.put(f"{BASE}/api/settings", json={
        "base_url": f"http://127.0.0.1:{tt.FAKE_PORT}/v1",
        "api_key": "sk-fake", "model": "fake-plain",
        "policy": "standard", "show_reasoning": "expanded"}, timeout=10)
    assert r.status_code == 200, r.text
    pg.reload(wait_until="networkidle")
    pg.locator("button:has-text('New chat'), .newchat").first.click()
    time.sleep(0.4)
    drive_turn(pg, "plain?")
    st = dom_state(pg)
    check("negative control: plain endpoint renders zero rows",
          st["nThink"] == 0, str(st))
    check("control: plain reply intact",
          st["reply"] == "No thinking here.", str(st["reply"])[:60])


def main():
    import shutil
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="tb38pix-"))
    fake = None
    srv = None
    try:
        from http.server import ThreadingHTTPServer
        fake = ThreadingHTTPServer(("127.0.0.1", tt.FAKE_PORT), tt.Fake)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        novnc = ThreadingHTTPServer(("127.0.0.1", tt.NOVNC_PORT),
                                    tt.OkHandler)
        threading.Thread(target=novnc.serve_forever, daemon=True).start()
        srv = boot_server(tmp)
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        assert r.status_code == 201, r.text
        r = s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{tt.FAKE_PORT}/v1",
            "api_key": "sk-fake", "model": "fake-stream",
            "policy": "standard"}, timeout=10)
        assert r.status_code == 200, r.text
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(bypass_csp=True, viewport={"width": 1280, "height": 800})
            try:
                run_ui(pg, s)
            finally:
                b.close()
    finally:
        if srv:
            srv.terminate()
        if fake:
            fake.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
