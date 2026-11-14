"""Regression: booting a large chat must not freeze the page (issue: hang).

Reproduces the 2026-11-13 defect: chat 13 (1180 events, mixed bubbles and
multi-KB tool payloads) rendered synchronously at boot; the main thread
never yielded again — a probe's second page.evaluate never returned for
>130 s while the server had already delivered /, app.js, WS, and events
200 (boot_owner.py receipt).

Pins the boot contract at the layer where it lives: state.events seeded
with 1200 chat-13-shaped events + the boot render call renderChat().
The page must (1) return from the render trigger promptly - the fill is
chunked across rAF tasks, one bounded batch per task - (2) stay
responsive while rows appear, (3) end with every row, in seq order.

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. Needs the live server ($TB_BASE, default 127.0.0.1:8123).
"""
from __future__ import annotations

import os
import sys
import time

import requests
from playwright.sync_api import sync_playwright

BASE = os.environ.get("TB_BASE", "http://127.0.0.1:8123")
TS = int(time.time())
N = 1200
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:200]}")


SEED_JS = """([cid, n]) => {
  // chat-13-shaped mix: short bubbles + multi-KB tool rows, deterministic.
  state.events = [];
  const pad = (n, len) => (n + ' ').repeat(Math.ceil(len / (n.length + 1)))
    .slice(0, len);
  for (let i = 1; i <= n; i++) {
    const m = i % 4;
    let ev;
    if (m === 0) ev = { type: 'user_message',
      payload: { text: pad('u' + i, 200) } };
    else if (m === 1) ev = { type: 'assistant_message',
      payload: { text: 'word '.repeat(60) + i + ' ' + pad('**a**', 400) } };
    else if (m === 2) ev = { type: 'tool_call',
      payload: { name: 'shell.run', args: { cmd: 'x', blob: pad('tc', 3000) } } };
    else ev = { type: 'tool_result',
      payload: { name: 'shell.run', output: pad('tr', 4000) } };
    ev.chat_id = cid; ev.seq = i; ev.created_at = Date.now() / 1000;
    state.events.push(ev);
  }
  state.streamNode = null;
}"""


def main() -> None:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": f"boot{TS}@x.io", "password": "pass-123"},
               timeout=10)
    assert r.status_code == 201, r.text
    cookie = s.cookies.get("tb_session")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(BASE, wait_until="domcontentloaded")
        page.evaluate(
            "c => document.cookie = 'tb_session=' + c + '; path=/'", cookie)
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_selector(".sidebar__new", timeout=5000)
        page.click(".sidebar__new")
        page.wait_for_selector(".composer__hint", timeout=5000)
        chat_id = page.evaluate("state.chatId")

        # Negative control: a small chat renders synchronously and stays
        # responsive — if this fails, the harness (not the fix) is broken.
        page.evaluate(
            """(cid) => {
              state.events = [];
              for (let i = 1; i <= 5; i++) state.events.push({
                chat_id: cid, seq: i, type: 'assistant_message',
                payload: { text: 'small ' + i },
                created_at: Date.now() / 1000 });
              state.streamNode = null;
            }""", chat_id)
        t0 = time.monotonic()
        page.evaluate("renderChat()")
        ctl = time.monotonic() - t0
        small = page.evaluate(
            "document.querySelectorAll('.chat__inner > .bubble').length")
        check("control small chat renders", small == 5 and ctl < 1.0,
              f"n={small} t={ctl:.2f}s")

        # The defect scenario: 1200 events, then the boot render call.
        page.evaluate(SEED_JS, [chat_id, N])

        # 1. The trigger must return promptly: renderChat may only do
        # bounded work per task. (Defect: this call itself blocked
        # >130 s — playwright waited on it.)
        t0 = time.monotonic()
        page.evaluate("renderChat()")
        trig = time.monotonic() - t0
        check("boot render trigger returns < 1s", trig < 1.0,
              f"trigger={trig:.2f}s")

        # 2. The page stays responsive while the rows appear: probe
        # round-trips must not queue behind a giant task.
        worst = 0.0
        for _ in range(5):
            t1 = time.monotonic()
            page.evaluate("1")
            worst = max(worst, time.monotonic() - t1)
            time.sleep(0.15)
        check("responsive while rendering", worst < 0.5,
              f"worst probe={worst:.2f}s")

        # 3. Completeness and order: every row present, seq order kept.
        try:
            page.wait_for_function(
                "document.querySelectorAll('.chat__inner > *').length >= %d"
                % N, timeout=15000)
            complete = True
        except Exception:
            complete = False
        got = page.evaluate(
            "document.querySelectorAll('.chat__inner > *').length")
        check("all rows rendered", complete and got >= N,
              f"children={got}/{N}")
        # Seed rotation pins both ends: seq 1 = assistant 'word...',
        # seq 1200 (m=0) = user 'u1200'. Earlier expectation of
        # user-first/tool_result-last was a misread of the rotation.
        order = page.evaluate(
            """() => { const kids = document.querySelectorAll(
                '.chat__inner > *');
              const f = kids[0]?.textContent || '';
              const l = kids[kids.length - 1]?.textContent || '';
              return f.includes('word') && l.includes('u1200'); }""")
        check("seq order preserved", bool(order))

        browser.close()

    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
