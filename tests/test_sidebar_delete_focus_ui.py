"""Deleting a sidebar chat keeps keyboard focus and Undo is keyboard-reachable.

Expected values, written before running:

1. With focus on the Side task Delete chat button, pressing Enter at
   375x812 light/dark, 320x568 light and 1280x800 light/dark removes the
   row and does not drop focus to BODY: a stable visible control inside
   `.sidebar` (the adjacent Main Chat row) receives focus while the mobile
   drawer stays open; the toast still announces "Chat deleted" through the
   polite live region with an Undo button.
2. While the pending delete exists, Ctrl+Z (or Cmd+Z) activates Undo before
   the 5 s DELETE timer fires: Side task returns, focus stays in the
   sidebar/not BODY, no DELETE request is sent, and the row remains after
   the 5 s window.
3. Without Undo, DELETE still fires after 5 s and the row disappears
   (checked in one combo).
4. The Keyboard shortcuts dialog documents Ctrl/Cmd+Z for the pending
   delete; no page errors or horizontal overflow.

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
  const toastBox = document.getElementById('toasts');
  const toast = toastBox && toastBox.querySelector('.toast');
  const r = a ? a.getBoundingClientRect() : null;
  const cs = a ? getComputedStyle(a) : null;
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
    sidebarInert: !!(side && side.inert),
    rows: [...document.querySelectorAll('.thread__title')].map((e) => e.textContent),
    live: toastBox ? toastBox.getAttribute('aria-live') : null,
    toastText: toast ? toast.textContent.trim() : '',
    hasUndo: !!(toast && toast.querySelector('.toast__action')),
    undoText: toast && toast.querySelector('.toast__action')
      ? toast.querySelector('.toast__action').textContent.trim() : '',
    focusRing: !!(cs && ((cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0)
      || cs.boxShadow !== 'none')),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def focus_delete(page):
    row = page.locator(".thread", has_text="Side task").first
    delbtn = row.locator("button[aria-label='Delete chat']")
    delbtn.focus()
    before = page.evaluate("""() => ({
      label: document.activeElement && document.activeElement.getAttribute('aria-label'),
      inSidebar: !!(document.querySelector('.sidebar')
        && document.querySelector('.sidebar').contains(document.activeElement)),
    })""")
    page.keyboard.press("Enter")
    return row, before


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

    # 1. Delete Side task with Enter: row gone, focus stays in the sidebar,
    # drawer remains open, toast announces Chat deleted with Undo.
    row, before = focus_delete(page)
    check(f"1. [{label}] delete control starts focused in the sidebar",
          before["label"] == "Delete chat" and before["inSidebar"], before)
    wait_side_task(page, False, timeout=6000)
    page.wait_for_timeout(250)
    st = page.evaluate(STATE_JS)
    check(f"1. [{label}] deleting keeps focus off BODY on a visible sidebar control",
          not st["body"] and st["inSidebar"] and st["visible"]
          and ("thread__title" in st["cls"] or "sidebar__new" in st["cls"])
          and st["text"] == "Main Chat" and st["rows"] == ["Main Chat"], st)
    check(f"1. [{label}] mobile drawer stays open while focus is visible",
          width > 375 or (st["drawerOpen"] and not st["sidebarInert"]), st)
    check(f"1. [{label}] toast announces Chat deleted with Undo in the live region",
          st["live"] == "polite" and "Chat deleted" in st["toastText"]
          and st["hasUndo"] and st["undoText"] == "Undo", st)
    check(f"1. [{label}] no horizontal overflow after delete",
          st["overflow"] <= 0, st["overflow"])
    shot(page, "delete-after", width, dark)

    # 2. Ctrl+Z activates Undo before the 5 s timer fires.
    page.keyboard.press("Control+z")
    try:
        wait_side_task(page, True, timeout=2500)
    except Exception:
        pass
    page.wait_for_timeout(200)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] Ctrl+Z restores Side task and clears the toast",
          "Side task" in st["rows"] and st["rows"] == ["Main Chat", "Side task"]
          and "Chat deleted" not in st["toastText"], st)
    check(f"2. [{label}] focus stays off BODY and in the sidebar after Undo",
          not st["body"] and st["inSidebar"] and st["visible"], st)
    check(f"2. [{label}] Undo cancels the pending DELETE request",
          not deletes, deletes)
    shot(page, "delete-undone", width, dark)

    # Wait past the 5 s delete window: the chat must remain and no DELETE sent.
    page.wait_for_timeout(5600)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] chat remains after the 5 s window with no DELETE sent",
          "Side task" in st["rows"] and not deletes, {"rows": st["rows"], "deletes": deletes})

    # 3. Keyboard shortcuts dialog documents the shortcut.
    page.evaluate("() => document.querySelector('.chatbar__help')?.click()")
    page.wait_for_selector(".modal__card", timeout=5000)
    page.wait_for_timeout(150)
    shortcut_text = page.locator(".modal__card").inner_text()
    check(f"3. [{label}] Keyboard shortcuts lists Ctrl/Cmd+Z for pending delete",
          "Ctrl/Cmd+Z" in shortcut_text
          and "Undo a deleted chat while its Undo toast is showing" in shortcut_text,
          shortcut_text[-160:])
    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.querySelector('.overlay')", timeout=5000)
    page.wait_for_timeout(100)

    # 4. Without Undo, the 5 s DELETE still fires (last combo, since this
    # permanently deletes the seeded Side task from the shared server).
    if width == 320:
        if page.locator(".thread", has_text="Side task").count() == 0:
            check("4. [320x568 light] without Undo the DELETE fires after 5 s and row leaves",
                  False, "Side task was not restored by Undo before the timer check")
        else:
            deletes.clear()
            focus_delete(page)
            wait_side_task(page, False, timeout=6000)
            deadline = time.time() + 8
            while time.time() < deadline and not deletes:
                page.wait_for_timeout(200)
            page.wait_for_timeout(400)
            st = page.evaluate(STATE_JS)
            check("4. [320x568 light] without Undo the DELETE fires after 5 s and row leaves",
                  bool(deletes) and "Side task" not in st["rows"], {"deletes": deletes, "rows": st["rows"]})

    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False), (1280, 800, True),
                                (320, 568, False)):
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
