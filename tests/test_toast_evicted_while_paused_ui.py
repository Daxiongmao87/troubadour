"""A paused "Chat deleted" toast pushed out of the stack still deletes the chat (#657).

The toast stack shows at most 3 toasts and drops the oldest when a fourth
arrives. The "Chat deleted / Undo" toast pauses the chat's delete timer
while it is hovered or focused. Expected values, written before running:

1. Delete a chat, hover its toast (paused), raise three more toasts so it
   is pushed out. Within the remaining undo window plus a bounded wait
   exactly one DELETE /api/chats/{id} is sent, and after a reload the
   chat is still gone.
2. The same with the Undo button focused instead of hovered. Before the
   fix this failed only in older Chromium (Playwright 1.60.0). The pinned
   Chromium fires focusout when the focused button is removed, which
   resumed the toast anyway, so there this check is a guard against a
   regression and only the hovered checks showed the bug.
3. Undo pressed while paused, then three more toasts: no DELETE is sent
   and the chat is back in the sidebar and survives a reload.
4. An evicted toast's caller is resumed once: no second DELETE for the
   same chat after a further 6s.
5. No page errors.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import sys
import time

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
ROWS_JS = "() => [...document.querySelectorAll('.thread__title')].map(e => e.textContent)"
TOASTS_JS = "() => [...document.querySelectorAll('#toasts .toast')].map(e => e.textContent.trim())"


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.chat_create(uid, "Hover task", "side")
    store.chat_create(uid, "Focus task", "side")
    store.chat_create(uid, "Undo task", "side")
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


def delete_chat(page, title, width):
    open_sidebar(page, width)
    page.locator(".thread", has_text=title).first.locator(
        "button[aria-label='Delete chat']").focus()
    page.keyboard.press("Enter")
    page.wait_for_function(
        "title => ![...document.querySelectorAll('.thread__title')].some(e => e.textContent === title)",
        arg=title, timeout=6000)
    page.wait_for_selector("#toasts .toast__action", timeout=4000)
    page.wait_for_timeout(150)


def push_out(page):
    """Raise three plain toasts; the stack keeps 3, so the oldest is dropped."""
    page.evaluate("() => { toast('Filler one'); toast('Filler two'); toast('Filler three'); }")
    page.wait_for_timeout(100)
    return page.evaluate(TOASTS_JS)


def wait_deletes(page, deletes, want, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline and len(deletes) < want:
        page.wait_for_timeout(200)
    page.wait_for_timeout(300)


def reload_rows(page):
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".thread__title:text-is('Main Chat')", timeout=15000)
    page.wait_for_timeout(600)
    return page.evaluate(ROWS_JS)


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    deletes = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: deletes.append(r.url)
            if r.method == "DELETE" and "/api/chats/" in r.url else None)
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".thread__title:text-is('Hover task')", timeout=15000)
    page.wait_for_timeout(600)

    # 1. Hovered (paused) toast is pushed out.
    delete_chat(page, "Hover task", width)
    page.locator("#toasts .toast").first.hover()
    page.wait_for_timeout(300)
    toasts = push_out(page)
    check(f"1. [{label}] the hovered delete toast was pushed out of the stack",
          len(toasts) == 3 and not any("Chat deleted" in t for t in toasts), toasts)
    check(f"1. [{label}] nothing was deleted at the moment of eviction", not deletes, deletes)
    wait_deletes(page, deletes, 1, 8)
    check(f"1. [{label}] hovered toast pushed out: one DELETE is still sent",
          len(deletes) == 1, {"deletes": len(deletes)})
    rows = reload_rows(page)
    check(f"1. [{label}] hovered toast pushed out: chat stays gone after reload",
          "Hover task" not in rows, rows)

    # 2. Focused (paused) toast is pushed out.
    before = len(deletes)
    delete_chat(page, "Focus task", width)
    page.locator("#toasts .toast__action").focus()
    page.wait_for_timeout(300)
    toasts = push_out(page)
    check(f"2. [{label}] the focused delete toast was pushed out of the stack",
          len(toasts) == 3 and not any("Chat deleted" in t for t in toasts), toasts)
    wait_deletes(page, deletes, before + 1, 8)
    check(f"2. [{label}] focused toast pushed out: one DELETE is still sent",
          len(deletes) == before + 1, {"deletes": len(deletes) - before})
    page.wait_for_timeout(6000)
    check(f"4. [{label}] no second DELETE for an evicted toast",
          len(deletes) == before + 1 and len(set(deletes)) == len(deletes),
          {"deletes": len(deletes) - before})
    rows = reload_rows(page)
    check(f"2. [{label}] focused toast pushed out: chat stays gone after reload",
          "Focus task" not in rows, rows)

    # 3. Undo while paused, then the stack turns over: nothing is deleted.
    before = len(deletes)
    delete_chat(page, "Undo task", width)
    undo = page.locator("#toasts .toast__action")
    undo.hover()
    page.wait_for_timeout(300)
    undo.click()
    page.wait_for_function(
        "() => [...document.querySelectorAll('.thread__title')].some(e => e.textContent === 'Undo task')",
        timeout=4000)
    push_out(page)
    page.wait_for_timeout(6500)
    rows = reload_rows(page)
    check(f"3. [{label}] Undo before the stack turns over sends no DELETE and keeps the chat",
          len(deletes) == before and "Undo task" in rows,
          {"deletes": len(deletes) - before, "rows": rows})

    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((1280, 800, False), (375, 812, True)):
        env = Env(seed=seed).start()
        try:
            try:
                run_combo(browser, env, width, height, dark)
            except Exception as e:
                check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed without error",
                      False, str(e).splitlines()[0])
        finally:
            env.stop()
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
