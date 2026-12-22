"""Modal form dialogs submit on Enter like native forms.

Expected values, written before running:

1. In New goal, pressing Enter with a blank title keeps the dialog open,
   shows the inline role=alert error "Enter a title for your goal." and
   keeps focus in Title; typing a title and pressing Enter saves and
   closes, and exactly one goal card with that title appears.
2. Pressing Enter while the select or checkbox is focused, while an IME
   composition is active, or after Escape/Cancel does not save; the
   Edit idea dialog also saves on Enter and updates its card.
3. During an in-flight save, extra Enter presses and a second Save click
   create exactly one goal (saving guard); a normal Save click and
   initial focus on Title still work.
4. No horizontal overflow, clipped modal controls or page errors at
   375x812 and 1280x800 light/dark plus 320x568 light.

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
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:240]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.idea_add(uid, "Idea one", "Some details")
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def open_goal_add(page):
    page.evaluate("nav('goals')")
    page.wait_for_selector(".page-head", timeout=15000)
    page.get_by_role("button", name="Add", exact=True).first.click()
    page.wait_for_selector(".modal__card", timeout=8000)
    page.wait_for_timeout(200)


def modal_visible(page):
    return page.locator(".modal__card").count() == 1


def enter_submit(page, timeout=2000):
    page.keyboard.press("Enter")
    try:
        page.wait_for_selector(".modal__card", state="detached", timeout=timeout)
        return True
    except Exception:
        if modal_visible(page):
            page.keyboard.press("Escape")
            page.wait_for_selector(".modal__card", state="detached", timeout=5000)
        return False


def run_combo(browser, env, width, height, dark):
    label = f"{width}px {'dark' if dark else 'light'}"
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

    saved_title = f"Enter goal {width} {'dark' if dark else 'light'}"

    # 1. New goal: initial focus, blank Enter validation, typed Enter save.
    open_goal_add(page)
    active0 = page.evaluate(
        "() => document.activeElement && document.activeElement.id")
    check(f"1. [{label}] modal opens with focus in Title",
          active0 == "modal-field-1" and modal_visible(page), active0)
    page.keyboard.press("Enter")
    page.wait_for_timeout(350)
    err = page.locator(".modal__card .field__error")
    err_text = (err.text_content() or "").strip()
    active1 = page.evaluate(
        "() => document.activeElement && document.activeElement.id")
    check(f"1. [{label}] blank Enter keeps modal, shows role=alert error, keeps focus",
          modal_visible(page) and err.get_attribute("role") == "alert"
          and err_text == "Enter a title for your goal."
          and active1 == "modal-field-1",
          {"open": modal_visible(page), "err": err_text, "active": active1})
    check(f"1. [{label}] errored modal controls fit (no clip/overflow)",
          page.locator(".modal__card").evaluate(
              "el => el.scrollWidth <= el.clientWidth + 1")
          and page.evaluate(
              "() => document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0)
    shot(page, "enter-modal-error", width, dark)
    page.locator(".modal__card input[type='text']").first.fill(saved_title)
    saved = enter_submit(page)
    page.wait_for_timeout(350)
    count_saved = page.locator(".g__title").filter(has_text=saved_title).count()
    check(f"1. [{label}] Enter with valid title saves and closes, one goal card",
          saved and count_saved == 1, f"saved={saved} count={count_saved}")
    if saved:
        shot(page, "enter-goals-saved", width, dark)
    else:
        page.evaluate("nav('goals')")
        page.wait_for_selector(".page-head", timeout=8000)

    # 2. Enter in select / checkbox / IME composition does not save.
    open_goal_add(page)
    page.locator(".modal__card input[type='text']").first.fill("Must not save")
    page.locator(".modal__card select").focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    check(f"2. [{label}] Enter on select does not submit", modal_visible(page))
    page.locator(".modal__card input[type='checkbox']").focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    check(f"2. [{label}] Enter on checkbox does not submit", modal_visible(page))
    page.locator(".modal__card input[type='text']").first.focus()
    page.evaluate("""() => {
      const i = document.querySelector('.modal__card input[type="text"]');
      i.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true,
        cancelable: true, isComposing: true }));
    }""")
    page.wait_for_timeout(250)
    check(f"2. [{label}] IME composing Enter does not submit", modal_visible(page))
    page.locator(".modal__card .btn--ghost").click()
    page.wait_for_selector(".modal__card", state="detached", timeout=5000)
    page.wait_for_timeout(250)
    check(f"2. [{label}] Cancel closes without saving",
          page.locator(".g__title").filter(has_text="Must not save").count() == 0)

    # Escape closes, Save click still saves.
    open_goal_add(page)
    page.locator(".modal__card input[type='text']").first.fill("Escaped goal")
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal__card", state="detached", timeout=5000)
    check(f"2. [{label}] Escape closes without saving",
          page.locator(".g__title").filter(has_text="Escaped goal").count() == 0)
    click_title = f"Click goal {width} {'dark' if dark else 'light'}"
    open_goal_add(page)
    page.locator(".modal__card input[type='text']").first.fill(click_title)
    page.locator(".modal__card .btn--primary").click()
    page.wait_for_selector(".modal__card", state="detached", timeout=8000)
    page.wait_for_timeout(350)
    check(f"2. [{label}] Save click still saves after Enter support",
          page.locator(".g__title").filter(has_text=click_title).count() == 1)

    # 3. Saving guard: delayed POST + rapid Enter/Enter/Save -> one goal.
    page.evaluate("""() => {
      const orig = window.fetch.bind(window);
      window.fetch = (...args) => {
        const o = args[1] || {};
        if (String(args[0]) === '/api/goals' && o.method === 'POST') {
          return new Promise(r => setTimeout(r, 250)).then(() => orig(...args));
        }
        return orig(...args);
      };
    }""")
    double_title = f"Guard goal {width} {'dark' if dark else 'light'}"
    open_goal_add(page)
    page.locator(".modal__card input[type='text']").first.fill(double_title)
    page.keyboard.press("Enter")
    page.wait_for_timeout(40)
    page.keyboard.press("Enter")
    save_btn = page.locator(".modal__card .btn--primary")
    save_btn.click()
    if modal_visible(page):
        save_btn.click()
    page.wait_for_selector(".modal__card", state="detached", timeout=8000)
    page.wait_for_timeout(500)
    count_guard = page.locator(".g__title").filter(has_text=double_title).count()
    check(f"3. [{label}] rapid Enter/Enter/Save creates exactly one goal",
          count_guard == 1, f"count={count_guard}")

    # 4. Another modalForm caller: Edit idea saves on Enter.
    page.evaluate("nav('ideas')")
    page.wait_for_selector(".card", timeout=15000)
    page.locator(".card button[data-action='edit']").first.click()
    page.wait_for_selector(".modal__card", timeout=8000)
    edit_title = f"Edited idea {width} {'dark' if dark else 'light'}"
    page.locator(".modal__card input[type='text']").first.fill(edit_title)
    edited = enter_submit(page)
    page.wait_for_timeout(350)
    check(f"4. [{label}] Edit idea saves on Enter",
          edited and page.locator(".card .card__title").filter(has_text=edit_title).count() == 1,
          f"saved={edited}")

    ov = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"4. [{label}] no horizontal overflow", ov <= 0, f"overflow={ov}")
    check(f"4. [{label}] no page errors", not errors, errors)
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
