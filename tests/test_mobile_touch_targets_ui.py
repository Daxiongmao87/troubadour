"""Mobile action controls meet the 44x44 CSS px touch target floor.

Expected values, written before running:
- 375x812 mobile (light and dark): every audited action/icon/chrome target
  is at least 44x44 CSS px: Feed Like/Post actions/Discuss, Ideas Add/
  Let's do it/Edit/Delete icon, chatbar Reasoning select + Keyboard
  shortcuts, header Sandbox toggle + avatar, sandbox pane close/session
  select/takeover/stop/paste controls, settings nav buttons and memory
  tabs, and the Goals Add button.
- Existing 44px controls (tabs, composer send, modal buttons) stay >=44.
- 320x568 has no horizontal overflow on Feed/Ideas/Chat/Settings.
- Desktop 1280x800 keeps the original compact control sizes (mobile-only
  breakpoint): .btn 36 high, .btn--sm 30 high, .feed-react 30 high,
  .chatbar__sel 26 high, .header__toggle 36 high.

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
FLOOR = 44

BOX_JS = """els => els.filter(el => {
  const r = el.getBoundingClientRect();
  if (!r.width || !r.height) return false;
  if (el.checkVisibility && !el.checkVisibility({checkVisibilityCSS: true, checkOpacity: false})) return false;
  return true;
}).map(el => {
  const r = el.getBoundingClientRect();
  const text = (el.getAttribute('aria-label') || el.innerText || el.value || el.title || '')
    .trim().replace(/\\s+/g, ' ').slice(0, 40);
  const clipped = el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1;
  return {w: +r.width.toFixed(2), h: +r.height.toFixed(2), text, clipped};
})"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.feed_add(uid, "post", "A feed item", "Body of the feed item.",
                   sources=[{"url": "https://example.test/news"}])
    store.idea_add(uid, "Idea one", "Some details")
    store.goal_add(uid, "Goal one", "details")
    store.claim_greeting(uid)


def assert_targets(page, selector, label, min_size=FLOOR):
    boxes = page.locator(selector).evaluate_all(BOX_JS)
    ok = bool(boxes) and all(b["w"] >= min_size and b["h"] >= min_size
                             and not b["clipped"] for b in boxes)
    detail = f"{len(boxes)} target(s): " + ", ".join(
        f"{b['text'][:18]!r} {b['w']}x{b['h']}{' CLIPPED' if b['clipped'] else ''}"
        for b in boxes[:6])
    check(f"[{label}] {selector} >= {min_size}x{min_size}", ok, detail)
    return boxes


def run_mobile(browser, env, width, dark):
    label = f"{width}px {'dark' if dark else 'light'}"
    height = 812 if width == 375 else 568
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=True, bypass_csp=True, service_workers="block",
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

    def shot(name):
        if SHOTS is not None:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))

    # Header + chatbar + open sandbox pane
    assert_targets(page, ".header__toggle", label)
    assert_targets(page, ".avatar", label)
    assert_targets(page, ".chatbar__sel", label)
    assert_targets(page, ".chatbar__help", label)
    assert_targets(page, ".tab", label)
    assert_targets(page, ".composer__send", label)
    page.locator(".header__toggle").click()
    page.wait_for_selector(".pane.open", timeout=8000)
    page.wait_for_timeout(300)
    assert_targets(page, ".pane__close", label)
    assert_targets(page, ".pane__session-select", label)
    assert_targets(page, ".pane__takeover", label)
    assert_targets(page, ".pane__stoptask", label)
    assert_targets(page, ".pane .btn", label)
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] chat pane has no horizontal overflow", overflow <= 0,
          f"overflow={overflow}")
    if width == 375:
        shot("chat-pane")
    page.locator(".pane__close").click()
    page.wait_for_function(
        "() => !document.querySelector('.pane').classList.contains('open')",
        timeout=8000)
    page.wait_for_timeout(350)

    # Feed card actions
    page.evaluate("nav('feed')")
    page.wait_for_selector(".feed-react", timeout=15000)
    assert_targets(page, ".feed-react", label)
    assert_targets(page, ".feed__more", label)
    assert_targets(page, ".feed-act", label)
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] feed has no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    if width == 375:
        shot("feed")

    # Ideas create row + card actions
    page.evaluate("nav('ideas')")
    page.wait_for_selector(".idea-actions .btn", timeout=15000)
    assert_targets(page, ".create-row .btn", label)
    assert_targets(page, ".idea-actions .btn", label)
    assert_targets(page, ".idea-actions .btn--icon", label)
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] ideas has no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    if width == 375:
        shot("ideas")

    # Goals Add + modal buttons remain 44
    page.evaluate("nav('goals')")
    page.wait_for_selector(".page-head .btn", timeout=15000)
    assert_targets(page, ".page-head .btn", label)
    page.locator(".page-head .btn").click()
    page.wait_for_selector(".modal__card", timeout=8000)
    assert_targets(page, ".modal__card .btn", label)
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal__card", state="detached", timeout=8000)

    # Settings nav + memory tabs
    page.evaluate("nav('settings')")
    page.wait_for_selector(".settings-nav button", timeout=15000)
    assert_targets(page, ".settings-nav button", label)
    page.locator(".settings-nav button:has-text('Memory files')").click()
    page.wait_for_selector(".memory-tabs button", timeout=15000)
    assert_targets(page, ".memory-tabs button", label)
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] settings has no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    if width == 375:
        shot("settings")

    check(f"[{label}] no page errors", not errors, errors)
    ctx.close()


def run_desktop(browser, env, dark):
    label = f"1280px {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": 1280, "height": 800}, bypass_csp=True,
        service_workers="block", color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    sel_box = page.locator(".chatbar__sel").bounding_box()
    check(f"[{label}] .chatbar__sel height stays 26", abs(sel_box["height"] - 26) < 1,
          f"h={sel_box['height']}")
    header_h = page.locator(".header__toggle").bounding_box()["height"]
    check(f"[{label}] .header__toggle height stays 36", abs(header_h - 36) < 1,
          f"h={header_h}")
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"chat-pane-1280-{'dark' if dark else 'light'}.png"))
    page.locator(".header__toggle").click()
    page.wait_for_selector(".pane.open", timeout=8000)
    page.locator(".pane__close").click()
    page.wait_for_function(
        "() => !document.querySelector('.pane').classList.contains('open')",
        timeout=8000)
    page.wait_for_timeout(350)

    page.evaluate("nav('feed')")
    page.wait_for_selector(".feed-react", timeout=15000)
    feed_react_h = page.locator(".feed-react").bounding_box()["height"]
    check(f"[{label}] .feed-react height stays 30", abs(feed_react_h - 30) < 1,
          f"h={feed_react_h}")
    if SHOTS is not None:
        page.screenshot(path=str(SHOTS / f"feed-1280-{'dark' if dark else 'light'}.png"))
    page.evaluate("nav('ideas')")
    page.wait_for_selector(".create-row .btn", timeout=15000)
    create_btn_h = page.locator(".create-row .btn").first.bounding_box()["height"]
    check(f"[{label}] .create-row .btn height stays 30", abs(create_btn_h - 30) < 1,
          f"h={create_btn_h}")
    idea_btn_h = page.locator(".idea-actions .btn").first.bounding_box()["height"]
    check(f"[{label}] .idea-actions .btn height stays 30", abs(idea_btn_h - 30) < 1,
          f"h={idea_btn_h}")
    check(f"[{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for dark in (False, True):
            run_mobile(browser, env, 375, dark)
            run_mobile(browser, env, 320, dark)
            run_desktop(browser, env, dark)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
