"""Chat disclosure summaries have usable pointer targets.

Expected values, written before running:

1. In a conversation with an activity group, a thinking row, a long tool
   output (>600 chars -> "… show more") and a compaction summary, each
   summary box is at least 44x44 CSS px at 375x812 light/dark and at least
   24x24 CSS px at 1280x800.
2. Labels/font sizes/disclosure markers stay as before, text is not
   clipped, and there is no horizontal overflow at 375/1280/320.
3. Clicking near the required-floor bottom edge of a summary (top +
   floor - 3) opens its disclosure and shows its real content; clicking
   the edge again closes it. Enter/Space toggle the activity group by
   keyboard with a visible focus ring.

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
LONG_OUTPUT = "long output line\n" * 60


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.events_append(anchor, "user_message", {"text": "run the thing"})
    store.events_append(anchor, "thinking", {
        "text": "planning the shell invocations carefully", "ms": 5000,
        "words": 6})
    store.events_append(anchor, "tool_call", {
        "name": "shell.run", "args": {"cmd": "x"}})
    store.events_append(anchor, "tool_result", {
        "name": "shell.run", "ok": True, "output": LONG_OUTPUT})
    store.events_append(anchor, "summary", {
        "text": "Earlier discussion about **shell** commands."})
    store.events_append(anchor, "assistant_message", {"text": "done"})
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
  const before = getComputedStyle(el, '::before');
  // Effective pointer target: include pseudo-element hit areas by probing
  // elementFromPoint around the summary box.
  const x = r.left + r.width / 2;
  const self = (y) => {
    const hit = document.elementFromPoint(x, y);
    return !!hit && (hit === el || el.contains(hit));
  };
  let hitTop = r.top, hitBottom = r.bottom;
  for (let y = r.top - 1; y >= Math.max(0, r.top - 30); y--) {
    if (!self(y)) break; hitTop = y;
  }
  for (let y = r.bottom + 1; y <= Math.min(window.innerHeight - 1, r.bottom + 30); y++) {
    if (!self(y)) break; hitBottom = y;
  }
  return {
    x: r.x, y: r.y, w: r.width, h: r.height,
    hitTop, hitBottom, hitH: hitBottom - hitTop,
    text: el.textContent.trim().replace(/\s+/g, ' ').slice(0, 60),
    font: cs.fontSize, color: cs.color, display: cs.display,
    listStyle: cs.listStyleType,
    clipped: el.scrollWidth > el.clientWidth + 1,
    markerW: before.width,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def box(page, selector):
    return page.evaluate(BOX_JS, selector)


def scroll_to(page, selector):
    page.evaluate(
        "(sel) => { const el = document.querySelector(sel);"
        " if (el) el.scrollIntoView({block: 'center'}); }", selector)
    page.wait_for_timeout(200)


def click_edge(page, selector, floor):
    scroll_to(page, selector)
    b = box(page, selector)
    if not b:
        return None
    page.mouse.click(b["x"] + b["w"] / 2, b["hitTop"] + floor - 3)
    page.wait_for_timeout(300)
    return b


def assert_size(page, label, selector, floor, expect_text, expect_font,
                expect_marker):
    scroll_to(page, selector)
    b = box(page, selector)
    if not b:
        check(f"1. [{label}] {selector} exists", False)
        return None
    check(f"1. [{label}] {selector} target is >= {floor}x{floor}",
          b["w"] >= floor and b["hitH"] >= floor,
          f"box={b['w']:.1f}x{b['h']:.1f} hitH={b['hitH']:.1f} text={b['text']!r}")
    check(f"2. [{label}] {selector} label/font/marker unchanged",
          expect_text in b["text"] and b["font"] == expect_font
          and (expect_marker is None or b["listStyle"] == expect_marker)
          and not b["clipped"], b)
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
    page.wait_for_selector(".actgroup > summary", timeout=30000)
    page.wait_for_selector(".bubble--summary > summary", timeout=15000)
    page.wait_for_timeout(700)

    def shot(name):
        if shots and SHOTS is not None:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(
                SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))

    # Closed state: activity group + compaction summary are visible.
    scroll_to(page, ".actgroup")
    act_b = assert_size(page, label, ".actgroup > summary", floor, "5s",
                        "12px", "none")
    check(f"2. [{label}] activity glyph bar stays compact (<=36 high)",
          bool(act_b) and act_b["h"] <= 36, act_b and act_b["h"])
    assert_size(page, label, ".bubble--summary > summary", floor,
                "Earlier conversation summarized", "13px",
                "disclosure-closed")
    shot("summary-closed")

    # Activity group: edge click opens; its real list and nested disclosures appear.
    click_edge(page, ".actgroup > summary", floor)
    try:
        page.wait_for_selector(".actgroup[open]", timeout=3000)
        group_open = True
    except Exception:
        group_open = False
    check(f"3. [{label}] activity group edge click opens", group_open)
    check(f"3. [{label}] activity group shows tool list",
          group_open and page.locator(".actgroup__list .tool").count() >= 1)

    # Nested disclosures inside the open group.
    think_b = assert_size(page, label, ".think > summary", floor,
                          "Thought for 5s", "12px", "none")
    more_b = assert_size(page, label, ".tool__more summary", floor,
                         "show more", "12px", "disclosure-closed")
    if think_b and more_b:
        check(f"2. [{label}] custom carets stay for group/think",
              box(page, ".actgroup > summary")["markerW"] == "5px"
              and think_b["markerW"] == "5px", think_b)

    click_edge(page, ".think > summary", floor)
    try:
        page.wait_for_selector(".think[open]", timeout=3000)
        think_open = True
    except Exception:
        think_open = False
    check(f"3. [{label}] thinking edge click opens and shows body",
          think_open and "planning the shell invocations carefully"
          in (page.locator(".think__body").first.text_content() or ""))
    click_edge(page, ".think > summary", floor)
    check(f"3. [{label}] thinking edge click closes",
          page.locator(".think[open]").count() == 0)

    click_edge(page, ".tool__more summary", floor)
    try:
        page.wait_for_selector(".tool__more[open]", timeout=3000)
        more_open = True
    except Exception:
        more_open = False
    pre_text = ""
    if more_open:
        pre_text = page.locator(".tool__more[open] pre").first.text_content() or ""
    check(f"3. [{label}] show-more edge click opens full output",
          more_open and "long output line" in pre_text and len(pre_text) > 600,
          len(pre_text))
    click_edge(page, ".tool__more summary", floor)
    check(f"3. [{label}] show-more edge click closes",
          page.locator(".tool__more[open]").count() == 0)

    # Compaction summary opens/closes at its required-floor bottom edge.
    scroll_to(page, ".bubble--summary")
    shot("summary-compaction")
    click_edge(page, ".bubble--summary > summary", floor)
    try:
        page.wait_for_selector(".bubble--summary[open]", timeout=3000)
        sum_open = True
    except Exception:
        sum_open = False
    body_text = ""
    if sum_open:
        body_text = page.locator(
            ".bubble--summary[open] .b__body").first.text_content() or ""
    check(f"3. [{label}] compaction edge click opens and shows body",
          sum_open and "Earlier discussion about" in body_text
          and "shell" in body_text, body_text[:60])
    click_edge(page, ".bubble--summary > summary", floor)
    check(f"3. [{label}] compaction edge click closes",
          page.locator(".bubble--summary[open]").count() == 0)

    # Keyboard on the activity group.
    scroll_to(page, ".actgroup")
    page.keyboard.press("Tab")
    group_sum = page.locator(".actgroup > summary")
    group_sum.focus()
    was = page.locator(".actgroup").first.evaluate("el => el.open")
    if was:
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        was = page.locator(".actgroup").first.evaluate("el => el.open")
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    enter_open = page.locator(".actgroup").first.evaluate("el => el.open")
    focus_style = page.evaluate("""() => {
      const s = document.querySelector('.actgroup > summary');
      const cs = getComputedStyle(s);
      return {fv: s.matches(':focus-visible'), style: cs.outlineStyle,
              width: cs.outlineWidth};
    }""")
    check(f"3. [{label}] Enter opens group with focus-visible ring",
          enter_open and focus_style["fv"] and focus_style["style"] == "solid"
          and focus_style["width"] != "0px", focus_style)
    page.keyboard.press("Space")
    page.wait_for_timeout(250)
    check(f"3. [{label}] Space closes group",
          not page.locator(".actgroup").first.evaluate("el => el.open"))

    # Open everything for the wide screenshot and final layout look.
    click_edge(page, ".actgroup > summary", floor)
    click_edge(page, ".think > summary", floor)
    click_edge(page, ".tool__more summary", floor)
    scroll_to(page, ".actgroup")
    shot("summary-open")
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
