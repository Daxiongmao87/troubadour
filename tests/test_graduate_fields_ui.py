"""Ideas -> Make it real asks only for what the chosen outcome uses.

Expected values, written before running:

1. The graduate modal offers "Just talk about it", "Scheduled task", "Goal"
   and "Watch a page"; its explanatory note and Make it select are always
   present.
2. "Just talk about it" and "Goal" show only the Make it field (no Every, no
   Page URL); "Scheduled task" shows Every and not Page URL; "Watch a page"
   shows Page URL and not Every. Changing the select updates visibility
   immediately.
3. Hidden fields are hidden with the hidden attribute / display:none, are
   not visible, are absent from the accessibility tree and are skipped by
   Tab; the modal keeps dialog semantics, Escape, Cancel and outside-click.
4. Save sends the right graduation payload for each kind: cron sends every,
   watch sends url, chat and goal send neither.
5. An unrelated modalForm user (Edit idea) still shows Title and Body and
   saves both unchanged.
6. Every check runs at 375x812 and 1280x800, light and dark.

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
SHOTS = Path(os.environ.get("TB_UX_SHOTS", "")) if os.environ.get("TB_UX_SHOTS") else None
IDEA_TITLE = "Graduate test idea"
CONTROL_TITLE = "Control edit idea"
KINDS = ("chat", "cron", "goal", "watch")
EXPECTED_LABELS = {
    "chat": ["Make it"],
    "goal": ["Make it"],
    "cron": ["Make it", "Every (seconds, or HH:MM daily)"],
    "watch": ["Make it", "Page URL (https://…)"],
}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def seed(store, uid, chat):
    store.idea_add(uid, IDEA_TITLE, "body for graduation", source="user")
    store.idea_add(uid, CONTROL_TITLE, "control body", source="user")


def is_hidden(wrap):
    return wrap.evaluate(
        "el => el.hidden && getComputedStyle(el).display === 'none'")


def open_modal(page, title, action):
    card = page.locator(".card").filter(has_text=title).first
    selector = (f"button[data-action='{action}']" if action == "edit"
                else "button[data-action='do'], button:has-text(\"Let's do it\")")
    card.locator(selector).first.click()
    page.wait_for_selector(".modal__card", timeout=8000)
    return page.locator(".modal__card")


def close_modal(page):
    page.wait_for_selector(".modal__card", state="detached", timeout=8000)


def run_combo(browser, env, width, dark, label):
    ctx = browser.new_context(
        viewport={"width": width, "height": 812 if width == 375 else 800},
        bypass_csp=True, service_workers="block", has_touch=(width == 375),
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    graduations: list[dict] = []
    edits: list[dict] = []

    def route_handler(route):
        req = route.request
        if req.method == "POST" and req.url.endswith("/graduate"):
            graduations.append(req.post_data_json or {})
            route.fulfill(status=200, content_type="application/json",
                          body='{"ok": true}')
        elif req.method == "POST" and "/api/ideas/" in req.url:
            edits.append(req.post_data_json or {})
            route.fulfill(status=200, content_type="application/json",
                          body='{"ok": true}')
        else:
            route.continue_()

    page.route("**/api/ideas/**", route_handler)
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.evaluate("nav('ideas')")
    page.wait_for_selector(".card__title", timeout=15000)
    page.locator(".card").filter(has_text=IDEA_TITLE).first.wait_for(timeout=8000)

    modal = open_modal(page, IDEA_TITLE, "do")
    check(f"1. [{label}] dialog semantics on Make it real",
          modal.get_attribute("role") == "dialog"
          and modal.get_attribute("aria-modal") == "true"
          and modal.get_attribute("aria-label") == "Make it real")
    check(f"1. [{label}] explanatory note is present",
          "Scheduled task" in modal.locator(".field__note").text_content())
    options = modal.locator("select option").all_text_contents()
    check(f"1. [{label}] all four outcomes are offered",
          options == ["Just talk about it", "Scheduled task", "Goal",
                      "Watch a page"], options)
    check(f"1. [{label}] initial focus is on the Make it select",
          page.evaluate("() => document.activeElement.tagName") == "SELECT")

    for kind in KINDS:
        modal.locator("select").select_option(kind)
        visible = page.locator(
            ".modal__card .field:not([hidden]) label").all_text_contents()
        check(f"2. [{label}] {kind} shows only its own fields",
              visible == EXPECTED_LABELS[kind], visible)
        every = modal.locator(".field").filter(has_text="Every (")
        url = modal.locator(".field").filter(has_text="Page URL")
        check(f"3. [{label}] {kind} hidden fields use hidden/display:none",
              every.evaluate("el => el.hidden && getComputedStyle(el).display === 'none'")
              == (kind != "cron")
              and url.evaluate("el => el.hidden && getComputedStyle(el).display === 'none'")
              == (kind != "watch"))
        check(f"3. [{label}] {kind} hidden fields are not visible",
              every.is_visible() == (kind == "cron")
              and url.is_visible() == (kind == "watch"))
        snap = modal.aria_snapshot()
        check(f"3. [{label}] {kind} accessibility tree matches visibility",
              ("Every (seconds" in snap) == (kind == "cron")
              and ("Page URL" in snap) == (kind == "watch"))
        if SHOTS is not None:
            SHOTS.mkdir(parents=True, exist_ok=True)
            theme = "dark" if dark else "light"
            page.screenshot(path=str(
                SHOTS / f"make-it-real-{width}-{theme}-{kind}.png"))

    modal.locator("select").select_option("chat")
    page.locator(".modal__card select").focus()
    page.keyboard.press("Tab")
    active = page.evaluate(
        "() => ({text: (document.activeElement.textContent || '').trim(),"
        " ph: document.activeElement.placeholder || ''})")
    check(f"3. [{label}] Tab skips the hidden fields",
          active["text"] == "Cancel" and active["ph"] == "", active)

    modal.locator("button:has-text('Cancel')").click()
    close_modal(page)

    modal = open_modal(page, IDEA_TITLE, "do")
    page.keyboard.press("Escape")
    close_modal(page)
    modal = open_modal(page, IDEA_TITLE, "do")
    page.locator(".overlay").click(position={"x": 3, "y": 3})
    close_modal(page)

    for kind in KINDS:
        modal = open_modal(page, IDEA_TITLE, "do")
        modal.locator("select").select_option(kind)
        expected = {"kind": kind}
        if kind == "cron":
            modal.locator("input[placeholder^='Every']").fill("3600")
            expected["every"] = "3600"
        if kind == "watch":
            modal.locator("input[placeholder^='Page URL']").fill(
                "https://example.com/story")
            expected["url"] = "https://example.com/story"
        before = len(graduations)
        modal.locator("button:has-text('Save')").click()
        deadline = time.time() + 8
        while len(graduations) == before and time.time() < deadline:
            page.wait_for_timeout(50)
        close_modal(page)
        got = graduations[-1] if len(graduations) > before else None
        check(f"4. [{label}] {kind} sends the right payload",
              got == expected, f"got={got} expected={expected}")
        if page.locator(".card").filter(has_text=IDEA_TITLE).count() == 0:
            page.evaluate("nav('ideas')")
            page.wait_for_selector(".card__title", timeout=10000)

    control = open_modal(page, CONTROL_TITLE, "edit")
    check(f"5. [{label}] Edit idea keeps Title and Body fields",
          control.locator("h3").text_content() == "Edit idea"
          and page.locator(".modal__card .field:not([hidden]) label")
          .all_text_contents() == ["Title", "Body"]
          and control.locator(".field[hidden]").count() == 0)
    control.locator("input[placeholder='Title']").fill("Control edited")
    before = len(edits)
    control.locator("button:has-text('Save')").click()
    deadline = time.time() + 8
    while len(edits) == before and time.time() < deadline:
        page.wait_for_timeout(50)
    close_modal(page)
    check(f"5. [{label}] Edit idea still saves title and body",
          edits[-1] == {"title": "Control edited", "body": "control body"}
          and page.locator(".card__title:has-text('Control edited')").count() >= 1,
          edits[-1] if edits else None)

    check(f"6. [{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(steps=[{"role": "assistant", "content": "ok"}], seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            for dark in (False, True):
                label = f"{width}px {'dark' if dark else 'light'}"
                run_combo(browser, env, width, dark, label)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
