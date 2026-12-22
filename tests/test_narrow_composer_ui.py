"""Narrow-phone composer placeholder stays short and unclipped.

Expected values, written before running:

1. At 320x568 light/dark and 360x640 light the Chat composer
   placeholder is "Message…", fits inside the textarea content box on
   one line (canvas width <= available width, line height <= content
   height) and the textarea keeps aria-label "Message your agent".
2. At 375x812 and 1280x800 light/dark the placeholder remains
   "Message your agent…" and fits on one line.
3. Resizing a 375 page down to 320 and back switches the placeholder
   live without reload and keeps it fitting.
4. Typing still works, no horizontal overflow or page errors.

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
SHORT = "Message…"
FULL = "Message your agent…"


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:240]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.claim_greeting(uid)


COMP_JS = r"""() => {
  const ta = document.querySelector('.composer__ta');
  if (!ta) return null;
  const cs = getComputedStyle(ta);
  const r = ta.getBoundingClientRect();
  const avail = ta.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  const contentH = ta.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
  const c = document.createElement('canvas').getContext('2d');
  c.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
  const need = c.measureText(ta.placeholder).width;
  const lh = cs.lineHeight === 'normal' ? parseFloat(cs.fontSize) * 1.2 : parseFloat(cs.lineHeight);
  const box = document.querySelector('.composer__box').getBoundingClientRect();
  const send = document.querySelector('.composer__send').getBoundingClientRect();
  return {
    ph: ta.placeholder, aria: ta.getAttribute('aria-label'),
    avail: +avail.toFixed(1), need: +need.toFixed(1),
    fs: cs.fontSize, lh: +lh.toFixed(2), contentH: +contentH.toFixed(2),
    w: +r.width.toFixed(1), h: +r.height.toFixed(1),
    boxH: +box.height.toFixed(1), sendW: +send.width.toFixed(1),
    fitsW: need <= avail + 0.5, fitsH: lh <= contentH + 0.5,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def comp(page):
    return page.evaluate(COMP_JS)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height}, has_touch=(width <= 375),
        bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_timeout(500)

    expected = SHORT if width <= 360 else FULL
    c = comp(page)
    check(f"1. [{label}] placeholder is {expected!r}",
          bool(c) and c["ph"] == expected, c)
    check(f"1. [{label}] placeholder fits one line in textarea",
          bool(c) and c["fitsW"] and c["fitsH"],
          {"avail": c["avail"], "need": c["need"], "lh": c["lh"],
           "contentH": c["contentH"]})
    check(f"1. [{label}] aria-label stays Message your agent",
          bool(c) and c["aria"] == "Message your agent")
    check(f"4. [{label}] composer controls/height stable, no overflow",
          bool(c) and c["sendW"] >= (44 if width <= 767 else 36) and c["boxH"] >= 44
          and c["overflow"] <= 0, c)
    shot(page, "narrow-composer", width, dark)

    # Typing works at the compact width; clear afterwards.
    page.fill(".composer__ta", "Hello")
    check(f"4. [{label}] typing into composer works",
          page.input_value(".composer__ta") == "Hello")
    page.fill(".composer__ta", "")

    # Live resize 375 -> 320 -> 375 switches placeholder without reload.
    if width == 375 and not dark:
        page.set_viewport_size({"width": 320, "height": 568})
        page.wait_for_timeout(400)
        c320 = comp(page)
        check("2. [resize] 375->320 switches to short placeholder and fits",
              c320["ph"] == SHORT and c320["fitsW"] and c320["fitsH"], c320)
        page.set_viewport_size({"width": 375, "height": 812})
        page.wait_for_timeout(400)
        c375 = comp(page)
        check("2. [resize] 320->375 restores full placeholder and fits",
              c375["ph"] == FULL and c375["fitsW"] and c375["fitsH"], c375)
    if width == 360 and not dark:
        page.set_viewport_size({"width": 320, "height": 568})
        page.wait_for_timeout(350)
        c320 = comp(page)
        check("2. [360->320] placeholder stays short and fits",
              c320["ph"] == SHORT and c320["fitsW"] and c320["fitsH"], c320)

    check(f"4. [{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height, dark in (
                (320, 568, False), (320, 568, True), (360, 640, False),
                (375, 812, False), (375, 812, True),
                (1280, 800, False), (1280, 800, True)):
            run_combo(browser, env, width, height, dark)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
