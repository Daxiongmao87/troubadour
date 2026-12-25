"""The visually active sidebar chat exposes aria-current to assistive tech.

Expected values, written before running:

1. On load at 375x812 and 1280x800 the active chat row's
   `.thread__title` has aria-current="true" and no other chat title has
   it; the count of `[aria-current="true"]` equals `.thread.is-active`
   (exactly one) and both name the same chat (Main Chat initially). The
   section tabs keep exactly one aria-current="page".
2. After clicking another chat title, creating a New chat, deleting a
   non-active chat and undoing it, and reloading, exactly one chat title
   carries aria-current="true" and it always matches `.thread.is-active`;
   no stale aria-current remains on the previous chat.
3. In the 375 mobile drawer the active chat title with aria-current is
   present and visible when the drawer is open.
4. No page errors or horizontal overflow at either viewport.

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
    store.chat_create(uid, "Other task", "side")
    store.claim_greeting(uid)


def shot(page, name, width):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}-{width}.png"))


STATE_JS = r"""() => {
  const rows = [...document.querySelectorAll('.thread')].map((r) => {
    const t = r.querySelector('.thread__title');
    const b = t ? t.getBoundingClientRect() : null;
    return {
      title: t ? t.textContent.trim() : null,
      active: r.classList.contains('is-active'),
      aria: t ? t.getAttribute('aria-current') : null,
      visible: !!(b && b.width > 0 && b.height > 0 && b.bottom > 0 && b.right > 0
        && b.top < innerHeight && b.left < innerWidth),
    };
  });
  const current = rows.filter((r) => r.aria === 'true');
  const active = rows.filter((r) => r.active);
  return {
    rows,
    currentTitles: current.map((r) => r.title),
    activeTitles: active.map((r) => r.title),
    currentVisible: current.length === 1 ? current[0].visible : false,
    pages: [...document.querySelectorAll('.tab[aria-current="page"]')]
      .map((b) => b.dataset.tab),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def one_match(st, expected_title=None):
    return (len(st["currentTitles"]) == 1
            and st["currentTitles"] == st["activeTitles"]
            and (expected_title is None or st["currentTitles"] == [expected_title])
            and all(r["aria"] is None for r in st["rows"] if not r["active"]))


def open_drawer(page):
    if page.locator(".sidebar.open").count():
        return
    page.locator(".hamburger").click()
    page.wait_for_function(
        "() => document.querySelector('.sidebar').classList.contains('open')"
        " && document.querySelector('.sidebar').getBoundingClientRect().left >= 0",
        timeout=3000)
    page.wait_for_timeout(150)


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".thread__title:text-is('Side task')", timeout=15000)
    page.wait_for_timeout(600)

    # 1. Initial state: exactly one current chat, matching the highlight.
    st = page.evaluate(STATE_JS)
    check(f"1. [{label}] initial active chat is Main Chat with aria-current",
          one_match(st, "Main Chat"), st)
    check(f"1. [{label}] tabs keep exactly one aria-current=page (chat)",
          st["pages"] == ["chat"], st["pages"])
    if width <= 375:
        open_drawer(page)
        st = page.evaluate(STATE_JS)
        check(f"3. [{label}] active aria-current chat is visible in the open drawer",
              one_match(st, "Main Chat") and st["currentVisible"], st)
    shot(page, "active-initial", width)

    # 2. Switch chats: aria-current moves, no stale attribute remains.
    if width <= 375:
        open_drawer(page)
    page.locator(".thread__title:text-is('Side task')").click()
    page.wait_for_function(
        "() => (document.querySelector('.thread.is-active .thread__title') || {})"
        ".textContent === 'Side task'", timeout=6000)
    page.wait_for_timeout(150)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] switching chat moves aria-current to Side task",
          one_match(st, "Side task")
          and all(r["aria"] is None for r in st["rows"]
                  if r["title"] == "Main Chat"), st)
    if width <= 375:
        open_drawer(page)
        st = page.evaluate(STATE_JS)
        check(f"3. [{label}] drawer shows Side task as the single current chat",
              one_match(st, "Side task") and st["currentVisible"], st)
    shot(page, "active-switched", width)

    # 3. Create a New chat: the new row becomes the one current chat.
    if width <= 375:
        open_drawer(page)
    page.locator(".sidebar__new").click()
    page.wait_for_function(
        "() => [...document.querySelectorAll('.thread__title')]"
        ".some(e => e.textContent.trim() === 'New chat')"
        " && (document.querySelector('.thread.is-active .thread__title') || {})"
        ".textContent.trim() === 'New chat'", timeout=8000)
    page.wait_for_timeout(200)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] New chat becomes the single aria-current chat",
          one_match(st, "New chat"), st)
    shot(page, "active-newchat", width)

    # 4. Delete a non-active chat and Undo it; current chat stays marked.
    target = page.locator(".thread", has_text="Other task").first
    if width <= 375:
        open_drawer(page)
    del_btn = target.locator("button[aria-label='Delete chat']")
    del_btn.focus()
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => ![...document.querySelectorAll('.thread__title')]"
        ".some(e => e.textContent.trim() === 'Other task')", timeout=6000)
    page.wait_for_timeout(250)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] after deleting Other task New chat is still the one current",
          one_match(st, "New chat"), st)
    page.keyboard.press("Control+z")
    page.wait_for_function(
        "() => [...document.querySelectorAll('.thread__title')]"
        ".some(e => e.textContent.trim() === 'Other task')", timeout=4000)
    page.wait_for_timeout(250)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] after Undo restores Other task, New chat is still current",
          one_match(st, "New chat"), st)

    # 5. Reload: exactly one current chat matching the highlight.
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".thread__title", timeout=15000)
    page.wait_for_timeout(600)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] after reload one aria-current chat matches is-active",
          one_match(st), st)
    check(f"2. [{label}] after reload only the active row has aria-current",
          sum(1 for r in st["rows"] if r["aria"] is not None) == 1, st)

    check(f"4. [{label}] no horizontal overflow", st["overflow"] <= 0, st["overflow"])
    check(f"4. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (1280, 800, False)):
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
