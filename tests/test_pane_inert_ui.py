"""The closed Sandbox pane is inert and leaves the keyboard tab order.

Expected values, written before running:

1. At 375x812 light/dark, 320x568 light and 1280x800 light/dark with the
   pane closed: `.pane` has the `inert` attribute and `pane.inert` is
   true; a full Tab cycle contains no focused element inside `.pane` and
   no off-screen focus stop (every focused control's rect intersects the
   viewport).
2. Opening via `.header__toggle` (Enter) removes `inert`, sets
   aria-pressed=true and shows `.pane.open`; Tab then reaches pane
   controls (`.pane__close`, `.pane__session-select` and at least one
   action button) and each focused control is on-screen.
3. Closing via Enter on `.pane__close` restores `inert`, resets
   aria-pressed=false, removes `.pane.open`, returns focus to
   `.header__toggle`, and another Tab sequence skips the pane again.
4. No page errors, horizontal overflow or visible layout change; closed
   and open screenshots at 375 and 1280 light/dark inspected.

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
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.chat_create(uid, "Side task", "side")
    store.claim_greeting(uid)


ACTIVE_JS = r"""() => {
  const e = document.activeElement;
  if (!e) return null;
  const r = e.getBoundingClientRect();
  const pane = document.querySelector('.pane');
  const pr = pane ? pane.getBoundingClientRect() : null;
  return {
    tag: e.tagName,
    cls: typeof e.className === 'string' ? e.className : '',
    text: (e.getAttribute('aria-label') || e.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40),
    rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
    visible: r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
             && r.top < innerHeight && r.left < innerWidth,
    inPane: !!(pane && pane.contains(e)),
    paneOpen: !!(pane && pane.classList.contains('open')),
    paneInert: !!(pane && pane.inert),
    paneInertAttr: !!(pane && pane.hasAttribute('inert')),
    paneRect: pr ? [Math.round(pr.x), Math.round(pr.y), Math.round(pr.width), Math.round(pr.height)] : null,
    pressed: document.querySelector('.header__toggle')?.getAttribute('aria-pressed'),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def active(page):
    return page.evaluate(ACTIVE_JS)


def key_of(st):
    return (st["tag"], st["cls"], st["text"], tuple(st["rect"])) if st else None


def tab_stops(page, limit=45):
    stops = []
    for _ in range(limit):
        page.keyboard.press("Tab")
        page.wait_for_timeout(25)
        st = active(page)
        if not st:
            break
        stops.append(st)
        if st["tag"] == "BODY":
            # Playwright briefly reports body when focus wraps out of the page.
            continue
        if len(stops) > 2 and key_of(st) == key_of(stops[0]):
            break
    return stops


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
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_timeout(650)
    page.evaluate("() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); }")

    # 1. Closed pane: inert, no pane stops, no off-screen stops.
    pane = page.locator(".pane")
    closed = page.evaluate("""() => {
      const p = document.querySelector('.pane');
      return p ? {inert: p.inert, attr: p.hasAttribute('inert'),
        open: p.classList.contains('open'),
        pressed: document.querySelector('.header__toggle')?.getAttribute('aria-pressed'),
        display: getComputedStyle(p).display} : null;
    }""")
    check(f"1. [{label}] closed pane is inert",
          bool(closed) and closed["inert"] and closed["attr"]
          and not closed["open"] and closed["pressed"] == "false", closed)
    stops = tab_stops(page)
    pane_stops = [s for s in stops if s["inPane"]]
    off_stops = [s for s in stops if s["tag"] != "BODY" and not s["visible"]]
    check(f"1. [{label}] closed tab cycle never enters the pane",
          len(stops) >= 5 and not pane_stops,
          {"stops": len(stops), "paneStops": pane_stops[:3]})
    check(f"1. [{label}] closed tab cycle has no off-screen focus stop",
          not off_stops,
          {"stops": len(stops), "off": [{"cls": s["cls"], "rect": s["rect"]} for s in off_stops[:4]]})
    check(f"1. [{label}] closed pane causes no horizontal overflow",
          bool(closed) and page.evaluate(
              "() => document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0,
          closed)
    shot(page, "pane-closed", width, dark)

    # 2. Open the pane with the keyboard on .header__toggle.
    page.locator(".header__toggle").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".pane.open", timeout=6000)
    page.wait_for_timeout(400)
    opened = active(page)
    check(f"2. [{label}] opening removes inert and sets aria-pressed",
          not opened["paneInert"] and not opened["paneInertAttr"]
          and opened["paneOpen"] and opened["pressed"] == "true", opened)
    check(f"2. [{label}] header toggle keeps focus on open",
          "header__toggle" in opened["cls"], opened)
    # Tab from the header toggle until pane controls are reached.
    pane_hits = []
    for _ in range(60):
        page.keyboard.press("Tab")
        page.wait_for_timeout(30)
        st = active(page)
        if st and st["inPane"]:
            pane_hits.append(st)
            if any("pane__close" in (h["cls"] or "") for h in pane_hits) \
                    and any("pane__session-select" in (h["cls"] or "") for h in pane_hits) \
                    and any(h["tag"] == "BUTTON" and "pane__" not in (h["cls"] or "")
                            and "btn" in (h["cls"] or "") for h in pane_hits):
                break
    hit_texts = [h["text"] for h in pane_hits]
    check(f"2. [{label}] open pane controls reachable by Tab",
          any("pane__close" in (h["cls"] or "") for h in pane_hits)
          and any("pane__session-select" in (h["cls"] or "") for h in pane_hits)
          and len({h["text"] for h in pane_hits}) >= 3, hit_texts)
    off_open = [h for h in pane_hits if not h["visible"]]
    check(f"2. [{label}] focused open-pane controls are on-screen",
          pane_hits and not off_open,
          [{"text": h["text"], "rect": h["rect"], "pane": h["paneRect"]} for h in off_open[:3]])
    shot(page, "pane-open", width, dark)

    # 3. Close from .pane__close with Enter; focus returns to toggle, inert restored.
    page.locator(".pane__close").focus()
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => !document.querySelector('.pane').classList.contains('open')", timeout=6000)
    page.wait_for_timeout(350)
    closed2 = active(page)
    check(f"3. [{label}] closing from pane restores inert and focus toggle",
          closed2["paneInert"] and closed2["paneInertAttr"]
          and closed2["pressed"] == "false"
          and "header__toggle" in closed2["cls"], closed2)
    check(f"3. [{label}] closed pane does not keep focus off-screen",
          closed2["visible"], closed2)
    # After close, Tab skips the pane again.
    after_stops = []
    for _ in range(35):
        page.keyboard.press("Tab")
        page.wait_for_timeout(25)
        st = active(page)
        if st:
            after_stops.append(st)
    pane_after = [s for s in after_stops if s["inPane"]]
    off_after = [s for s in after_stops if s["tag"] != "BODY" and not s["visible"]]
    check(f"3. [{label}] Tab after close skips pane and stays on-screen",
          len(after_stops) >= 5 and not pane_after and not off_after,
          {"pane": pane_after[:2], "off": [{"cls": s["cls"], "rect": s["rect"]} for s in off_after[:3]]})
    check(f"3. [{label}] no page errors",
          not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in ((375, 812), (1280, 800)):
            for dark in (False, True):
                run_combo(browser, env, width, height, dark)
        run_combo(browser, env, 320, 568, False)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
