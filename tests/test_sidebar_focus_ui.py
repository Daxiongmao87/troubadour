"""Keyboard focus survives the Agent chats sidebar redraw.

Expected values, written before running:

1. At 375x812 light/dark and 320x568 light, Tab to the sidebar "Agent
   chats (N)" `.thread-group`, activate it with Enter: the agent rows
   appear, aria-expanded becomes true, and document.activeElement is the
   rebuilt `.thread-group` (not body) with a visible focus-visible ring
   and a >=44px box.
2. Pressing Space on the rebuilt group collapses the rows, keeps focus on
   the rebuilt group and keeps the visible ring; pressing Escape with
   focus in the mobile drawer closes it and returns focus to .hamburger.
3. At 1280x800 light/dark, keyboard Enter/Space toggles also keep focus
   on the rebuilt group after the row list redraws with the correct
   aria-expanded state and unchanged compact geometry.
4. No page errors, horizontal overflow or clipped labels; screenshots
   inspected.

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
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:240]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.chat_create(uid, "Side task", "side")
    p = store.project_add(uid, "Running project", "Spec", time.time())
    store.project_set(p["id"], {"status": "running"})
    store.claim_greeting(uid)


ACTIVE_JS = r"""() => {
  const el = document.activeElement;
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  return {
    tag: el.tagName.toLowerCase(),
    cls: typeof el.className === 'string' ? el.className : '',
    text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40),
    aria: el.getAttribute('aria-expanded'),
    fv: el.matches(':focus-visible'),
    outline: cs.outlineStyle + ' ' + cs.outlineWidth,
    w: +r.width.toFixed(1), h: +r.height.toFixed(1),
    scrollW: el.scrollWidth, clientW: el.clientWidth,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def active(page):
    return page.evaluate(ACTIVE_JS)


def tab_to_group(page):
    for _ in range(30):
        page.keyboard.press("Tab")
        st = active(page)
        if st and "thread-group" in st["cls"] and "is-static" not in st["cls"]:
            return st
    return active(page)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def run_combo(browser, env, width, height, dark):
    label = f"{width}px {'dark' if dark else 'light'}"
    mobile = width <= 767
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile, bypass_csp=True, service_workers="block",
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
    page.wait_for_timeout(500)

    if mobile:
        page.locator(".hamburger").click()
        page.wait_for_selector(".sidebar.open", timeout=8000)
        page.wait_for_timeout(250)
    # Reach the interactive thread-group via real Tab navigation so the
    # focus-visible modality is active.
    st = tab_to_group(page)
    check(f"1. [{label}] keyboard Tab reaches Agent chats toggle",
          bool(st) and "thread-group" in st["cls"], st)

    rows0 = page.locator(".sidebar .thread").count()
    page.keyboard.press("Enter")
    page.wait_for_function(
        "n => document.querySelectorAll('.sidebar .thread').length > n",
        arg=rows0, timeout=6000)
    page.wait_for_timeout(300)
    rows1 = page.locator(".sidebar .thread").count()
    st1 = active(page)
    if mobile:
        check(f"1. [{label}] Enter expands rows and preserves focus with ring",
              rows1 > rows0 and st1 and "thread-group" in st1["cls"]
              and "is-static" not in st1["cls"] and st1["aria"] == "true"
              and st1["fv"] and st1["outline"].endswith("2px")
              and st1["scrollW"] <= st1["clientW"] + 1,
              {"rows": [rows0, rows1], "active": st1})
        check(f"1. [{label}] rebuilt toggle keeps >=44px and no overflow",
              st1["w"] >= 44 and st1["h"] >= 44 and st1["overflow"] <= 0, st1)
    else:
        check(f"3. [{label}] desktop Enter expands rows and preserves focus",
              rows1 > rows0 and st1 and "thread-group" in st1["cls"]
              and "is-static" not in st1["cls"] and st1["aria"] == "true"
              and st1["fv"] and st1["scrollW"] <= st1["clientW"] + 1,
              {"rows": [rows0, rows1], "active": st1})
    shot(page, "focus-sidebar", width, dark)

    focus_ok = bool(st1 and "thread-group" in st1["cls"]
                    and "is-static" not in st1["cls"])
    if focus_ok:
        page.keyboard.press("Space")
        page.wait_for_function(
            "n => document.querySelectorAll('.sidebar .thread').length === n",
            arg=rows0, timeout=6000)
        page.wait_for_timeout(300)
        rows2 = page.locator(".sidebar .thread").count()
        st2 = active(page)
        check(f"1. [{label}] Space collapses rows and keeps focus on toggle",
              rows2 == rows0 and st2 and "thread-group" in st2["cls"]
              and "is-static" not in st2["cls"] and st2["aria"] == "false"
              and st2["fv"] and st2["scrollW"] <= st2["clientW"] + 1, st2)
    else:
        check(f"1. [{label}] Space collapses rows and keeps focus on toggle",
              False, "focus was lost after Enter: " + str(st1))
        st2 = st1

    if mobile:
        if focus_ok:
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => !document.querySelector('.sidebar').classList.contains('open')",
                timeout=5000)
            page.wait_for_timeout(200)
        else:
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
        st3 = active(page)
        check(f"2. [{label}] Escape closes drawer with focus on hamburger",
              bool(st3) and "hamburger" in st3["cls"]
              and page.locator(".sidebar.open").count() == 0, st3)
    else:
        check(f"3. [{label}] desktop toggle stays compact after redraw",
              bool(st2) and st2["w"] == 255 and 36 <= st2["h"] <= 38, st2)

    check(f"4. [{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in ((375, 812), (1280, 800)):
            for dark in (False, True):
                run_combo(browser, env, width, height, dark)
        run_combo(browser, env, 320, 568, False)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
