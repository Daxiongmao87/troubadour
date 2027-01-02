"""gh #732: sidebar chat search over titles and message contents.

Expected values, written before running:

1. Typing a word found only in message bodies shows one result per
   matching chat, newest match first (Beta's later message ahead of
   Alpha's), each with the snippet and a timestamp; the New chat
   button stays visible while searching.
2. A word found only in a title shows exactly that chat, as a title
   result with no snippet.
3. Clearing the box restores the normal grouped chat list unchanged
   (thread rows back, no search results).
4. A query with no match shows a clear no-results state and still
   leaves the New chat button visible.
5. Opening the newest content result lands in that chat, showing the
   matching message.

Script-style like tests/test_sidebar_active_current_ui.py: PASS/FAIL
per check, non-zero exit on any FAIL.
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
    alpha = store.chat_create(uid, "Alpha chat", "side")["id"]
    store.events_append(alpha, "user_message",
                        {"text": "I saw a quokka at the sanctuary yesterday"})
    beta = store.chat_create(uid, "Beta chat", "side")["id"]
    # user_message, not assistant_message: an assistant message would
    # reclassify the chat to kind=agent (hidden behind the toggle),
    # which would test the agent group instead of the side list.
    store.events_append(beta, "user_message",
                        {"text": "The quokka photo you sent is lovely"})
    store.chat_create(uid, "Zebra notes", "side")
    store.claim_greeting(uid)


def open_drawer(page):
    if page.locator(".sidebar.open").count():
        return
    page.locator(".hamburger").click()
    page.wait_for_function(
        "() => document.querySelector('.sidebar').classList.contains('open')",
        timeout=3000)
    page.wait_for_timeout(150)


def run_combo(browser, width, height):
    label = f"{width}x{height}"
    env = Env(seed=seed).start()
    try:
        ctx = browser.new_context(
            viewport={"width": width, "height": height},
            has_touch=(width <= 375), bypass_csp=True,
            service_workers="block", color_scheme="light")
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                          "url": env.base}])
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=30000)
        page.wait_for_selector(".thread__title:text-is('Alpha chat')",
                               timeout=15000)
        page.wait_for_timeout(500)
        if width <= 375:
            open_drawer(page)
        check(f"1. [{label}] search box is present",
              page.locator(".sidebar__search").count() == 1)

        # 1. Content-only search, newest first.
        page.locator(".sidebar__search").fill("quokka")
        page.wait_for_function(
            "() => document.querySelectorAll('.search-result').length === 2",
            timeout=8000)
        page.wait_for_timeout(200)
        titles = page.locator(".search-result__title").all_inner_texts()
        check(f"1. [{label}] content matches newest first",
              titles == ["Beta chat", "Alpha chat"], titles)
        snippets = page.locator(".search-result__snippet").all_inner_texts()
        check(f"1. [{label}] each content result shows its snippet",
              len(snippets) == 2
              and all("quokka" in s.lower() for s in snippets), snippets)
        check(f"1. [{label}] each content result shows a timestamp",
              page.locator(".search-result__time").count() == 2)
        check(f"1. [{label}] New chat stays visible while searching",
              page.locator(".sidebar__new").is_visible())

        # 2. Title-only search.
        page.locator(".sidebar__search").fill("zebra")
        page.wait_for_function(
            "() => document.querySelectorAll('.search-result').length === 1",
            timeout=8000)
        page.wait_for_timeout(200)
        check(f"2. [{label}] title-only search shows just that chat",
              page.locator(".search-result__title").all_inner_texts()
              == ["Zebra notes"]
              and page.locator(".search-result__snippet").count() == 0)
        if SHOTS is not None:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"chat-search-{width}.png"))

        # 3. Empty query restores the grouped list.
        page.locator(".sidebar__search").fill("")
        page.wait_for_function(
            "() => document.querySelectorAll('.search-result').length === 0"
            " && document.querySelectorAll('.thread').length >= 3",
            timeout=8000)
        check(f"3. [{label}] empty query restores grouped thread rows",
              page.locator(".thread__title:text-is('Alpha chat')").count() == 1
              and page.locator(".thread__title:text-is('Beta chat')").count() == 1)

        # 4. No results.
        page.locator(".sidebar__search").fill("qqqq-no-match")
        page.wait_for_selector(".sidebar__no-results", timeout=8000)
        check(f"4. [{label}] no-results state is clear",
              "No chats match" in page.locator(".sidebar__no-results")
              .inner_text())
        check(f"4. [{label}] New chat stays visible with no results",
              page.locator(".sidebar__new").is_visible())

        # 5. Opening the newest content result lands in that chat.
        page.locator(".sidebar__search").fill("quokka")
        page.wait_for_function(
            "() => document.querySelectorAll('.search-result').length === 2",
            timeout=8000)
        page.locator(".search-result").first.click()
        page.wait_for_function(
            "() => (document.querySelector('.thread.is-active .thread__title')"
            " || {}).textContent === 'Beta chat'", timeout=8000)
        page.wait_for_function(
            "() => document.body.innerText.includes('quokka photo')",
            timeout=8000)
        check(f"5. [{label}] opening a result lands in its chat",
              True)
        check(f"4. [{label}] no page errors", not errors, errors[:3])
        ctx.close()
    finally:
        env.stop()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height in ((1280, 800), (375, 812)):
        run_combo(browser, width, height)
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
