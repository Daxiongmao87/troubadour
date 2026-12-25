"""Deciding an Approvals list request keeps keyboard focus in the list.

Expected values, written before running:

1. Approvals tab with three ordinary pending requests (Deny / Allow /
   Allow always buttons, pending chips). A failed decision request shows
   an error toast, keeps the actions and pending chip, and leaves focus
   on the clicked Deny button.
2. Keyboard Deny on the first pending row removes its action buttons and
   sets its chip to "denied" / chip--deny; focus moves off BODY to the
   next pending row's first action button (visible).
3. Keyboard Allow on the next pending row sets "allowed" / chip--allow and
   moves focus to the last pending row's first action button.
4. Keyboard Allow always on the last pending row sets "always allowed" /
   chip--always; no pending actions remain and focus lands on the decided
   row itself (visible, tabIndex -1), off BODY.
5. No page errors and no horizontal overflow at 375x812 light/dark and
   1280x800 light.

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

PURPOSES = ["Approval one", "Approval two", "Approval three"]

ROWS_JS = r"""() => [...document.querySelectorAll('.list-item')].map(li => {
  const chip = li.querySelector('.chip');
  const acts = li.querySelector('.approval__actions');
  return {
    purpose: (li.querySelector('.list-item__sub') || {}).textContent?.trim() || '',
    chip: chip ? chip.textContent.trim() : '',
    chipClass: chip ? chip.className : '',
    actions: acts ? 1 : 0,
    buttons: acts ? [...acts.querySelectorAll('button')].map(b => b.textContent.trim()) : [],
  };
})"""

STATE_JS = r"""() => {
  const a = document.activeElement;
  const li = a && a.closest ? a.closest('.list-item') : null;
  const r = a ? a.getBoundingClientRect() : null;
  return {
    body: a === document.body,
    tag: a ? a.tagName : null,
    text: a ? (a.textContent || '').trim().slice(0, 40) : '',
    cls: a && typeof a.className === 'string' ? a.className : '',
    tabIndex: a ? a.tabIndex : null,
    purpose: li ? ((li.querySelector('.list-item__sub') || {}).textContent || '').trim() : null,
    visible: !!(r && r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
      && r.top < innerHeight && r.left < innerWidth),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:280]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def row(page, purpose):
    return page.locator(".list-item").filter(
        has=page.locator(f".list-item__sub:text-is('{purpose}')")).first


def button(page, purpose, text):
    return row(page, purpose).locator(f".approval__actions button:text-is('{text}')")


def activate(page, purpose, text):
    btn = button(page, purpose, text)
    btn.scroll_into_view_if_needed()
    page.wait_for_timeout(120)
    btn.focus()
    page.keyboard.press("Enter")


def wait_resolved(page, purpose, label):
    page.wait_for_function(
        """([purpose, label]) => {
          const li = [...document.querySelectorAll('.list-item')].find(li =>
            ((li.querySelector('.list-item__sub') || {}).textContent || '').trim() === purpose);
          return !!(li && !li.querySelector('.approval__actions')
            && li.querySelector('.chip')
            && li.querySelector('.chip').textContent.trim() === label);
        }""", arg=[purpose, label], timeout=6000)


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
    page.locator(".tab[data-tab='approvals']").click()
    page.wait_for_selector(".list-item", timeout=15000)
    page.wait_for_timeout(400)

    rows = page.evaluate(ROWS_JS)
    check(f"1. [{label}] three pending ordinary approvals with Deny/Allow/Allow always",
          len(rows) == 3 and all(r["actions"] == 1 and r["chip"] == "pending"
                                 and r["chipClass"].find("chip--pending") >= 0
                                 and r["buttons"] == ["Deny", "Allow", "Allow always"]
                                 for r in rows), rows)

    # 1. Failed decision keeps the actions/pending chip and the clicked button.
    first = rows[0]["purpose"]
    failed = {"once": False}

    def fail_once(route, request):
        if request.method == "POST" and not failed["once"]:
            failed["once"] = True
            route.fulfill(status=500, content_type="application/json",
                          body='{"detail":"simulated failure"}')
        else:
            route.continue_()

    page.route("**/api/approvals/*", fail_once)
    activate(page, first, "Deny")
    page.wait_for_selector("#toasts .toast--error", timeout=5000)
    page.wait_for_timeout(250)
    st = page.evaluate(STATE_JS)
    after_fail = page.evaluate(ROWS_JS)
    first_row = next(r for r in after_fail if r["purpose"] == first)
    check(f"1. [{label}] failed decision keeps pending chip, actions and error toast",
          first_row["chip"] == "pending" and first_row["actions"] == 1
          and first_row["buttons"] == ["Deny", "Allow", "Allow always"],
          first_row)
    check(f"1. [{label}] failed decision leaves focus on the clicked Deny button",
          not st["body"] and st["visible"] and st["text"] == "Deny"
          and st["purpose"] == first,
          {"body": st["body"], "text": st["text"], "purpose": st["purpose"]})
    page.unroute("**/api/approvals/*", fail_once)
    page.locator("#toasts .toast--error").click()
    page.wait_for_timeout(200)

    # 2-4. Keyboard chain: Deny -> Allow -> Allow always.
    steps = [("Deny", "denied", "chip--deny"),
             ("Allow", "allowed", "chip--allow"),
             ("Allow always", "always allowed", "chip--always")]
    for i, (action, decision_label, chip_class) in enumerate(steps):
        before = [r for r in page.evaluate(ROWS_JS) if r["actions"] == 1]
        purpose = before[0]["purpose"]
        next_purpose = before[1]["purpose"] if len(before) > 1 else None
        activate(page, purpose, action)
        wait_resolved(page, purpose, decision_label)
        page.wait_for_timeout(250)
        rows_after = page.evaluate(ROWS_JS)
        resolved = next(r for r in rows_after if r["purpose"] == purpose)
        st = page.evaluate(STATE_JS)
        check(f"{i + 2}. [{label}] {action} sets {decision_label} / {chip_class} and removes actions",
              resolved["chip"] == decision_label and resolved["actions"] == 0
              and resolved["chipClass"].find(chip_class) >= 0, resolved)
        if next_purpose is not None:
            next_row = next(r for r in rows_after if r["purpose"] == next_purpose)
            check(f"{i + 2}. [{label}] {action} moves focus to the next pending row's first action button",
                  not st["body"] and st["visible"] and st["tag"] == "BUTTON"
                  and st["purpose"] == next_purpose and st["text"] == next_row["buttons"][0],
                  {"body": st["body"], "visible": st["visible"], "tag": st["tag"],
                   "purpose": st["purpose"], "text": st["text"],
                   "want": [next_purpose, next_row["buttons"][0]]})
        else:
            check(f"{i + 2}. [{label}] last decision lands on the decided row itself",
                  not st["body"] and st["visible"] and st["tag"] == "DIV"
                  and st["purpose"] == purpose and st["tabIndex"] == -1
                  and st["cls"].find("list-item") >= 0,
                  {"body": st["body"], "visible": st["visible"], "tag": st["tag"],
                   "purpose": st["purpose"], "tabIndex": st["tabIndex"], "cls": st["cls"]})
            shot(page, "after-last-decision", width, dark)
        if i == 0:
            shot(page, "after-first-decision", width, dark)

    final = page.evaluate(ROWS_JS)
    check(f"2. [{label}] no pending approvals remain",
          len(final) == 3 and all(r["actions"] == 0 for r in final),
          [(r["purpose"], r["chip"], r["actions"]) for r in final])
    check(f"5. [{label}] no document horizontal overflow",
          page.evaluate(STATE_JS)["overflow"] <= 0, page.evaluate(STATE_JS)["overflow"])
    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False)):
        env = Env(seed=seed).start()
        try:
            for purpose in PURPOSES:
                env.store.approvals_create(env.uid, env.chat, "fs.write", "write",
                                           {}, purpose)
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
