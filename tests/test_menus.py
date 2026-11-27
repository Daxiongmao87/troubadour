"""Regression tests for gh #25: goal "⋯" menu Delete confirm unreachable.

Mechanism pinned (web/app.js goalMenu): the `{ once: true }` dismiss
listener on `document` fires on the FIRST Delete click (the click bubbles),
removing the menu in the same event, so the inline two-step confirm never
becomes reachable and Delete can never complete.

Checks (red-first against 9d89d28):
  1. control: ⋯ opens the menu,
  2. first Delete click: menu STILL open and button reads "Confirm delete?"
     (pre-fix: menu is gone -> FAIL),
  3. second Delete click on the same control: goal actually deleted
     (pre-fix: unreachable -> FAIL),
  4. Escape closes an open menu (pre-fix: no listener -> FAIL).

Script-style like the other tests/: PASS/FAIL per check, TOTAL, exit code.
Needs the live server ($TB_BASE, default 127.0.0.1:8123).
"""
from __future__ import annotations

import os
import sys
import time

import requests
from playwright.sync_api import sync_playwright

from _tbbase import base  # noqa: E402
BASE = base()
TS = int(time.time())
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


def main() -> None:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": f"menu{TS}@x.io", "password": "pass-123"},
               timeout=10)
    assert r.status_code == 201, r.text
    goal = s.post(f"{BASE}/api/goals",
                  json={"title": f"del-me-{TS}", "section": "goal"},
                  timeout=10).json()
    gid = goal["id"]
    check("seed_goal_exists",
          any(g["id"] == gid for g in s.get(f"{BASE}/api/goals",
                                            timeout=10).json()))
    cookie = s.cookies.get("tb_session")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
        page.goto(BASE, wait_until="domcontentloaded")
        page.evaluate(
            "c => document.cookie = 'tb_session=' + c + '; path=/'", cookie)
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_selector(".sidebar__new", timeout=5000)
        page.click("button.tab[data-tab='goals']")
        row = page.locator(".goal-row", has_text=f"del-me-{TS}")
        row.wait_for(timeout=5000)

        # 1. Control: ⋯ opens the menu.
        row.locator(".goal__del").click()
        opened = page.locator(".menu").count() == 1
        check("menu_opens", opened)
        if not opened:
            browser.close()
            print("TOTAL 1 FAIL 1")
            sys.exit(1)

        # 2. First Delete click must reach the inline confirm, not die.
        page.click(".menu .danger")
        still = page.locator(".menu").count() == 1
        label = page.locator(".menu .danger").inner_text() if still else ""
        check("delete_reaches_confirm", still and "Confirm" in label,
              f"menu_open={still} label={label!r}")

        # 3. Second click on the same control completes the delete.
        if still:
            page.click(".menu .danger")
            page.wait_for_timeout(600)
        gone = all(g["id"] != gid
                   for g in s.get(f"{BASE}/api/goals", timeout=10).json())
        check("second_click_deletes_goal", gone)

        # 4. Escape closes an open menu (fresh row: del-me is gone now).
        esc_goal = s.post(f"{BASE}/api/goals",
                          json={"title": f"esc-{TS}", "section": "goal"},
                          timeout=10).json()
        page.click("button.tab[data-tab='chat']")
        page.click("button.tab[data-tab='goals']")
        erow = page.locator(".goal-row", has_text=f"esc-{TS}")
        erow.wait_for(timeout=5000)
        erow.locator(".goal__del").click()
        was_open = page.locator(".menu").count() == 1
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        check("escape_closes_menu", was_open
              and page.locator(".menu").count() == 0, f"opened={was_open}")
        s.delete(f"{BASE}/api/goals/{esc_goal['id']}", timeout=10)

        browser.close()

    fails = [x for x in RESULTS if not x[1]]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
