"""The scheduled-task "Run history" disclosure has a usable touch target.

Expected values, written before running:

1. At 375x812 light/dark the `.cron-history summary` bounding box is at
   least 44x44 CSS px; at 1280x800 it is at least 24x24 CSS px
   (WCAG 2.2 SC 2.5.8 AA minimum and the project's mobile 44px floor).
2. The label is still "Run history", the font stays 12px / 18px line,
   color matches the details text, the 24px left indent and native
   disclosure marker remain, and nothing is clipped or overlaps the
   preceding scheduled-task row.
3. Clicking near the bottom of the expanded target (44 - 3 = 41px from
   the top on mobile, 24 - 3 = 21px on desktop) opens the disclosure and
   shows the real empty run-history body ("No runs yet."); clicking the
   same point again closes it. Enter/Space toggle it by keyboard and the
   focus-visible outline is visible.
4. No horizontal overflow at 375x812, 1280x800 and 320x568; no page errors.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.cron_add(uid, "Recurring prompt", "86400")


DETAILS_JS = r"""() => {
  const d = document.querySelector('.cron-history');
  const s = d && d.querySelector('summary');
  if (!s) return {error: 'missing Run history summary'};
  const r = s.getBoundingClientRect();
  const dr = d.getBoundingClientRect();
  const cs = getComputedStyle(s);
  const ds = getComputedStyle(d);
  const prev = d.previousElementSibling;
  const pr = prev ? prev.getBoundingClientRect() : null;
  const card = d.closest('.card, .settings-group, .section') || d.parentElement;
  const cr = card ? card.getBoundingClientRect() : null;
  return {
    x: r.x, y: r.y, w: r.width, h: r.height,
    top: r.top, bottom: r.bottom,
    detailsMarginLeft: ds.marginLeft,
    detailsLeftInCard: cr ? +(dr.left - cr.left).toFixed(2) : null,
    font: cs.fontSize, lineHeight: cs.lineHeight, color: cs.color,
    detailsColor: ds.color, display: cs.display, listStyle: cs.listStyleType,
    text: s.textContent.trim(),
    summaryScrollW: s.scrollWidth, summaryClientW: s.clientWidth,
    prevBottom: pr ? pr.bottom : null,
    detailsTop: dr.top,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    open: d.open,
  };
}"""


def run_page(browser, env, width, height, dark, shot):
    label = f"{width}px {'dark' if dark else 'light'}"
    floor = 44 if width <= 767 else 24
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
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
    page.evaluate("nav('settings')")
    page.wait_for_selector(".settings-nav", timeout=15000)
    page.locator(".settings-nav button:text-is('Agent')").click()
    page.wait_for_selector(".cron-history summary", timeout=15000)
    page.wait_for_timeout(500)
    summary = page.locator(".cron-history summary")
    # Center it below the pinned mobile settings rail (which overlays the top
    # of the content scrollport) before measuring and clicking.
    page.evaluate("document.querySelector('.cron-history summary').scrollIntoView({block: 'center'})")
    page.wait_for_timeout(250)

    st = page.evaluate(DETAILS_JS)
    if st.get("error"):
        check(f"1. [{label}] summary exists", False, st["error"])
        ctx.close()
        return
    check(f"1. [{label}] Run history target is >= {floor}x{floor}",
          st["w"] >= floor and st["h"] >= floor,
          f"{st['w']}x{st['h']}")
    check(f"2. [{label}] label, font, color and marker unchanged",
          st["text"] == "Run history" and st["font"] == "12px"
          and st["lineHeight"] == "18px" and st["color"] == st["detailsColor"]
          and st["display"] == "list-item"
          and st["listStyle"] != "none", st)
    check(f"2. [{label}] 24px indent and no clipping/overlap",
          st["detailsMarginLeft"] == "24px"
          and st["summaryScrollW"] <= st["summaryClientW"] + 1
          and (st["prevBottom"] is None or st["detailsTop"] >= st["prevBottom"] - 1),
          st)
    if shot and SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"cron-closed-{width}-{'dark' if dark else 'light'}.png"))

    # A point inside the required target near its bottom edge; on the old
    # 18px strip this lands below the summary and cannot toggle it.
    click_x = st["x"] + st["w"] / 2
    click_y = st["y"] + floor - 3
    page.mouse.click(click_x, click_y)
    try:
        page.wait_for_selector(".cron-history[open]", timeout=4000)
        opened = True
    except Exception:
        opened = False
    check(f"3. [{label}] edge click opens Run history", opened,
          f"click=({click_x:.1f},{click_y:.1f}) box={st['w']}x{st['h']}")
    body = page.locator(".cron-history__empty")
    try:
        page.wait_for_selector(".cron-history__empty", timeout=5000)
        body_text = body.first.text_content()
    except Exception:
        body_text = None
    check(f"3. [{label}] empty run history body is shown",
          body_text == "No runs yet.", body_text)
    if shot and SHOTS is not None:
        page.screenshot(path=str(SHOTS / f"cron-open-{width}-{'dark' if dark else 'light'}.png"))

    page.mouse.click(click_x, click_y)
    page.wait_for_timeout(250)
    check(f"3. [{label}] edge click toggles it closed",
          page.locator(".cron-history[open]").count() == 0)

    # Keyboard: Enter opens, Space closes, focus ring visible.
    page.keyboard.press("Tab")
    summary.focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    enter_open = page.locator(".cron-history[open]").count() == 1
    focus_style = page.evaluate("""() => {
      const s = document.querySelector('.cron-history summary');
      const cs = getComputedStyle(s);
      return {fv: s.matches(':focus-visible'), style: cs.outlineStyle,
              width: cs.outlineWidth, off: cs.outlineOffset};
    }""")
    check(f"3. [{label}] Enter opens and focus-visible ring is shown",
          enter_open and focus_style["fv"]
          and focus_style["style"] == "solid"
          and focus_style["width"] != "0px", focus_style)
    page.keyboard.press("Space")
    page.wait_for_timeout(250)
    check(f"3. [{label}] Space closes by keyboard",
          page.locator(".cron-history[open]").count() == 0)

    check(f"4. [{label}] no horizontal overflow", st["overflow"] <= 0,
          f"overflow={st['overflow']}")
    check(f"4. [{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in ((375, 812), (1280, 800)):
            for dark in (False, True):
                run_page(browser, env, width, height, dark, True)
        run_page(browser, env, 320, 568, False, False)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
