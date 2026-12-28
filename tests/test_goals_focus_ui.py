"""Regression test for #230: Goals keyboard focus retention across Move, Add, and Delete rollback.

Expected values, written before implementing the fix:
1. At 375x812 light/dark and 1280x800 light/dark, activating "Move to Tracking"
   from a goal's actions menu via keyboard moves the goal to Tracking and leaves
   `document.activeElement` off `BODY` on that moved goal's visible, unobscured
   `.goal__del` actions button.
2. Activating "Move to Goals" via keyboard moves the goal back to Goals and
   leaves focus on that moved goal's visible, unobscured `.goal__del` button.
3. A delayed Move POST does not steal focus if the user already moved focus
   outside the Goals view.
4. Creating a goal via keyboard `Add` -> `New goal` modal -> Enter closes the
   modal, lists the new goal, and leaves focus on the new goal's visible,
   unobscured `.goal__del` button.
5. On a simulated DELETE failure in the goal actions menu, rollback reinserts
   the row, shows a `.toast--error` alert, and restores focus to that row's
   visible, unobscured `.goal__del` button.
6. On a delayed failed DELETE where the user moved focus outside Goals before
   rollback, rollback reinserts the row and alerts without stealing focus.
7. Zero page errors and zero horizontal overflow at all 4 viewport x theme combos.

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

STATE_JS = r"""() => {
  const a = document.activeElement;
  const r = a ? a.getBoundingClientRect() : null;
  const clip = document.querySelector('.content')?.getBoundingClientRect();
  const row = a && a.closest ? a.closest('.goal-row') : null;
  const rowTitle = row ? (row.querySelector('.g__title')?.textContent || '').trim() : null;
  const secTitle = row && row.parentElement
    ? (row.parentElement.querySelector('.section__title--goal')?.textContent || '').trim()
    : null;
  const toasts = [...document.querySelectorAll('#toasts .toast')].map((t) => ({
    text: (t.textContent || '').trim(),
    cls: t.className,
    role: t.getAttribute('role'),
    isError: t.classList.contains('toast--error'),
  }));
  const visible = !!(r && r.width > 0 && r.height > 0 && clip
    && r.top >= clip.top - 1 && r.bottom <= clip.bottom + 1
    && r.left >= 0 && r.right <= innerWidth + 1);
  const cx = r ? Math.min(innerWidth - 1, Math.max(0, r.left + r.width / 2)) : 0;
  const cy = r ? Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2)) : 0;
  const hit = r ? document.elementFromPoint(cx, cy) : null;
  const unobscured = !!(hit && (a === hit || a.contains(hit)));
  return {
    body: a === document.body,
    tag: a ? a.tagName : null,
    cls: a ? (a.className || '') : '',
    aria: a && a.getAttribute ? (a.getAttribute('aria-label') || '') : '',
    dataTab: a && a.dataset ? (a.dataset.tab || '') : '',
    rowTitle,
    secTitle,
    visible,
    unobscured,
    toasts,
    errorToasts: toasts.filter((t) => t.isError && t.role === 'alert').length,
    rowCount: document.querySelectorAll('.goal-row').length,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name: str, ok: bool, detail="") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def shot(page, name: str, width: int, dark: bool) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def clear_toasts(page) -> None:
    page.evaluate("() => { const b = document.querySelector('#toasts'); if (b) b.textContent = ''; }")


def open_goal_menu_kb(page, title: str) -> None:
    btn = page.locator(f"button.goal__del[aria-label='Goal actions: {title}']").first
    btn.scroll_into_view_if_needed()
    page.wait_for_timeout(60)
    btn.focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".menu button", timeout=8000)


def wait_goal_section(page, title: str, section_label: str, timeout: int = 8000) -> None:
    page.wait_for_function(
        """(a) => {
          const rows = [...document.querySelectorAll('.goal-row')];
          return rows.some((r) => {
            const t = (r.querySelector('.g__title')?.textContent || '').trim();
            const s = (r.parentElement?.querySelector('.section__title--goal')?.textContent || '').trim();
            return t === a[0] && s === a[1];
          });
        }""",
        arg=[title, section_label],
        timeout=timeout,
    )


def run_combo(browser, width: int, height: int, dark: bool) -> None:
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    mobile = width <= 767
    env = Env(steps=[{"role": "assistant", "content": "ok"}])
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile,
        bypass_csp=True,
        service_workers="block",
        color_scheme="dark" if dark else "light",
    )
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    try:
        env.start()
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=30000)

        # Seed Goals & Tracking rows through real POST /api/goals
        page.evaluate("""async () => {
          for (const g of [
            {title: 'Alpha Goal', subtitle: 'Goal one', section: 'goal', done: false},
            {title: 'Beta Goal', subtitle: 'Goal two', section: 'goal', done: false},
            {title: 'Gamma Track', subtitle: 'Tracking one', section: 'tracking', done: false},
          ]) {
            await fetch('/api/goals', {
              method: 'POST',
              headers: {'content-type': 'application/json'},
              body: JSON.stringify(g),
            });
          }
        }""")
        page.evaluate("nav('goals')")
        page.wait_for_function("() => document.querySelectorAll('.goal-row').length === 3",
                               timeout=15000)

        # 1. Move to Tracking via keyboard -> focus moved goal's .goal__del in Tracking
        open_goal_menu_kb(page, "Alpha Goal")
        mv = page.locator(".menu button", has_text="Move to Tracking").first
        mv.focus()
        page.keyboard.press("Enter")
        wait_goal_section(page, "Alpha Goal", "Tracking")
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        check(f"1. [{label}] Move to Tracking via keyboard focuses moved goal .goal__del",
              not st["body"] and "goal__del" in st["cls"]
              and st["rowTitle"] == "Alpha Goal" and st["secTitle"] == "Tracking"
              and st["visible"] and st["unobscured"],
              st)
        shot(page, "move-to-tracking", width, dark)

        # 2. Move to Goals via keyboard -> focus moved goal's .goal__del in Goals
        open_goal_menu_kb(page, "Alpha Goal")
        mv = page.locator(".menu button", has_text="Move to Goals").first
        mv.focus()
        page.keyboard.press("Enter")
        wait_goal_section(page, "Alpha Goal", "Goals")
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        check(f"2. [{label}] Move to Goals via keyboard focuses moved goal .goal__del",
              not st["body"] and "goal__del" in st["cls"]
              and st["rowTitle"] == "Alpha Goal" and st["secTitle"] == "Goals"
              and st["visible"] and st["unobscured"],
              st)
        shot(page, "move-to-goals", width, dark)

        # 3. Delayed Move POST does not steal focus moved outside Goals (.tab[data-tab='feed'])
        page.evaluate("""() => {
          const orig = window.fetch;
          window._origFetch230 = orig;
          window.fetch = async (...args) => {
            const url = String(args[0] || '');
            const method = (args[1]?.method || 'GET').toUpperCase();
            if (url.includes('/api/goals/') && method === 'POST' && !window._moveHeldDone) {
              window._moveHeld = true;
              await new Promise((r) => { window._releaseMove = r; });
              window._moveHeldDone = true;
            }
            return orig(...args);
          };
        }""")
        open_goal_menu_kb(page, "Beta Goal")
        mv = page.locator(".menu button", has_text="Move to Tracking").first
        mv.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => window._moveHeld === true", timeout=8000)
        page.locator(".tab[data-tab='feed']").focus()
        page.evaluate("() => window._releaseMove()")
        wait_goal_section(page, "Beta Goal", "Tracking")
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        page.evaluate("() => { window.fetch = window._origFetch230; }")
        check(f"3. [{label}] delayed Move does not steal focus moved to Feed tab",
              st["dataTab"] == "feed" and not st["body"],
              {"dataTab": st["dataTab"], "tag": st["tag"], "cls": st["cls"], "body": st["body"]})

        # 4. Add new goal via keyboard modal -> focuses new goal's .goal__del (visible, unobscured)
        add_btn = page.locator(".page-head__actions button").first
        add_btn.scroll_into_view_if_needed()
        add_btn.focus()
        page.keyboard.press("Enter")
        page.wait_for_selector(".modal__card input", timeout=8000)
        page.locator(".modal__card input[placeholder='Title']").fill("Delta New Goal")
        page.keyboard.press("Enter")
        page.wait_for_selector(".modal__card", state="detached", timeout=8000)
        wait_goal_section(page, "Delta New Goal", "Goals")
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"4. [{label}] keyboard Add goal focuses new goal .goal__del",
              not st["body"] and "goal__del" in st["cls"]
              and st["rowTitle"] == "Delta New Goal" and st["secTitle"] == "Goals"
              and st["visible"] and st["unobscured"],
              st)
        shot(page, "add-goal", width, dark)

        # 5. Failed Delete rollback -> row reinserted, error toast, focus back on row's .goal__del
        del_once = {"hit": False}

        def fail_delete(route):
            if route.request.method == "DELETE" and not del_once["hit"]:
                del_once["hit"] = True
                route.fulfill(status=500, content_type="application/json",
                              body='{"detail":"simulated goal delete failure"}')
            else:
                route.continue_()

        page.route("**/api/goals/*", fail_delete)
        open_goal_menu_kb(page, "Delta New Goal")
        del_btn = page.locator(".menu .danger").first
        del_btn.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelector('.menu .danger')?.textContent === 'Confirm delete?'",
                               timeout=5000)
        page.keyboard.press("Enter")
        page.wait_for_selector("#toasts .toast", timeout=8000)
        wait_goal_section(page, "Delta New Goal", "Goals")
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        page.unroute("**/api/goals/*", fail_delete)
        check(f"5. [{label}] failed Delete rollback reinserts row, alerts, and restores focus to .goal__del",
              del_once["hit"] and st["errorToasts"] >= 1 and st["rowCount"] == 4
              and not st["body"] and "goal__del" in st["cls"]
              and st["rowTitle"] == "Delta New Goal"
              and st["visible"] and st["unobscured"],
              st)
        shot(page, "delete-rollback", width, dark)
        clear_toasts(page)

        # 6. Delayed failed Delete rollback does not steal focus moved outside Goals
        page.evaluate("""() => {
          const orig = window.fetch;
          window._origFetchDel230 = orig;
          window.fetch = async (...args) => {
            const url = String(args[0] || '');
            const method = (args[1]?.method || 'GET').toUpperCase();
            if (url.includes('/api/goals/') && method === 'DELETE' && !window._delHeldDone) {
              window._delHeld = true;
              await new Promise((r) => { window._releaseDel = r; });
              window._delHeldDone = true;
              return new Response(JSON.stringify({detail: 'delayed delete failure'}), {
                status: 500, headers: {'content-type': 'application/json'},
              });
            }
            return orig(...args);
          };
        }""")
        open_goal_menu_kb(page, "Delta New Goal")
        del_btn = page.locator(".menu .danger").first
        del_btn.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelector('.menu .danger')?.textContent === 'Confirm delete?'",
                               timeout=5000)
        page.keyboard.press("Enter")
        page.wait_for_function("() => window._delHeld === true", timeout=8000)
        page.locator(".tab[data-tab='feed']").focus()
        page.evaluate("() => window._releaseDel()")
        page.wait_for_selector("#toasts .toast", timeout=8000)
        wait_goal_section(page, "Delta New Goal", "Goals")
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        page.evaluate("() => { window.fetch = window._origFetchDel230; }")
        check(f"6. [{label}] delayed failed Delete rollback does not steal focus moved to Feed tab",
              st["errorToasts"] >= 1 and st["rowCount"] == 4 and st["dataTab"] == "feed" and not st["body"],
              {"dataTab": st["dataTab"], "cls": st["cls"], "rows": st["rowCount"], "errorToasts": st["errorToasts"]})

        check(f"7a. [{label}] zero page errors", not errors, errors[:3])
        check(f"7b. [{label}] zero horizontal overflow", st["overflow"] <= 0, st["overflow"])
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height, dark in ((375, 812, False), (375, 812, True),
                                    (1280, 800, False), (1280, 800, True)):
            try:
                run_combo(browser, width, height, dark)
            except Exception as exc:
                check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed",
                      False, str(exc).splitlines()[0])
        browser.close()

    failed = [name for name, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    sys.exit(1 if failed else 0)
