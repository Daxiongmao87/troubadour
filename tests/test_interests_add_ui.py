"""You can say what you want to hear about, in Settings.

Expected values, written before running:

1. Settings -> Interests has "Add something you want to hear about"
2. typing a topic and pressing Add (or Enter) lists it, marked "You asked for this" and Active, and it
   is stored as the owner's own
3. an empty topic is not sent (nothing new is listed)
4. it can be removed like any interest
5. at 375 px the form fits and nothing scrolls sideways

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []

# The add-topic example must stay readable at phone width instead of being
# cut off by the fixed row beside the Add button.
PLACEHOLDER_FIT_JS = """el => {
  const cs = getComputedStyle(el);
  const canvas = document.createElement('canvas').getContext('2d');
  canvas.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
  const text = canvas.measureText(el.placeholder).width;
  const room = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  return { placeholder: el.placeholder, text: +text.toFixed(2), room: +room.toFixed(2), fits: text <= room };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


env = Env(steps=[{"role": "assistant", "content": "ok"}]).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, label in ((1280, "desktop"), (375, "phone")):
            ctx = browser.new_context(viewport={"width": width, "height": 900}, bypass_csp=True, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
            page = ctx.new_page()
            page.goto(env.base, wait_until="domcontentloaded")
            page.wait_for_selector(".composer__ta", timeout=30000)
            page.evaluate("nav('settings')")
            page.wait_for_selector(".interest-add", timeout=15000)
            if width == 1280:
                check("1. the add form is in Settings -> Interests",
                      "Add something you want to hear about" in page.locator(".interest-add").text_content())
                page.locator(".interest-add input").fill("new open-weight language models")
                page.keyboard.press("Enter")
                page.wait_for_selector(".interest-row:has-text('new open-weight language models')", timeout=10000)
                row = page.locator(".interest-row:has-text('new open-weight language models')")
                stored = [r for r in env.store.interest_list(env.uid, int(time.time())) if r["topic"] == "new open-weight language models"]
                check("2. it is listed as the owner's own, Active, and stored as such",
                      "You asked for this" in row.text_content() and "Active" in row.text_content()
                      and stored and stored[0]["source"] == "owner", row.text_content()[:100])
                before = page.locator(".interest-row").count()
                page.locator(".interest-add input").fill("   ")
                page.locator(".interest-add button[type=submit]").click()
                page.wait_for_timeout(500)
                check("3. an empty topic is not sent", page.locator(".interest-row").count() == before)
                row.locator("button:has-text('Remove')").click()
                page.wait_for_timeout(800)
                check("4. it can be removed", page.locator(".interest-row:has-text('new open-weight language models')").count() == 0)
                page.locator(".interest-add").scroll_into_view_if_needed()
            sw = page.evaluate("document.documentElement.scrollWidth")
            box = page.locator(".interest-add input").bounding_box()
            check(f"5. [{label}] the form fits and nothing scrolls sideways",
                  sw <= width and box and box["x"] >= 0 and box["x"] + box["width"] <= width + 1, f"sw={sw} box={box}")
            ph = page.locator(".interest-add input").evaluate(PLACEHOLDER_FIT_JS)
            check(f"5a. [{label}] the add-topic placeholder is not clipped",
                  ph["fits"],
                  f"placeholder={ph['placeholder']!r} {ph['text']}px vs room {ph['room']}px")
            page.screenshot(path=str(Path(env.tmp) / f"interests_{width}.png"))
            ctx.close()
        print("shots in", env.tmp)
        browser.close()
finally:
    env.stop()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
