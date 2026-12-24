"""The Jump-to-latest pill stays clear of the composer however tall it grows.

Expected values, written before running:

1. Seeded chat with ~90 bubbles; scrolling `.content` to the top shows the
   `.newmsg` pill.
2. At 375x812, 320x568 and 1280x800 (light and dark), with (a) an empty
   composer, (b) three staged attachments and (c) a six-line draft, the pill
   sits strictly above `.composer__box`: `box.top - pill.bottom >= 4` px, and
   its box does not intersect the textarea's box inflated by 3 px (the
   focus ring), so focusing `.composer__ta` leaves the field unobstructed
   (WCAG 2.2 SC 2.4.11).
3. The pill stays inside the viewport (left >= 0, right <= width) and below
   the header; on desktop it is horizontally centred on the chat column
   within 2 px.
4. The pill follows the composer: its gap to the composer's own top edge
   (which includes the attachment tray) stays <= 40 px after every state
   change, including shrinking back after attachments are removed and the
   draft is cleared.
5. No page errors and no horizontal overflow.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

GEOM_JS = r"""() => {
  const R = (n) => { const r = n.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, w: r.width, h: r.height}; };
  const pill = document.querySelector('.newmsg');
  const box = document.querySelector('.composer__box');
  const ta = document.querySelector('.composer__ta');
  const comp = document.querySelector('.composer');
  const chat = document.querySelector('.chat');
  const head = document.querySelector('.header');
  return {
    pill: R(pill), box: R(box), ta: R(ta), comp: R(comp), chat: R(chat),
    headerBottom: head ? head.getBoundingClientRect().bottom : 0,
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
                            {"text": f"Question {i}: checking jump pill clearance."})
        store.events_append(anchor, "assistant_message",
                            {"text": f"Answer {i}: a response line to build history."})
    store.claim_greeting(uid)


def intersects(a, b, pad=0):
    return not (a["right"] <= b["left"] - pad or a["left"] >= b["right"] + pad
                or a["bottom"] <= b["top"] - pad or a["top"] >= b["bottom"] + pad)


def run_combo(browser, env, files, width, height, dark):
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    mobile = width < 768
    ctx = browser.new_context(
        viewport={"width": width, "height": height}, has_touch=mobile,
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
        gap = g["box"]["top"] - g["pill"]["bottom"]
        check(f"[{label}] {state}: pill is >= 4px above the composer box",
              gap >= 4, f"gap={gap:.1f} pill={g['pill']} box={g['box']}")
        check(f"[{label}] {state}: pill does not cover the textarea or its focus ring",
              not intersects(g["pill"], g["ta"], pad=3), f"pill={g['pill']} ta={g['ta']}")
        check(f"[{label}] {state}: pill inside viewport and below the header",
              g["pill"]["left"] >= 0 and g["pill"]["right"] <= width
              and g["pill"]["top"] >= g["headerBottom"] - 1, g)
        check(f"[{label}] {state}: pill not left floating far above the composer",
              g["comp"]["top"] - g["pill"]["bottom"] <= 40,
              f"gap to composer={g['comp']['top'] - g['pill']['bottom']:.1f}")
        check(f"[{label}] {state}: no horizontal overflow", g["overflow"] <= 0, g["overflow"])
        if not mobile:
            centre = (g["pill"]["left"] + g["pill"]["right"]) / 2
            want = (g["chat"]["left"] + g["chat"]["right"]) / 2
            check(f"[{label}] {state}: pill centred on the chat column",
                  abs(centre - want) <= 2, f"centre={centre:.1f} want={want:.1f}")
        if SHOTS is not None and shot_tag:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"{shot_tag}-{width}-{theme}.png"))

    measure("empty composer", "pill-empty")

    page.locator(".composer__file").set_input_files(files)
    page.wait_for_function("() => document.querySelectorAll('.attach-chip').length === 3")
    measure("3 staged attachments", "pill-attachments")
    page.locator(".composer__ta").focus()
    g = page.evaluate(GEOM_JS)
    check(f"[{label}] attachments: focused textarea unobstructed by the pill",
          not intersects(g["pill"], g["ta"], pad=3), g)
    for _ in range(3):
        page.locator(".attach-chip__x").first.click()
    page.wait_for_function("() => document.querySelectorAll('.attach-chip').length === 0")

    page.locator(".composer__ta").fill("\n".join(f"line {i}" for i in range(6)))
    page.locator(".composer__ta").dispatch_event("input")
    page.wait_for_timeout(200)
    measure("six-line draft", "pill-multiline")

    page.locator(".composer__ta").fill("")
    page.locator(".composer__ta").dispatch_event("input")
    page.wait_for_timeout(200)
    measure("cleared draft", None)

    check(f"[{label}] no page errors", not errors, errors[:3])
    ctx.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        with tempfile.TemporaryDirectory() as td:
            files = []
            for n in ("a.txt", "b.txt", "c.txt"):
                p = Path(td) / n
                p.write_text(f"{n} body\n")
                files.append(str(p))
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                for width, height in ((1280, 800), (375, 812), (320, 568)):
                    for dark in (False, True):
                        try:
                            run_combo(browser, env, files, width, height, dark)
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
