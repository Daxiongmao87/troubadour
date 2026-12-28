"""Regression tests for gh #74: the UI must answer the click, not the
network. Every check below is written against the acceptance list of the
issue:

  1  Send paints the message instantly (pending row with a `sending`
     state) even when the socket lags the frame by >1 s.
  2  The server echo replaces the local row: exactly one bubble.
  3  An echo that never arrives becomes `failed` with Retry after a
     bounded timeout - a message cannot evaporate.
  4  Send with the socket down says so: reconnecting banner, the draft
     stays in the composer, and after reconnect Enter sends for real.
  5  Goal toggle is optimistic: no refetch on the wire, no skeleton,
     and a rejected PUT rolls the box back with a visible toast.
  6  Idea delete with a rejected DELETE puts the card back.
  7  Cron edit patches the row: no second /api/crons request.
  8  Order across a busy turn: queued rows keep the Send-now controls
     (visually distinct from `sending`), FIFO holds.
  9  Mobile width: the pending row fits 390 px (pixel gate separately
     inspected at /tmp/tb74_mobile.png).

Red on HEAD: 1, 3, 4, 5, 7, 9 (HEAD paints nothing until the echo,
silently drops when the socket is down, refetches on every in-tab
mutation, and rolls back nothing).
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
sys.path.insert(0, ROOT)

PORT = int(os.environ.get("TB_PORT", "8541"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8542"))
BASE = f"http://127.0.0.1:{PORT}"
SEND_TIMEOUT_WAIT_MS = 9500   # client SEND_TIMEOUT_MS 8000 + slack

LONG = ("walking through the plan in careful detail so the stream "
        "stays open for a measurable while across chunks one by one "
        "and the chat holds the busy flag long enough to observe it")
results = []

INIT = """
window.__TB_DELAY = 0;
window.__TB_SWALLOW = 0;
(() => {
  const orig = WebSocket.prototype.send;
  WebSocket.prototype.send = function (data) {
    let d = null;
    try { d = JSON.parse(data); } catch (e) { /* keep */ }
    if (d && d.type === 'user_message') {
      if (window.__TB_SWALLOW) return;
      if (window.__TB_DELAY) {
        const ws = this;
        setTimeout(() => { if (ws.readyState === 1) orig.call(ws, data); },
                   window.__TB_DELAY);
        return;
      }
    }
    return orig.call(this, data);
  };
})();
"""


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" [{extra}]" if extra else ""))


def _free(port):
    for _ in range(15):
        with socket.socket() as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(1)
    raise RuntimeError(f"port {port} still busy after 15s")


def main():
    _free(PORT)
    _free(FAKE_PORT)
    db_path = f"/tmp/tb_opt74_{os.getpid()}.db"
    run_root = f"/tmp/tb_opt74_sb_{os.getpid()}"
    os.makedirs(run_root, exist_ok=True)
    step = {"role": "assistant", "content": LONG}
    env = dict(os.environ, FAKE_STEPS=json.dumps([step] * 10),
               FAKE_STREAM_CHUNK="1", FAKE_STREAM_DELAY_S="0.012")
    fake = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", str(FAKE_PORT), "--log-level", "warning"],
        cwd=ROOT, env=env)
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=dict(env,
                           TROUBADOUR_DB_PATH=db_path,
                           TROUBADOUR_SANDBOX_ROOT=run_root,
                           TROUBADOUR_SANDBOX_MODE="elastic",
                           TROUBADOUR_CRON_ENABLED="false",
                           TROUBADOUR_NIGHTLY_ENABLED="false"))
    pr = None
    try:
        wait_up(BASE)
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"o74{int(time.time())}@x.io",
                         "password": "pass-123"}, timeout=10)
        assert r.status_code == 201, r.text
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-a", "model": "fake", "policy": "standard"},
            timeout=10)
        cookie = s.cookies.get("tb_session")
        s.post(f"{BASE}/api/chats", json={"title": "Opt74"},
                      timeout=10).json()["id"]

        pr = sync_playwright().start()
        b = pr.chromium.launch()
        ctx = b.new_context(bypass_csp=True, service_workers="block", viewport={"width": 1280, "height": 900})
        pg = ctx.new_page()
        pg.add_init_script(INIT)
        reqs = []
        pg.on("request", lambda rq: reqs.append((rq.method, rq.url)))
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                    cookie)
        pg.goto(BASE, wait_until="networkidle")
        pg.locator(".thread__title:has-text('Opt74')").first.click()
        pg.wait_for_selector(".composer__ta", timeout=8000)

        def send(text):
            ta = pg.locator(".composer__ta")
            ta.fill(text)
            ta.press("Enter")

        # -- 1: paint before the echo ------------------------------------
        pg.evaluate("window.__TB_DELAY = 1200")
        send("paint me first")
        pg.wait_for_timeout(400)
        rows = pg.locator(".queued-row--sending").count()
        cleared = (pg.locator(".composer__ta").input_value() == "")
        check("gh #74: send paints a pending row with a sending state "
              "before any echo (WS delayed 1.2 s)",
              rows == 1 and cleared, f"rows={rows} cleared={cleared}")

        # -- 2: the echo replaces the row --------------------------------
        pg.wait_for_timeout(2400)
        dupes = pg.locator(".bubble--user", has_text="paint me first").count()
        left = pg.locator(".queued-row--sending").count()
        check("server echo replaces the local row: exactly one bubble",
              dupes == 1 and left == 0, f"dupes={dupes} left={left}")

        # -- 3: swallowed echo -> failed row with Retry -------------------
        pg.evaluate("window.__TB_DELAY = 0; window.__TB_SWALLOW = 1")
        send("ghost note")
        failed = False
        try:
            pg.wait_for_selector(".queued-row--failed",
                                 timeout=SEND_TIMEOUT_WAIT_MS)
            failed = True
        except Exception:
            pass
        retry = pg.locator(".queued-row--failed button:has-text('Retry')")
        check("gh #74: an echo that never arrives becomes failed with "
              "Retry after the bounded timeout",
              failed and retry.count() >= 1, f"failed={failed}")
        pg.evaluate("window.__TB_SWALLOW = 0")
        if retry.count() >= 1:
            retry.first.click()
            pg.wait_for_timeout(2500)
            got = pg.locator(".bubble--user",
                             has_text="ghost note").count()
            left2 = pg.locator(".queued-row--failed").count()
        else:
            got, left2 = 0, 1
        check("Retry re-sends the failed message exactly once",
              got == 1 and left2 == 0, f"got={got} left={left2}")

        # -- 4: socket down: never a silent no-op -------------------------
        # (gh #74 held the draft in the composer behind a "reconnecting"
        # banner; the outbox replaces that: the message is kept on the device
        # as a pending row and sent by itself, once, when a socket opens --
        # nothing for the person to re-send. Here the server is reachable, so
        # the app reconnects at once; the offline half, with the server really
        # down, is pinned in test_offline_web.py.)
        pg.evaluate("() => { if (state.ws) { state.ws.onclose = null; "
                    "state.ws.close(); } }")
        pg.wait_for_timeout(400)
        send("offline draft")
        pg.wait_for_timeout(3500)
        held = pg.locator(".composer__ta").input_value()
        got3 = pg.locator(".bubble--user", has_text="offline draft").count()
        left = pg.evaluate("localStorage.getItem('tb-outbox') || '[]'")
        check("gh #74: a send while the socket is down is never lost or "
              "duplicated: it is delivered by itself, once, and the outbox "
              "empties",
              got3 == 1 and held == "" and left in ("[]", ""),
              f"got={got3} held={held!r} outbox={left[:60]!r}")

        # -- 5: goals: optimistic toggle, no refetch, rollback -------------
        gr = s.post(f"{BASE}/api/goals", json={"title": "OPT74 goal",
                                               "section": "goal"},
                    timeout=10)
        assert gr.ok, gr.text
        gid = next(g["id"] for g in s.get(f"{BASE}/api/goals",
                                          timeout=10).json()
                   if g["title"] == "OPT74 goal")
        pg.locator(".tab[data-tab=goals]").click()
        row = pg.locator(".goal-row:has-text('OPT74 goal')").first
        pg.wait_for_selector(".goal-row:has-text('OPT74 goal')",
                             timeout=8000)
        mark = len(reqs)
        row.locator("input").first.click()
        pg.wait_for_timeout(700)
        gets = [u for (m, u) in reqs[mark:]
                if m == "GET" and "/api/goals" in u]
        cls = row.get_attribute("class") or ""
        no_sk = pg.locator(".skeleton").count() == 0
        check("gh #74: goal toggle changes the row with no refetch and "
              "no skeleton",
              "is-done" in cls and not gets and no_sk,
              f"cls={cls!r} gets={gets}")

        def bad(route):
            if route.request.method in ("POST", "PUT", "PATCH"):
                route.fulfill(status=400, content_type="application/json",
                              body=json.dumps({"detail": "nope"}))
            else:
                route.continue_()
        pg.route(f"**/api/goals/{gid}", bad)
        row.locator("input").first.click()
        pg.wait_for_timeout(900)
        back = row.locator("input").first.is_checked()
        toasted = pg.locator(".toast--error", has_text="nope").count() >= 1
        pg.unroute(f"**/api/goals/{gid}")
        check("gh #74: a rejected goal PUT rolls the box back with a "
              "visible toast", back and toasted,
              f"back={back} toasted={toasted}")

        # -- 6: ideas: rejected DELETE puts the card back -------------------
        ir = s.post(f"{BASE}/api/ideas", json={"title": "OPT74 idea",
                                               "body": "b"}, timeout=10)
        assert ir.ok, ir.text
        pg.locator(".tab[data-tab=ideas]").click()
        card = pg.locator(".card:has-text('OPT74 idea')").first
        pg.wait_for_selector(".card:has-text('OPT74 idea')", timeout=8000)
        def bad_all(route):
            route.fulfill(status=400, content_type="application/json",
                          body=json.dumps({"detail": "nope"}))
        pg.route("**/api/ideas/*", bad_all)
        card.locator("button[data-action=delete]").click()
        # a hard delete asks first (feed.js ideaCard): confirm it
        pg.locator(".modal__card .btn--danger-ghost").click()
        pg.wait_for_timeout(900)
        still = pg.locator(".card:has-text('OPT74 idea')").count() >= 1
        toasted2 = pg.locator(".toast--error", has_text="nope").count() >= 1
        pg.unroute("**/api/ideas/*")
        check("gh #74: a rejected idea DELETE restores the card with a "
              "toast", still and toasted2,
              f"still={still} toasted={toasted2}")

        # -- 7: cron edit patches the row, no refetch ----------------------
        cr = s.post(f"{BASE}/api/crons", json={"prompt": "OPT74 cron",
                                               "cron": "1800",
                                               "active": True}, timeout=10)
        assert cr.ok, cr.text
        pg.locator(".sidebar__foot button:has-text('Settings')").first.click()
        pg.wait_for_selector(".cron-row:has-text('OPT74 cron')",
                             timeout=8000)
        mark = len(reqs)
        pg.locator(".cron-row:has-text('OPT74 cron') [data-action=edit]"
                   ).first.click()
        pg.wait_for_selector(".modal__card", timeout=4000)
        pg.locator(".modal__card input").first.fill("OPT74 cron edited")
        pg.locator(".modal__card .btn--primary").click()
        try:  # #262: wait for the patched row, not a fixed 800 ms; a
            # refetch-driven render would put its GET on the wire first
            pg.locator(".cron-row:has-text('OPT74 cron edited')").first.wait_for(timeout=10000)
        except Exception:
            pass  # reported by the check below as rows=0
        gets = [u for (m, u) in reqs[mark:]
                if m == "GET" and "/api/crons" in u]
        txt = (pg.locator(".cron-row:has-text('OPT74 cron edited')"
                          ).count() or 0)
        check("gh #74: cron Edit patches the row in place (no refetch "
              "request on the wire)", not gets and txt >= 1,
              f"gets={gets} rows={txt}")

        # -- 8: busy turn: queued row keeps its controls, FIFO holds ---------
        pg.locator(".tab[data-tab=chat]").click()
        pg.locator(".thread__title:has-text('Opt74')").first.click()
        pg.wait_for_timeout(500)
        send("slow one")
        pg.wait_for_selector(".composer__stop", timeout=6000)
        # #240: a queued plain message now joins the running turn at its next
        # model round and its row retires then, and renderQueued rebuilds rows
        # on every change, so a locator read after wait_for can race the row
        # away. Record every state the row passes through from before the
        # send, then judge the history.
        pg.evaluate("""() => {
          window.__q2 = [];
          const seen = () => document.querySelectorAll('.queued-row').forEach((r) => {
            if (!r.textContent.includes('slow two')) return;
            window.__q2.push({cls: r.className, sendnow: [...r.querySelectorAll('button')]
              .some((b) => b.textContent.includes('Send now'))});
          });
          new MutationObserver(seen).observe(document.querySelector('.chat__inner'),
            {childList: true, subtree: true, attributes: true, attributeFilter: ['class']});
        }""")
        send("slow two")
        pg.wait_for_function("() => window.__q2.some((s) => s.sendnow)", timeout=6000)
        hist = pg.evaluate("window.__q2")
        queued = [h for h in hist if h["sendnow"]]
        sendnow = len(queued)
        qcls = queued[0]["cls"] if queued else ""
        pg.wait_for_selector(".bubble--user:has-text('slow two')",
                             timeout=25000)
        idx = pg.evaluate(
            "() => [...document.querySelectorAll('.bubble--user')]"
            ".map((n) => n.textContent)")
        i1 = next((k for k, t in enumerate(idx) if "slow one" in t), -1)
        i2 = next((k for k, t in enumerate(idx) if "slow two" in t), -1)
        pg.wait_for_selector(".composer__stop", state="detached",
                             timeout=25000)
        check("gh #74: across a busy turn the queued row keeps the "
              "queued controls (not sending/failed) and FIFO holds",
              sendnow >= 1 and "--sending" not in qcls
              and not any("--failed" in h["cls"] for h in hist) and 0 <= i1 < i2,
              f"sendnow={sendnow} cls={qcls!r} states={len(hist)} i=({i1},{i2})")

        # -- 9: mobile width: the pending row fits 390 ------------------------
        m = b.new_context(bypass_csp=True, service_workers="block", viewport={"width": 390, "height": 780})
        mpg = m.new_page()
        mpg.add_init_script(INIT)
        mpg.goto(BASE, wait_until="domcontentloaded")
        mpg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                     cookie)
        mpg.goto(BASE, wait_until="networkidle")
        mpg.locator(".hamburger").click()
        mpg.wait_for_timeout(250)
        mpg.locator(".thread__title:has-text('Opt74')").first.click()
        mpg.wait_for_selector(".composer__ta", timeout=8000)
        mpg.evaluate("window.__TB_DELAY = 1500")
        mta = mpg.locator(".composer__ta")
        mta.fill("mob74 pending row")
        mta.press("Enter")
        mpg.wait_for_timeout(500)
        box = mpg.locator(".queued-row--sending").first.bounding_box() \
            if mpg.locator(".queued-row--sending").count() else None
        ta_box = mpg.locator(".composer__ta").bounding_box()
        # Pixel-gate finding: a row laid out under the composer is on
        # screen yet invisible behind it; it must sit ABOVE the input.
        fits = bool(box) and box["x"] >= 0 \
            and (box["x"] + box["width"]) <= 391 \
            and box["y"] >= 0 \
            and (box["y"] + box["height"]) <= ta_box["y"] + 2
        mpg.screenshot(path="/tmp/tb74_mobile.png")
        check("gh #74 mobile: the pending row is on screen inside "
              "390 px", fits, f"box={box}")
        pg.wait_for_timeout(2000)
        b.close()
        pr.stop()
        return 0
    finally:
        srv.terminate()
        fake.terminate()


if __name__ == "__main__":
    main()
    sys.exit(0 if results and all(results) else 1)
