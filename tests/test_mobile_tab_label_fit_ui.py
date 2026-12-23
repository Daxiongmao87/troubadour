"""The mobile bottom-tab labels stay unclipped at 320 CSS px (WCAG 1.4.10).

Expected values, written before running:

1. At 320x568 light/dark and 340x568 light every `.tab__label` fits its
   button (scrollWidth <= clientWidth) and the "Approvals" label renders in
   full; every `.tab` is at least 44x44 and has no internal clipping.
2. At 375x812 the uniform seven-column layout is unchanged: all tabs share
   one width (within 0.5px), labels fit and tabs stay >=44x44. At 1280x800
   the header tabs sit in the top header with no horizontal overflow and
   every label fits.
3. Activating the Approvals tab at 320x568 opens the Approvals view (h1
   "Approvals", title "Approvals · Troubadour") with no page errors and no
   document horizontal overflow.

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

TABS_JS = r"""() => {
  const tabs = [...document.querySelectorAll('.tab')];
  const bar = document.querySelector('.header__tabs');
  const bcs = bar ? getComputedStyle(bar) : null;
  return {
    barPosition: bcs ? bcs.position : null,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    tabs: tabs.map((t) => {
      const r = t.getBoundingClientRect();
      const l = t.querySelector('.tab__label');
      const lr = l ? l.getBoundingClientRect() : null;
      return {
        tab: t.dataset.tab,
        w: +r.width.toFixed(2),
        h: +r.height.toFixed(2),
        left: +r.left.toFixed(2),
        right: +r.right.toFixed(2),
        label: l ? l.textContent : '',
        labelW: lr ? +lr.width.toFixed(2) : null,
        labelSw: l ? l.scrollWidth : null,
        labelCw: l ? l.clientWidth : null,
        labelClipped: l ? l.scrollWidth > l.clientWidth + 1 : null,
        tabClipped: t.scrollWidth > t.clientWidth + 1 || t.scrollHeight > t.clientHeight + 1,
      };
    }),
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.chat_create(uid, "Side task", "side")


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".tab__label", timeout=15000)
    page.wait_for_timeout(500)

    st = page.evaluate(TABS_JS)
    by = {t["tab"]: t for t in st["tabs"]}
    mobile = width <= 767
    if mobile:
        check(f"1. [{label}] seven bottom tabs",
              [t["tab"] for t in st["tabs"]] ==
              ["chat", "feed", "ideas", "goals", "library", "approvals", "projects"],
              [t["tab"] for t in st["tabs"]])
        check(f"1. [{label}] every tab is at least 44x44 and unclipped internally",
              all(t["w"] >= 44 and t["h"] >= 44 and not t["tabClipped"]
                  for t in st["tabs"]),
              [(t["tab"], t["w"], t["h"], t["tabClipped"]) for t in st["tabs"]])
        check(f"1. [{label}] every label fits without truncation",
              all(not t["labelClipped"] and t["labelSw"] <= t["labelCw"] + 1
                  for t in st["tabs"]),
              [(t["tab"], t["labelSw"], t["labelCw"], t["labelClipped"])
               for t in st["tabs"]])
        check(f"1. [{label}] Approvals label renders in full",
              by["approvals"]["label"] == "Approvals" and not by["approvals"]["labelClipped"],
              by["approvals"])
        check(f"1. [{label}] bottom bar stays within the viewport",
              all(t["left"] >= -0.5 and t["right"] <= width + 0.5 for t in st["tabs"]),
              [(t["tab"], t["left"], t["right"]) for t in st["tabs"]])
    else:
        check(f"2. [{label}] header tabs stay in the top header",
              st["barPosition"] == "static" or st["barPosition"] == "relative",
              st["barPosition"])
        check(f"2. [{label}] every label fits without truncation",
              all(not t["labelClipped"] for t in st["tabs"]),
              [(t["tab"], t["labelSw"], t["labelCw"]) for t in st["tabs"]])
    if width == 375:
        widths = [t["w"] for t in st["tabs"]]
        check(f"2. [{label}] uniform seven-column layout is unchanged",
              max(widths) - min(widths) <= 0.5, widths)
    check(f"3. [{label}] no document horizontal overflow", st["overflow"] <= 0, st["overflow"])
    shot(page, "tabs", width, dark)

    # Activating Approvals opens the view.
    page.locator(".tab[data-tab='approvals']").click()
    page.wait_for_function(
        "() => { const h = document.querySelector('.section__title, h1');"
        " return h && h.textContent.trim() === 'Approvals'; }", timeout=8000)
    page.wait_for_timeout(200)
    heading = page.locator(".section__title, h1").first.inner_text().strip()
    title = page.title()
    check(f"3. [{label}] Approvals tab opens the Approvals view",
          heading == "Approvals" and title == "Approvals · Troubadour",
          {"heading": heading, "title": title})
    st2 = page.evaluate(TABS_JS)
    check(f"3. [{label}] no horizontal overflow on the Approvals view",
          st2["overflow"] <= 0, st2["overflow"])
    check(f"4. [{label}] no page errors", not errors, errors[:3])
    shot(page, "approvals", width, dark)
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((320, 568, False), (320, 568, True),
                                (340, 568, False), (375, 812, False),
                                (1280, 800, False)):
        env = Env(seed=seed).start()
        try:
            run_combo(browser, env, width, height, dark)
        finally:
            env.stop()
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
