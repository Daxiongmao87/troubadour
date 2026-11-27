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

import sys
import time

import requests
from _ui import new_chat
from playwright.sync_api import sync_playwright

from _tbbase import base  # noqa: E402
BASE = base()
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
        page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
        page.goto(BASE, wait_until="domcontentloaded")
        page.evaluate(
            "c => document.cookie = 'tb_session=' + c + '; path=/'", cookie)
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_selector(".sidebar__new", timeout=5000)
        boot_id = page.evaluate("state.chatId")
        new_chat(page)
        # The click handler awaits POST /api/chats and commits
        # state.chatId only after that round trip (app.js:284-285).
        # Reading chat_id before the commit races the draw: seeded
        # events get the old id and every later renderChat filters
        # them out (the control flaked n=1 in 2 of 4 runs; an earlier
        # wait on handleEvent.pause passed vacuously - pause only
        # flips when the POST lands). Wait for the commit, then for
        # that chat's event fetch and fill to finish, then seed.
        page.wait_for_function(
            "(old) => state.chatId !== null && state.chatId !== old",
            arg=boot_id, timeout=5000)
        page.wait_for_function(
            "() => handleEvent.pause === false && !filling", timeout=5000)
        page.wait_for_selector(".composer__hint", timeout=5000)
        chat_id = page.evaluate("state.chatId")

        # Negative control: a small chat fills to completion and the
        # page stays responsive - if this fails, the harness (not the
        # fix) is broken. renderChat is chunked (app.js:669,698): the
        # calling task paints one budget-limited batch (diag: kids=1,
        # filling=true, evsCur=5, cid==state.chatId) and rAF
        # continuations paint the rest - so the count must wait for
        # the fill's done callback (app.js:672), the contract the
        # earlier "n=1" readings were caught violating mid-fill. The
        # 3 s race only covers renderChat's no-.chat__inner early
        # return: a broken harness then fails at 0 rows, never hangs.
        t0 = time.monotonic()
        small = page.evaluate("""(cid) => {
          state.events = [];
          for (let i = 1; i <= 5; i++) state.events.push({
            chat_id: cid, seq: i, type: 'assistant_message',
            payload: { text: 'small ' + i },
            created_at: Date.now() / 1000 });
          state.streamNode = null;
          return Promise.race([
            new Promise((r) => renderChat(r)),
            new Promise((r) => setTimeout(r, 3000)),
          ]).then(() => document.querySelectorAll(
            '.chat__inner > .bubble').length);
        }""", chat_id)
        ctl = time.monotonic() - t0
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

        # 3. Completeness and order: every seeded seq present, order kept.
        # gh #73 (committed) folds a run of consecutive machinery rows into
        # one <details class="actgroup">, so a collapsed pair of tool rows
        # is ONE child for two events. The old "children of .chat__inner
        # >= N" counted the pre-#73 DOM and fails against the shipped
        # contract (900 children for 1200 events = 300 folded pairs) —
        # the test encoded the wrong expectation, not a lost row. What the
        # check owns is: every seeded seq exists in the chat DOM somewhere.
        # A group element's own data-event-seq always equals its last
        # folded row (app.js actAddStep), so unique-seq counting is exact.
        dom_seqs = ("new Set([...document.querySelectorAll("
                    "'[data-event-seq]')].map(e => e.dataset.eventSeq)"
                    ").size")
        try:
            page.wait_for_function(
                dom_seqs + " >= %d" % N, timeout=15000)
            complete = True
        except Exception:
            complete = False
        got = page.evaluate(dom_seqs)
        check("all rows rendered", complete and got >= N,
              f"domSeqs={got}/{N}")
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

        # Poison row: a malformed event whose renderEvent throws must
        # not wedge the chat. Pre-fix, the throw unwound step() with
        # `filling` left true forever, so every later appendEvent
        # re-entered renderChat, cleared inner, and died at the same
        # row again - one bad row broke the chat permanently. The
        # poison is a real code path, not an injected fault:
        # approval_request with an empty payload hits
        # JSON.stringify(undefined).slice() in renderApproval.
        try:
            page.evaluate("renderEvent({ type: 'approval_request',"
                          " payload: {}, created_at: 1, chat_id: 1,"
                          " seq: 1 })")
            throws = False
        except Exception:
            throws = True
        check("poison precondition: empty approval_request throws", throws)
        page.evaluate("""(cid) => {
          state.events = [];
          let s = 0;
          const push = (ev) => { s += 1; ev.chat_id = cid; ev.seq = s;
            ev.created_at = Date.now() / 1000; state.events.push(ev); };
          for (let i = 0; i < 20; i++)
            push({ type: 'assistant_message',
                   payload: { text: 'row ' + i } });
          push({ type: 'approval_request', payload: {} });
          for (let i = 0; i < 20; i++)
            push({ type: 'assistant_message',
                   payload: { text: 'tail ' + i } });
          state.streamNode = null;
        }""", chat_id)
        try:
            page.evaluate("renderChat()")   # red: the first batch unwinds
        except Exception:
            pass
        try:
            page.wait_for_function(
                "document.querySelectorAll('.chat__inner > *').length >= 41",
                timeout=5000)
            filled = True
        except Exception:
            filled = False
        n1 = page.evaluate(
            "document.querySelectorAll('.chat__inner > *').length")
        check("poison row: fill completes", filled, f"children={n1}/41")
        ph = page.evaluate(
            "() => [...document.querySelectorAll('.chat__inner > *')]"
            ".some((n) => /could not be rendered/.test(n.textContent))")
        check("poison row: visible placeholder", bool(ph))
        try:
            page.evaluate("""(cid) => {
              handleEvent({ chat_id: cid, seq: 999,
                type: 'assistant_message',
                payload: { text: 'live after poison' } });
            }""", chat_id)
        except Exception:
            pass
        n2 = page.evaluate(
            "document.querySelectorAll('.chat__inner > *').length")
        check("poison row: live event appends once, no restart wedge",
              n2 == n1 + 1, f"{n1}->{n2}")

        browser.close()

    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
