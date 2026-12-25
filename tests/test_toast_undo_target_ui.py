"""The delete toast's Undo button meets touch/minimum target sizes.

Expected values, written before running:

1. At 320x568 light, 375x812 light/dark and 1280x800 light, the delete
   toast's `.toast__action` button measures >= 44x44 CSS px on mobile
   (<=767px) and >= 24x24 CSS px at 1280x800; it sits inside the toast
   and viewport without clipping, its text/background contrast is >= 4.5,
   and there is no horizontal overflow or page error.
2. Clicking or pressing Enter on the enlarged Undo restores the chat,
   clears the toast, sends no DELETE and keeps focus off BODY. In the
   375 light combo hovering the toast for 6s keeps it visible with no
   DELETE (#213 pause), then clicking Undo restores the chat; in the
   320 light combo an idle delete still fires at ~5s.
3. A non-action toast still dismisses on click (1280 combo).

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
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.chat_create(uid, "Side task", "side")
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


TOAST_JS = r"""() => {
  const b = document.querySelector('#toasts .toast__action');
  const t = document.querySelector('#toasts .toast');
  if (!b || !t) return {missing: true};
  const br = b.getBoundingClientRect();
  const tr = t.getBoundingClientRect();
  const cs = getComputedStyle(b);
  const ts = getComputedStyle(t);
  const parse = (s) => (s.match(/[\d.]+/g) || []).slice(0, 3).map(Number);
  const lum = (c) => {
    const v = c.map((x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2];
  };
  const L1 = lum(parse(cs.color)); const L2 = lum(parse(ts.backgroundColor));
  const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
  return {
    btn: [+br.width.toFixed(2), +br.height.toFixed(2)],
    toast: [+tr.width.toFixed(2), +tr.height.toFixed(2)],
    btnRect: [br.left, br.top, br.right, br.bottom].map((n) => +n.toFixed(2)),
    toastRect: [tr.left, tr.top, tr.right, tr.bottom].map((n) => +n.toFixed(2)),
    color: cs.color, bg: ts.backgroundColor, ratio: +ratio.toFixed(2),
    text: (b.textContent || '').trim(),
    vw: innerWidth, vh: innerHeight,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""

FOCUS_JS = r"""() => {
  const b = document.querySelector('#toasts .toast__action');
  const cs = b ? getComputedStyle(b) : null;
  const a = document.activeElement;
  return {
    activeIsUndo: !!(b && a === b),
    ring: !!(cs && ((cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0)
      || cs.boxShadow !== 'none')),
    body: a === document.body,
    cls: a && typeof a.className === 'string' ? a.className : '',
    inSidebar: !!(document.querySelector('.sidebar')
      && document.querySelector('.sidebar').contains(a)),
    tag: a ? a.tagName : null,
  };
}"""


def delete_side(page, width):
    if width <= 375:
        if not page.evaluate("() => document.querySelector('.sidebar').classList.contains('open')"):
            page.locator(".hamburger").click()
            page.wait_for_function(
                "() => document.querySelector('.sidebar').classList.contains('open')"
                " && document.querySelector('.sidebar').getBoundingClientRect().left >= 0",
                timeout=3000)
            page.wait_for_timeout(150)
    page.locator(".thread", has_text="Side task").first.locator(
        "button[aria-label='Delete chat']").focus()
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => ![...document.querySelectorAll('.thread__title')].some(e => e.textContent === 'Side task')",
        timeout=6000)
    page.wait_for_selector("#toasts .toast__action", timeout=4000)
    page.wait_for_timeout(150)


def wait_restored(page):
    page.wait_for_function(
        "() => [...document.querySelectorAll('.thread__title')].some(e => e.textContent === 'Side task')",
        timeout=4000)
    page.wait_for_timeout(200)


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    mobile = width <= 767
    floor = 44 if mobile else 24
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    deletes = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: deletes.append(r.url)
            if r.method == "DELETE" and "/api/chats/" in r.url else None)
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".thread__title:text-is('Side task')", timeout=15000)
    page.wait_for_timeout(600)

    # 1. Measure the delete toast's Undo target.
    delete_side(page, width)
    st = page.evaluate(TOAST_JS)
    check(f"1. [{label}] Undo button is at least {floor}x{floor} CSS px",
          not st.get("missing") and st["btn"][0] >= floor and st["btn"][1] >= floor, st)
    check(f"1. [{label}] Undo sits inside the toast and viewport without clipping",
          not st.get("missing")
          and st["btnRect"][0] >= st["toastRect"][0] - 0.5
          and st["btnRect"][1] >= st["toastRect"][1] - 0.5
          and st["btnRect"][2] <= st["toastRect"][2] + 0.5
          and st["btnRect"][3] <= st["toastRect"][3] + 0.5
          and st["toastRect"][0] >= 0 and st["toastRect"][1] >= 0
          and st["toastRect"][2] <= st["vw"] + 0.5
          and st["toastRect"][3] <= st["vh"] + 0.5, st)
    check(f"1. [{label}] Undo label and contrast remain readable",
          st.get("text") == "Undo" and st.get("ratio", 0) >= 4.5, st)
    check(f"1. [{label}] no horizontal overflow", st.get("overflow", 1) <= 0, st.get("overflow"))
    shot(page, "toast-undo-target", width, dark)

    # 2. 375 light: hover pauses past 6s (#213), then clicking Undo restores.
    if width == 375 and not dark:
        page.locator("#toasts .toast").first.hover()
        page.wait_for_timeout(6000)
        st_paused = page.evaluate(TOAST_JS)
        check(f"2. [{label}] hover keeps the enlarged toast/Undo visible past 6s with no DELETE",
              not st_paused.get("missing") and st_paused["btn"][0] >= floor
              and st_paused["btn"][1] >= floor and not deletes, st_paused)
        page.locator("#toasts .toast__action").click()
        wait_restored(page)
        page.wait_for_timeout(5400)
        st = page.evaluate(TOAST_JS)
        check(f"2. [{label}] clicking Undo restores Side task and sends no DELETE",
              st.get("missing") and not deletes, {"toastMissing": st.get("missing"), "deletes": deletes})
        check(f"2. [{label}] focus stays off BODY after clicking Undo",
              page.evaluate("() => document.activeElement !== document.body"), page.evaluate("() => document.activeElement.tagName"))
    else:
        # Focus Undo via keyboard modality and activate with Enter.
        page.locator("#toasts .toast__action").focus()
        page.wait_for_timeout(100)
        f = page.evaluate(FOCUS_JS)
        check(f"2. [{label}] focused Undo shows a visible focus ring",
              f["activeIsUndo"] and f["ring"], f)
        shot(page, "toast-undo-focus", width, dark)
        page.keyboard.press("Enter")
        wait_restored(page)
        st = page.evaluate(TOAST_JS)
        f2 = page.evaluate(FOCUS_JS)
        check(f"2. [{label}] Enter on Undo restores Side task and clears the toast",
              st.get("missing") and not deletes, {"toastMissing": st.get("missing"), "deletes": deletes})
        check(f"2. [{label}] focus lands off BODY on a visible sidebar control",
              not f2["body"] and f2["inSidebar"] and f2["tag"] == "BUTTON" and f2["cls"] == "thread__title", f2)

    # 3. 320 light: idle delete still fires at ~5s.
    if width == 320:
        before = len(deletes)
        delete_side(page, width)
        deadline = time.time() + 8
        while time.time() < deadline and len(deletes) == before:
            page.wait_for_timeout(150)
        page.wait_for_timeout(300)
        gone = page.evaluate(
            "() => ![...document.querySelectorAll('.thread__title')].some(e => e.textContent === 'Side task')")
        check(f"3. [{label}] idle delete still fires at ~5s with the larger Undo target",
              len(deletes) == before + 1 and gone, {"deletes": len(deletes) - before, "gone": gone})

    # 4. 1280 light: a plain (no-action) toast still dismisses on click.
    if width == 1280:
        page.wait_for_timeout(5200)
        page.evaluate("() => toast('Saved')")
        page.wait_for_selector("#toasts .toast", timeout=3000)
        box = page.locator("#toasts .toast").last.bounding_box()
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.wait_for_timeout(200)
        left = page.evaluate("() => document.querySelectorAll('#toasts .toast').length")
        check(f"4. [{label}] plain toast still dismisses on click", left == 0, left)

    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((320, 568, False), (375, 812, False),
                                (375, 812, True), (1280, 800, False)):
        env = Env(seed=seed).start()
        try:
            run_combo(browser, env, width, height, dark)
        finally:
            env.stop()
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
