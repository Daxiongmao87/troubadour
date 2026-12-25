"""Mobile text-entry form controls use at least 16px text (no iOS zoom).

Expected values, written before running:

1. At 375x812 light/dark and 320x568 light, every visible text-entry
   form control on Chat, Projects, Ideas, Goals modal, Feed and all
   Settings panels has computed font-size >=16px (Chat composer and
   Reasoning select, Ideas create row, modal fields, project routing,
   field inputs/selects/textareas, node pairing select/input, invite
   and ticker fields).
2. At 1280x800 light/dark original typography/geometry is unchanged:
   Settings field input 15px/40px, chatbar Reasoning select 12px/26px,
   node select 13px/34px, composer textarea 15px/33.8px, project routing
   15px/40px, modal fields 15px/40px; mobile heights stay >=44px.
3. No single-line input placeholder or selected select label clips at
   375/320 (canvas measure against the control content box), no page
   horizontal overflow, no page errors; Ideas still adds a typed idea
   and the Goal modal still saves. This font-only fix leaves control
   heights/geometry unchanged.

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
FLOOR = 16


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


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
    return true;
  };
  const canvas = document.createElement('canvas').getContext('2d');
  return [...document.querySelectorAll(sel)].filter(visible).map(el => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const fs = parseFloat(cs.fontSize);
    const label = (el.id && document.querySelector(`label[for="${el.id}"]`)?.textContent)
      || el.getAttribute('aria-label') || el.placeholder || el.value || '';
    /* A number input keeps room for its spin buttons, and only clientWidth
       reflects it; for other inputs Chromium 159 already leaves padding out of
       clientWidth, so measure the CSS content box instead. */
    const pad = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight);
    const avail = el.type === 'number' ? el.clientWidth - pad
      : r.width - parseFloat(cs.borderLeftWidth) - parseFloat(cs.borderRightWidth) - pad;
    let text = '', clip = false, need = 0;
    if (el.tagName !== 'TEXTAREA') {
      if (el.tagName === 'SELECT') text = el.options[el.selectedIndex]?.textContent || '';
      else text = el.value || el.placeholder || '';
      canvas.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
      need = canvas.measureText(text).width + (el.tagName === 'SELECT' ? 20 : 0);
      clip = need > avail + 0.5;
    }
    return {
      tag: el.tagName.toLowerCase(), type: el.type || '', id: el.id || '',
      cls: typeof el.className === 'string' ? el.className : '',
      w: +r.width.toFixed(1), h: +r.height.toFixed(1), fs,
      text: text.slice(0, 40), label: label.trim().slice(0, 40),
      need: +Math.round(need), avail: +Math.round(avail),
      clip,
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
}"""


def controls(page):
    return page.evaluate(CONTROLS_JS)


def audit(page, label, scope, mobile):
    items = controls(page)
    if mobile:
        small = [x for x in items if x["fs"] < FLOOR]
        check(f"1. [{label}] {scope}: all {len(items)} controls fs >= {FLOOR}px",
              bool(items) and not small, small[:4] or f"n={len(items)}")
    clipped = [x for x in items if x["clip"]]
    check(f"3. [{label}] {scope}: no single-line placeholder/select clip",
          not clipped, clipped[:4])
    ov = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"3. [{label}] {scope}: no horizontal overflow", ov <= 0, f"overflow={ov}")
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

    # Chat: composer textarea + Reasoning select.
    chat = audit(page, label, "Chat", mobile)
    if mobile:
        reason = next(x for x in chat if "chatbar__sel" in x["cls"])
        ta = next(x for x in chat if "composer__ta" in x["cls"])
        check(f"1. [{label}] Chat Reasoning select/composer fs>=16",
              reason["fs"] >= FLOOR and ta["fs"] >= FLOOR, [reason, ta])
    else:
        reason = next(x for x in chat if "chatbar__sel" in x["cls"])
        ta = next(x for x in chat if "composer__ta" in x["cls"])
        check(f"2. [{label}] desktop Reasoning stays 12px/26px",
              abs(reason["fs"] - 12) < 0.1 and abs(reason["h"] - 26) < 1, reason)
        check(f"2. [{label}] desktop composer stays 15px/~33.8px",
              abs(ta["fs"] - 15) < 0.1 and abs(ta["h"] - 33.8) < 1.5, ta)
    shot(page, "forms16-chat", width, dark)

    # Projects: routing select.
    page.evaluate("nav('projects')")
    page.wait_for_selector(".project-routing", timeout=15000)
    page.wait_for_timeout(450)
    proj = audit(page, label, "Projects", mobile)
    routing = next(x for x in proj if "project-routing" in x["cls"])
    if mobile:
        check(f"1. [{label}] project routing fs>=16",
              routing["fs"] >= FLOOR, routing)
    else:
        check(f"2. [{label}] desktop project routing stays 15px/40px",
              abs(routing["fs"] - 15) < 0.1 and abs(routing["h"] - 40) < 1, routing)

    # Feed: prompt textarea + ticker inputs.
    page.evaluate("nav('feed')")
    page.wait_for_selector(".feed-react", timeout=15000)
    page.wait_for_timeout(600)
    audit(page, label, "Feed", mobile)
    shot(page, "forms16-feed", width, dark)

    # Ideas: create row inputs and real add.
    page.evaluate("nav('ideas')")
    page.wait_for_selector(".create-row", timeout=15000)
    page.wait_for_timeout(400)
    audit(page, label, "Ideas", mobile)
    row = page.locator(".create-row")
    title = f"16px idea {width} {'dark' if dark else 'light'}"
    row.locator("input").nth(0).fill(title)
    row.locator("input").nth(1).fill("typed at 16px")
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

    # Goals modal fields (opens, measures, saves).
    page.evaluate("nav('goals')")
    page.wait_for_selector(".page-head", timeout=15000)
    page.get_by_role("button", name="Add", exact=True).first.click()
    page.wait_for_selector(".modal__card", timeout=8000)
    page.wait_for_timeout(300)
    modal = audit(page, label, "Goal modal", mobile)
    fields = [x for x in modal if x["id"].startswith("modal-field-")]
    if mobile:
        check(f"1. [{label}] Goal modal fields fs>=16 (n={len(fields)})",
              len(fields) >= 3 and all(x["fs"] >= FLOOR for x in fields),
              fields)
    else:
        check(f"2. [{label}] desktop Goal modal fields stay 15px/40px",
              len(fields) >= 3
              and all(abs(x["fs"] - 15) < 0.1 and abs(x["h"] - 40) < 1 for x in fields),
              fields)
    shot(page, "forms16-goal-modal", width, dark)
    page.locator(".modal__card input").first.fill("16px goal")
    page.locator(".modal__card .btn--primary").click()
    page.wait_for_selector(".modal__card", state="detached", timeout=8000)
    page.wait_for_timeout(300)
    check(f"3. [{label}] Goal modal still saves/closes",
          page.locator(".content").get_by_text("16px goal", exact=True).count() >= 1)

    # Settings: every visible text-entry control and node select.
    page.evaluate("nav('settings')")
    page.wait_for_selector(".settings-nav", timeout=15000)
    page.wait_for_timeout(1400)
    settings = audit(page, label, "Settings", mobile)
    if mobile:
        node = next((x for x in settings if "node-select" in x["cls"]), None)
        check(f"1. [{label}] Settings node select fs>=16",
              bool(node) and node["fs"] >= FLOOR, node)
    else:
        field_in = next((x for x in settings
                         if x["tag"] == "input" and x["type"] in ("text", "url")
                         and x["h"] >= 40), None)
        node = next((x for x in settings if "node-select" in x["cls"]), None)
        check(f"2. [{label}] desktop Settings field stays 15px/40px",
              bool(field_in) and abs(field_in["fs"] - 15) < 0.1
              and abs(field_in["h"] - 40) < 1, field_in)
        check(f"2. [{label}] desktop node select stays 13px/34px",
              bool(node) and abs(node["fs"] - 13) < 0.1
              and abs(node["h"] - 34) < 1, node)
    shot(page, "forms16-settings", width, dark)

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
