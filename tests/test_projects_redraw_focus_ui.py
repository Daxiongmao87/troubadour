"""Projects actions that redraw the view keep keyboard focus in Projects.

Expected values, written before running:

1. The seeded Projects view has a running project (Stop), a done project
   (Archive / Request changes), an archived project (Restore), a
   stakeholder-review project (Accept as done / Request changes / Stop)
   and another done project.
2. Archiving a done project while archived rows are hidden removes its
   row and moves focus off BODY to the visible recreated "Show archived"
   toggle; activating that toggle moves focus to the same toggle (now
   "Hide archived") with the archived rows shown.
3. Restoring an archived project with the keyboard moves focus off BODY
   to its visible `.list-item` row in its new active status group.
4. Hiding the archived list moves focus off BODY to the visible recreated
   "Show archived" toggle.
5. Stopping a running project moves focus off BODY to its visible
   `.list-item` row in the Cancelled group (Stop button gone).
6. Accept as done moves focus off BODY to the project's row in Done.
   Request changes opens the existing dialog, focuses the textarea,
   accepts typed words with Tab to "Send back" + Enter, closes the dialog
   and moves focus to the project's row in "Needs your agent".
7. No page errors or horizontal overflow at 375x812 light/dark and
   1280x800 light; focused targets are visible.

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

STATE_JS = r"""() => {
  const a = document.activeElement;
  const li = a && a.closest ? a.closest('.list-item') : null;
  const r = a ? a.getBoundingClientRect() : null;
  const clip = document.querySelector('.content').getBoundingClientRect();
  let group = null;
  if (li) {
    let n = li.previousElementSibling;
    while (n && !(n.classList && n.classList.contains('group-title'))) n = n.previousElementSibling;
    if (n) {
      const g = n.cloneNode(true);
      const cnt = g.querySelector('.group-title__count');
      if (cnt) cnt.remove();
      group = g.textContent.trim();
    }
  }
  return {
    body: a === document.body,
    tag: a ? a.tagName : null,
    cls: a && typeof a.className === 'string' ? a.className : '',
    text: a ? (a.textContent || '').trim().slice(0, 40) : '',
    rowTitle: li ? ((li.querySelector('.list-item__tool') || {}).textContent || '').trim() : null,
    group,
    toggle: !!(a && a.matches && a.matches('.group-title > .btn')
      && (a.textContent || '').includes('archived')),
    toggleText: a && a.matches && a.matches('.group-title > .btn') ? a.textContent.trim() : null,
    visible: !!(r && r.width > 0 && r.height > 0 && r.top >= clip.top
      && r.bottom <= clip.bottom && r.left >= 0 && r.right <= innerWidth),
    hasDialog: !!document.querySelector('.overlay [role="dialog"]'),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:280]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    now = time.time()
    run = store.project_add(uid, "Running job", "go", now)
    store.project_set(run["id"], {"status": "running", "next_check_at": now + 3600})
    done = store.project_add(uid, "Finished job", "shipped", now)
    store.project_set(done["id"], {"status": "done", "finished_at": now})
    arch = store.project_add(uid, "Archived job", "kept", now)
    store.project_set(arch["id"], {"status": "done", "finished_at": now})
    store.project_archive(uid, arch["id"])
    rev = store.project_add(uid, "Review job", "ship it", now)
    store.project_submit(rev["id"], {
        "summary": "Ready to ship.", "not_done": "",
        "evidence": ["ls"], "notes": [], "submitted_at": now}, now)
    done2 = store.project_add(uid, "Done two", "follow up", now)
    store.project_set(done2["id"], {"status": "done", "finished_at": now})
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def row(page, title):
    return page.locator(".list-item").filter(
        has=page.locator(f".list-item__tool:text-is('{title}')")).filter(
        has_not=page.locator(".project-archived__toggle")).first


def toggle(page, text):
    return page.locator(".group-title > .btn").filter(has_text=text).first


def activate(page, title, text):
    btn = row(page, title).locator(f"button:text-is('{text}')").first
    btn.scroll_into_view_if_needed()
    page.wait_for_timeout(120)
    btn.focus()
    page.keyboard.press("Enter")


def wait_group(page, title, group, present=True, timeout=8000):
    page.wait_for_function(
        """([title, group, present]) => {
          const li = [...document.querySelectorAll('.list-item')].find(li =>
            ((li.querySelector('.list-item__tool') || {}).textContent || '').trim() === title);
          if (!li) return !present;
          let n = li.previousElementSibling;
          while (n && !(n.classList && n.classList.contains('group-title'))) n = n.previousElementSibling;
          if (!n) return false;
          const c = n.cloneNode(true), cnt = c.querySelector('.group-title__count');
          if (cnt) cnt.remove();
          return present && c.textContent.trim() === group;
        }""", arg=[title, group, present], timeout=timeout)


def expect_row_focus(page, label, title, group, prefix):
    st = page.evaluate(STATE_JS)
    check(prefix, not st["body"] and st["visible"] and st["rowTitle"] == title
          and st["group"] == group,
          {"body": st["body"], "visible": st["visible"], "row": st["rowTitle"],
           "group": st["group"], "want": [title, group], "tag": st["tag"]})
    return st


def expect_toggle_focus(page, label, prefix, starts):
    st = page.evaluate(STATE_JS)
    check(prefix, not st["body"] and st["visible"] and st["toggle"]
          and (st["toggleText"] or "").startswith(starts),
          {"body": st["body"], "visible": st["visible"], "toggle": st["toggle"],
           "text": st["toggleText"], "want": starts})
    return st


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
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.locator(".tab[data-tab='projects']").click()
    page.wait_for_selector(".list-item[data-id]", timeout=15000)
    page.wait_for_timeout(500)

    # 2. Archive Finished job while archived rows are hidden.
    check(f"2. [{label}] finished and archived rows are seeded",
          row(page, "Finished job").count() == 1
          and toggle(page, "Show archived").count() == 1
          and row(page, "Archived job").count() == 0,
          {"finished": row(page, "Finished job").count(),
           "toggle": toggle(page, "Show archived").count(),
           "archived": row(page, "Archived job").count()})
    activate(page, "Finished job", "Archive")
    page.wait_for_function(
        """() => {
          const t = document.querySelector('.group-title > .btn');
          return t && t.textContent.trim().startsWith('Show archived (2)')
            && ![...document.querySelectorAll('.list-item')].some(li =>
              ((li.querySelector('.list-item__tool') || {}).textContent || '').trim()
                === 'Finished job');
        }""", timeout=8000)
    page.wait_for_timeout(250)
    expect_toggle_focus(page, label,
                        f"2. [{label}] Archive moves focus to the Show archived toggle",
                        "Show archived (2)")
    shot(page, "after-archive", width, dark)

    # 2b. Open archived rows with the keyboard; focus stays on the toggle.
    toggle(page, "Show archived").focus()
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => (document.querySelector('.group-title > .btn') || {}).textContent"
        "?.trim().startsWith('Hide archived (2)')", timeout=8000)
    page.wait_for_timeout(250)
    expect_toggle_focus(page, label,
                        f"2. [{label}] Show archived focuses the Hide archived toggle",
                        "Hide archived (2)")

    # 3. Restore Archived job with the keyboard.
    btn = row(page, "Archived job").locator("button:text-is('Restore')").first
    btn.scroll_into_view_if_needed()
    page.wait_for_timeout(120)
    btn.focus()
    page.keyboard.press("Enter")
    page.wait_for_function(
        """() => [...document.querySelectorAll('.list-item')].some(li =>
          ((li.querySelector('.list-item__tool') || {}).textContent || '').trim() === 'Archived job'
          && li.querySelector('.approval__actions')
          && ![...li.querySelectorAll('.approval__actions button')]
            .some(b => b.textContent.trim() === 'Restore'))""", timeout=8000)
    page.wait_for_timeout(250)
    expect_row_focus(page, label, "Archived job", "Done",
                     f"3. [{label}] Restore focuses the restored project row")
    shot(page, "after-restore", width, dark)

    # 4. Hide archived rows again with the keyboard.
    toggle(page, "Hide archived").focus()
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => (document.querySelector('.group-title > .btn') || {}).textContent"
        "?.trim().startsWith('Show archived (1)')", timeout=8000)
    page.wait_for_timeout(250)
    expect_toggle_focus(page, label,
                        f"4. [{label}] Hide archived moves focus to the Show archived toggle",
                        "Show archived (1)")

    # 5. Stop the running project.
    activate(page, "Running job", "Stop")
    wait_group(page, "Running job", "Cancelled")
    page.wait_for_timeout(250)
    st = expect_row_focus(page, label, "Running job", "Cancelled",
                          f"5. [{label}] Stop focuses the project row in Cancelled")
    check(f"5. [{label}] stopped project no longer offers Stop",
          row(page, "Running job").locator("button:text-is('Stop')").count() == 0, st["text"])
    shot(page, "after-stop", width, dark)

    # 6. Accept as done on the stakeholder-review project.
    activate(page, "Review job", "Accept as done")
    wait_group(page, "Review job", "Done")
    page.wait_for_timeout(250)
    expect_row_focus(page, label, "Review job", "Done",
                     f"6. [{label}] Accept as done focuses the project row in Done")
    shot(page, "after-accept", width, dark)

    # 7. Request changes on Done two through the existing dialog.
    activate(page, "Done two", "Request changes")
    page.wait_for_selector('.overlay [role="dialog"]', timeout=5000)
    st = page.evaluate(STATE_JS)
    check(f"7. [{label}] Request changes opens the dialog with the textarea focused",
          st["hasDialog"] and st["tag"] == "TEXTAREA", st)
    page.keyboard.type("Please add tests")
    page.keyboard.press("Tab")
    st = page.evaluate(STATE_JS)
    check(f"7. [{label}] Tab reaches Send back", st["text"] == "Send back", st["text"])
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => !document.querySelector('.overlay [role=\"dialog\"]')", timeout=5000)
    wait_group(page, "Done two", "Needs your agent")
    page.wait_for_timeout(250)
    expect_row_focus(page, label, "Done two", "Needs your agent",
                     f"7. [{label}] Request changes focuses the project row in Needs your agent")
    shot(page, "after-request-changes", width, dark)

    check(f"8. [{label}] no document horizontal overflow",
          page.evaluate(STATE_JS)["overflow"] <= 0, page.evaluate(STATE_JS)["overflow"])
    check(f"8. [{label}] no page errors", not errors, errors[:3])
    # A delayed action must not move focus back after the user has moved on.
    page.evaluate(r"""() => {
      const original = window.fetch;
      window.fetch = async (...args) => {
        const response = await original(...args);
        if (String(args[0]).match(/\/api\/projects\/[^/]+\/archive$/)) {
          window.testArchiveHeld = true;
          await new Promise(resolve => { window.releaseTestArchive = resolve; });
        }
        return response;
      };
    }""")
    activate(page, "Archived job", "Archive")
    page.wait_for_function("() => window.testArchiveHeld === true")
    feed_tab = page.locator(".tab[data-tab='feed']:visible").first
    feed_tab.focus()
    page.evaluate("() => window.releaseTestArchive()")
    page.wait_for_function("""() => ![...document.querySelectorAll('.list-item__tool')]
      .some(node => node.textContent.trim() === 'Archived job')""")
    check(f"9. [{label}] delayed Archive does not steal focus from the Feed tab",
          feed_tab.evaluate("node => document.activeElement === node"))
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
