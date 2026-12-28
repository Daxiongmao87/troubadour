"""The Jump-to-latest pill stays centred on the chat column when the Sandbox pane is open.

Expected values, written before running:

1. Seeded chat with ~90 bubbles; scrolling `.content` to the top shows the
   `.newmsg` pill.
2. At 1280x800, light and dark, with the Sandbox pane CLOSED, the pill's
   horizontal centre matches the `.chat` column's centre within 2 px (the
   sidebar-aware rule in responsive.css for >= 1024px viewports).
3. Opening the Sandbox pane narrows `.chat` (the 392px pane comes partly
   from the sidebar region, partly from the chat column: observed -260px
   wide and -66px further left at 1280x800): the pill's horizontal centre
   still matches the narrowed `.chat` column's centre within 2 px. On the
   unpatched base the pane-open rule reads `.shell.has-pane` but the shell
   element carries `app-shell`, so it never matches and the pill keeps the
   closed-pane centre - about pane-w/2 (~196px) off. This check FAILS on
   base and PASSES after the fix.
4. After the toggle the shell carries `has-pane` and the toggle button
   reports aria-pressed=true (the state the centring rule keys on).
5. The pill stays inside the viewport; no page errors and no horizontal
   overflow.
6. gh #255: the same holds at 1000x800, 900x800 and 768x800, where the
   sidebar is a drawer but the pane still docks. Before the 768-1023px
   rule the pane-open pill sat 196px right of the column centre there
   (measured: centre 500 vs 304 at 1000, 450 vs 254 at 900).

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

GEOM_JS = r"""() => {
  const R = (n) => { const r = n.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, w: r.width, h: r.height}; };
  const pill = document.querySelector('.newmsg');
  const chat = document.querySelector('.chat');
  const shell = document.querySelector('.app-shell');
  const btn = document.querySelector('.header__toggle');
  return {
    pill: R(pill), chat: R(chat),
    hasPane: shell ? shell.classList.contains('has-pane') : null,
    pressed: btn ? btn.getAttribute('aria-pressed') : null,
    shown: !pill.hidden,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}")


def seed(store, uid, anchor):
    for i in range(45):
        store.events_append(anchor, "user_message",
                            {"text": f"Question {i}: checking jump pill centring."})
        store.events_append(anchor, "assistant_message",
                            {"text": f"Answer {i}: a response line to build history."})
    store.claim_greeting(uid)


def run_combo(browser, env, width, height, dark):
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        bypass_csp=True, service_workers="block", color_scheme=theme)
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_function(
        "() => document.querySelectorAll('.chat__inner .bubble').length >= 80", timeout=20000)

    def show_pill():
        page.evaluate("""() => { const sc = document.querySelector('.content');
          sc.scrollTop = 0; sc.dispatchEvent(new Event('scroll')); }""")
        page.wait_for_selector(".newmsg:not([hidden])", timeout=8000)
        page.wait_for_timeout(350)

    def measure(state, shot_tag):
        show_pill()
        g = page.evaluate(GEOM_JS)
        centre = (g["pill"]["left"] + g["pill"]["right"]) / 2
        want = (g["chat"]["left"] + g["chat"]["right"]) / 2
        check(f"[{label}] {state}: pill centred on the chat column",
              g["shown"] and abs(centre - want) <= 2,
              f"centre={centre:.1f} want={want:.1f} off={centre - want:.1f} "
              f"shown={g['shown']} pill={g['pill']} chat={g['chat']}")
        check(f"[{label}] {state}: pill inside viewport",
              g["pill"]["left"] >= 0 and g["pill"]["right"] <= width, g["pill"])
        check(f"[{label}] {state}: no horizontal overflow", g["overflow"] <= 0, g["overflow"])
        if SHOTS is not None and shot_tag:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"{shot_tag}-{width}-{theme}.png"))
        return g

    closed = measure("pane closed", "newmsg-closed")
    check(f"[{label}] closed: shell carries no has-pane", closed["hasPane"] is False,
          closed["hasPane"])

    # tb-pane persists in localStorage (app.js:10), so check state before clicking
    # (pattern from tests/test_takeover.py).
    if not page.evaluate("state.paneOpen"):
        page.click(".header__toggle")
    page.wait_for_function(
        "() => document.querySelector('.app-shell').classList.contains('has-pane')",
        timeout=8000)
    opened = measure("pane open", "newmsg-pane-open")
    check(f"[{label}] open: shell carries has-pane and toggle reports pressed",
          opened["hasPane"] is True and opened["pressed"] == "true",
          f"hasPane={opened['hasPane']} pressed={opened['pressed']}")
    check(f"[{label}] open: chat column measurably narrows when the pane opens",
          closed["chat"]["w"] - opened["chat"]["w"] >= 200,
          f"closed w={closed['chat']['w']:.1f} open w={opened['chat']['w']:.1f} "
          f"delta={closed['chat']['w'] - opened['chat']['w']:.1f}")

    check(f"[{label}] no page errors", not errors, errors[:3])
    ctx.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height in ((1280, 800), (1000, 800), (900, 800), (768, 800)):
                for dark in (False, True):
                    try:
                        run_combo(browser, env, width, height, dark)
                    except Exception as e:  # keep going; record the failure
                        check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed",
                              False, str(e).splitlines()[0])
            browser.close()
    finally:
        env.stop()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())