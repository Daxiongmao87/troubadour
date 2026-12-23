"""Feed action toasts (Undo / Open ...) pause while hovered or focused.

Expected values, written before running:

1. Deleting a Feed post via its "..." menu shows "Post deleted" with an
   Undo action. Focusing that Undo button keeps the toast alive past the
   default 3.5s window (test waits 4.2s): the toast is still visible and
   document.activeElement is the Undo button.
2. Pressing Enter on the paused focused Undo restores the post (POST
   /restore) and removes the toast.
3. Hovering another delete toast keeps it alive past 4.2s; moving the
   pointer away resumes the remaining countdown and the toast dismisses
   on its own without a restore. An idle delete toast (pointer away)
   still dismisses at ~3.5s.
4. No page errors or horizontal overflow at 375x812 light/dark and
   1280x800 light.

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

POST_ONE = "Post one"
POST_TWO = "Post two"
POST_THREE = "Post three"

STATE_JS = r"""() => {
  const a = document.activeElement;
  const toast = document.querySelector('#toasts .toast');
  return {
    toast: toast ? toast.textContent.trim() : null,
    hasUndo: !!(toast && toast.querySelector('.toast__action')),
    activeText: a ? (a.getAttribute('aria-label') || a.textContent || '').trim().slice(0, 30) : null,
    activeCls: a && typeof a.className === 'string' ? a.className : '',
    titles: [...document.querySelectorAll('.feed-title')].map((e) => e.textContent.trim()),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    for title in (POST_ONE, POST_TWO, POST_THREE):
        store.feed_add(uid, "post", title, f"Body for {title}",
                       sources=[{"title": "S", "url": "https://example.test/p"}])
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def post_row(page, title):
    return page.locator(".feed-row").filter(
        has=page.locator(f".feed-title:text-is('{title}')")).first


def has_title(page, title):
    return page.locator(f".feed-title:text-is('{title}')").count() > 0


def delete_post(page, title):
    row = post_row(page, title)
    row.locator(".feed__more").click()
    page.wait_for_selector(".menu", timeout=4000)
    page.locator(".menu .danger").click()
    page.wait_for_function(
        "title => ![...document.querySelectorAll('.feed-title')]"
        ".some(e => e.textContent.trim() === title)", arg=title, timeout=5000)
    page.wait_for_selector("#toasts .toast__action", timeout=4000)
    page.wait_for_timeout(120)


def wait_toast_gone(page, timeout=6000):
    page.wait_for_function(
        "() => !document.querySelector('#toasts .toast')", timeout=timeout)


def wait_title(page, title, timeout=6000):
    page.wait_for_function(
        "title => [...document.querySelectorAll('.feed-title')]"
        ".some(e => e.textContent.trim() === title)", arg=title, timeout=timeout)


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    mobile = width <= 767
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile, bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    restores = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: restores.append(r.url)
            if r.method == "POST" and r.url.endswith("/restore") else None)
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    if mobile:
        page.locator(".tab[data-tab='feed']").click()
    else:
        page.evaluate("nav('feed')")
    page.wait_for_selector(f".feed-title:text-is('{POST_ONE}')", timeout=15000)
    page.wait_for_timeout(500)

    # 1+2. Focus the Undo button: toast survives past 3.5s, Enter restores.
    delete_post(page, POST_ONE)
    st = page.evaluate(STATE_JS)
    check(f"1. [{label}] deleting a post shows the Post deleted + Undo toast",
          st["toast"] == "Post deletedUndo" and st["hasUndo"], st["toast"])
    page.locator("#toasts .toast__action").focus()
    page.wait_for_timeout(4200)
    st = page.evaluate(STATE_JS)
    check(f"1. [{label}] focused Undo keeps the toast alive past 4.2s",
          st["toast"] == "Post deletedUndo" and st["hasUndo"]
          and st["activeText"] == "Undo" and "toast__action" in st["activeCls"], st)
    shot(page, "feed-toast-focus-paused", width, dark)
    page.keyboard.press("Enter")
    wait_title(page, POST_ONE, timeout=6000)
    wait_toast_gone(page, timeout=4000)
    page.wait_for_timeout(200)
    check(f"2. [{label}] Enter on paused Undo restores the post and clears the toast",
          has_title(page, POST_ONE) and len(restores) == 1, 
          {"restored": has_title(page, POST_ONE), "restores": len(restores)})

    # 3. Hover pause, then leave: resumes and dismisses without restore.
    delete_post(page, POST_TWO)
    page.locator("#toasts .toast").first.hover()
    page.wait_for_timeout(4200)
    st = page.evaluate(STATE_JS)
    check(f"3. [{label}] hovered toast stays alive past 4.2s",
          st["toast"] == "Post deletedUndo" and "Post two" not in st["titles"], st["toast"])
    shot(page, "feed-toast-hover-paused", width, dark)
    page.mouse.move(0, 0)
    wait_toast_gone(page, timeout=6000)
    check(f"3. [{label}] leaving hover resumes and dismisses without restoring",
          not has_title(page, POST_TWO) and len(restores) == 1,
          {"present": has_title(page, POST_TWO), "restores": len(restores)})

    # 3b. Idle delete still dismisses at ~3.5s.
    delete_post(page, POST_THREE)
    page.mouse.move(0, 0)
    page.wait_for_timeout(2800)
    st = page.evaluate(STATE_JS)
    check(f"3. [{label}] idle action toast still present at 2.8s",
          st["toast"] == "Post deletedUndo", st["toast"])
    wait_toast_gone(page, timeout=4000)
    check(f"3. [{label}] idle action toast dismisses at ~3.5s",
          not has_title(page, POST_THREE), has_title(page, POST_THREE))

    check(f"4. [{label}] no horizontal overflow",
          page.evaluate(STATE_JS)["overflow"] <= 0, page.evaluate(STATE_JS)["overflow"])
    check(f"4. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False)):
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
