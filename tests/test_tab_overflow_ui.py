"""Every section tab can be reached with a mouse when the header strip is too narrow (gh #256).

Expected values, written before running:

1. At 768, 800 and 850 px wide with the Sandbox pane open, the header tab
   strip is narrower than its seven tabs (measured on 32d1fe9: 220, 249 and
   294 px of strip for 297 px of tabs) and its scrollbar is hidden. Pointing
   at each tab, clicking the visible edge chevron when the tab is cut off,
   must bring every tab fully inside the strip with the tab itself under the
   pointer at its centre. On the unpatched base there is no chevron, so the
   last tabs (Library, Approvals, Projects at 768) stay out of reach: FAIL
   on base, PASS after the fix.
2. While tabs are cut off at the end the "next" chevron shows and the "prev"
   one does not; once scrolled to the end it is the other way round.
3. When the strip fits (899 px pane open, any width with the pane closed,
   1280 px) neither chevron is displayed.
4. The chevrons are out of the tab order (tabIndex -1) and hidden from
   assistive technology (aria-hidden="true"); Tab from the first tab walks
   the seven tabs in order, so keyboard users are unchanged.
5. On a 375x812 phone the strip is the bottom bar: seven tabs, no chevron
   displayed, no horizontal page overflow.
6. No page errors.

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
TABS = 7

STRIP_JS = r"""() => {
  const s = document.querySelector('.header__tabs');
  const r = s.getBoundingClientRect();
  const shown = (sel) => { const b = s.querySelector(sel);
    return !!b && getComputedStyle(b).display !== 'none'; };
  return { left: r.left, right: r.right, sw: s.scrollWidth, cw: s.clientWidth,
           sl: s.scrollLeft, prev: shown('.tabs-more--prev'), next: shown('.tabs-more--next'),
           tabs: s.querySelectorAll('.tab').length,
           overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth };
}"""

# Is tab i fully inside the strip and the topmost element at its centre?
HIT_JS = r"""(i) => {
  const s = document.querySelector('.header__tabs');
  const t = s.querySelectorAll('.tab')[i];
  const sr = s.getBoundingClientRect(), tr = t.getBoundingClientRect();
  const x = (tr.left + tr.right) / 2, y = (tr.top + tr.bottom) / 2;
  const top = document.elementFromPoint(x, y);
  // scrollLeft and scrollWidth round to whole pixels: a fraction of one is not cut off
  return { inside: tr.left >= sr.left - 1 && tr.right <= sr.right + 1,
           hit: !!top && t.contains(top), name: t.dataset.tab };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}")


def seed(store, uid, anchor):
    store.claim_greeting(uid)


def open_page(browser, env, width, height, dark):
    theme = "dark" if dark else "light"
    ctx = browser.new_context(viewport={"width": width, "height": height},
                              bypass_csp=True, service_workers="block", color_scheme=theme)
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    return ctx, page, errors


def set_pane(page, want):
    # tb-pane persists in localStorage, so read state before toggling
    if bool(page.evaluate("state.paneOpen")) != want:
        page.click(".header__toggle")
    page.wait_for_function(
        f"() => document.querySelector('.app-shell').classList.contains('has-pane') === {str(want).lower()}",
        timeout=8000)
    page.wait_for_timeout(250)


def reach_all(page, label):
    """Point at each tab in turn, clicking a visible chevron while it is cut off."""
    page.evaluate("document.querySelector('.header__tabs').scrollLeft = 0")
    page.wait_for_timeout(150)
    missed = []
    for i in range(TABS):
        h = page.evaluate(HIT_JS, i)
        for _ in range(8):
            if h["inside"] and h["hit"]:
                break
            g = page.evaluate(STRIP_JS)
            sel = ".tabs-more--next" if g["next"] else ".tabs-more--prev" if g["prev"] else None
            if sel is None:
                break
            page.click(f".header__tabs {sel}")
            page.wait_for_timeout(450)  # smooth scroll settles
            h = page.evaluate(HIT_JS, i)
        if not (h["inside"] and h["hit"]):
            missed.append(h["name"])
    check(f"[{label}] every tab can be brought under the pointer", not missed, missed)


def run_desktop(browser, env, width, dark):
    label = f"{width} {'dark' if dark else 'light'}"
    ctx, page, errors = open_page(browser, env, width, 800, dark)
    for pane in (False, True):
        tag = f"{label} pane {'open' if pane else 'closed'}"
        set_pane(page, pane)
        g = page.evaluate(STRIP_JS)
        cut = g["sw"] > g["cw"] + 1
        if cut:
            check(f"[{tag}] at the start only the next chevron shows",
                  g["next"] and not g["prev"], g)
            if SHOTS is not None:
                SHOTS.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(SHOTS / f"tabs-{width}-{'dark' if dark else 'light'}"
                                         f"-{'open' if pane else 'closed'}-start.png"))
            reach_all(page, tag)
            page.evaluate("""() => { const s = document.querySelector('.header__tabs');
              s.scrollLeft = s.scrollWidth; }""")
            page.wait_for_timeout(250)
            g2 = page.evaluate(STRIP_JS)
            check(f"[{tag}] at the end only the prev chevron shows",
                  g2["prev"] and not g2["next"], g2)
            if SHOTS is not None:
                page.screenshot(path=str(SHOTS / f"tabs-{width}-{'dark' if dark else 'light'}"
                                         f"-{'open' if pane else 'closed'}-end.png"))
        else:
            check(f"[{tag}] strip fits: no chevron shows", not g["next"] and not g["prev"], g)
            reach_all(page, tag)
        check(f"[{tag}] no horizontal page overflow", g["overflow"] <= 0, g["overflow"])
    if width in (768, 850):
        check(f"[{label}] strip overflows with the pane open (the case this guards)",
              cut, page.evaluate(STRIP_JS))
    attrs = page.evaluate("""() => [...document.querySelectorAll('.tabs-more')].map(
        (b) => [b.tabIndex, b.getAttribute('aria-hidden')])""")
    check(f"[{label}] chevrons out of tab order and hidden from AT",
          len(attrs) == 2 and all(a == [-1, "true"] for a in attrs), attrs)
    page.evaluate("document.querySelector('.header__tabs').scrollLeft = 0")
    page.focus(".header__tabs .tab")
    order = [page.evaluate("document.activeElement.dataset.tab")]
    for _ in range(TABS - 1):
        page.keyboard.press("Tab")
        order.append(page.evaluate("document.activeElement.dataset.tab || document.activeElement.className"))
    want = page.evaluate("[...document.querySelectorAll('.header__tabs .tab')].map((t) => t.dataset.tab)")
    check(f"[{label}] Tab walks the seven tabs in order", order == want, order)
    check(f"[{label}] no page errors", not errors, errors[:3])
    ctx.close()


def run_phone(browser, env, dark):
    label = f"375x812 {'dark' if dark else 'light'}"
    ctx, page, errors = open_page(browser, env, 375, 812, dark)
    g = page.evaluate(STRIP_JS)
    check(f"[{label}] bottom bar: seven tabs, no chevron, no overflow",
          g["tabs"] == TABS and not g["prev"] and not g["next"] and g["overflow"] <= 0, g)
    reach_all(page, label)
    check(f"[{label}] no page errors", not errors, errors[:3])
    ctx.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for dark in (False, True):
                for width in (768, 800, 850, 899, 1280):
                    try:
                        run_desktop(browser, env, width, dark)
                    except Exception as e:  # keep going; record the failure
                        check(f"run [{width} {'dark' if dark else 'light'}] completed",
                              False, str(e).splitlines()[0])
                try:
                    run_phone(browser, env, dark)
                except Exception as e:
                    check(f"run [375 {'dark' if dark else 'light'}] completed",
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
