"""The Feed hint separates the interests "Change" action from its sentence.

Expected values, written before running:

1. With no researched topics, the Feed hint renders "... Settings -> Interests.
   Change" with a real word space: the gap between the last text character and
   the Change button is >= 2px, and the DOM text contains "Interests. Change"
   rather than "Interests.Change".
2. With researched topics, the hint ends "... <topics>. Change" with a single
   space and no double space.
3. Change still opens Settings, the hint stays unclipped, there is no
   horizontal overflow at 375x812, 1280x800 and 320x568, and no page error.
4. Checks run at 375x812 and 1280x800 in light and dark.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ["TROUBADOUR_SEARCH_URL"] = "http://127.0.0.1:9"     # configured; nothing is fetched here
os.environ["TROUBADOUR_SEARCH"] = "ddgs"                       # on (the runner turns it off)

from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

GAP_JS = r"""() => {
  const about = document.querySelector('.feed-about');
  const btn = about.querySelector('.linkbtn');
  if (!btn) return {error: 'missing Change button'};
  const r = btn.getBoundingClientRect();
  let end = null, lastTop = null;
  for (const n of [...about.childNodes].reverse()) {
    if (n === btn || n.nodeType !== 3) continue;
    const txt = n.textContent.replace(/\s+$/, '');
    if (!txt.length) continue;
    const range = document.createRange();
    range.setStart(n, 0);
    range.setEnd(n, txt.length);
    const rects = [...range.getClientRects()].filter(x => x.width > 0);
    if (rects.length) {
      const last = rects[rects.length - 1];
      end = last.right; lastTop = last.top;
      break;
    }
  }
  const sameLine = end !== null && Math.abs(lastTop - r.top) < 4;
  return {
    text: about.textContent,
    sameLine,
    gap: end === null ? null : +(r.left - end).toFixed(2),
    clipped: about.scrollWidth > about.clientWidth + 1,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def seed_empty(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})


def seed_topics(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    now = int(time.time())
    store.interest_record(
        uid, "Open-weight language models", "interest", "active",
        [{"chat_id": 1, "seq": 1, "created_at": now},
         {"chat_id": 1, "seq": 2, "created_at": now - 90000}],
        now, source="owner")


def open_feed(page, env):
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.evaluate("nav('feed')")
    page.wait_for_selector(".feed-about .linkbtn", timeout=15000)


def new_page(browser, env, width, height, dark):
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width < 768), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    return ctx, page, errors


def run_empty(browser, env, width, height, dark, shot, navigate=True):
    label = f"empty {width}px {'dark' if dark else 'light'}"
    ctx, page, errors = new_page(browser, env, width, height, dark)
    open_feed(page, env)
    out = page.evaluate(GAP_JS)
    check(f"1. [{label}] hint has a visible space before Change",
          out.get("gap") is not None
          and (not out.get("sameLine") or out["gap"] >= 2), out)
    check(f"1. [{label}] DOM text reads 'Interests. Change'",
          "Interests. Change" in out.get("text", "")
          and "Interests.Change" not in out.get("text", ""),
          out.get("text", "")[-70:])
    check(f"3. [{label}] hint is not clipped", not out.get("clipped"))
    check(f"3. [{label}] no horizontal overflow", out.get("overflow", 1) <= 0,
          f"overflow={out.get('overflow')}")
    if shot and SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"feed-empty-{width}-{'dark' if dark else 'light'}.png"))
    if navigate:
        page.locator(".feed-about .linkbtn").click()
        page.wait_for_selector(".settings-nav", timeout=8000)
        check(f"2. [{label}] Change opens Settings",
              page.locator(".settings-nav").count() >= 1)
    check(f"4. [{label}] no page errors", not errors, errors)
    ctx.close()


def run_topics(browser, env, width, height, dark, shot, navigate=True):
    label = f"topics {width}px {'dark' if dark else 'light'}"
    ctx, page, errors = new_page(browser, env, width, height, dark)
    open_feed(page, env)
    out = page.evaluate(GAP_JS)
    text = out.get("text", "")
    check(f"2. [{label}] topics hint has a visible space before Change",
          out.get("gap") is not None
          and (not out.get("sameLine") or out["gap"] >= 2), out)
    check(f"2. [{label}] topics hint has one space, not two or none",
          ". Change" in text and ".  Change" not in text
          and ".Change" not in text, text[-70:])
    check(f"2. [{label}] researched topic is shown",
          "Open-weight language models" in text, text[:120])
    check(f"3. [{label}] hint is not clipped", not out.get("clipped"))
    check(f"3. [{label}] no horizontal overflow", out.get("overflow", 1) <= 0,
          f"overflow={out.get('overflow')}")
    if shot and SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"feed-topics-{width}-{'dark' if dark else 'light'}.png"))
    if navigate:
        page.locator(".feed-about .linkbtn").click()
        page.wait_for_selector(".settings-nav", timeout=8000)
        check(f"2. [{label}] Change opens Settings",
              page.locator(".settings-nav").count() >= 1)
    check(f"4. [{label}] no page errors", not errors, errors)
    ctx.close()


env_empty = Env(seed=seed_empty).start()
env_topics = Env(seed=seed_topics).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in ((375, 812), (1280, 800)):
            for dark in (False, True):
                run_empty(browser, env_empty, width, height, dark, True)
                run_topics(browser, env_topics, width, height, dark, True)
        run_empty(browser, env_empty, 320, 568, False, False, navigate=False)
        run_topics(browser, env_topics, 320, 568, False, False, navigate=False)
        browser.close()
finally:
    env_empty.stop()
    env_topics.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
