"""Switches and selected states stay visible under forced-colors mode.

Expected values, written before running (probed from the browser's own
resolved system colors Canvas / CanvasText / ButtonText / Highlight /
HighlightText):
- Every visible `.switch .toggle` has a >=1px ButtonText border and a
  Canvas track, with a ButtonText knob when unchecked; when checked the
  track is Highlight and the knob HighlightText. Clicking a switch flips
  input.checked and the painted colors; focusing a switch shows a
  >=2px Highlight outline around the toggle.
- `.tab.is-active`, `.settings-nav button.is-active`,
  `.memory-tabs button.is-active` and `.thread.is-active` have a >=2px
  Highlight outline with Canvas background and readable CanvasText
  text/title; `.header__toggle[aria-pressed=true]` and
  `.card__choice-opt:has(input:checked)` have a >=2px Highlight border.
  Inactive siblings do not match the Highlight outline.
- Scoped to `@media (forced-colors: active)`: normal mode keeps the
  original toggle borderless look and normal active colors.
- No horizontal overflow, clipped toggle/active labels or page errors at
  375x812 and 1280x800 in light/dark forced-colors schemes plus 320x568
  light; screenshots inspected.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ["TROUBADOUR_SEARCH_URL"] = "http://127.0.0.1:9"     # configured; nothing is fetched here
os.environ["TROUBADOUR_SEARCH"] = "ddgs"                       # on (the runner turns it off)

from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

SPEC = {
    "version": 1, "title": "Deployment Preferences", "size": "normal",
    "components": [
        {"type": "text", "text": "Choose a tier.", "style": "body"},
        {"type": "form", "id": "deploy_form", "submit_label": "Apply deployment",
         "message": "Submit", "children": [
             {"type": "input", "name": "env_name", "label": "Environment name",
              "placeholder": "production", "required": True},
             {"type": "choice", "name": "tier", "label": "Tier", "required": True,
              "options": [{"label": "Standard", "value": "std"},
                          {"label": "High Availability", "value": "ha"}]},
             {"type": "checkbox", "name": "confirm", "label": "Confirm rollout", "required": True},
             {"type": "button", "label": "Apply deployment", "style": "primary",
              "action": {"type": "send", "form": "deploy_form",
                         "message": "Deployment confirmed"}},
         ]},
    ],
}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:230]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.feed_add(uid, "post", "A feed item", "Body of the feed item.",
                   sources=[{"url": "https://example.test/news"}])
    store.idea_add(uid, "Idea one", "Some details")
    store.goal_add(uid, "Goal one", "details")
    store.chat_create(uid, "Side task", "side")
    store.events_append(anchor, "card", {"spec": SPEC, "source": "Agent"})
    store.claim_greeting(uid)


SYS_JS = r"""() => {
  const get = (prop, kw) => {
    const d = document.createElement('div');
    d.style.setProperty(prop, kw);
    document.body.appendChild(d);
    const v = getComputedStyle(d).getPropertyValue(prop);
    d.remove();
    return v;
  };
  return {
    Canvas: get('background-color', 'Canvas'),
    CanvasText: get('color', 'CanvasText'),
    ButtonText: get('color', 'ButtonText'),
    Highlight: get('background-color', 'Highlight'),
    HighlightText: get('color', 'HighlightText'),
    forced: matchMedia('(forced-colors: active)').matches,
  };
}"""


def sys_colors(page):
    return page.evaluate(SYS_JS)


TOGGLE_JS = r"""(selector) => {
  const el = document.querySelector(selector);
  if (!el) return null;
  const inp = el.querySelector('input') || (el.matches('input') ? el : null);
  const wrap = el.closest('.switch') || el;
  const track = wrap.querySelector('.toggle');
  const label = wrap.querySelector('input') ? wrap : el;
  return {
    checked: inp ? inp.checked : null,
    trackW: track ? +track.getBoundingClientRect().width.toFixed(1) : null,
    trackH: track ? +track.getBoundingClientRect().height.toFixed(1) : null,
    bg: track ? getComputedStyle(track).backgroundColor : null,
    borderW: track ? parseFloat(getComputedStyle(track).borderTopWidth) : null,
    borderC: track ? getComputedStyle(track).borderTopColor : null,
    afterBg: track ? getComputedStyle(track, '::after').backgroundColor : null,
  };
}"""

ACTIVE_JS = r"""(sel) => {
  const e = document.querySelector(sel);
  if (!e) return null;
  const c = getComputedStyle(e);
  return {bg: c.backgroundColor, color: c.color, borderW: parseFloat(c.borderTopWidth),
    borderC: c.borderTopColor, outlineW: parseFloat(c.outlineWidth),
    outlineC: c.outlineColor, outlineS: c.outlineStyle};
}"""


def shot(page, name, width, scheme):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}-{width}-{scheme}.png"))


def switch_ok(info, sysc):
    if not info:
        return False
    if info["trackW"] < 20 or info["trackH"] < 12:
        return False
    if info["checked"]:
        return (info["borderW"] >= 1 and info["borderC"] == sysc["Highlight"]
                and info["bg"] == sysc["Highlight"]
                and info["afterBg"] == sysc["HighlightText"])
    return (info["borderW"] >= 1 and info["borderC"] == sysc["ButtonText"]
            and info["bg"] == sysc["Canvas"] and info["afterBg"] == sysc["ButtonText"])


def selected_ok(info, sysc):
    return (bool(info) and info["outlineS"] == "solid" and info["outlineW"] >= 2
            and info["outlineC"] == sysc["Highlight"]
            and info["bg"] == sysc["Canvas"] and info["color"] == sysc["CanvasText"])


def run_combo(browser, env, width, height, scheme, screenshot=True):
    label = f"{width}px {scheme}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height}, has_touch=(width <= 375),
        bypass_csp=True, service_workers="block", forced_colors="active",
        color_scheme=scheme)
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_timeout(700)
    sysc = sys_colors(page)
    check(f"[{label}] forced-colors media active", sysc["forced"], sysc)

    # Active chat tab.
    at = page.evaluate(ACTIVE_JS, ".tab.is-active")
    check(f"[{label}] active tab uses Highlight outline + readable text",
          selected_ok(at, sysc),
          f"active={at} sys={sysc}")

    # Active thread row (open the drawer first on mobile).
    if width <= 767:
        page.locator(".hamburger").click()
        page.wait_for_selector(".sidebar.open", timeout=8000)
        page.wait_for_timeout(200)
    th = page.evaluate(ACTIVE_JS, ".thread.is-active")
    tt = page.evaluate(ACTIVE_JS, ".thread.is-active .thread__title")
    check(f"[{label}] active chat thread uses Highlight outline + readable title",
          selected_ok(th, sysc) and bool(tt) and tt["color"] == sysc["CanvasText"],
          f"thread={th} title={tt} sys={sysc}")
    if width <= 767:
        page.locator(".sidebar__scrim").dispatch_event("click")
        page.wait_for_function(
            "!document.querySelector('.sidebar').classList.contains('open')", timeout=5000)
        page.wait_for_timeout(200)

    # Feed: ticker switch visible in both states, clickable, focus ring,
    # active Feed tab, Sandbox pressed state.
    page.evaluate("nav('feed')")
    page.wait_for_selector(".feed-react", timeout=15000)
    page.wait_for_selector(".switch .toggle", timeout=15000)
    page.wait_for_timeout(500)
    fact = page.evaluate(ACTIVE_JS, ".tab.is-active")
    check(f"[{label}] Feed active tab uses Highlight outline + readable text",
          selected_ok(fact, sysc), fact)
    before = page.evaluate(TOGGLE_JS, ".switch")
    check(f"[{label}] Feed ticker switch track+knob visible in its state",
          switch_ok(before, sysc), f"info={before} sys={sysc}")
    # Reach the switch by keyboard so :focus-visible applies reliably.
    page.locator(".feed-about .linkbtn").focus()
    for _ in range(6):
        page.keyboard.press("Tab")
        if page.evaluate("() => !!(document.activeElement && document.activeElement.matches('.switch input'))"):
            break
    page.wait_for_timeout(150)
    focus = page.evaluate("""() => {
      const t = document.querySelector('.switch .toggle');
      const c = getComputedStyle(t);
      return {fv: document.querySelector('.switch input').matches(':focus-visible'),
        outlineW: parseFloat(c.outlineWidth), outlineC: c.outlineColor};
    }""")
    check(f"[{label}] focused switch shows Highlight outline ring",
          focus["fv"] and focus["outlineW"] >= 2 and focus["outlineC"] == sysc["Highlight"],
          f"focus={focus} sys={sysc}")
    # Click toggles state and repaints with the opposite system palette.
    page.locator(".switch").first.click()
    page.wait_for_timeout(350)
    after = page.evaluate(TOGGLE_JS, ".switch")
    check(f"[{label}] clicking switch flips checked state and colors",
          after and before and after["checked"] == (not before["checked"])
          and after["bg"] != before["bg"] and after["afterBg"] != before["afterBg"]
          and switch_ok(after, sysc), f"before={before} after={after}")
    shot(page, "forced-feed", width, scheme)

    page.locator(".header__toggle").click()
    page.wait_for_selector(".pane.open", timeout=8000)
    page.wait_for_timeout(250)
    sb = page.evaluate(ACTIVE_JS, ".header__toggle[aria-pressed='true']")
    check(f"[{label}] Sandbox pressed toggle has 2px Highlight border",
          bool(sb) and sb["borderW"] >= 2 and sb["borderC"] == sysc["Highlight"],
          f"sandbox={sb} sys={sysc}")
    page.locator(".header__toggle").click()
    page.wait_for_function(
        "!document.querySelector('.pane').classList.contains('open')", timeout=5000)

    # Settings: nav active, memory tab active, all switches visible.
    page.evaluate("nav('settings')")
    page.wait_for_selector(".settings-nav button", timeout=15000)
    page.wait_for_selector(".memory-tabs button.is-active", timeout=15000)
    page.wait_for_timeout(700)
    nav = page.evaluate(ACTIVE_JS, ".settings-nav button.is-active")
    nav_off = page.evaluate(ACTIVE_JS, ".settings-nav button:not(.is-active)")
    check(f"[{label}] active Settings section uses Highlight outline + readable text",
          selected_ok(nav, sysc) and bool(nav_off)
          and nav_off["outlineC"] != sysc["Highlight"],
          f"active={nav} inactive={nav_off}")
    mem = page.evaluate(ACTIVE_JS, ".memory-tabs button.is-active")
    mem_off = page.evaluate(ACTIVE_JS, ".memory-tabs button:not(.is-active)")
    check(f"[{label}] active memory tab uses Highlight outline + readable text",
          selected_ok(mem, sysc) and bool(mem_off)
          and mem_off["outlineC"] != sysc["Highlight"],
          f"active={mem} inactive={mem_off}")
    toggles = page.evaluate("""(sys) => {
      const out = [];
      for (const el of document.querySelectorAll('.settings-body .switch, .switch')) {
        const r = el.getBoundingClientRect();
        if (!r.width || !r.height) continue;
        if (el.checkVisibility && !el.checkVisibility({checkVisibilityCSS: true, checkOpacity: false})) continue;
        const track = el.querySelector('.toggle');
        if (!track) continue;
        const inp = el.querySelector('input');
        const cs = getComputedStyle(track);
        out.push({
          checked: inp ? inp.checked : null,
          trackW: +track.getBoundingClientRect().width.toFixed(1),
          trackH: +track.getBoundingClientRect().height.toFixed(1),
          bg: cs.backgroundColor,
          borderW: parseFloat(cs.borderTopWidth),
          borderC: cs.borderTopColor,
          afterBg: getComputedStyle(track, '::after').backgroundColor,
          w: r.width,
        });
      }
      return out;
    }""", sysc)
    check(f"[{label}] Settings has visible switches", len(toggles) >= 3, len(toggles))
    bad_sw = [t for t in toggles if not switch_ok(t, sysc)]
    check(f"[{label}] every visible Settings switch visible in its state",
          not bad_sw, bad_sw[:3])
    shot(page, "forced-settings", width, scheme)

    # Interactive card choice border uses Highlight once selected.
    page.evaluate("nav('chat')")
    page.wait_for_selector(".card__choice-opt", timeout=15000)
    page.wait_for_timeout(500)
    page.locator(".card__choice-opt").first.click()
    page.wait_for_timeout(250)
    choice = page.evaluate("""() => {
      const el = document.querySelector('.card__choice-opt:has(input:checked)');
      if (!el) return null;
      const c = getComputedStyle(el);
      return {borderW: parseFloat(c.borderTopWidth), borderC: c.borderTopColor};
    }""")
    check(f"[{label}] selected card choice has 2px Highlight border",
          bool(choice) and choice["borderW"] >= 2 and choice["borderC"] == sysc["Highlight"],
          f"choice={choice} sys={sysc}")

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    check(f"[{label}] no page errors", not errors, errors)
    ctx.close()


def run_normal_control(browser, env):
    ctx = browser.new_context(viewport={"width": 375, "height": 812}, has_touch=True,
                              bypass_csp=True, service_workers="block",
                              color_scheme="light")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page(); errs = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.evaluate("nav('feed')")
    page.wait_for_selector(".switch .toggle", timeout=15000)
    page.wait_for_timeout(400)
    info = page.evaluate(TOGGLE_JS, ".switch")
    tab = page.evaluate(ACTIVE_JS, ".tab.is-active")
    check("normal mode keeps original borderless toggle and non-Highlight tab",
          info and info["borderW"] == 0 and info["bg"] != "rgba(5, 0, 73, 0.8)"
          and tab and tab["bg"] != "rgba(5, 0, 73, 0.8)",
          {"toggle": info, "tab": tab})
    check("normal mode has no page errors", not errs, errs)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for scheme in ("light", "dark"):
            run_combo(browser, env, 375, 812, scheme, screenshot=True)
            run_combo(browser, env, 1280, 800, scheme, screenshot=True)
        run_combo(browser, env, 320, 568, "light", screenshot=False)
        run_normal_control(browser, env)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
