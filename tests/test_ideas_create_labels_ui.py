"""WCAG 3.3.2 / 4.1.2: the Ideas create-row inputs have explicit names.

Expected values, written before running:

1. The Ideas create row exposes two textboxes whose accessible names are
   "Idea title" and "Idea details (optional)", supplied by an explicit label
   or aria-label rather than only the placeholder text.
2. The visible placeholders stay "New idea…" and "details (optional)" and the
   layout is unchanged.
3. The accessible names stay the same after typing, and Add / Enter still
   create the idea with the typed title and body and clear the row.
4. Every check runs at 375x812 and 1280x800 in light and dark.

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
TITLE_NAME = "Idea title"
DETAILS_NAME = "Idea details (optional)"


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})


def wait_card(page, title, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        if page.locator(".card").filter(has_text=title).count():
            return True
        page.wait_for_timeout(100)
    return False


def run_combo(browser, env, width, dark):
    label = f"{width}px {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": 812 if width == 375 else 800},
        bypass_csp=True, service_workers="block", has_touch=(width == 375),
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
    page.evaluate("nav('ideas')")
    page.wait_for_selector(".create-row", timeout=15000)

    row = page.locator(".create-row")
    snap = row.aria_snapshot()
    check(f"1. [{label}] title textbox has the explicit accessible name",
          f'textbox "{TITLE_NAME}"' in snap,
          snap.replace("\n", " | "))
    check(f"1. [{label}] details textbox has the explicit accessible name",
          f'textbox "{DETAILS_NAME}"' in snap,
          snap.replace("\n", " | "))
    check(f"1. [{label}] placeholder-only names are gone",
          'textbox "New idea…"' not in snap
          and 'textbox "details (optional)"' not in snap)
    check(f"1. [{label}] rows are labeled by explicit attributes",
          page.get_by_role("textbox", name=TITLE_NAME).count() == 1
          and page.get_by_role("textbox", name=DETAILS_NAME).count() == 1
          and row.locator("input").evaluate_all(
              "els => els.map(e => e.getAttribute('aria-label'))")
          == [TITLE_NAME, DETAILS_NAME])
    placeholders = row.locator("input").evaluate_all(
        "els => els.map(e => e.placeholder)")
    check(f"2. [{label}] visible placeholders are unchanged",
          placeholders == ["New idea…", "details (optional)"], placeholders)
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"ideas-create-{width}-{'dark' if dark else 'light'}.png"))

    title = f"Label check {width} {'dark' if dark else 'light'}"
    detail = f"details {width} {'dark' if dark else 'light'}"
    title_in = row.locator("input").nth(0)
    details_in = row.locator("input").nth(1)
    title_in.fill(title)
    details_in.fill(detail)
    typed_snap = row.aria_snapshot()
    check(f"2. [{label}] names persist after typing",
          f'textbox "{TITLE_NAME}"' in typed_snap
          and f'textbox "{DETAILS_NAME}"' in typed_snap,
          typed_snap.replace("\n", " | "))
    check(f"2. [{label}] typed values stay visible",
          title_in.input_value() == title and details_in.input_value() == detail)

    row.locator("button").click()
    check(f"2. [{label}] Add creates the idea with title and body",
          wait_card(page, title)
          and page.locator(".card").filter(has_text=title)
          .filter(has_text=detail).count() >= 1)
    cleared = row.locator("input").evaluate_all("els => els.map(e => e.value)")
    check(f"2. [{label}] Add clears both fields", cleared == ["", ""], cleared)

    enter_title = f"Enter idea {width} {'dark' if dark else 'light'}"
    row.locator("input").nth(0).fill(enter_title)
    row.locator("input").nth(0).press("Enter")
    check(f"2. [{label}] Enter still creates the idea",
          wait_card(page, enter_title))
    enter_vals = row.locator("input").evaluate_all("els => els.map(e => e.value)")
    check(f"2. [{label}] Enter clears both fields", enter_vals == ["", ""],
          enter_vals)

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"3. [{label}] no horizontal overflow", overflow <= 0,
          f"overflow={overflow}")
    check(f"4. [{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            for dark in (False, True):
                run_combo(browser, env, width, dark)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
