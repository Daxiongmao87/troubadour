"""A view opened for the first time starts at the top (#641).

Every view is drawn into one scroller, `.content`. draw() restores a saved
position for a view that has one, but never reset the scroller for a view
that has none: the new view kept whatever offset the previous view left,
unless the browser happened to lay out the short loading placeholder first
and clamp the offset to 0. When the view's data arrived before that layout,
Settings opened scrolled by the chat's offset.

The checks make the clamp impossible instead of racing it: the loading
placeholder is made taller than any offset used here, so only draw() can
bring the scroller back to the top.

Checks, at 320 px (touch) and 1280 px:
  1. each tab opened for the first time from a scrolled chat is at the top;
  2. control: the chat is back at its own offset afterwards;
  3. control: a tab that has a saved position still returns to it.
"""
from __future__ import annotations

import sys

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS = []
TABS = ["settings", "feed", "ideas", "goals", "library", "approvals", "projects"]
TALL = "<style>.skeleton{min-height:6000px}</style>"
TOP = "() => document.querySelector('.content').scrollTop"


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def seed(store, uid, chat):
    for i in range(30):
        store.events_append(chat, "user_message", {"text": f"question {i}"})
        store.events_append(chat, "assistant_message",
                            {"text": f"reply {i} " + "words " * 30})
    store.claim_greeting(uid)


def drawn(page, view):
    """Wait until draw() has replaced the loading placeholder of `view`."""
    page.wait_for_function(
        "v => state.view === v && !document.querySelector('.content .skeleton')",
        arg=view, timeout=20000)


def run(browser, env, width, height):
    label = f"{width}px"
    ctx = browser.new_context(viewport={"width": width, "height": height},
                              has_touch=(width <= 375), service_workers="block")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_function("() => typeof filling !== 'undefined' && !filling"
                           " && document.querySelectorAll('.bubble').length >= 60",
                           timeout=30000)
    page.evaluate("document.head.insertAdjacentHTML('beforeend', %r)" % TALL)

    def scroll_chat():
        """Leave the chat 300 px above its bottom and let the app record it.
        A chat that is still restoring its own position moves the scroller
        again, so repeat until the offset holds."""
        for _ in range(40):
            want = page.evaluate(
                "() => { const c = document.querySelector('.content');"
                " const y = c.scrollHeight - c.clientHeight - 300;"
                " if (Math.abs(c.scrollTop - y) > 2) c.scrollTop = y; return y; }")
            page.wait_for_timeout(150)
            if page.evaluate("y => !filling && Math.abs(document.querySelector('.content')"
                             ".scrollTop - y) <= 2 && state.chatScroll[state.chatId] > 0",
                             want):
                return page.evaluate(TOP)
        raise AssertionError("the chat did not hold a scrolled position")

    for tab in TABS:
        page.evaluate("nav('chat')")
        drawn(page, "chat")
        page.wait_for_function("() => !filling", timeout=20000)
        was = scroll_chat()
        page.evaluate("v => nav(v)", tab)
        drawn(page, tab)
        top = page.evaluate(TOP)
        check(f"[{label}] {tab} opened for the first time from a chat at {was} is at the top",
              top == 0, f"scrollTop={top}")

    page.evaluate("nav('chat')")
    drawn(page, "chat")
    page.wait_for_function("() => !filling", timeout=20000)
    was = scroll_chat()
    page.evaluate("nav('settings')")
    drawn(page, "settings")
    page.evaluate("nav('chat')")
    drawn(page, "chat")
    try:
        page.wait_for_function("y => !filling && Math.abs(document.querySelector("
                               "'.content').scrollTop - y) <= 2", arg=was, timeout=5000)
    except Exception:  # noqa: BLE001 - the check below reports the real state
        pass
    back = page.evaluate(TOP)
    check(f"[{label}] control: the chat returns to its own offset",
          abs(back - was) <= 2, f"left at {was}, back at {back}")

    page.evaluate("nav('settings')")
    drawn(page, "settings")
    page.wait_for_selector(".memory__ta", timeout=15000)
    page.evaluate("() => { document.querySelector('.content').scrollTop = 400; }")
    page.wait_for_function("() => state.tabScroll.settings === 400", timeout=5000)
    page.evaluate("nav('chat')")
    drawn(page, "chat")
    page.evaluate("nav('settings')")
    drawn(page, "settings")
    kept = page.evaluate(TOP)
    check(f"[{label}] control: Settings returns to its saved position",
          kept == 400, f"scrollTop={kept}")
    check(f"[{label}] no page errors", not errors, errors)
    ctx.close()


def main():
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height in [(320, 568), (1280, 800)]:
                run(browser, env, width, height)
            browser.close()
    finally:
        env.stop()
    fails = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
