"""Switch rows meet the 44px mobile touch floor in Feed and Settings.

Expected values, written before running:

1. At 320x568 light, 375x812 light/dark and 1280x800 light, the Feed
   "Scrolling headlines" `.switch` label and every visible Settings
   `.switch` label are measured; the hidden checkbox overlay covers the
   label's full height; the visible `.toggle` track stays 42x24.
2. On mobile (<=767px) every switch label is at least 44x44 CSS px, and
   tapping near the label's bottom edge toggles the checkbox for the Feed
   scrolling-headlines switch and the Settings "Your chat comes first"
   switch.
3. On desktop (1280x800) the original sizing is unchanged: the Feed
   switch label and Settings switch labels stay 24px high.
4. No page errors or horizontal overflow at any tested combo.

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

SWITCH_JS = r"""() => {
  const vis = (e) => {
    const cs = getComputedStyle(e);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const rows = [...document.querySelectorAll('.switch')].filter(vis).map((l) => {
    const r = l.getBoundingClientRect();
    const inp = l.querySelector('input[type=checkbox]');
    const ir = inp ? inp.getBoundingClientRect() : null;
    const tg = l.querySelector('.toggle');
    const tr = tg ? tg.getBoundingClientRect() : null;
    return {
      text: (l.textContent || '').trim().slice(0, 40),
      aria: inp ? inp.getAttribute('aria-label') : null,
      checked: inp ? inp.checked : null,
      label: [+r.width.toFixed(2), +r.height.toFixed(2)],
      input: ir ? [+ir.width.toFixed(2), +ir.height.toFixed(2)] : null,
      coverTop: ir ? +(ir.top - r.top).toFixed(2) : null,
      coverBottom: ir ? +(r.bottom - ir.bottom).toFixed(2) : null,
      toggle: tr ? [+tr.width.toFixed(2), +tr.height.toFixed(2)] : null,
    };
  });
  return {
    rows,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.feed_add(uid, "post", "Switch test post", "Body",
                   sources=[{"title": "S", "url": "https://example.test/p"}])
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def goto(page, view, mobile):
    if view == 'feed' and mobile:
        page.locator(".tab[data-tab='feed']").click()
    else:
        page.evaluate("v => nav(v)", view)
    page.wait_for_timeout(450)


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
    page.wait_for_timeout(600)

    # Feed view switches.
    goto(page, 'feed', mobile)
    page.wait_for_selector(".feed-ticker-prefs .switch", timeout=8000)
    feed = page.evaluate(SWITCH_JS)
    feed_sw = next((r for r in feed["rows"] if "Scrolling headlines" in r["text"]), None)
    check(f"1. [{label}] Feed Scrolling headlines switch exists",
          feed_sw is not None, feed["rows"])
    if feed_sw:
        if mobile:
            check(f"2. [{label}] Feed switch label is at least 44x44",
                  feed_sw["label"][0] >= 44 and feed_sw["label"][1] >= 44, feed_sw["label"])
        else:
            check(f"3. [{label}] desktop Feed switch label stays 24px high",
                  abs(feed_sw["label"][1] - 24) <= 0.5, feed_sw["label"])
        check(f"1. [{label}] Feed switch input covers the label height",
              feed_sw["input"][1] >= feed_sw["label"][1] - 0.5
              and abs(feed_sw["coverTop"]) <= 0.5 and feed_sw["coverBottom"] <= 0.5,
              {"input": feed_sw["input"], "label": feed_sw["label"],
               "top": feed_sw["coverTop"], "bottom": feed_sw["coverBottom"]})
        check(f"1. [{label}] Feed toggle track stays 42x24",
              feed_sw["toggle"] == [42, 24], feed_sw["toggle"])
        check(f"1. [{label}] no horizontal overflow on Feed", feed["overflow"] <= 0, feed["overflow"])

    # Tap near the bottom edge of the Feed switch label (enlarged target area).
    if feed_sw:
        box = page.locator(".feed-ticker-prefs .switch").first.bounding_box()
        before = page.locator(".feed-ticker-prefs .switch input").is_checked()
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] - 2)
        page.wait_for_timeout(350)
        after = page.locator(".feed-ticker-prefs .switch input").is_checked()
        check(f"2. [{label}] tapping the label bottom edge toggles Feed switch",
              after != before, {"before": before, "after": after})
        # Toggle back via the label text area to leave defaults.
        page.locator(".feed-ticker-prefs .switch").first.click()
        page.wait_for_timeout(350)
    shot(page, "switches-feed", width, dark)

    # Settings view switches.
    goto(page, 'settings', mobile)
    page.wait_for_selector(".settings-body .switch", timeout=10000)
    page.wait_for_timeout(200)
    sett = page.evaluate(SWITCH_JS)
    switches = sett["rows"]
    check(f"1. [{label}] Settings renders switch rows", bool(switches), len(switches))
    if mobile:
        bad = [r for r in switches if r["label"][0] < 44 or r["label"][1] < 44]
        check(f"2. [{label}] every Settings switch label is at least 44x44",
              bool(switches) and not bad, bad[:3] or switches[:2])
    else:
        badh = [r for r in switches if abs(r["label"][1] - 24) > 0.5]
        check(f"3. [{label}] desktop Settings switch labels stay 24px high",
              bool(switches) and not badh, badh[:3] or [r["label"] for r in switches[:3]])
    check(f"1. [{label}] Settings switch inputs cover label height",
          bool(switches) and all(
              r["input"][1] >= r["label"][1] - 0.5
              and abs(r["coverTop"]) <= 0.5 and r["coverBottom"] <= 0.5
              for r in switches),
          switches[:2])
    check(f"1. [{label}] Settings toggle tracks stay 42x24",
          bool(switches) and all(r["toggle"] == [42, 24] for r in switches),
          [r["toggle"] for r in switches[:3]])
    check(f"1. [{label}] no horizontal overflow on Settings",
          sett["overflow"] <= 0, sett["overflow"])
    shot(page, "switches-settings", width, dark)

    # Tap near the bottom edge of the "Your chat comes first" switch label.
    target = page.locator("label.switch", has=page.locator(
        "input[aria-label='Your chat comes first']")).first
    if target.count():
        target.scroll_into_view_if_needed()
        page.wait_for_timeout(200)
        box = target.bounding_box()
        cb = target.locator("input[type=checkbox]")
        before = cb.is_checked()
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] - 2)
        page.wait_for_timeout(350)
        after = cb.is_checked()
        check(f"2. [{label}] tapping the label bottom edge toggles Settings switch",
              after != before, {"before": before, "after": after})
    else:
        check(f"2. [{label}] Settings chat-first switch found", False, "missing")
    check(f"4. [{label}] no page errors", not errors, errors[:3])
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
