"""A server echo that arrives after the 8 s send window must not leave a
duplicate-able Retry (gh #74 pending row, #240 criterion 3).

Expected values, written before running:
1. The page's chat socket is wrapped so every server->client frame is held
   for 10 s after a message is sent. The pending row flips to "not delivered"
   with a Retry button at ~8 s (that timeout is unchanged and measured).
3. (#251) Retry pressed while the echo is still held re-sends the same qid;
   the server ignores it, so after release there is one bubble, one stored
   user_message, and no leftover row.
2. When the held echo lands, the failed row disappears and exactly one user
   bubble with the text exists; no Retry button remains; no second message
   was posted (the fake LLM saw the text once).
4. (#240 follow-up) With a failed row showing, dropping the socket turns
   its label to "not delivered" in the same tick (base 1069d52: it stays
   "no confirmation yet"); after the reconnect the stored message shows
   once and no row says "not delivered".
Run at 1280x800 and 375x812. Script-style PASS/FAIL.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS = []
LOG = Path(tempfile.mkdtemp(prefix="late-", dir=os.environ.get("TMPDIR"))) / "llm.jsonl"
os.environ["FAKE_LOG"] = str(LOG)
HOLD_S = 10.0


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:250]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Ready."})
    store.claim_greeting(uid)


def run(browser, env, w, h):
    label = f"{w}x{h}"
    LOG.write_text("")
    ctx = browser.new_context(viewport={"width": w, "height": h}, bypass_csp=True,
                              service_workers="block", has_touch=w < 768)
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    hold = {"on": False}

    def handler(ws):
        server = ws.connect_to_server()

        def from_server(msg):
            if hold["on"]:
                pending.append(msg)
            else:
                ws.send(msg)
        pending = []
        ws.on_message(lambda m: server.send(m))
        server.on_message(from_server)
        hold["flush"] = lambda: [ws.send(m) for m in pending]

    page.route_web_socket("**/ws/chat/**", handler)
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_timeout(1500)
    hold["on"] = True
    ta = page.locator(".composer__ta")
    ta.fill("late echo please")
    ta.press("Enter")
    page.wait_for_selector(".queued-row--failed", timeout=15000)
    check(f"[{label}] open socket, no echo: the row says no confirmation yet, not not delivered",
          page.locator(".queued-row--failed .queued-row__meta").inner_text().strip()
          == "no confirmation yet")
    check(f"[{label}] with the echo held, the row flips to not-delivered with Retry",
          page.locator(".queued-row--failed button:has-text('Retry')").count() == 1)
    hold["on"] = False
    hold["flush"]()
    page.wait_for_selector(".bubble--user:has-text('late echo please')", timeout=15000)
    page.wait_for_timeout(500)
    check(f"[{label}] late echo retires the failed row (no failed row, no Retry in it)",
          page.locator(".queued-row").count() == 0)
    check(f"[{label}] exactly one user bubble",
          page.locator(".bubble--user:has-text('late echo please')").count() == 1)
    # #251: Retry pressed while the first send's echo is still held must not
    # run the message twice (the server already has it, only the echo is late).
    hold["on"] = True
    ta.fill("retry inside window")
    ta.press("Enter")
    page.wait_for_selector(".queued-row--failed", timeout=15000)
    page.locator(".queued-row--failed button:has-text('Retry')").click()
    page.wait_for_timeout(1500)
    hold["on"] = False
    hold["flush"]()
    page.wait_for_selector(".bubble--user:has-text('retry inside window')", timeout=15000)
    page.wait_for_timeout(1500)
    stored = [e for e in env.store.events_after(env.chat_id if hasattr(env, "chat_id") else
              env.store.assistant_chat(env.uid), 0)
              if e["type"] == "user_message" and e["payload"].get("text") == "retry inside window"]
    check(f"[{label}] Retry inside the window: exactly one user bubble",
          page.locator(".bubble--user:has-text('retry inside window')").count() == 1)
    check(f"[{label}] Retry inside the window: the server stored the message once",
          len(stored) == 1, len(stored))
    asked = [json.loads(x) for x in LOG.read_text().splitlines() if x.strip()]
    hits = [r for r in asked if "retry inside window" in json.dumps(r["messages"][-1])]
    check(f"[{label}] Retry inside the window: exactly one model request carried it",
          len(hits) == 1, len(hits))
    check(f"[{label}] Retry inside the window: no pending or failed row left",
          page.locator(".queued-row").count() == 0)
    # #240 follow-up: the failed row's label follows the socket. When the
    # socket drops it must say "not delivered" at once, not keep "no
    # confirmation yet" until some later queue change repaints it; when the
    # socket is back it says "no confirmation yet" again.
    hold["on"] = True
    ta.fill("label follows socket")
    ta.press("Enter")
    page.wait_for_selector(".queued-row--failed", timeout=15000)
    meta = ".queued-row--failed .queued-row__meta"
    before = page.locator(meta).inner_text().strip()
    after_close = page.evaluate("""(sel) => new Promise((res) => {
      const ws = state.ws;
      ws.addEventListener('close', () => setTimeout(() =>
        res(document.querySelector(sel)?.textContent || null), 0));
      ws.close();
    })""", meta)
    check(f"[{label}] socket drops: the failed row says not delivered at once",
          before == "no confirmation yet" and after_close == "not delivered",
          f"before={before!r} after_close={after_close!r}")
    hold["on"] = False
    # the reconnect reloads history and the stored message retires the row
    page.wait_for_selector(".bubble--user:has-text('label follows socket')", timeout=15000)
    page.wait_for_timeout(500)
    left = page.locator(".queued-row").all_inner_texts()
    check(f"[{label}] socket back: message shown once, no row says not delivered",
          page.locator(".bubble--user:has-text('label follows socket')").count() == 1
          and not any("not delivered" in t for t in left), left)
    check(f"[{label}] no page errors", not errors, errors[:3])
    ctx.close()


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for w, h in ((1280, 800), (375, 812)):
            env = Env(seed=seed, steps=[{"role": "assistant", "content": "ok"}] * 3)
            env.store.settings_put(env.uid, {"context_window": 131072})
            env.start()
            try:
                try:
                    run(browser, env, w, h)
                except Exception as e:
                    check(f"run {w}x{h} completed", False, str(e).splitlines()[0])
            finally:
                env.stop()
        browser.close()
    bad = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
