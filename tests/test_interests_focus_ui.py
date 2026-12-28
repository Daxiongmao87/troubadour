"""Settings -> Interests: keyboard focus retention across Add, Remove and Show all.

Expected values, written before running:

1. Removing a middle row via keyboard (focus its Remove, Enter) drops focus
   onto the next VISIBLE row's Remove button - never document.body - and the
   removed row is gone.
2. Removing the last VISIBLE row while hidden rows remain focuses the
   previous visible row's Remove button; hidden rows stay hidden.
3. A failed Remove (simulated 500) keeps the row, shows a `.toast--error`
   alert, and returns focus to that row's (re-enabled) Remove button.
4. Show all (keyboard Enter) reveals every row, removes the button, and
   focuses the first newly revealed row's control - visible and unobscured.
5. Removing every row shows the empty-state hint and focuses
   `#interest-add-input` instead of dropping to the body.
6. Adding a topic via keyboard lists it and leaves focus on
   `#interest-add-input`, ready for the next topic.
7. A failed Add shows the error toast, lists nothing new, and returns focus
   to `#interest-add-input`.
8. A delayed Add response does not steal focus back if the user already moved
   it outside the Interests section (e.g. to `#cron-add`).
9. Zero page errors and zero horizontal overflow at 375x812 light/dark and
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

TOPICS = tuple(f"Focus topic {i:02d}" for i in range(1, 9))

STATE_JS = r"""() => {
  const a = document.activeElement;
  const r = a ? a.getBoundingClientRect() : null;
  const clip = document.querySelector('.content')?.getBoundingClientRect();
  const panel = document.querySelector('.settings-interests');
  const row = a && a.closest ? a.closest('.interest-row') : null;
  const rowTopic = row ? (row.querySelector('.interest-row__topic')?.textContent || '').trim() : null;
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
    aria: a && a.getAttribute ? (a.getAttribute('aria-label') || '') : '',
    inPanel: !!(panel && a && panel.contains(a)),
    rowTopic,
    visible,
    unobscured,
    toasts,
    errorToasts: toasts.filter((t) => t.isError && t.role === 'alert').length,
    rowCount: document.querySelectorAll('.interest-row').length,
    hiddenCount: document.querySelectorAll('.interest-row[hidden]').length,
    emptyHint: !!document.querySelector('.interest-list .field__hint'),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def row_by_topic(page, topic):
    return page.locator(".interest-row").filter(
        has=page.locator(f".interest-row__topic:text-is('{topic}')")).first


def press_remove(page, row):
    btn = row.locator("button[aria-label^='Remove interest']")
    btn.scroll_into_view_if_needed()
    page.wait_for_timeout(80)
    btn.focus()
    page.keyboard.press("Enter")


def wait_topic(page, topic, present=True, timeout=8000):
    page.wait_for_function(
        """(a) => [...document.querySelectorAll('.interest-row__topic')]
             .some((n) => n.textContent.trim() === a[0]) === a[1]""",
        arg=[topic, present], timeout=timeout)


def wait_rows(page, count, timeout=8000):
    page.wait_for_function(
        "(n) => document.querySelectorAll('.interest-row').length === n",
        arg=count, timeout=timeout)


def visible_topics(page):
    return page.evaluate(
        """() => [...document.querySelectorAll('.interest-row:not([hidden]) .interest-row__topic')]
             .map((n) => n.textContent.trim())""")


def clear_toasts(page):
    page.evaluate("() => { const b = document.querySelector('#toasts'); if (b) b.textContent = ''; }")


def run_combo(browser, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    mobile = width <= 767
    env = Env(steps=[{"role": "assistant", "content": "ok"}])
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

        # Seed 8 interests through the real endpoint so the list renders with
        # 6 visible rows, hidden overflow rows, and a Show all button.
        page.evaluate(
            """async (topics) => {
              for (const t of topics) {
                await fetch('/api/interests', { method: 'POST',
                  headers: { 'content-type': 'application/json' },
                  body: JSON.stringify({ topic: t }) });
              }
            }""", list(TOPICS))
        page.evaluate("nav('settings')")
        page.wait_for_selector(".interest-row", timeout=15000)
        wait_rows(page, 8)
        page.wait_for_selector(".interest-list__all", timeout=15000)
        page.wait_for_timeout(300)

        vt = visible_topics(page)
        assert len(vt) == 6, vt

        # 1. Remove a middle visible row -> focus the next visible row's Remove.
        mid, nxt = vt[1], vt[2]
        press_remove(page, row_by_topic(page, mid))
        wait_topic(page, mid, present=False)
        wait_rows(page, 7)
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"1. [{label}] Remove middle row focuses the next visible row's Remove",
              not st["body"] and st["inPanel"] and st["text"] == "Remove"
              and st["rowTopic"] == nxt and st["visible"] and st["unobscured"],
              {"rowTopic": st["rowTopic"], "want": nxt, "body": st["body"],
               "tag": st["tag"], "visible": st["visible"], "unobscured": st["unobscured"]})
        shot(page, "remove-middle", width, dark)

        # 2. Remove the last visible row while hidden rows remain -> focus the
        #    previous visible row's Remove; hidden rows stay hidden.
        vt2 = visible_topics(page)
        last, prev = vt2[-1], vt2[-2]
        press_remove(page, row_by_topic(page, last))
        wait_topic(page, last, present=False)
        wait_rows(page, 6)
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"2. [{label}] Remove last visible row (hidden remain) focuses the previous visible row's Remove",
              st["hiddenCount"] == 2 and not st["body"] and st["inPanel"]
              and st["text"] == "Remove" and st["rowTopic"] == prev
              and st["visible"] and st["unobscured"],
              {"rowTopic": st["rowTopic"], "want": prev, "hidden": st["hiddenCount"],
               "body": st["body"], "visible": st["visible"], "unobscured": st["unobscured"]})

        # 3. Failed Remove: row stays, error toast, focus returns to its Remove.
        vt3 = visible_topics(page)
        target = vt3[1]
        failed_del = {"once": False}

        def fail_delete(route):
            if route.request.method == "DELETE" and not failed_del["once"]:
                failed_del["once"] = True
                route.fulfill(status=500, content_type="application/json",
                              body='{"detail":"simulated interest delete failure"}')
            else:
                route.continue_()

        page.route("**/api/interests/*", fail_delete)
        press_remove(page, row_by_topic(page, target))
        page.wait_for_selector("#toasts .toast", timeout=6000)
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        page.unroute("**/api/interests/*", fail_delete)
        check(f"3. [{label}] failed Remove keeps the row, alerts, and refocuses its Remove button",
              failed_del["once"] and st["errorToasts"] >= 1 and st["rowCount"] == 6
              and not st["body"] and st["inPanel"] and st["text"] == "Remove"
              and st["rowTopic"] == target
              and st["aria"].startswith("Remove interest"),
              {"toasts": st["toasts"], "rowTopic": st["rowTopic"], "want": target,
               "body": st["body"], "rows": st["rowCount"]})
        shot(page, "remove-failure", width, dark)
        clear_toasts(page)

        # 4. Show all (keyboard) reveals every row and focuses the first
        #    newly revealed row's control, visible and unobscured.
        first_hidden = page.evaluate(
            "() => (document.querySelector('.interest-row[hidden] .interest-row__topic')?.textContent || '').trim()")
        all_btn = page.locator(".interest-list__all")
        all_btn.scroll_into_view_if_needed()
        page.wait_for_timeout(80)
        all_btn.focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            "() => document.querySelectorAll('.interest-row[hidden]').length === 0", timeout=8000)
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"4. [{label}] Show all reveals every row and focuses the first revealed row's control",
              first_hidden and st["hiddenCount"] == 0 and st["rowCount"] == 6
              and not page.locator(".interest-list__all").count()
              and not st["body"] and st["inPanel"] and st["rowTopic"] == first_hidden
              and ((st["tag"] == "BUTTON" and st["text"] == "Remove") or st["tag"] == "SUMMARY")
              and st["visible"] and st["unobscured"],
              {"rowTopic": st["rowTopic"], "want": first_hidden, "tag": st["tag"],
               "text": st["text"], "body": st["body"], "visible": st["visible"],
               "unobscured": st["unobscured"]})
        shot(page, "show-all", width, dark)

        # 5. Remove every remaining row -> empty-state hint and focus on the
        #    add input instead of the body. Wait for each delete to land
        #    before pressing the next, or the next press grabs a row whose
        #    removal is still in flight ("not attached to the DOM").
        remaining = page.evaluate(
            "() => document.querySelectorAll('.interest-row').length")
        while remaining > 0:
            press_remove(page, page.locator(".interest-row").first)
            remaining -= 1
            page.wait_for_function(
                "(k) => document.querySelectorAll('.interest-row').length === k",
                arg=remaining, timeout=8000)
        page.wait_for_timeout(300)
        st = page.evaluate(STATE_JS)
        check(f"5. [{label}] removing every row shows the empty hint and focuses the add input",
              st["rowCount"] == 0 and st["emptyHint"]
              and not st["body"] and st["id"] == "interest-add-input" and st["inPanel"],
              {"id": st["id"], "body": st["body"], "rows": st["rowCount"],
               "emptyHint": st["emptyHint"]})
        shot(page, "empty-after-removes", width, dark)

        # 6. Add via keyboard -> the row is listed and focus stays on the input.
        add_input = page.locator("#interest-add-input")
        add_input.scroll_into_view_if_needed()
        add_input.fill("Focus added topic")
        page.keyboard.press("Enter")
        wait_topic(page, "Focus added topic")
        wait_rows(page, 1)
        page.wait_for_timeout(400)
        st = page.evaluate(STATE_JS)
        check(f"6. [{label}] keyboard Add lists the topic and keeps focus on the add input",
              not st["body"] and st["id"] == "interest-add-input" and st["inPanel"]
              and st["rowCount"] == 1,
              {"id": st["id"], "body": st["body"], "rows": st["rowCount"]})
        shot(page, "add-focus", width, dark)

        # 7. Failed Add -> error toast, nothing listed, focus back on the input.
        failed_post = {"once": False}

        def fail_post(route):
            if route.request.method == "POST" and not failed_post["once"]:
                failed_post["once"] = True
                route.fulfill(status=500, content_type="application/json",
                              body='{"detail":"simulated interest add failure"}')
            else:
                route.continue_()

        page.route("**/api/interests", fail_post)
        add_input.fill("Will fail topic")
        page.keyboard.press("Enter")
        page.wait_for_selector("#toasts .toast", timeout=6000)
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        page.unroute("**/api/interests", fail_post)
        check(f"7. [{label}] failed Add alerts, lists nothing, and refocuses the add input",
              failed_post["once"] and st["errorToasts"] >= 1 and st["rowCount"] == 1
              and not st["body"] and st["id"] == "interest-add-input" and st["inPanel"],
              {"toasts": st["toasts"], "rows": st["rowCount"], "id": st["id"],
               "body": st["body"]})
        shot(page, "add-failure", width, dark)
        clear_toasts(page)

        # 8. Delayed Add response does not steal focus moved to #cron-add.
        page.evaluate(
            """() => {
              const orig = window.fetch;
              window.fetch = async (...args) => {
                const res = await orig(...args);
                if (String(args[0]).includes('/api/interests') && args[1]?.method === 'POST') {
                  window.addPostHeld = true;
                  await new Promise((r) => { window.releaseAddPost = r; });
                }
                return res;
              };
            }""")
        add_input.fill("Held topic")
        page.keyboard.press("Enter")
        page.wait_for_function("() => window.addPostHeld === true", timeout=8000)
        cron_add = page.locator("#cron-add")
        cron_add.scroll_into_view_if_needed()
        cron_add.focus()
        page.evaluate("() => window.releaseAddPost()")
        wait_topic(page, "Held topic")
        wait_rows(page, 2)
        page.wait_for_timeout(400)
        st = page.evaluate(STATE_JS)
        check(f"8. [{label}] delayed Add does not steal focus moved to #cron-add",
              st["id"] == "cron-add" and st["rowCount"] == 2,
              {"id": st["id"], "rows": st["rowCount"]})

        check(f"9a. [{label}] no page errors", not errors, errors[:3])
        check(f"9b. [{label}] no horizontal overflow", st["overflow"] <= 0, st["overflow"])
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