"""Settings section rail stays reachable on mobile while scrolling.

Expected values, written before running:
- At 375x812 (and 320x568) with `.settings-layout` switched to a flex
  column, `.settings-nav` is a sticky horizontal rail at the top of
  `.content`; after scrolling thousands of pixels or jumping to a late
  section, the rail stays visible near the content top and paints above
  the content.
- The active rail button (`is-active` + `aria-current="location"`) is
  fully visible inside the rail's horizontal viewport when a late section
  (Memory files / System / Appearance) is activated by scrolling or by
  clicking the rail; the rail auto-scrolls horizontally to it.
- A heading reached via rail jump lands below the pinned mobile rail and
  is visible (not obscured); desktop 1280x800 keeps its sticky left
  column rail and all layouts have no horizontal overflow/page errors.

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


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


RAIL_JS = """() => {
  const rail = document.querySelector('.settings-nav');
  const content = document.querySelector('.content');
  const active = rail.querySelector('button.is-active');
  const r = rail.getBoundingClientRect();
  const c = content.getBoundingClientRect();
  const a = active ? active.getBoundingClientRect() : null;
  const mid = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return {
    rail: {left: r.left, right: r.right, top: r.top, bottom: r.bottom, w: r.width, h: r.height},
    content: {top: c.top, bottom: c.bottom, h: c.height},
    scrollTop: content.scrollTop,
    scrollHeight: content.scrollHeight,
    active: active ? active.textContent.trim() : null,
    activeCurrent: active ? active.getAttribute('aria-current') : null,
    activeRect: a ? {left: a.left, right: a.right, top: a.top, bottom: a.bottom} : null,
    railScrollLeft: rail.scrollLeft,
    railScrollWidth: rail.scrollWidth,
    railClientWidth: rail.clientWidth,
    railOnTop: !!(mid && mid.closest('.settings-nav')),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def state(page, label, tag, pinned=True, max_gap=100):
    out = page.evaluate(RAIL_JS)
    visible = (out["rail"]["h"] > 0
               and out["rail"]["top"] >= out["content"]["top"] - 2
               and out["rail"]["bottom"] <= out["content"]["bottom"] + 2)
    near_top = (not pinned
                or out["rail"]["top"] <= out["content"]["top"] + max_gap)
    check(f"[{label}] {tag}: rail visible"
          + (" and pinned near top" if pinned else ""),
          visible and near_top,
          f"rail={out['rail']} content={out['content']} scrollTop={out['scrollTop']}")
    check(f"[{label}] {tag}: rail paints above content", out["railOnTop"])
    return out


def heading_below_rail(page, label, tag, group_id, mobile):
    info = page.evaluate("""(id) => {
      const h = document.querySelector('#' + id + ' h2');
      const rail = document.querySelector('.settings-nav');
      if (!h) return {error: 'missing heading for ' + id};
      const hr = h.getBoundingClientRect();
      const rr = rail.getBoundingClientRect();
      return {h: {top: hr.top, bottom: hr.bottom}, rail: {bottom: rr.bottom, top: rr.top},
              visible: hr.top >= 0 && hr.bottom <= window.innerHeight};
    }""", group_id)
    if info.get("error"):
        check(f"[{label}] {tag}: heading visible", False, info["error"])
        return
    if mobile:
        check(f"[{label}] {tag}: heading lands below pinned rail and is visible",
              info["visible"] and info["h"]["top"] >= info["rail"]["bottom"] - 1,
              info)
    else:
        check(f"[{label}] {tag}: heading is visible", info["visible"], info)


def active_in_rail(page, label, tag, expected_text):
    out = page.evaluate(RAIL_JS)
    active = out["active"] or ""
    rect = out["activeRect"]
    rail = out["rail"]
    inside = bool(rect) and rect["left"] >= rail["left"] - 1 and rect["right"] <= rail["right"] + 1
    check(f"[{label}] {tag}: active chip is '{expected_text}' with aria-current",
          active == expected_text and out["activeCurrent"] == "location",
          f"active={active!r} aria-current={out['activeCurrent']!r}")
    check(f"[{label}] {tag}: active chip fully visible inside rail",
          inside, f"activeRect={rect} rail={rail} scrollLeft={out['railScrollLeft']}")
    return out


def run_combo(browser, env, width, dark, screenshot=True):
    label = f"{width}px {'dark' if dark else 'light'}"
    height = 812 if width == 375 else (568 if width == 320 else 800)
    mobile = width <= 1023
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
    page.wait_for_selector(".settings-nav button:text-is('Appearance')", timeout=15000)
    page.wait_for_selector(".memory__ta", timeout=15000)
    page.wait_for_timeout(900)

    def shot(name):
        if SHOTS is not None and screenshot:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))

    state(page, label, "initial", pinned=False)
    shot("rail-top")

    # Scroll deep into the page: rail must stay pinned and active chip visible.
    page.evaluate("() => { document.querySelector('.content').scrollTop = 3000; }")
    page.wait_for_timeout(500)
    state(page, label, "scrolled", max_gap=4 if mobile else 40)
    out = page.evaluate(RAIL_JS)
    if out["activeRect"]:
        check(f"[{label}] scrolled: active chip visible in rail",
              out["activeRect"]["left"] >= out["rail"]["left"] - 1
              and out["activeRect"]["right"] <= out["rail"]["right"] + 1,
              f"active={out['active']} rect={out['activeRect']} rail={out['rail']}")

    # Scroll to a late section by coordinates: active chip must auto-scroll into view.
    page.evaluate("""() => {
      const c = document.querySelector('.content');
      const g = document.querySelector('#settings-system');
      c.scrollTop += g.getBoundingClientRect().top - c.getBoundingClientRect().top;
    }""")
    page.wait_for_timeout(700)
    state(page, label, "system section", max_gap=4 if mobile else 40)
    out = page.evaluate(RAIL_JS)
    if out["active"] == "System":
        active_in_rail(page, label, "system section", "System")
    else:
        # Observer margins can activate the neighbours; still require the
        # active chip to be inside the rail viewport.
        check(f"[{label}] system section: active chip visible in rail",
              bool(out["activeRect"])
              and out["activeRect"]["left"] >= out["rail"]["left"] - 1
              and out["activeRect"]["right"] <= out["rail"]["right"] + 1,
              f"active={out['active']}")

    # Rail click jump to the last section: heading below pinned rail and active chip visible.
    page.locator(".settings-nav button:text-is('Appearance')").click()
    page.wait_for_timeout(900)
    state(page, label, "jumped Appearance", max_gap=4 if mobile else 40)
    active_in_rail(page, label, "jumped Appearance", "Appearance")
    heading_below_rail(page, label, "jumped Appearance", "settings-appearance", mobile)
    shot("rail-appearance")

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    check(f"[{label}] no page errors", not errors, errors)
    ctx.close()


env = Env().start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for dark in (False, True):
            run_combo(browser, env, 375, dark, True)
            run_combo(browser, env, 1280, dark, True)
        run_combo(browser, env, 320, False, False)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
