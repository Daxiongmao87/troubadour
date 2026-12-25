"""The pending chat-delete countdown pauses while its Undo toast is hovered/focused.

Expected values, written before running:

1. Hovering the "Chat deleted / Undo" toast pauses both dismissals: after
   6s (past the 5s idle window) the toast is still visible with its Undo
   button, no DELETE was sent, and the row stays pending (hidden). Moving
   the pointer away resumes the remaining countdown, so the DELETE then
   fires within a bounded wait and the row stays gone.
2. After deleting a second chat, focusing `.toast__action` also pauses
   past 6s (toast present, focus on Undo, no DELETE); pressing Enter while
   paused activates Undo, restores the row, removes the toast, sends no
   DELETE and leaves focus off BODY in the sidebar.
3. With idle hover/focus (delete then wait without touching the toast),
   the DELETE still fires at ~5s; and Ctrl/Cmd+Z while the toast is hovered
   still restores the chat and cancels the pending DELETE.
4. No page errors or horizontal overflow at any tested combo.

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
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.chat_create(uid, "Hover task", "side")
    store.chat_create(uid, "Focus task", "side")
    store.chat_create(uid, "Shortcut task", "side")
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


STATE_JS = r"""() => {
  const a = document.activeElement;
  const side = document.querySelector('.sidebar');
  const toast = document.querySelector('#toasts .toast');
  const r = a ? a.getBoundingClientRect() : null;
  return {
    body: a === document.body,
    tag: a ? a.tagName : null,
    cls: a && typeof a.className === 'string' ? a.className : '',
    text: a ? (a.getAttribute('aria-label') || a.textContent || '').trim().slice(0, 40) : '',
    inSidebar: !!(side && a && side.contains(a)),
    visible: !!(r && r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
      && r.top < innerHeight && r.left < innerWidth),
    rows: [...document.querySelectorAll('.thread__title')].map((e) => e.textContent),
    toast: toast ? toast.textContent.trim() : null,
    hasUndo: !!(toast && toast.querySelector('.toast__action')),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def wait_rows(page, expect, timeout=6000):
    page.wait_for_function(
        "expect => { const rows = [...document.querySelectorAll('.thread__title')].map(e => e.textContent).sort();"
        " const want = [...expect].sort();"
        " return rows.length === want.length && rows.every((t, i) => t === want[i]); }",
        arg=expect, timeout=timeout)


def delete_chat(page, title, width):
    if width <= 375:
        if not page.evaluate("() => document.querySelector('.sidebar').classList.contains('open')"):
            page.locator(".hamburger").click()
            page.wait_for_function(
                "() => document.querySelector('.sidebar').classList.contains('open')"
                " && document.querySelector('.sidebar').getBoundingClientRect().left >= 0",
                timeout=3000)
            page.wait_for_timeout(150)
    page.locator(".thread", has_text=title).first.locator(
        "button[aria-label='Delete chat']").focus()
    page.keyboard.press("Enter")
    page.wait_for_function(
        "title => ![...document.querySelectorAll('.thread__title')].some(e => e.textContent === title)",
        arg=title, timeout=6000)
    page.wait_for_selector("#toasts .toast__action", timeout=4000)
    page.wait_for_timeout(150)


def skip_row(page, title, expect, timeout=6000):
    wait_rows(page, expect, timeout=timeout)
    return title in page.evaluate(
        "() => [...document.querySelectorAll('.thread__title')].map(e => e.textContent)")


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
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

    # 1. Hover the toast: both timers pause beyond 5s.
    delete_chat(page, "Hover task", width)
    toast = page.locator("#toasts .toast").first
    toast.hover()
    page.wait_for_timeout(6000)
    st = page.evaluate(STATE_JS)
    check(f"1. [{label}] hovered toast and Undo stay visible past 6s",
          st["toast"] is not None and st["hasUndo"] and "Chat deleted" in (st["toast"] or ""),
          st["toast"])
    check(f"1. [{label}] hovering pauses the DELETE and row stays pending",
          not deletes and "Hover task" not in st["rows"], {"deletes": deletes, "rows": st["rows"]})
    shot(page, "toast-hover-paused", width, dark)
    # Leave the toast: remaining countdown resumes and DELETE fires.
    page.mouse.move(0, 0)
    deadline = time.time() + 8
    while time.time() < deadline and not deletes:
        page.wait_for_timeout(200)
    page.wait_for_timeout(300)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] leaving the toast resumes the countdown and DELETE fires",
          len(deletes) == 1 and "Hover task" not in st["rows"] and st["toast"] is None,
          {"deletes": len(deletes), "rows": st["rows"], "toast": st["toast"]})

    # 2. Focus the Undo button: pause, then activate Undo with Enter while paused.
    delete_chat(page, "Focus task", width)
    undo = page.locator("#toasts .toast__action")
    undo.focus()
    page.wait_for_timeout(6000)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] focused Undo pausing keeps toast visible past 6s",
          st["toast"] is not None and st["hasUndo"] and st["text"] == "Undo"
          and st["tag"] == "BUTTON",
          {"toast": st["toast"], "active": st["text"], "tag": st["tag"]})
    check(f"2. [{label}] focusing pauses the DELETE and row stays pending",
          len(deletes) == 1 and "Focus task" not in st["rows"],
          {"deletes": len(deletes), "rows": st["rows"]})
    check(f"2. [{label}] no horizontal overflow while paused", st["overflow"] <= 0,
          st["overflow"])
    shot(page, "toast-focus-paused", width, dark)
    page.keyboard.press("Enter")
    ok = skip_row(page, "Focus task", ["Main Chat", "Focus task", "Shortcut task"], timeout=4000)
    page.wait_for_timeout(300)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] Enter on paused Undo restores the chat and clears the toast",
          ok and st["toast"] is None, {"restored": ok, "toast": st["toast"]})
    check(f"2. [{label}] focus stays off BODY inside the sidebar after Undo",
          not st["body"] and st["inSidebar"] and st["visible"], st)
    page.wait_for_timeout(5400)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] Undo while paused sent no DELETE and chat remains",
          len(deletes) == 1 and "Focus task" in st["rows"],
          {"deletes": len(deletes), "rows": st["rows"]})

    # 3. Idle behavior unchanged (no hover/focus): DELETE fires at ~5s.
    delete_chat(page, "Focus task", width)
    before = len(deletes)
    page.wait_for_timeout(2800)
    check(f"3. [{label}] idle delete has not fired before the 5s window",
          len(deletes) == before, len(deletes) - before)
    deadline = time.time() + 5
    while time.time() < deadline and len(deletes) == before:
        page.wait_for_timeout(150)
    page.wait_for_timeout(300)
    st = page.evaluate(STATE_JS)
    check(f"3. [{label}] idle delete still fires at ~5s without interaction",
          len(deletes) == before + 1 and "Focus task" not in st["rows"] and st["toast"] is None,
          {"deletes": len(deletes) - before, "rows": st["rows"]})

    # 4. Ctrl/Cmd+Z while the toast is hovered cancels the pending DELETE.
    if width == 375 and dark:
        delete_chat(page, "Shortcut task", width)
        before_shortcut = len(deletes)
        page.locator("#toasts .toast").first.hover()
        page.wait_for_timeout(1500)
        page.keyboard.press("Control+z")
        ok = skip_row(page, "Shortcut task", ["Main Chat", "Shortcut task"], timeout=4000)
        page.wait_for_timeout(5400)
        st = page.evaluate(STATE_JS)
        check("4. [shortcut] Ctrl+Z while hovered restores the chat and cancels DELETE",
              ok and len(deletes) == before_shortcut and "Shortcut task" in st["rows"]
              and st["toast"] is None,
              {"restored": ok, "rows": st["rows"], "deletes": len(deletes) - before_shortcut})

    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False), (1280, 800, True)):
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
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
