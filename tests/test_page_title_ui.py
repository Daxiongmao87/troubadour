"""Every main view exposes a descriptive document title.

Expected values, written before running:
- Signed in at 375x812 and 1280x800, light and dark, navigating to each of
  the 8 views sets document.title / page.title to "<View> · Troubadour"
  (Chat, Feed, Ideas, Goals, Library, Approvals, Projects, Settings).
- A seeded pending approval prefixes every view's title with "(1) " and
  clearing it returns to "<View> · Troubadour" without losing the view
  name; the count updates immediately on navigation.
- Deep-loading "/#ideas" opens on Ideas with title "Ideas · Troubadour"
  and strips the deep-link hash.
- Signing out (or loading the signed-out auth screen) shows the plain
  title "Troubadour" with no stale view name; no overflow or page errors.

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

VIEWS = [
    ("chat", "Chat", ".composer__ta"),
    ("feed", "Feed", ".feed-react"),
    ("ideas", "Ideas", ".create-row"),
    ("goals", "Goals", ".goal-row"),
    ("library", "Library", ".section"),
    ("approvals", "Approvals", ".section"),
    ("projects", "Projects", ".section"),
    ("settings", "Settings", ".settings-nav button"),
]


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.feed_add(uid, "post", "A feed item", "Body of the feed item.",
                   sources=[{"url": "https://example.test/news"}])
    store.idea_add(uid, "Idea one", "Some details")
    store.goal_add(uid, "Goal one", "details")
    store.project_add(uid, "Checklist project", "Spec", time.time(),
                      criteria=[{"text": "The thing works", "origin": "owner"}])
    store.claim_greeting(uid)


def go(page, view, ready):
    if view == "settings":
        page.evaluate("nav('settings')")
    else:
        page.locator(f".tab[data-tab='{view}']").click()
    page.wait_for_selector(f".content {ready}", timeout=15000)
    page.wait_for_timeout(450)


def title_state(page):
    return page.evaluate("""() => ({
      title: document.title,
      titleEl: (document.querySelector('title') || {}).textContent || '',
      active: (document.querySelector('.tab.is-active') || {}).dataset?.tab || 'settings',
      hash: location.hash,
    })""")


def run_combo(browser, env, width, height, dark, screenshot=True):
    label = f"{width}px {'dark' if dark else 'light'}"
    # A pending approval inserted after boot survives the server's startup
    # sweep and is picked up by the shell's approval poll on page load.
    env.store.approvals_create(
        env.uid, env.chat, "shell", "run", {"cmd": "echo hi"},
        "Echo hi for the title check")
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def shot(name):
        if SHOTS is not None and screenshot:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))

    def expect_title(tag, expected):
        st = title_state(page)
        pt = page.title()
        check(f"[{label}] {tag}: document.title == {expected!r}",
              st["title"] == expected and pt == expected and st["titleEl"] == expected,
              f"document.title={st['title']!r} page.title={pt!r} titleEl={st['titleEl']!r}")

    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".content .chat", timeout=15000)
    page.wait_for_function(
        "() => document.title.startsWith('(1) ')", timeout=15000)
    page.wait_for_timeout(400)

    # Pending approval: every view shows the count prefix AND the view name.
    expect_title("pending initial Chat", "(1) Chat · Troubadour")
    for view, name, ready in VIEWS:
        if view == "chat":
            continue
        go(page, view, ready)
        expect_title(f"pending {name}", f"(1) {name} · Troubadour")
        st = title_state(page)
        check(f"[{label}] pending {name}: title matches active tab",
              st["active"] == view, f"active={st['active']}")

    # Resolve the approval on the Approvals tab: prefix clears, view name stays.
    go(page, "approvals", ".list-item")
    page.locator(".list-item:has-text('pending') button:text-is('Allow')").first.click()
    page.wait_for_function(
        "() => !document.title.startsWith('(')", timeout=15000)
    expect_title("after approval resolved", "Approvals · Troubadour")
    check(f"[{label}] badge clears after resolving approval",
          page.locator("[data-tab='approvals'] .tab__badge:visible").count() == 0)

    # No pending approvals: every view has the exact un-prefixed title.
    for view, name, ready in VIEWS:
        go(page, view, ready)
        expect_title(name, f"{name} · Troubadour")
        st = title_state(page)
        check(f"[{label}] {name}: title matches active tab",
              st["active"] == view, f"active={st['active']}")
        if screenshot and view == "feed":
            shot("title-feed")

    # Deep link honours the target view in the title and clears the hash.
    deep = ctx.new_page()
    deep.goto(env.base + "/#ideas", wait_until="domcontentloaded")
    deep.wait_for_selector(".content .create-row", timeout=30000)
    deep.wait_for_timeout(500)
    dst = title_state(deep)
    check(f"[{label}] deep link #ideas opens with Ideas · Troubadour",
          dst["title"] == "Ideas · Troubadour" and deep.title() == "Ideas · Troubadour",
          dst)
    check(f"[{label}] deep link hash is cleaned", dst["hash"] == "", f"hash={dst['hash']!r}")
    deep.close()

    # Signing out returns to the plain app title (no stale view title).
    if width <= 767:
        page.locator(".hamburger").click()
        page.wait_for_selector(".sidebar.open", timeout=8000)
    page.locator(".sidebar__foot button:has-text('Sign out')").click()
    page.wait_for_selector(".auth__card", timeout=15000)
    page.wait_for_timeout(300)
    check(f"[{label}] sign-out resets document.title to plain Troubadour",
          page.title() == "Troubadour" and page.evaluate("document.title") == "Troubadour",
          page.title())

    # Fresh signed-out context also has the plain app title.
    ac = browser.new_context(viewport={"width": width, "height": height},
                             bypass_csp=True, service_workers="block")
    ap = ac.new_page()
    ap.goto(env.base, wait_until="domcontentloaded")
    ap.wait_for_selector(".auth__card", timeout=15000)
    check(f"[{label}] signed-out auth screen title is Troubadour",
          ap.title() == "Troubadour", ap.title())
    ac.close()

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    check(f"[{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for dark in (False, True):
            run_combo(browser, env, 375, 812, dark, screenshot=True)
            run_combo(browser, env, 1280, 800, dark, screenshot=True)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
