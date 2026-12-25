"""Remaining disclosure summaries meet the pointer-target floors.

Expected values, written before running:

1. At 375x812 (light/dark) every visible disclosure <summary> on Projects
   and across all Settings panels is at least 44x44 CSS px; at 1280x800
   the floor is 24x24.
2. Specifically the finished-project "Checklist (1)" summary and the
   evidence-backed "From 1 message" summary meet those floors, keep their
   12px font and native disclosure marker, and do not clip.
3. Clicking near the required-floor bottom edge (top + floor - 3) opens
   each disclosure with its real content ("You asked: The thing works",
   the quoted user message) and clicking again closes it; Enter/Space
   toggle by keyboard with a visible focus ring.
4. No horizontal overflow and no page errors at 375/1280/320.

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
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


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
    store.cron_add(uid, "Recurring prompt", "86400")
    store.claim_greeting(uid)


BOX_JS = r"""(selector) => {
  const els = [...document.querySelectorAll(selector)].filter(el => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    if (el.checkVisibility && !el.checkVisibility({checkVisibilityCSS: true, checkOpacity: false})) return false;
    return true;
  });
  if (!els.length) return null;
  const el = els[0];
  const r = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  return {
    x: r.x, y: r.y, w: r.width, h: r.height,
    text: el.textContent.trim().replace(/\s+/g, ' ').slice(0, 60),
    font: cs.fontSize, display: cs.display, listStyle: cs.listStyleType,
    clipped: el.scrollWidth > el.clientWidth + 1,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""

AUDIT_JS = r"""(minSize) => {
  const visible = el => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    if (el.checkVisibility && !el.checkVisibility({checkVisibilityCSS: true, checkOpacity: false})) return false;
    return true;
  };
  const out = [];
  for (const el of document.querySelectorAll('summary')) {
    if (!visible(el) || el.closest('.sidebar:not(.open), .modal__card')) continue;
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    out.push({text: el.textContent.trim().replace(/\s+/g, ' ').slice(0, 40),
              w: +r.width.toFixed(1), h: +r.height.toFixed(1),
              font: cs.fontSize, listStyle: cs.listStyleType,
              clipped: el.scrollWidth > el.clientWidth + 1,
              ok: r.width >= minSize && r.height >= minSize
                  && el.scrollWidth <= el.clientWidth + 1});
  }
  return out;
}"""


def box(page, selector):
    return page.evaluate(BOX_JS, selector)


def scroll_to(page, selector):
    page.evaluate(
        "(sel) => { const el = document.querySelector(sel);"
        " if (el) el.scrollIntoView({block: 'center'}); }", selector)
    page.wait_for_timeout(200)


def assert_summary(page, label, selector, floor, expect_text, do_shot=None):
    scroll_to(page, selector)
    b = box(page, selector)
    if not b:
        check(f"1. [{label}] {selector} exists", False)
        return None
    check(f"1. [{label}] {selector} >= {floor}x{floor}",
          b["w"] >= floor and b["h"] >= floor,
          f"{b['w']:.1f}x{b['h']:.1f} text={b['text']!r}")
    check(f"2. [{label}] {selector} label/font/marker/clip unchanged",
          expect_text in b["text"] and b["font"] == "12px"
          and b["display"] == "list-item"
          and b["listStyle"] == "disclosure-closed" and not b["clipped"], b)
    return b


def click_edge(page, selector, floor):
    scroll_to(page, selector)
    b = box(page, selector)
    if not b:
        return None
    page.mouse.click(b["x"] + b["w"] / 2, b["y"] + floor - 3)
    page.wait_for_timeout(300)
    return b


def run_combo(browser, env, width, height, dark, shots):
    label = f"{width}px {'dark' if dark else 'light'}"
    floor = 44 if width <= 767 else 24
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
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
    page.wait_for_timeout(500)

    def shot(name):
        if shots and SHOTS is not None:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(
                SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))

    # Projects: checklist summary.
    page.evaluate("nav('projects')")
    page.wait_for_selector(".project-checklist summary", timeout=15000)
    page.wait_for_timeout(500)
    pb = assert_summary(page, label, ".project-checklist summary", floor,
                        "Checklist (1)")
    shot("summary-project")
    if pb and pb["h"] >= floor:
        click_edge(page, ".project-checklist summary", floor)
        try:
            page.wait_for_selector(".project-checklist[open]", timeout=3000)
            opened = True
        except Exception:
            opened = False
        detail = (page.locator(".project-checklist").first.text_content() or "")
        check(f"3. [{label}] checklist edge click opens real criteria",
              opened and "You asked: The thing works" in detail, detail[:90])
        click_edge(page, ".project-checklist summary", floor)
        check(f"3. [{label}] checklist edge click closes",
              page.locator(".project-checklist[open]").count() == 0)
    else:
        check(f"3. [{label}] checklist edge click opens real criteria",
              False, "target box shorter than the required floor")

    # Audit every visible summary on Projects.
    proj = page.evaluate(AUDIT_JS, floor)
    bad = [x for x in proj if not x["ok"]]
    check(f"1. [{label}] all Projects summaries >= {floor}x{floor}",
          bool(proj) and not bad, bad or proj)

    # Settings -> Interests: evidence summary.
    page.evaluate("nav('settings')")
    page.wait_for_selector(".settings-nav", timeout=15000)
    page.locator(".settings-nav button:has-text('Interests')").click()
    page.wait_for_selector(".interest-row__evidence summary", timeout=15000)
    page.wait_for_timeout(500)
    ib = assert_summary(page, label, ".interest-row__evidence summary", floor,
                        "From 1 message")
    if ib and ib["h"] >= floor:
        click_edge(page, ".interest-row__evidence summary", floor)
        try:
            page.wait_for_selector(".interest-row__evidence[open]", timeout=3000)
            opened = True
        except Exception:
            opened = False
        quote = (page.locator(".interest-row__evidence").first.text_content() or "")
        check(f"3. [{label}] evidence edge click opens the quoted message",
              opened and "open-weight language models" in quote
              and "I keep following" in quote, quote[:100])
        shot("summary-interest-open")
        click_edge(page, ".interest-row__evidence summary", floor)
        check(f"3. [{label}] evidence edge click closes",
              page.locator(".interest-row__evidence[open]").count() == 0)
    else:
        check(f"3. [{label}] evidence edge click opens the quoted message",
              False, "target box shorter than the required floor")

    # Keyboard toggling + focus ring on the interest evidence summary.
    scroll_to(page, ".interest-row__evidence summary")
    page.keyboard.press("Tab")
    ev_sum = page.locator(".interest-row__evidence summary")
    ev_sum.focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    enter_open = page.locator(".interest-row__evidence").first.evaluate(
        "el => el.open")
    fstyle = page.evaluate("""() => {
      const s = document.querySelector('.interest-row__evidence summary');
      const cs = getComputedStyle(s);
      return {fv: s.matches(':focus-visible'), style: cs.outlineStyle,
              width: cs.outlineWidth};
    }""")
    check(f"3. [{label}] Enter opens evidence summary with focus ring",
          enter_open and fstyle["fv"] and fstyle["style"] == "solid"
          and fstyle["width"] != "0px", fstyle)
    page.keyboard.press("Space")
    page.wait_for_timeout(250)
    check(f"3. [{label}] Space closes evidence summary",
          not page.locator(".interest-row__evidence").first.evaluate(
              "el => el.open"))

    # Audit every visible summary across all Settings panels (also visits
    # every rail button so async panels render before the final scan).
    panels = page.locator(".settings-nav button")
    for i in range(panels.count()):
        panels.nth(i).click()
        page.wait_for_timeout(150)
    page.wait_for_timeout(400)
    settings = page.evaluate(AUDIT_JS, floor)
    bad = [x for x in settings if not x["ok"]]
    texts = sorted({x["text"] for x in settings})
    check(f"1. [{label}] all Settings summaries >= {floor}x{floor}",
          bool(settings) and not bad, bad or texts)
    check(f"4. [{label}] cron Run history summary still present/passing",
          any(x["text"] == "Run history" and x["ok"] for x in settings),
          texts)

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"2. [{label}] no horizontal overflow", overflow <= 0,
          f"overflow={overflow}")
    check(f"2. [{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in ((375, 812), (1280, 800)):
            for dark in (False, True):
                run_combo(browser, env, width, height, dark, True)
        run_combo(browser, env, 320, 568, False, False)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
