"""Regression tests for gh #20 (client render path, via Playwright).

Pins the mechanisms, not the symptom:
  1. A live WS event appends exactly one node; existing bubble nodes are
     NOT rebuilt (expando property survives the append).
  2. Scrolled-up: a new event shows the pill and does not move scrollTop.
     Pinned: a new event keeps the view at the bottom and hides the pill.
  3. Tab switch paints the skeleton synchronously, before the view's
     /api fetch resolves (delayed route; skeleton visible while pending).

Script-style like the other tests/: PASS/FAIL per check, exit non-zero on
any FAIL. Needs the live server ($TB_BASE, default 127.0.0.1:8123).
"""
from __future__ import annotations

import sys
import time

import requests
from playwright.sync_api import sync_playwright

from _tbbase import base  # noqa: E402
BASE = base()
TS = int(time.time())
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


def main() -> None:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": f"render{TS}@x.io", "password": "pass-123"},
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
        page.wait_for_selector(".sidebar__new", timeout=30000)
        # The boot view already has a composer hint, so waiting for the hint after the click
        # proves nothing: the new chat is only current once state.chatId has moved. Reading
        # the id earlier (loaded host, slow /api/chats) seeded events into the OLD chat, and
        # every later check measured an empty chat.
        before = page.evaluate("state.chatId")
        page.click(".sidebar__new")
        page.wait_for_function("(b) => state.chatId && state.chatId !== b", arg=before,
                               timeout=30000)
        page.wait_for_selector(".composer__hint", timeout=30000)
        chat_id = page.evaluate("state.chatId")

        # gh #21: a fresh chat (no overflow yet) must still seat the
        # composer at the viewport bottom, not float it under the header.
        gap = page.evaluate(
            """() => { const r = document.querySelector('.composer')
                           .getBoundingClientRect();
                       return Math.round(innerHeight - r.bottom); }""")
        check("composer_bottom_in_empty_chat", abs(gap) <= 4, f"gap={gap}")
        # Seed 80 events client-side (same path a live WS flood takes).
        # The new-chat click's draw() runs renderChat: textContent wipe,
        # then a time-sliced fill (step() yields every ~16 ms). Injecting
        # into that window loses the events to the fill's wipe - the race
        # that crashed 1/4 runs ISOLATED on a quiet machine (loop probe
        # 2026-11-19, /tmp/render_loop_*.log, 4 identical signatures at
        # line 69). Deterministic: renderChat sets filling=true at the
        # wipe and releases it only when the slice drains, so
        # filling===false means the fill is over, no wipe can land.
        page.wait_for_function("() => state.chatId && filling === false",
                               timeout=15000)
        page.evaluate(
            """(cid) => {
              for (let i = 1; i <= 80; i++) {
                handleEvent({ chat_id: cid, seq: i, type: 'assistant_message',
                  payload: { text: 'bubble ' + i + ' with some words to render' },
                  created_at: Date.now() / 1000 });
              }
            }""", chat_id)
        page.wait_for_selector(".chat__inner > *", timeout=30000)
        page.evaluate("document.querySelectorAll('.chat__inner > *').length")

        # 1. Append-one-node without rebuilding existing nodes.
        page.evaluate(
            """(cid) => {
              const inner = document.querySelector('.chat__inner');
              inner.lastElementChild.__mark = 'keep';
              window.__before = inner.childElementCount;
              handleEvent({ chat_id: cid, seq: 999, type: 'user_message',
                payload: { text: 'live' }, created_at: Date.now() / 1000 });
              window.__after = inner.childElementCount;
              window.__kept = inner.children[window.__before - 1]?.__mark;
            }""", chat_id)
        grew = page.evaluate("__after - __before")
        kept = page.evaluate("__kept")
        check("append_exactly_one_node", grew == 1, f"grew={grew}")
        check("existing_nodes_not_rebuilt", kept == "keep", f"mark={kept}")

        # 2a. Scrolled up: pill shows, scrollTop untouched.
        page.evaluate("document.querySelector('.content').scrollTop = 0")
        page.evaluate(
            """(cid) => {
              handleEvent({ chat_id: cid, seq: 1000, type: 'assistant_message',
                payload: { text: 'while away' }, created_at: Date.now() / 1000 });
            }""", chat_id)
        pill_up = page.evaluate("!document.querySelector('.newmsg').hidden")
        st = page.evaluate("document.querySelector('.content').scrollTop")
        check("scrolled_up_shows_pill", pill_up)
        check("scrolled_up_keeps_position", st == 0, f"scrollTop={st}")

        # 2c. gh #21: history scrolls; the composer must stay on screen.
        vis = page.evaluate(
            """() => { const c = document.querySelector('.composer');
                       if (!c) return 'missing';
                       const r = c.getBoundingClientRect();
                       return (r.top >= 0 && r.bottom <= innerHeight)
                           ? 'pinned'
                           : 'off:' + r.top.toFixed(0) + ',' + r.bottom.toFixed(0); }""")
        check("composer_pinned_while_scrolled_up", vis == "pinned",
              f"state={vis}")

        # 2b. Pinned at bottom: stays pinned, pill hidden.
        page.evaluate(
            """() => { const c = document.querySelector('.content');
                        c.scrollTop = c.scrollHeight; }""")
        page.evaluate("() => { document.querySelector('.newmsg').hidden = true; }")
        page.evaluate(
            """(cid) => {
              handleEvent({ chat_id: cid, seq: 1001, type: 'assistant_message',
                payload: { text: 'at bottom' }, created_at: Date.now() / 1000 });
            }""", chat_id)
        pinned = page.evaluate(
            """() => { const c = document.querySelector('.content');
                       return c.scrollHeight - c.scrollTop - c.clientHeight < 4; }""")
        pill_hidden = page.evaluate("document.querySelector('.newmsg').hidden")
        check("bottom_stays_pinned", pinned)
        check("pinned_hides_pill", pill_hidden)

        # 2d. gh #28/#37: a bare URL renders as a link and does not crash
        #     the renderer (the uncaptured bare-URL group read as m[6]).
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.evaluate(
            """(cid) => { handleEvent({ chat_id: cid, seq: 1100,
              type: 'assistant_message',
              payload: { text: 'see https://example.com/a, ok' },
              created_at: Date.now() / 1000 }); }""", chat_id)
        href = page.evaluate(
            """() => { const as = document.querySelectorAll(
                         '.bubble--agent a');
                       return as.length
                           ? as[as.length - 1].getAttribute('href')
                           : null; }""")
        check("bare_url_renders_as_link",
              href == "https://example.com/a", f"href={href}")
        check("bare_url_renders_without_pageerror", not errs,
              f"errs={errs[:1]}")

        # 2e. gh #21: mobile. The media block restyles .content padding
        # AFTER the chat override; the composer must still seat flush at
        # the viewport bottom with history overflowing above it.
        page.set_viewport_size({"width": 375, "height": 667})
        page.evaluate("document.querySelector('.content').scrollTop = 0")
        page.wait_for_timeout(300)
        mgap = page.evaluate(
            """() => { const r = document.querySelector('.composer')
                           .getBoundingClientRect();
                       return Math.round(innerHeight - r.bottom); }""")
        # at phone width the tab strip is a 58 px bottom bar (responsive.css),
        # so "flush" means: seated directly on top of that bar
        bar = page.evaluate("Math.round(document.querySelector('.header__tabs')"
                            ".getBoundingClientRect().height)")
        check("composer_flush_bottom_mobile", abs(mgap - bar) <= 4,
              f"gap={mgap} bar={bar}")
        page.set_viewport_size({"width": 1280, "height": 900})
        page.wait_for_timeout(200)

        # 3. Skeleton paints synchronously on tab switch (delayed /api/feed).
        def delay(route):
            time.sleep(0.8)
            route.continue_()

        page.route("**/api/feed", delay)
        page.click("button.tab[data-tab='feed']")
        skel = page.evaluate("!!document.querySelector('.skeleton')")
        check("skeleton_painted_before_data", skel)
        page.unroute("**/api/feed")
        page.wait_for_selector(".skeleton", state="detached", timeout=30000)

        browser.close()

    fails = [r for r in RESULTS if not r[1]]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
