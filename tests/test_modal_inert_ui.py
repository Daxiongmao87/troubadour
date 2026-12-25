"""Modal dialogs make the app background inert and keep focus in the dialog.

Expected values, written before running:

1. While a modal is open (New goal modal form, Keyboard shortcuts dialog,
   Rename chat prompt, and the updates dialog), `#app` has `inert` and
   `#app.inert === true`; a forced `.header__toggle.focus()` leaves focus
   inside the dialog; the dialog has role=dialog, aria-modal=true and an
   accessible name; toasts outside `#app` stay live and visible.
2. Closing via Escape, Cancel, outside click or the updates dialog button
   clears `inert` from `#app` and restores focus to the connected opener
   (or keeps it in the remaining dialog when a stacked modal closes first);
   closing the outer of two stacked overlays leaves `#app` inert while the
   inner one remains.
3. No page errors, horizontal overflow or clipped dialog controls; open and
   closed screenshots captured at 375x812 and 1280x800 light/dark (and
   320x568 light).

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
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:240]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.chat_create(uid, "Side task", "side")
    store.idea_add(uid, "Idea one", "Some details")
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


APP_STATE = r"""() => {
  const app = document.getElementById('app');
  const overlays = [...document.querySelectorAll('.overlay')];
  const card = overlays.length ? overlays[overlays.length - 1].querySelector('.modal__card') : null;
  const by = card && card.getAttribute('aria-labelledby');
  const nameEl = by ? document.getElementById(by) : null;
  const active = document.activeElement;
  const toasts = document.getElementById('toasts');
  const toast = toasts && toasts.querySelector('.toast');
  return {
    appInert: !!(app && app.inert),
    appInertAttr: !!(app && app.hasAttribute('inert')),
    overlays: overlays.length,
    cardRole: card ? card.getAttribute('role') : null,
    cardModal: card ? card.getAttribute('aria-modal') : null,
    cardName: card ? (card.getAttribute('aria-label') || (nameEl && nameEl.textContent) || '').trim() : null,
    activeTag: active ? active.tagName : null,
    activeInCard: !!(card && active && card.contains(active)),
    activeInApp: !!(app && active && app.contains(active)),
    toastsInert: !!(toasts && toasts.inert),
    toastPresent: !!toast,
    toastRect: toast ? (() => { const r = toast.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; })() : null,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""

FOCUS_BG = r"""() => {
  const bg = document.querySelector('.header__toggle') || document.querySelector('.tab');
  if (!bg) return {found: false};
  bg.focus();
  const card = document.querySelector('.overlay .modal__card');
  return {found: true, activeIsBg: document.activeElement === bg,
          activeInCard: !!(card && card.contains(document.activeElement))};
}"""


def wait_modal(page, timeout=8000):
    page.wait_for_selector(".modal__card", timeout=timeout)
    page.wait_for_timeout(180)


def wait_no_modal(page, timeout=5000):
    page.wait_for_function("() => !document.querySelector('.overlay')", timeout=timeout)
    page.wait_for_timeout(120)


def opener_is(page):
    return page.evaluate("""() => {
      const a = document.activeElement;
      if (!a || a === document.body) return {tag: 'BODY', text: '', opener: false};
      return {tag: a.tagName, text: (a.getAttribute('aria-label') || a.textContent || '').trim().slice(0, 40),
              opener: window.__tbOpener ? a === window.__tbOpener : null};
    }""")


def ensure_focus_in_card(page):
    inside = page.evaluate(
        "() => !!(document.querySelector('.modal__card')"
        " && document.querySelector('.modal__card').contains(document.activeElement))")
    if not inside:
        page.locator(".modal__card input, .modal__card button").first.focus()


def open_goal_add(page):
    page.evaluate("nav('goals')")
    page.wait_for_selector(".page-head", timeout=15000)
    add = page.get_by_role("button", name="Add", exact=True).first
    add.focus()
    page.evaluate("() => { window.__tbOpener = document.activeElement; }")
    page.keyboard.press("Enter")
    wait_modal(page)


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

    # 1. New goal modal form: inert app, forced background focus blocked,
    # toasts stay live, Escape closes and returns focus.
    open_goal_add(page)
    st = page.evaluate(APP_STATE)
    check(f"1. [{label}] New goal opens inert app with labelled dialog",
          st["appInert"] and st["appInertAttr"] and st["overlays"] == 1
          and st["cardRole"] == "dialog" and st["cardModal"] == "true"
          and bool(st["cardName"]) and st["activeInCard"], st)
    fg = page.evaluate(FOCUS_BG)
    check(f"1. [{label}] forced background focus stays out of #app",
          fg.get("found") and not fg["activeIsBg"] and fg["activeInCard"], fg)
    ensure_focus_in_card(page)
    shot(page, "modal-open", width, dark)
    page.evaluate("() => toast('Background toast check')")
    page.wait_for_timeout(100)
    tm = page.evaluate(APP_STATE)
    check(f"1. [{label}] toast outside #app stays live while modal is open",
          tm["toastPresent"] and not tm["toastsInert"] and tm["toastRect"]
          and tm["toastRect"][0] > 0 and tm["toastRect"][1] > 0 and tm["appInert"], tm)
    page.evaluate("() => document.querySelectorAll('.toast').forEach((t) => t.remove())")
    page.keyboard.press("Escape")
    wait_no_modal(page)
    st = page.evaluate(APP_STATE)
    op = opener_is(page)
    check(f"1. [{label}] Escape clears inert and restores the opener",
          not st["appInert"] and not st["appInertAttr"] and st["overlays"] == 0
          and op["opener"] is True, {"state": st, "opener": op})
    check(f"1. [{label}] no overflow or page errors after close",
          st["overflow"] <= 0 and not errors, {"overflow": st["overflow"], "errors": errors})
    shot(page, "modal-closed", width, dark)

    # 2. Cancel and outside-click close paths clear inert too.
    open_goal_add(page)
    page.locator(".modal__card .btn--ghost").click()
    wait_no_modal(page)
    st = page.evaluate(APP_STATE)
    check(f"2. [{label}] Cancel clears inert and returns focus to opener",
          not st["appInert"] and st["overlays"] == 0
          and opener_is(page)["opener"] is True, st)
    open_goal_add(page)
    page.mouse.click(3, 3)
    wait_no_modal(page)
    st = page.evaluate(APP_STATE)
    check(f"2. [{label}] outside click clears inert and restores focus",
          not st["appInert"] and st["overlays"] == 0
          and opener_is(page)["opener"] is True, st)

    # 3. Stacked overlays: inert stays until the last modal closes.
    open_goal_add(page)
    page.evaluate("() => promptModal('Stacked check', 'value', () => {})")
    page.wait_for_function("() => document.querySelectorAll('.overlay').length === 2", timeout=5000)
    page.wait_for_timeout(150)
    st = page.evaluate(APP_STATE)
    check(f"3. [{label}] stacked prompt keeps app inert and focus in top dialog",
          st["appInert"] and st["overlays"] == 2 and st["activeInCard"], st)
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelectorAll('.overlay').length === 1", timeout=5000)
    page.wait_for_timeout(180)
    st = page.evaluate(APP_STATE)
    check(f"3. [{label}] closing the top overlay keeps the app inert",
          st["appInert"] and st["overlays"] == 1 and st["activeInCard"], st)
    page.keyboard.press("Escape")
    wait_no_modal(page)
    st = page.evaluate(APP_STATE)
    check(f"3. [{label}] closing the last overlay clears inert",
          not st["appInert"] and st["overlays"] == 0, st)

    # 4. Keyboard shortcuts modal (mountModal custom dialog) via real UI.
    page.evaluate("nav('chat')")
    page.wait_for_selector(".chatbar__help", timeout=15000)
    help = page.locator(".chatbar__help")
    help.focus()
    page.evaluate("() => { window.__tbOpener = document.activeElement; }")
    page.keyboard.press("Enter")
    wait_modal(page)
    st = page.evaluate(APP_STATE)
    fg = page.evaluate(FOCUS_BG)
    check(f"4. [{label}] Keyboard shortcuts dialog inerts app and traps focus",
          st["appInert"] and st["cardRole"] == "dialog" and st["cardModal"] == "true"
          and st["cardName"] == "Keyboard shortcuts" and st["activeInCard"]
          and fg.get("found") and not fg["activeIsBg"], {"state": st, "bg": fg})
    ensure_focus_in_card(page)
    page.locator(".modal__card .btn--ghost").click()
    wait_no_modal(page)
    st = page.evaluate(APP_STATE)
    check(f"4. [{label}] Closing shortcuts clears inert and restores help focus",
          not st["appInert"] and st["overlays"] == 0
          and opener_is(page)["opener"] is True, st)

    # 5. Rename chat prompt via the sidebar (real promptModal opener).
    if width <= 375:
        page.locator(".hamburger").click()
        page.wait_for_function(
            "() => document.querySelector('.sidebar').getBoundingClientRect().left >= 0",
            timeout=3000)
        page.wait_for_timeout(150)
    rename = page.locator(".thread", has_text="Side task").first.locator("[aria-label='Rename chat']")
    rename.focus()
    page.evaluate("() => { window.__tbOpener = document.activeElement; }")
    page.keyboard.press("Enter")
    wait_modal(page)
    st = page.evaluate(APP_STATE)
    fg = page.evaluate(FOCUS_BG)
    check(f"5. [{label}] Rename chat prompt inerts app and holds focus",
          st["appInert"] and st["cardRole"] == "dialog" and st["cardModal"] == "true"
          and bool(st["cardName"]) and st["activeInCard"]
          and fg.get("found") and not fg["activeIsBg"], {"state": st, "bg": fg})
    ensure_focus_in_card(page)
    page.keyboard.press("Escape")
    wait_no_modal(page)
    st = page.evaluate(APP_STATE)
    check(f"5. [{label}] Closing prompt clears inert and restores rename focus",
          not st["appInert"] and st["overlays"] == 0
          and opener_is(page)["opener"] is True, st)
    if width <= 375:
        page.keyboard.press("Escape")
        page.wait_for_function(
            "() => document.querySelector('.sidebar').getBoundingClientRect().right <= 1",
            timeout=3000)
        page.wait_for_timeout(120)

    # 6. Updates dialog (updates.js modal implementation) also inerts app.
    page.evaluate("() => { window.__updOpener = document.activeElement; }")
    page.evaluate("""() => {
      const body = [el('p', 'update-modal__copy', 'A test update is ready.')];
      const actions = [{cls: 'btn btn--primary', label: 'Later', onClick: (close) => close()}];
      _openUpdateModal('Update available', body, actions);
    }""")
    page.wait_for_selector(".update-modal-overlay .modal__card", timeout=5000)
    page.wait_for_timeout(180)
    st = page.evaluate(APP_STATE)
    fg = page.evaluate(FOCUS_BG)
    check(f"6. [{label}] Update dialog inerts app and traps focus",
          st["appInert"] and st["cardRole"] == "dialog" and st["cardModal"] == "true"
          and st["cardName"] == "Update available" and st["activeInCard"]
          and fg.get("found") and not fg["activeIsBg"], {"state": st, "bg": fg})
    ensure_focus_in_card(page)
    page.locator(".update-modal-overlay .btn--primary").click()
    page.wait_for_function("() => !document.querySelector('.update-modal-overlay')", timeout=5000)
    page.wait_for_timeout(150)
    st = page.evaluate(APP_STATE)
    rest = page.evaluate(
        "() => ({restored: document.activeElement === window.__updOpener,"
        " active: document.activeElement && document.activeElement.tagName})")
    check(f"6. [{label}] Closing update dialog clears inert and restores focus",
          not st["appInert"] and st["overlays"] == 0 and rest["restored"], {"state": st, "focus": rest})
    check(f"6. [{label}] no page errors at end", not errors, errors)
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
