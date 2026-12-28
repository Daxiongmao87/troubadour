"""Deleting a scheduled task or custom skill in Settings keeps keyboard focus.

Expected values, written before running:

1. Seeded Settings > Agent: scheduled tasks "Task A", "Task B", "Task C"
   and custom skills skill-a..skill-d (plus the built-in skills).
2. Keyboard Delete -> confirm on Task B leaves activeElement off BODY on
   Task C's Delete button (the row now at B's position); deleting Task C
   (now last) lands on Task A's Delete; deleting the last task, Task A,
   lands on the Add button (#cron-add).
3. Keyboard Delete -> Sure? on skill-b lands on skill-c's Delete; on
   skill-d (last position) lands on skill-c's Delete; on skill-c (last
   custom skill) lands on a remaining built-in row's visible button,
   never BODY.
4. A DELETE still in flight when the user moves focus to a Settings rail
   button does not move focus back (no focus stealing).
5. No page errors or horizontal overflow at 375x812 and 1280x800,
   light and dark. The focused button is inside the viewport.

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
  const row = a && a.closest ? a.closest('.cron-row, .skill-row') : null;
  const title = row ? ((row.querySelector('.g__title') || row.querySelector('.g__main > div')
    || {}).textContent || '').trim() : null;
  return {
    body: a === document.body,
    id: a ? a.id : '',
    text: a ? (a.textContent || '').trim() : '',
    rowTitle: title,
    unobscured: !!(r && (() => {
      const h = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return h === a || (h && a.contains(h));
    })()),
    visible: !!(r && r.width > 0 && r.height > 0 && r.top >= 0
      && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:280]}")


def seed(store, uid, anchor):
    from agentcore import skills

    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    for t in ("Task A", "Task B", "Task C"):
        store.cron_add(uid, t, "86400")
    for s in ("skill-a", "skill-b", "skill-c", "skill-d"):
        skills.write_skill(Path(os.environ["TROUBADOUR_SANDBOX_ROOT"]), uid,
                           s, f"{s} description", f"# {s}\nbody")
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def cron_row(page, title):
    return page.locator(".cron-row").filter(
        has=page.locator(f".g__title:text-is('{title}')")).first


def skill_row(page, sid):
    return page.locator(".skill-row").filter(
        has=page.locator(f".g__main > div:text-is('{sid}')")).first


def delete_cron(page, title):
    btn = cron_row(page, title).locator("[data-action=delete]")
    btn.scroll_into_view_if_needed()
    page.wait_for_timeout(120)
    btn.focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".overlay [role=dialog]", timeout=5000)
    page.locator(".modal__row button:text-is('Delete')").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".overlay [role=dialog]", state="detached", timeout=5000)
    page.wait_for_function(
        "t => ![...document.querySelectorAll('.cron-row .g__title')]"
        ".some(n => n.textContent === t)", arg=title, timeout=8000)
    page.wait_for_timeout(300)


def delete_skill(page, sid):
    btn = skill_row(page, sid).locator(".btn--danger-ghost")
    btn.scroll_into_view_if_needed()
    page.wait_for_timeout(120)
    btn.focus()
    page.keyboard.press("Enter")          # arms: Sure?
    page.keyboard.press("Enter")          # confirms
    page.wait_for_function(
        "s => ![...document.querySelectorAll('.skill-row .g__main > div:first-child')]"
        ".some(n => n.textContent === s)", arg=sid, timeout=8000)
    page.wait_for_timeout(300)


def expect(page, name, want_title=None, want_id=None):
    st = page.evaluate(STATE_JS)
    ok = (not st["body"] and st["visible"] and st["unobscured"]
          and (want_title is None or st["rowTitle"] == want_title)
          and (want_id is None or st["id"] == want_id))
    check(name, ok, {"state": st, "want": want_title or want_id})


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=width <= 767, bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.evaluate("nav('settings')")
    page.wait_for_selector(".settings-nav", timeout=15000)
    page.locator(".settings-nav button:text-is('Agent')").click()
    page.wait_for_selector(".cron-row", timeout=15000)
    page.wait_for_selector(".skill-row .btn--danger-ghost", timeout=15000)
    page.wait_for_timeout(500)

    # 2. Scheduled tasks.
    delete_cron(page, "Task B")
    expect(page, f"2. [{label}] deleting Task B focuses Task C's Delete", "Task C")
    shot(page, "after-cron-delete", width, dark)
    delete_cron(page, "Task C")
    expect(page, f"2. [{label}] deleting last-position Task C focuses Task A's Delete", "Task A")

    delete_cron(page, "Task A")
    expect(page, f"2. [{label}] deleting the only remaining task focuses the Add button",
           want_id="cron-add")
    shot(page, "after-last-cron-delete", width, dark)

    # 3. Custom skills.
    delete_skill(page, "skill-b")
    expect(page, f"3. [{label}] deleting skill-b focuses skill-c's Delete", "skill-c")
    shot(page, "after-skill-delete", width, dark)

    # 4. A DELETE still in flight must not steal focus the user moved away.
    page.evaluate("""() => {
      const original = window.fetch;
      window.fetch = async (...args) => {
        const opts = args[1] || {};
        if (String(args[0]).match(/\\/api\\/skills\\/skill-a$/) && opts.method === 'DELETE') {
          window.testHeld = true;
          await new Promise(resolve => { window.releaseTest = resolve; });
        }
        return original(...args);
      };
    }""")
    btn = skill_row(page, "skill-a").locator(".btn--danger-ghost")
    btn.focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    page.wait_for_function("() => window.testHeld === true")
    rail = page.locator(".settings-nav button").first
    rail.focus()
    page.evaluate("() => window.releaseTest()")
    page.wait_for_function(
        "() => ![...document.querySelectorAll('.skill-row .g__main > div:first-child')]"
        ".some(n => n.textContent === 'skill-a')", timeout=8000)
    page.wait_for_timeout(300)
    check(f"4. [{label}] in-flight skill Delete does not steal focus from the Settings rail",
          rail.evaluate("n => document.activeElement === n"))

    delete_skill(page, "skill-d")
    expect(page, f"3. [{label}] deleting last-position skill-d focuses skill-c's Delete", "skill-c")
    delete_skill(page, "skill-c")
    st = page.evaluate(STATE_JS)
    check(f"3. [{label}] deleting the last custom skill lands on a remaining skill row's button",
          st["rowTitle"] is not None and not st["body"] and st["visible"] and st["unobscured"], st)

    st = page.evaluate(STATE_JS)
    check(f"5. [{label}] no document horizontal overflow", st["overflow"] <= 0, st["overflow"])
    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False), (1280, 800, True)):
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
