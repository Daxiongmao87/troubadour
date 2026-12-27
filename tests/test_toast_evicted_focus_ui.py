"""Keyboard focus survives a focused toast being pushed off the stack (#278).

The toast stack keeps 3 toasts and drops the oldest when a fourth arrives.
If keyboard focus is on the dropped toast's action button, removing the
node would leave focus on <body> (WCAG 2.4.3). Expected values, written
before running:

1. Delete "Side task" from the sidebar with the keyboard, focus the toast's
   Undo button, raise three more toasts. The delete toast is gone, focus is
   not on BODY, and it lands on a visible control inside .sidebar (the
   neighbouring row title "Other task"). At 1280x800 and 375x812.
2. The evicted delete still runs: one DELETE is sent.
3. A generic action toast (no caller focus target, like the feed's
   "Open chat" toast) whose button is focused and then pushed out leaves
   focus on the visible composer textarea, not BODY.
4. No page errors.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import sys
import time

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
FOCUS_JS = """() => {
  const a = document.activeElement;
  if (!a || a === document.body) return {tag: 'BODY'};
  const r = a.getBoundingClientRect();
  return {tag: a.tagName, cls: a.className, text: (a.textContent || '').trim().slice(0, 40),
          inSidebar: !!a.closest('.sidebar'), inToasts: !!a.closest('#toasts'),
          visible: r.width > 0 && r.height > 0 && r.right > 0 && r.left < innerWidth
            && getComputedStyle(a).visibility !== 'hidden'};
}"""
TOASTS_JS = "() => [...document.querySelectorAll('#toasts .toast')].map(e => e.textContent.trim())"


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.chat_create(uid, "Other task", "side")
    store.chat_create(uid, "Side task", "side")
    store.claim_greeting(uid)


def open_sidebar(page, width):
    if width > 375:
        return
    if not page.evaluate("() => document.querySelector('.sidebar').classList.contains('open')"):
        page.locator(".hamburger").click()
        page.wait_for_function(
            "() => document.querySelector('.sidebar').classList.contains('open')"
            " && document.querySelector('.sidebar').getBoundingClientRect().left >= 0",
            timeout=3000)
        page.wait_for_timeout(150)


def push_out(page):
    page.evaluate("() => { toast('Filler one'); toast('Filler two'); toast('Filler three'); }")
    page.wait_for_timeout(250)
    return page.evaluate(TOASTS_JS)


def run_combo(browser, env, width, height):
    label = f"{width}x{height}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    deletes = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: deletes.append(r.url)
            if r.method == "DELETE" and "/api/chats/" in r.url else None)
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".thread__title:text-is('Side task')", timeout=15000)
    page.wait_for_timeout(600)

    # 1. Focused Undo button pushed out of the stack.
    open_sidebar(page, width)
    page.locator(".thread", has_text="Side task").first.locator(
        "button[aria-label='Delete chat']").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector("#toasts .toast__action", timeout=4000)
    page.wait_for_timeout(700)
    page.locator("#toasts .toast__action").focus()
    page.wait_for_timeout(200)
    toasts = push_out(page)
    check(f"1. [{label}] the focused delete toast was pushed out",
          len(toasts) == 3 and not any("Chat deleted" in t for t in toasts), toasts)
    f = page.evaluate(FOCUS_JS)
    check(f"1. [{label}] focus did not drop to BODY", f["tag"] != "BODY", f)
    check(f"1. [{label}] focus is on a visible sidebar control (the neighbour row)",
          f.get("inSidebar") and f.get("visible") and f.get("text") == "Other task", f)

    deadline = time.time() + 8
    while time.time() < deadline and not deletes:
        page.wait_for_timeout(200)
    check(f"2. [{label}] the evicted delete still sends one DELETE", len(deletes) == 1, deletes)

    # 3. Generic action toast with no caller focus target.
    page.evaluate("() => toast('Agent finished', { action: { label: 'Open chat', fn: () => {} } })")
    page.locator("#toasts .toast__action").last.focus()
    page.wait_for_timeout(200)
    push_out(page)
    f = page.evaluate(FOCUS_JS)
    check(f"3. [{label}] generic action toast pushed out: focus on the visible composer",
          f["tag"] == "TEXTAREA" and "composer__ta" in (f.get("cls") or "") and f.get("visible"), f)

    check(f"4. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height in ((1280, 800), (375, 812)):
        env = Env(seed=seed).start()
        try:
            try:
                run_combo(browser, env, width, height)
            except Exception as e:
                check(f"run [{width}x{height}] completed without error", False, str(e).splitlines()[0])
        finally:
            env.stop()
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
