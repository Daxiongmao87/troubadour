"""Settings -> Notifications checkboxes have full-row clickable lab
targets (>=44px) while the visible box stays compact.

Expected values, written before running:

1. At 375x812 light/dark, 1280x800 light/dark and 320x568 light, the
   master and every category `.notify-toggle` label is associated with
   its checkbox (label.control), measures at least 44x44 CSS px, and the
   visible input stays 16x16.
2. Clicking the label text toggles the checkbox and persists through
   PUT /api/notifications/preferences (master and category); clicking
   the checkbox itself still toggles; turning the master off disables
   category checkboxes and marks rows `.is-muted`; clicking a disabled
   category label does not toggle it or send a PUT.
3. Keyboard Tab/Space still toggles a focused checkbox with a visible
   focus ring; aria-labels are unchanged.
4. Under the Android bridge, a Channel button stays outside the label
   and clicking it does not toggle the checkbox.
5. No page errors or horizontal overflow at any tested combo.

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


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


TARGETS_JS = r"""() => {
  const rows = [...document.querySelectorAll('.notify-master, .notify-category')];
  return rows.map((r) => {
    const cb = r.querySelector('input[type=checkbox]');
    const lab = r.querySelector('.notify-toggle');
    const lr = lab ? lab.getBoundingClientRect() : null;
    const cr = cb ? cb.getBoundingClientRect() : null;
    return {
      row: r.className,
      key: cb ? (cb.dataset.notifyCategory || 'master') : null,
      hasLabel: !!lab,
      labelTag: lab ? lab.tagName : null,
      labelFor: lab ? lab.htmlFor : null,
      controlOk: !!(lab && cb && lab.control === cb),
      labelRect: lr ? [Math.round(lr.width), Math.round(lr.height)] : [0, 0],
      cbRect: cr ? [Math.round(cr.width), Math.round(cr.height)] : null,
      ariaLabel: cb ? cb.getAttribute('aria-label') : null,
      inLabel: !!(lab && cb && lab.contains(cb)),
    };
  });
}"""

STATE_JS = r"""() => {
  const master = document.querySelector(".notify-master input[type=checkbox]");
  const cats = [...document.querySelectorAll(".notify-category input[type=checkbox]")];
  const first = cats[0];
  const lab = first && document.querySelector(`label[for="${first.id}"]`);
  const cs = first ? getComputedStyle(first) : null;
  return {
    masterChecked: master ? master.checked : null,
    catCount: cats.length,
    catsDisabled: cats.every(c => c.disabled),
    mutedRows: document.querySelectorAll(".notify-category.is-muted").length,
    firstChecked: first ? first.checked : null,
    firstKey: first ? first.dataset.notifyCategory : null,
    firstAria: first ? first.getAttribute("aria-label") : null,
    labelText: lab ? lab.textContent.trim().slice(0, 60) : null,
    focusRing: !!(cs && ((cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) > 0)
      || cs.boxShadow !== "none")),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def put_response(page):
    return page.expect_response(
        lambda r: r.url.endswith("/api/notifications/preferences")
        and r.request.method == "PUT", timeout=5000)


def click_put(page, locator):
    """Click and return the PUT JSON, or None when no PUT was sent."""
    try:
        with put_response(page) as info:
            locator.click()
        return info.value.json()
    except Exception:
        return None


def mouse_put(page, x, y):
    try:
        with put_response(page) as info:
            page.mouse.click(x, y)
        return info.value.json()
    except Exception:
        return None


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    puts = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: puts.append(r.url)
            if r.method == "PUT" and r.url.endswith("/api/notifications/preferences")
            else None)
    page.goto(f"{env.base}/#settings", wait_until="domcontentloaded")
    page.wait_for_selector(".settings-notifications input[data-notify-master]", timeout=20000)
    page.wait_for_timeout(300)
    page.locator(".settings-notifications").scroll_into_view_if_needed()
    page.wait_for_timeout(200)

    # 1. Target sizes and label association for every row.
    rows = page.evaluate(TARGETS_JS)
    ok_size = bool(rows) and all(
        r["hasLabel"] and r["controlOk"] and not r["inLabel"]
        and r["labelTag"] == "LABEL"
        and r["labelRect"][0] >= 44 and r["labelRect"][1] >= 44
        for r in rows)
    ok_box = all(
        r["cbRect"][0] == 16 and r["cbRect"][1] == 16 for r in rows)
    check(f"1. [{label}] all {len(rows)} notify rows have associated label >= 44x44",
          ok_size, rows[:2])
    check(f"1. [{label}] visible checkbox stays 16x16", ok_box,
          [r["cbRect"] for r in rows[:2]])
    check(f"1. [{label}] 1 master + 7 categories rendered",
          len(rows) == 8, len(rows))

    st = page.evaluate(STATE_JS)
    check(f"1. [{label}] checkbox aria-labels unchanged",
          st["firstAria"] == "Direct chat responses", st["firstAria"])
    shot(page, "notify-targets", width, dark)

    # 2. Master label click toggles off and persists, disabling categories.
    body = click_put(page, page.locator(".notify-master .g__main"))
    body = body or {}
    page.wait_for_timeout(250)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] master label click toggles off and PUTs enabled=false",
          st["masterChecked"] is False and body.get("enabled") is False, body)
    check(f"2. [{label}] master off disables category checkboxes and mutes rows",
          st["catsDisabled"] and st["mutedRows"] == st["catCount"],
          {"disabled": st["catsDisabled"], "muted": st["mutedRows"]})
    label_cls = page.locator(".notify-category .g__main").first
    before = page.evaluate(STATE_JS)["firstChecked"]
    puts_before = len(puts)
    label_cls.click(force=True)
    page.wait_for_timeout(250)
    after = page.evaluate(STATE_JS)["firstChecked"]
    check(f"2. [{label}] disabled category label click does not toggle or PUT",
          before == after and before is True and len(puts) == puts_before,
          {"before": before, "after": after, "puts": len(puts) - puts_before})

    # Re-enable master via label.
    body = click_put(page, page.locator(".notify-master .g__main"))
    body = body or {}
    page.wait_for_timeout(250)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] master label click re-enables and PUTs enabled=true",
          st["masterChecked"] is True and body.get("enabled") is True
          and not st["catsDisabled"], body)

    # 3. Category label text click toggles and persists.
    key = page.evaluate(STATE_JS)["firstKey"]
    body = click_put(page, label_cls)
    body = body or {}
    page.wait_for_timeout(250)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] category label text click toggles off and PUTs {key}=false",
          st["firstChecked"] is False
          and body.get("categories", {}).get(key) is False, body)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".settings-notifications input[data-notify-master]", timeout=20000)
    page.wait_for_timeout(250)
    persisted = page.locator(
        f".settings-notifications input[data-notify-category='{key}']").is_checked()
    check(f"2. [{label}] category label toggle persists across reload",
          persisted is False, persisted)

    # Click the checkbox itself to toggle back on.
    cb = page.locator(f".settings-notifications input[data-notify-category='{key}']")
    body = click_put(page, cb)
    body = body or {}
    page.wait_for_timeout(200)
    check(f"2. [{label}] clicking the checkbox itself still toggles on",
          cb.is_checked() and body.get("categories", {}).get(key) is True, body)

    # 3. Keyboard: focus + Space toggles, visible focus ring.
    cb.focus()
    page.keyboard.press("Space")
    page.wait_for_timeout(350)
    st = page.evaluate(STATE_JS)
    check(f"3. [{label}] keyboard Space toggles the focused category checkbox",
          st["firstChecked"] is False, st["firstChecked"])
    check(f"3. [{label}] focused checkbox shows a visible focus ring",
          st["focusRing"], st)

    # 4. Clicking just right of the checkbox lands in the label and toggles.
    box = cb.bounding_box()
    mouse_put(page, box["x"] + box["width"] + 6, box["y"] + box["height"] / 2)
    page.wait_for_timeout(200)
    check(f"2. [{label}] click 6px right of checkbox toggles via label padding",
          cb.is_checked() is True, cb.is_checked())

    check(f"5. [{label}] no horizontal overflow",
          page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth"),
          page.evaluate("() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]"))
    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


def run_android_channel(browser, env):
    """Channel button must stay outside the label and never toggle it."""
    ctx = browser.new_context(
        viewport={"width": 1280, "height": 800}, bypass_csp=True,
        service_workers="block")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    ctx.add_init_script("""
        window.__androidCalls = [];
        window.TroubadourNotify = {
          isAndroid: () => true,
          permissionState: () => 'granted',
          openSystemSettings: (ch) => { window.__androidCalls.push(ch); },
          syncPreferences: () => {}
        };
    """)
    page = ctx.new_page()
    errors = []
    puts = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: puts.append(r.url)
            if r.method == "PUT" and r.url.endswith("/api/notifications/preferences")
            else None)
    page.goto(f"{env.base}/#settings", wait_until="domcontentloaded")
    page.wait_for_selector(".settings-notifications input[data-notify-master]", timeout=20000)
    page.wait_for_timeout(400)
    row = page.locator(".notify-category").filter(has=page.locator("button")).first
    cb = row.locator("input[type=checkbox]")
    btn = row.locator("button", has_text="Channel")
    inside_label = page.evaluate(
        "() => { const b = [...document.querySelectorAll('.notify-category button')][0];"
        " return !!b && !!b.closest('label'); }")
    before = cb.is_checked()
    btn.click()
    page.wait_for_timeout(250)
    after = cb.is_checked()
    calls = page.evaluate("() => window.__androidCalls")
    check("4. [android] Channel button is outside the row label",
          inside_label is False, inside_label)
    check("4. [android] clicking Channel does not toggle its checkbox or PUT",
          before == after and calls and not puts,
          {"before": before, "after": after, "calls": calls, "puts": puts})
    check("4. [android] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False), (1280, 800, True),
                                (320, 568, False)):
        env = Env(seed=seed).start()
        try:
            run_combo(browser, env, width, height, dark)
        finally:
            env.stop()
    env = Env(seed=seed).start()
    try:
        run_android_channel(browser, env)
    finally:
        env.stop()
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
