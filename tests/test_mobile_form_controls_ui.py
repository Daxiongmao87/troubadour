"""Mobile text-entry form controls meet the 44px touch floor.

Expected values, written before running:

1. At 375x812 light/dark and 320x568 light, every visible text-entry
   input (excluding checkbox/radio/hidden/file), single select and
   textarea on Chat, Projects, the Goal modal, Ideas and every Settings
   panel is at least 44x44 CSS px.
2. Desktop 1280x800 light/dark keeps original sizes: .project-routing
   40px, Goal modal fields 40px, chatbar Reasoning select 26px, composer
   textarea ~33.8px, .field input 40px, .node-select 34px; checkboxes
   stay small (not forced to 44) and fonts are unchanged.
3. Ideas still adds a typed idea, the Goal modal saves a new goal, no
   control overflows its box horizontally, no page horizontal overflow
   at any width, and no page errors.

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
FLOOR = 44


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:240]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    ev = store.events_append(
        anchor, "user_message",
        {"text": "I keep following open-weight language models closely."})
    now = ev["created_at"]
    store.interest_record(
        uid, "Open-weight language models", "interest", "active",
        [{"chat_id": anchor, "seq": ev["seq"], "created_at": now}], now,
        source="owner")
    p = store.project_add(
        uid, "Checklist project", "Spec", time.time(),
        criteria=[{"text": "The thing works", "origin": "owner"}])
    store.project_set(p["id"], {"status": "done", "finished_at": time.time()})
    p2 = store.project_add(uid, "Running project", "Spec", time.time())
    store.project_set(p2["id"], {"status": "running"})
    store.cron_add(uid, "Recurring prompt", "86400")
    store.feed_add(uid, "post", "A feed item", "Body",
                   sources=[{"url": "https://example.test/news"}])
    store.idea_add(uid, "Idea one", "Some details")
    store.goal_add(uid, "Goal one", "details")
    store.claim_greeting(uid)


CONTROLS_JS = r"""() => {
  const sel = 'input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"]):not([type="file"]), select:not([multiple]), textarea:not([readonly])';
  const visible = el => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    if (el.checkVisibility && !el.checkVisibility({checkVisibilityCSS: true, checkOpacity: false})) return false;
    const ov = el.closest('.overlay');
    if (ov && !ov.querySelector('.modal__card')) return false;
    return true;
  };
  return [...document.querySelectorAll(sel)].filter(visible).map(el => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const label = (el.id && document.querySelector(`label[for="${el.id}"]`)?.textContent)
      || el.getAttribute('aria-label') || el.placeholder || el.value || '';
    return {
      tag: el.tagName.toLowerCase(), type: el.type || '', id: el.id || '',
      cls: typeof el.className === 'string' ? el.className : '',
      w: +r.width.toFixed(1), h: +r.height.toFixed(1),
      fs: cs.fontSize, text: label.trim().slice(0, 36),
      clipped: el.scrollWidth > el.clientWidth + 1,
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
}"""


def controls(page):
    return page.evaluate(CONTROLS_JS)


def audit_floor(page, label, scope):
    items = controls(page)
    bad = [x for x in items if x["w"] < FLOOR or x["h"] < FLOOR]
    check(f"1. [{label}] {scope}: all {len(items)} text controls >= {FLOOR}x{FLOOR}",
          bool(items) and not bad, bad[:5] or f"n={len(items)}")
    return items


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def run_combo(browser, env, width, height, dark):
    label = f"{width}px {'dark' if dark else 'light'}"
    mobile = width <= 767
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile, bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_timeout(600)

    # Chat controls.
    chat = controls(page)
    if mobile:
        audit_floor(page, label, "Chat")
        reason = next((x for x in chat if "chatbar__sel" in x["cls"]), None)
        ta = next((x for x in chat if "composer__ta" in x["cls"]), None)
        check(f"1. [{label}] Chat Reasoning select and composer >=44",
              bool(reason and reason["h"] >= FLOOR)
              and bool(ta and ta["h"] >= FLOOR), [reason, ta])
    else:
        reason = next((x for x in chat if "chatbar__sel" in x["cls"]), None)
        ta = next((x for x in chat if "composer__ta" in x["cls"]), None)
        check(f"2. [{label}] desktop Reasoning select stays 26px",
              bool(reason) and abs(reason["h"] - 26) < 1
              and reason["fs"] == "12px", reason)
        check(f"2. [{label}] desktop composer textarea stays ~33.8px",
              bool(ta) and abs(ta["h"] - 33.8) < 1.5, ta)

    # Projects: routing select.
    page.evaluate("nav('projects')")
    page.wait_for_selector(".project-routing", timeout=15000)
    page.wait_for_timeout(500)
    if mobile:
        audit_floor(page, label, "Projects")
        routing = next(x for x in controls(page) if "project-routing" in x["cls"])
        check(f"1. [{label}] project routing select >=44",
              routing["h"] >= FLOOR and routing["w"] >= FLOOR, routing)
    else:
        routing = next(x for x in controls(page) if "project-routing" in x["cls"])
        check(f"2. [{label}] desktop project routing stays 40px/15px",
              abs(routing["h"] - 40) < 1 and routing["fs"] == "15px", routing)
    shot(page, "forms-projects", width, dark)

    # Goal modal (modalForm fields) opens, saves and closes.
    page.evaluate("nav('goals')")
    page.wait_for_selector(".page-head", timeout=15000)
    page.get_by_role("button", name="Add", exact=True).first.click()
    page.wait_for_selector(".modal__card", timeout=8000)
    modal_items = controls(page)
    modal_fields = [x for x in modal_items if x["tag"] in ("input", "select", "textarea")]
    if mobile:
        bad = [x for x in modal_fields if x["h"] < FLOOR or x["w"] < FLOOR]
        check(f"1. [{label}] Goal modal fields >=44 (n={len(modal_fields)})",
              len(modal_fields) >= 3 and not bad, bad or modal_fields)
    else:
        check(f"2. [{label}] desktop Goal modal fields stay 40px",
              len(modal_fields) >= 3
              and all(abs(x["h"] - 40) < 1 for x in modal_fields),
              [x["h"] for x in modal_fields])
    shot(page, "forms-goal-modal", width, dark)
    page.locator(".modal__card input").first.fill("Form floor goal")
    page.locator(".modal__card .btn--primary").click()
    page.wait_for_selector(".modal__card", state="detached", timeout=8000)
    page.wait_for_timeout(300)
    check(f"3. [{label}] Goal modal saves/closes intact",
          page.locator(".content").get_by_text("Form floor goal", exact=True).count() >= 1)

    # Ideas create row still adds; inputs are covered by Settings CSS too.
    page.evaluate("nav('ideas')")
    page.wait_for_selector(".create-row", timeout=15000)
    if mobile:
        audit_floor(page, label, "Ideas")
    row = page.locator(".create-row")
    title = f"Form floor idea {width} {'dark' if dark else 'light'}"
    row.locator("input").nth(0).fill(title)
    row.locator("input").nth(1).fill("typed at the new height")
    row.locator("button").click()
    end = time.time() + 8
    found = False
    while time.time() < end:
        if page.locator(".card").filter(has_text=title).count():
            found = True
            break
        page.wait_for_timeout(100)
    check(f"3. [{label}] Ideas create row still adds an idea",
          found and row.locator("input").nth(0).input_value() == "")

    # Settings: every visible text-entry control on every panel.
    page.evaluate("nav('settings')")
    page.wait_for_selector(".settings-nav", timeout=15000)
    page.wait_for_timeout(1500)
    settings = controls(page)
    if mobile:
        audit_floor(page, label, "Settings")
        node = next((x for x in settings if "node-select" in x["cls"]), None)
        check(f"1. [{label}] node pairing select >=44",
              bool(node) and node["h"] >= FLOOR, node)
        # A .switch input is the switch row's invisible hit area, sized to the
        # row on purpose (#219, test_switch_touch_targets_ui); it is not a box.
        boxes = page.evaluate("""() => [...document.querySelectorAll('.settings-body input[type=checkbox]')]
          .filter(e => e.getBoundingClientRect().width > 0 && !e.closest('.switch'))
          .map(e => e.getBoundingClientRect().height)""")
        check(f"2. [{label}] checkboxes stay unchanged (not forced to 44)",
              bool(boxes) and all(h < FLOOR for h in boxes), boxes[:6])
    else:
        field_in = next((x for x in settings if x["tag"] == "input" and x["type"] in ("text", "url")), None)
        node = next((x for x in settings if "node-select" in x["cls"]), None)
        check(f"2. [{label}] desktop .field input stays 40px/15px",
              bool(field_in) and abs(field_in["h"] - 40) < 1
              and field_in["fs"] == "15px", field_in)
        check(f"2. [{label}] desktop .node-select stays 34px",
              bool(node) and abs(node["h"] - 34) < 1, node)
    # No control text overflows its own box / placeholder rows unchanged.
    clipped = [x for x in settings if x["clipped"]]
    check(f"3. [{label}] no Settings control clips its text",
          not clipped, clipped[:5])
    shot(page, "forms-settings", width, dark)
    page.evaluate("() => document.querySelector('.node-select')?.scrollIntoView({block: 'center'})")
    page.wait_for_timeout(250)
    shot(page, "forms-settings-nodes", width, dark)

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"3. [{label}] no horizontal overflow", overflow <= 0,
          f"overflow={overflow}")
    check(f"3. [{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in ((375, 812), (1280, 800)):
            for dark in (False, True):
                run_combo(browser, env, width, height, dark)
        run_combo(browser, env, 320, 568, False)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
