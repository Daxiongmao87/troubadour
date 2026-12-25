"""Settings rail returns to the first section when the page scrolls to the top.

Expected values, written before running:
- At 375x812 and 1280x800, light and dark, opening Settings starts the
  section rail on "LLM endpoint" with exactly one `.is-active` button
  carrying `aria-current="location"`.
- Scrolling `.content` to a later section (scrollTop=1500) moves the active
  chip to a non-first section; scrolling back to scrollTop=0 returns the
  rail to "LLM endpoint" (one active, one aria-current) with the first
  section heading visible at the top of the content viewport.
- Clicking a rail section (Appearance) still activates it, and returning
  to the top still restores "LLM endpoint"; 320x568 light has the same top
  state and no width/theme has horizontal overflow or page errors.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import TimeoutError as PWTimeout, sync_playwright

DIAG_HOOK = """
window.__sc = [];
document.addEventListener('scroll', (e) => {
  const t = e.target; if (!t || !t.classList || !t.classList.contains('content')) return;
  const a = document.activeElement;
  window.__sc.push(Math.round(performance.now()) + ' y' + Math.round(t.scrollTop) + ' ' + (a ? a.tagName + '.' + String(a.className).split(' ')[0] : '-'));
}, true);
"""
RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


RAIL_JS = """() => {
  const nav = document.querySelector('.settings-nav');
  const active = nav ? [...nav.querySelectorAll('button.is-active')] : [];
  const current = nav ? [...nav.querySelectorAll('button[aria-current="location"]')] : [];
  const c = document.querySelector('.content');
  const h = document.querySelector('#settings-llm-endpoint h2');
  const hr = h ? h.getBoundingClientRect() : null;
  const cr = c ? c.getBoundingClientRect() : null;
  return {
    active: active.map(b => b.textContent.trim()),
    current: current.map(b => b.textContent.trim()),
    scrollTop: c ? c.scrollTop : null,
    firstHeadingVisible: !!hr && !!cr && hr.top >= cr.top - 1 && hr.bottom <= cr.bottom + 1,
    firstHeadingTop: hr ? hr.top : null,
    contentTop: cr ? cr.top : null,
  };
}"""


def run_combo(browser, env, width, height, dark, screenshot=True):
    label = f"{width}px {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    ctx.add_init_script(DIAG_HOOK)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.evaluate("nav('settings')")
    page.wait_for_selector(".settings-nav button:text-is('LLM endpoint')", timeout=15000)
    page.wait_for_selector(".memory__ta", timeout=15000)

    def settle(active, top=False):
        """Wait for the rail to show `active` (and .content at the top) instead of
        sleeping a fixed time: a slow runner can take longer than any sleep to
        run the scroll handler or finish a smooth scroll. The check that follows
        reports the real state either way."""
        cond = ("([want, top]) => { const b = [...document.querySelectorAll("
                "'.settings-nav button.is-active')].map(x => x.textContent.trim());"
                " const c = document.querySelector('.content');"
                " const hit = want === null ? (b.length === 1 && b[0] !== 'LLM endpoint')"
                " : (b.length === 1 && b[0] === want);"
                " return hit && (!top || (c && c.scrollTop === 0)); }")
        try:
            page.wait_for_function(cond, arg=[active, top], timeout=10000)
        except PWTimeout:
            pass

    settle("LLM endpoint", top=True)

    def shot(name):
        if SHOTS is not None and screenshot:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))

    def expect_top(tag):
        out = page.evaluate(RAIL_JS)
        if out["scrollTop"] != 0:   # CI shows only check names (cut at the first colon): say what scrolled
            d = page.evaluate("() => { const c = document.querySelector('.content'); return {sc: window.__sc.slice(-4).join(' / '), ch: c.clientHeight, sh: c.scrollHeight, ae: document.activeElement ? document.activeElement.tagName + '.' + String(document.activeElement.className).split(' ')[0] : '-'} }")
            print(f"FAIL DIAG {label} {tag} st{out['scrollTop']} ch{d['ch']} sh{d['sh']} ae {d['ae']} sc {d['sc']}".replace(":", ";")[:200], flush=True)
        check(f"[{label}] {tag}: rail shows LLM endpoint as the only active/current section",
              out["active"] == ["LLM endpoint"] and out["current"] == ["LLM endpoint"],
              out)
        check(f"[{label}] {tag}: first section heading is visible at the top",
              out["scrollTop"] == 0 and out["firstHeadingVisible"], out)
        return out

    expect_top("initial")
    shot("rail-top-initial")

    # Scroll deep into the page: the rail must leave the first section.
    page.evaluate("() => { document.querySelector('.content').scrollTop = 1500; }")
    settle(None)
    down = page.evaluate(RAIL_JS)
    check(f"[{label}] scrolled down: rail moves off LLM endpoint with one active/current",
          len(down["active"]) == 1 and len(down["current"]) == 1
          and down["active"] != ["LLM endpoint"], down)
    shot("rail-top-down")

    # Return to top: the rail must come back to the first section.
    page.evaluate("() => { document.querySelector('.content').scrollTop = 0; }")
    settle("LLM endpoint", top=True)
    expect_top("scrolled back to top")
    shot("rail-top-back")

    # Rail click still activates the clicked section, then top restores first.
    page.locator(".settings-nav button:text-is('Appearance')").click()
    settle("Appearance")
    # The click marks Appearance at once; let the IntersectionObserver see the
    # jump (it reports changes between rendered frames) before scrolling back,
    # or a jump-and-return inside one frame looks like no change at all.
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame("
                  "() => requestAnimationFrame(() => requestAnimationFrame(r)))))")
    clicked = page.evaluate(RAIL_JS)
    check(f"[{label}] Appearance click still activates its rail button",
          clicked["active"] == ["Appearance"] and clicked["current"] == ["Appearance"],
          clicked)
    page.evaluate("() => { document.querySelector('.content').scrollTop = 0; }")
    settle("LLM endpoint", top=True)
    expect_top("top after Appearance jump")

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
            run_combo(browser, env, 375, 812, dark, screenshot=True)
            run_combo(browser, env, 1280, 800, dark, screenshot=True)
        run_combo(browser, env, 320, 568, False, screenshot=False)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
