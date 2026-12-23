"""Activating the delete toast's Undo button keeps keyboard focus in the sidebar.

Expected values, written before running:

1. After deleting "Side task" from the sidebar with the keyboard and focusing
   the toast's Undo button (`.toast__action`), pressing Enter restores the
   chat and does not drop focus to BODY at 375x812 light/dark or 1280x800
   light/dark. Focus lands on a visible, stable control inside `.sidebar`
   (the restored "Side task" row title).
2. No DELETE request is sent and the restored row remains after the 5 s
   pending-delete window.
3. The toast is gone, no horizontal overflow appears and no page errors occur.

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
    rect: r ? [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)] : null,
    drawerOpen: !!(side && side.classList.contains('open')),
    rows: [...document.querySelectorAll('.thread__title')].map((e) => e.textContent),
    toastGone: !toast,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def wait_side_task(page, present, timeout=6000):
    page.wait_for_function(
        "present => [...document.querySelectorAll('.thread__title')]"
        ".some(e => e.textContent === 'Side task') === present",
        arg=present, timeout=timeout)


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
    page.wait_for_selector(".thread__title:text-is('Side task')", timeout=15000)
    page.wait_for_timeout(600)
    if width <= 375:
        page.locator(".hamburger").click()
        page.wait_for_function(
            "() => document.querySelector('.sidebar').classList.contains('open')"
            " && document.querySelector('.sidebar').getBoundingClientRect().left >= 0",
            timeout=3000)
        page.wait_for_timeout(150)

    # Delete Side task with the keyboard; #208 leaves focus in the sidebar.
    row = page.locator(".thread", has_text="Side task").first
    row.locator("button[aria-label='Delete chat']").focus()
    page.keyboard.press("Enter")
    wait_side_task(page, False, timeout=6000)
    page.wait_for_timeout(250)
    st = page.evaluate(STATE_JS)
    check(f"1. [{label}] delete leaves focus on a visible sidebar control",
          not st["body"] and st["inSidebar"] and st["visible"], st)

    # Focus the toast Undo button and activate it with Enter.
    undo = page.locator("#toasts .toast__action")
    undo.focus()
    before = page.evaluate("() => document.activeElement && document.activeElement.textContent")
    check(f"1. [{label}] toast Undo button receives focus",
          before == "Undo", before)
    page.keyboard.press("Enter")
    try:
        wait_side_task(page, True, timeout=2500)
    except Exception:
        pass
    page.wait_for_timeout(250)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] Enter on Undo restores Side task and clears the toast",
          "Side task" in st["rows"] and st["rows"] == ["Main Chat", "Side task"]
          and st["toastGone"], st)
    check(f"2. [{label}] focus lands off BODY on a visible sidebar control",
          not st["body"] and st["inSidebar"] and st["visible"]
          and "thread__title" in st["cls"] and st["text"] in ("Side task", "Main Chat"),
          st)
    check(f"2. [{label}] mobile drawer stays open while focus is visible",
          width > 375 or (st["drawerOpen"] and not st["body"]), st)
    check(f"2. [{label}] no horizontal overflow", st["overflow"] <= 0, st["overflow"])
    shot(page, "undo-after", width, dark)

    # Wait past the 5 s pending-delete window: no DELETE and the row remains.
    page.wait_for_timeout(5400)
    st = page.evaluate(STATE_JS)
    check(f"3. [{label}] chat remains after the 5 s window with no DELETE sent",
          "Side task" in st["rows"] and not deletes,
          {"rows": st["rows"], "deletes": deletes})
    check(f"4. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False), (1280, 800, True)):
        env = Env(seed=seed).start()
        try:
            run_combo(browser, env, width, height, dark)
        finally:
            env.stop()
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
