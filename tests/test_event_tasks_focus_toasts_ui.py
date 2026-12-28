"""Settings -> Event tasks: alert error toasts and keyboard focus retention.

Expected values, written before running:

1. Simulated API failures on Event task Pause/Resume/Delete and Test render a
   `.toast--error` alert with `role="alert"` and record an entry in
   `state.errors` (instead of a plain non-error toast).
2. Activating Refresh, Pause, Resume, confirmed Test, and confirmed Delete via
   keyboard keeps `document.activeElement` off `document.body` on the expected
   visible, unobscured control inside `.event-tasks`:
   - Refresh -> recreated Refresh button
   - Pause / Resume -> same task's recreated Resume / Pause button
   - Confirmed Test -> same task's recreated Test button
   - Confirmed Delete -> adjacent remaining task's Delete button (next, else
     previous), or recreated Refresh button when the last task is deleted
   - Cancel / Escape from Test or Delete confirm dialogs returns focus to the
     triggering button.
3. A delayed response does not steal focus back if the user has already moved
   focus outside `.event-tasks` (e.g., to `#cron-add`).
4. Zero page errors and zero horizontal overflow at 375x812 light/dark and
   1280x800 light/dark.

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

TASKS = ("First event watch", "Second event watch", "Third event watch")


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(db, uid, _chat):
    db.claim_greeting(uid)
    for prompt in TASKS:
        db.trigger_create(uid, prompt)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


STATE_JS = r"""() => {
  const a = document.activeElement;
  const r = a ? a.getBoundingClientRect() : null;
  const clip = document.querySelector('.content')?.getBoundingClientRect();
  const panel = document.querySelector('.event-tasks');
  const card = a && a.closest ? a.closest('.event-task') : null;
  const title = card ? (card.querySelector('strong')?.textContent || '').trim() : null;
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
    id: a ? a.id : '',
    text: a ? (a.textContent || '').trim().slice(0, 40) : '',
    inPanel: !!(panel && a && panel.contains(a)),
    taskTitle: title,
    visible,
    unobscured,
    toasts,
    errorToasts: toasts.filter((t) => t.isError && t.role === 'alert').length,
    errorLogCount: typeof state !== 'undefined' && Array.isArray(state.errors)
      ? state.errors.length : -1,
    hasDialog: !!document.querySelector('.overlay [role="dialog"]'),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def task_card(page, title):
    return page.locator(".event-task").filter(
        has=page.locator(f"strong:text-is('{title}')")).first


def press_btn(page, loc):
    loc.scroll_into_view_if_needed()
    page.wait_for_timeout(80)
    loc.focus()
    page.keyboard.press("Enter")


def clear_toasts(page):
    page.evaluate("() => { const b = document.querySelector('#toasts'); if (b) b.textContent = ''; }")


def run_combo(browser, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    mobile = width <= 767
    env = Env(seed=seed, steps=[{"content": "Sample received [notify: none]"}])
    (env.tmp / "sand" / str(env.uid) / "config").mkdir(parents=True, exist_ok=True)
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile, bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    try:
        env.start()
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=30000)
        page.evaluate("nav('settings')")
        page.wait_for_selector(".event-task", timeout=15000)
        page.wait_for_timeout(300)

        # 1a. Simulated failure on Pause emits .toast--error with role="alert" and logs error.
        err_before = page.evaluate("() => state.errors.length")
        failed_put = {"once": False}

        def fail_put(route):
            if route.request.method == "PUT" and not failed_put["once"]:
                failed_put["once"] = True
                route.fulfill(status=500, content_type="application/json",
                              body='{"detail":"simulated trigger put failure"}')
            else:
                route.continue_()

        page.route("**/api/triggers/*", fail_put)
        press_btn(page, task_card(page, TASKS[0]).get_by_role("button", name="Pause"))
        page.wait_for_selector("#toasts .toast", timeout=6000)
        page.wait_for_timeout(150)
        st = page.evaluate(STATE_JS)
        page.unroute("**/api/triggers/*", fail_put)
        check(f"1a. [{label}] failed Pause shows .toast--error with role=alert and logs state.errors",
              failed_put["once"] and st["errorToasts"] >= 1
              and st["errorLogCount"] > err_before
              and not st["body"] and st["inPanel"] and st["taskTitle"] == TASKS[0]
              and st["text"] == "Pause",
              {"toasts": st["toasts"], "errLog": (err_before, st["errorLogCount"]),
               "body": st["body"], "text": st["text"], "task": st["taskTitle"]})
        shot(page, "event-tasks-error-toast", width, dark)
        clear_toasts(page)

        # 1b. Simulated failure on confirmed Test emits .toast--error with role="alert".
        err_before = page.evaluate("() => state.errors.length")
        failed_test = {"once": False}

        def fail_test(route):
            if route.request.method == "POST" and not failed_test["once"]:
                failed_test["once"] = True
                route.fulfill(status=500, content_type="application/json",
                              body='{"detail":"simulated trigger test failure"}')
            else:
                route.continue_()

        page.route("**/api/triggers/*/test", fail_test)
        press_btn(page, task_card(page, TASKS[0]).get_by_role("button", name="Test", exact=True))
        page.wait_for_selector('.overlay [role="dialog"]', timeout=5000)
        page.locator('.overlay [role="dialog"]').get_by_role("button", name="Run test").focus()
        page.keyboard.press("Enter")
        page.wait_for_selector("#toasts .toast", timeout=6000)
        page.wait_for_timeout(150)
        st = page.evaluate(STATE_JS)
        page.unroute("**/api/triggers/*/test", fail_test)
        check(f"1b. [{label}] failed Test shows .toast--error with role=alert and logs state.errors",
              failed_test["once"] and st["errorToasts"] >= 1
              and st["errorLogCount"] > err_before
              and not st["body"] and st["inPanel"] and st["taskTitle"] == TASKS[0]
              and st["text"] == "Test",
              {"toasts": st["toasts"], "errLog": (err_before, st["errorLogCount"]),
               "body": st["body"], "text": st["text"], "task": st["taskTitle"]})
        clear_toasts(page)

        # 2a. Keyboard Refresh keeps focus on recreated Refresh button.
        press_btn(page, page.locator(".event-tasks__head").get_by_role("button", name="Refresh"))
        page.wait_for_timeout(300)
        st = page.evaluate(STATE_JS)
        check(f"2a. [{label}] Refresh keeps focus on recreated Refresh button",
              not st["body"] and st["inPanel"] and st["text"] == "Refresh"
              and st["visible"] and st["unobscured"], st)

        # 2b. Keyboard Pause keeps focus on same task's recreated Resume button.
        press_btn(page, task_card(page, TASKS[0]).get_by_role("button", name="Pause"))
        page.wait_for_function(
            """(title) => {
              const c = [...document.querySelectorAll('.event-task')]
                .find((n) => (n.querySelector('strong')?.textContent || '').trim() === title);
              return !!(c && [...c.querySelectorAll('button')].some((b) => b.textContent.trim() === 'Resume'));
            }""", arg=TASKS[0], timeout=8000)
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        check(f"2b. [{label}] Pause keeps focus on same task's Resume button",
              not st["body"] and st["inPanel"] and st["taskTitle"] == TASKS[0]
              and st["text"] == "Resume" and st["visible"] and st["unobscured"], st)
        shot(page, "event-tasks-after-pause", width, dark)

        # 2c. Keyboard Resume keeps focus on same task's recreated Pause button.
        page.keyboard.press("Enter")
        page.wait_for_function(
            """(title) => {
              const c = [...document.querySelectorAll('.event-task')]
                .find((n) => (n.querySelector('strong')?.textContent || '').trim() === title);
              return !!(c && [...c.querySelectorAll('button')].some((b) => b.textContent.trim() === 'Pause'));
            }""", arg=TASKS[0], timeout=8000)
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        check(f"2c. [{label}] Resume keeps focus on same task's Pause button",
              not st["body"] and st["inPanel"] and st["taskTitle"] == TASKS[0]
              and st["text"] == "Pause" and st["visible"] and st["unobscured"], st)

        # 2d. Test modal Escape returns focus to Test button; confirmed Test keeps focus on Test.
        press_btn(page, task_card(page, TASKS[0]).get_by_role("button", name="Test", exact=True))
        page.wait_for_selector('.overlay [role="dialog"]', timeout=5000)
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('.overlay [role=\"dialog\"]')", timeout=5000)
        page.wait_for_timeout(150)
        st = page.evaluate(STATE_JS)
        check(f"2d. [{label}] Escape from Test dialog returns focus to Test button",
              not st["body"] and st["inPanel"] and st["taskTitle"] == TASKS[0]
              and st["text"] == "Test", st)

        page.keyboard.press("Enter")
        page.wait_for_selector('.overlay [role="dialog"]', timeout=5000)
        page.locator('.overlay [role="dialog"]').get_by_role("button", name="Run test").focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => !document.querySelector('.overlay [role=\"dialog\"]')", timeout=5000)
        page.wait_for_selector("#toasts .toast", timeout=8000)
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"2e. [{label}] confirmed Test keeps focus on same task's Test button",
              not st["body"] and st["inPanel"] and st["taskTitle"] == TASKS[0]
              and st["text"] == "Test" and st["visible"] and st["unobscured"], st)
        clear_toasts(page)

        # 2f. Delete dialog Cancel returns focus; confirmed Delete moves to next, then previous, then Refresh.
        press_btn(page, task_card(page, TASKS[1]).get_by_role("button", name="Delete"))
        page.wait_for_selector('.overlay [role="dialog"]', timeout=5000)
        page.keyboard.press("Enter")  # Cancel is initially focused in confirmModal
        page.wait_for_function("() => !document.querySelector('.overlay [role=\"dialog\"]')", timeout=5000)
        page.wait_for_timeout(150)
        st = page.evaluate(STATE_JS)
        check(f"2f. [{label}] Cancel from Delete dialog returns focus to Delete button",
              not st["body"] and st["inPanel"] and st["taskTitle"] == TASKS[1]
              and st["text"] == "Delete", st)

        page.keyboard.press("Enter")
        page.wait_for_selector('.overlay [role="dialog"]', timeout=5000)
        page.locator('.overlay [role="dialog"]').get_by_role("button", name="Delete").focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            """(title) => ![...document.querySelectorAll('.event-task strong')]
              .some((n) => (n.textContent || '').trim() === title)""",
            arg=TASKS[1], timeout=8000)
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        check(f"2g. [{label}] Delete middle task focuses next task's Delete button",
              not st["body"] and st["inPanel"] and st["taskTitle"] == TASKS[2]
              and st["text"] == "Delete" and st["visible"] and st["unobscured"], st)
        shot(page, "event-tasks-after-delete", width, dark)

        # Delete last task (TASKS[2]) -> focuses previous remaining task (TASKS[0]) Delete button.
        page.keyboard.press("Enter")
        page.wait_for_selector('.overlay [role="dialog"]', timeout=5000)
        page.locator('.overlay [role="dialog"]').get_by_role("button", name="Delete").focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            """(title) => ![...document.querySelectorAll('.event-task strong')]
              .some((n) => (n.textContent || '').trim() === title)""",
            arg=TASKS[2], timeout=8000)
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        check(f"2h. [{label}] Delete last task focuses previous task's Delete button",
              not st["body"] and st["inPanel"] and st["taskTitle"] == TASKS[0]
              and st["text"] == "Delete" and st["visible"] and st["unobscured"], st)

        # 3. Delayed Pause response does not steal focus moved outside .event-tasks (#cron-add).
        page.evaluate("""() => {
          const orig = window.fetch;
          window.fetch = async (...args) => {
            const res = await orig(...args);
            if (String(args[0]).includes('/api/triggers/') && args[1]?.method === 'PUT') {
              window.eventPutHeld = true;
              await new Promise((r) => { window.releaseEventPut = r; });
            }
            return res;
          };
        }""")
        press_btn(page, task_card(page, TASKS[0]).get_by_role("button", name="Pause"))
        page.wait_for_function("() => window.eventPutHeld === true", timeout=8000)
        cron_add = page.locator("#cron-add")
        cron_add.scroll_into_view_if_needed()
        cron_add.focus()
        page.evaluate("() => window.releaseEventPut()")
        page.wait_for_function(
            """(title) => {
              const c = [...document.querySelectorAll('.event-task')]
                .find((n) => (n.querySelector('strong')?.textContent || '').trim() === title);
              return !!(c && [...c.querySelectorAll('button')].some((b) => b.textContent.trim() === 'Resume'));
            }""", arg=TASKS[0], timeout=8000)
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        check(f"3. [{label}] delayed Pause does not steal focus moved to #cron-add",
              st["id"] == "cron-add", {"id": st["id"], "text": st["text"], "inPanel": st["inPanel"]})

        # 2i. Delete the sole remaining task -> focuses recreated Refresh button.
        press_btn(page, task_card(page, TASKS[0]).get_by_role("button", name="Delete"))
        page.wait_for_selector('.overlay [role="dialog"]', timeout=5000)
        page.locator('.overlay [role="dialog"]').get_by_role("button", name="Delete").focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelectorAll('.event-task').length === 0", timeout=8000)
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        check(f"2i. [{label}] Delete final task focuses recreated Refresh button",
              not st["body"] and st["inPanel"] and st["text"] == "Refresh"
              and st["visible"] and st["unobscured"], st)

        check(f"4a. [{label}] no page errors", not errors, errors[:3])
        check(f"4b. [{label}] no horizontal overflow", st["overflow"] <= 0, st["overflow"])
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    os.environ.update(TROUBADOUR_EVENT_PAYLOAD_BYTES="512",
                      TROUBADOUR_EVENT_PENDING="2",
                      TROUBADOUR_EVENT_PER_MINUTE="10")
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
