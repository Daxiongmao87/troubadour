"""The remaining standalone sidebar and Feed-hint targets meet the floor.

Expected values, written before running:

1. At 375x812 light/dark and 320x568 light, with the mobile sidebar
   open, the interactive "Agent chats (N)" `.thread-group` button is at
   least 44x44 CSS px, its label is vertically centered, its text is
   unclipped, it expands/collapses the agent chat rows, and the static
   "Side chats" label keeps its original compact height (not forced to
   44px).
2. At those sizes the Feed hint "Change" `.linkbtn` is at least 44x44
   CSS px, unclipped, no horizontal overflow; the hint keeps a visible
   gap before Change, and clicking Change opens Settings.
3. At 1280x800 light/dark desktop stays compact: sidebar group about
   37px high, Feed Change inline about 17px high, typography unchanged.
4. No page errors, clipped target text or horizontal overflow anywhere.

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
FLOOR = 44


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:240]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    now = int(time.time())
    store.interest_record(
        uid, "Open-weight language models", "interest", "active",
        [{"chat_id": anchor, "seq": 1, "created_at": now}], now,
        source="owner")
    store.chat_create(uid, "Side task", "side")
    p = store.project_add(uid, "Running project", "Spec", time.time())
    store.project_set(p["id"], {"status": "running"})
    store.claim_greeting(uid)


BOX_JS = r"""() => {
  const btn = document.querySelector('.sidebar .thread-group:not(.is-static)');
  const stat = document.querySelector('.sidebar .thread-group.is-static');
  const out = {btn: null, stat: null};
  if (btn) {
    const r = btn.getBoundingClientRect();
    const cs = getComputedStyle(btn);
    const range = document.createRange();
    const textNode = [...btn.childNodes].find(n => n.nodeType === 3 && n.textContent.trim());
    let textRect = null;
    if (textNode) {
      range.setStart(textNode, 0);
      range.setEnd(textNode, textNode.textContent.length);
      textRect = range.getBoundingClientRect();
    }
    out.btn = {
      w: +r.width.toFixed(1), h: +r.height.toFixed(1),
      top: r.top, bottom: r.bottom,
      text: btn.textContent.trim(), aria: btn.getAttribute('aria-expanded'),
      scrollW: btn.scrollWidth, clientW: btn.clientWidth,
      scrollH: btn.scrollHeight, clientH: btn.clientHeight,
      display: cs.display, align: cs.alignItems,
      padTop: cs.paddingTop, padBottom: cs.paddingBottom,
      textMid: textRect ? +(textRect.top + textRect.height / 2).toFixed(2) : null,
      boxMid: +((r.top + r.bottom) / 2).toFixed(2),
    };
  }
  if (stat) {
    const r = stat.getBoundingClientRect();
    out.stat = {w: +r.width.toFixed(1), h: +r.height.toFixed(1),
                text: stat.textContent.trim()};
  }
  return out;
}"""

HINT_JS = r"""() => {
  const about = document.querySelector('.feed-about');
  const btn = about && about.querySelector('.linkbtn');
  if (!btn) return {error: 'missing Change button'};
  const r = btn.getBoundingClientRect();
  const cs = getComputedStyle(btn);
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
    w: +r.width.toFixed(1), h: +r.height.toFixed(1),
    text: btn.textContent.trim(), fs: cs.fontSize,
    display: cs.display,
    gap: end === null ? null : +(r.left - end).toFixed(2),
    sameLine,
    aboutText: about.textContent.trim().replace(/\s+/g, ' '),
    aboutClipped: about.scrollWidth > about.clientWidth + 1,
    btnClipped: btn.scrollWidth > btn.clientWidth + 1,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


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
    page.wait_for_timeout(500)

    # Sidebar: open the mobile drawer if needed.
    if mobile:
        page.locator(".hamburger").click()
        page.wait_for_selector(".sidebar.open", timeout=8000)
        page.wait_for_timeout(250)
    box = page.evaluate(BOX_JS)
    btn, stat = box["btn"], box["stat"]
    if mobile:
        check(f"1. [{label}] Agent chats group >= 44x44",
              bool(btn) and btn["w"] >= FLOOR and btn["h"] >= FLOOR, btn)
        check(f"1. [{label}] Agent chats label unclipped and vertically centered",
              bool(btn) and btn["scrollW"] <= btn["clientW"] + 1
              and btn["scrollH"] <= btn["clientH"] + 1
              and btn["textMid"] is not None
              and abs(btn["textMid"] - btn["boxMid"]) <= 2.5
              and btn["padTop"] == "0px" and btn["padBottom"] == "0px", btn)
        check(f"1. [{label}] static Side chats label stays compact (not 44)",
              bool(stat) and stat["text"] == "Side chats" and stat["h"] < FLOOR,
              stat)
    else:
        check(f"3. [{label}] desktop Agent chats group stays about 37px",
              bool(btn) and 30 <= btn["h"] <= 40, btn)
        check(f"3. [{label}] desktop static label unchanged",
              bool(stat) and stat["text"] == "Side chats" and stat["h"] < 40,
              stat)
    shot(page, "targets-sidebar", width, dark)

    # Toggle agent chats: rows appear, then collapse; size survives rebuild.
    grp = page.locator(".sidebar .thread-group:not(.is-static)")
    rows0 = page.locator(".sidebar .thread").count()
    before = btn["aria"] if btn else None
    grp.click()
    page.wait_for_function(
        "(prev) => document.querySelector('.sidebar .thread-group:not(.is-static)')"
        ".getAttribute('aria-expanded') !== prev", arg=before, timeout=5000)
    page.wait_for_timeout(250)
    rows1 = page.locator(".sidebar .thread").count()
    expanded = page.locator(
        ".sidebar .thread-group:not(.is-static)").get_attribute("aria-expanded")
    check(f"1. [{label}] Agent chats expands to show rows",
          expanded == "true" and rows1 > rows0, f"rows {rows0}->{rows1}")
    grp.click()
    page.wait_for_function(
        "() => document.querySelector('.sidebar .thread-group:not(.is-static)')"
        ".getAttribute('aria-expanded') === 'false'", timeout=5000)
    page.wait_for_timeout(250)
    rows2 = page.locator(".sidebar .thread").count()
    check(f"1. [{label}] Agent chats collapses back",
          rows2 == rows0, f"rows {rows0}->{rows2}")
    if mobile:
        box2 = page.evaluate(BOX_JS)["btn"]
        check(f"1. [{label}] Agent chats stays >=44 after redraw",
              bool(box2) and box2["w"] >= FLOOR and box2["h"] >= FLOOR, box2)
        # Close the mobile drawer before Feed via its scrim handler.
        page.locator(".sidebar__scrim").dispatch_event("click")
        page.wait_for_function(
            "() => !document.querySelector('.sidebar').classList.contains('open')",
            timeout=5000)
        page.wait_for_timeout(250)

    # Feed hint: Change target and spacing.
    page.evaluate("nav('feed')")
    page.wait_for_selector(".feed-about .linkbtn", timeout=15000)
    page.wait_for_timeout(500)
    hint = page.evaluate(HINT_JS)
    if mobile:
        check(f"2. [{label}] Feed Change >= 44x44",
              hint["w"] >= FLOOR and hint["h"] >= FLOOR, hint)
        check(f"2. [{label}] Feed Change label unclipped + inline-flex",
              hint["text"] == "Change" and hint["fs"] == "12px"
              and hint["display"] == "inline-flex" and not hint["btnClipped"],
              hint)
        check(f"2. [{label}] Feed hint unclipped with visible space before Change",
              not hint["aboutClipped"]
              and ". Change" in hint["aboutText"]
              and ".  Change" not in hint["aboutText"]
              and ".Change" not in hint["aboutText"]
              and hint["gap"] is not None
              and (not hint["sameLine"] or hint["gap"] >= 2), hint)
    else:
        check(f"3. [{label}] desktop Feed Change stays inline compact",
              14 <= hint["h"] <= 22 and hint["text"] == "Change", hint)
        check(f"3. [{label}] desktop Feed hint keeps visible space",
              hint["gap"] is not None and hint["gap"] >= 2
              and ". Change" in hint["aboutText"]
              and ".  Change" not in hint["aboutText"]
              and ".Change" not in hint["aboutText"], hint)
    check(f"4. [{label}] Feed no horizontal overflow",
          hint["overflow"] <= 0, hint)
    shot(page, "targets-feed", width, dark)

    page.locator(".feed-about .linkbtn").click()
    page.wait_for_selector(".settings-nav", timeout=8000)
    page.wait_for_timeout(200)
    check(f"2. [{label}] Change still opens Settings",
          page.locator(".settings-nav").count() >= 1
          and page.locator(".settings-nav button").count() >= 8)
    check(f"4. [{label}] no page errors", not errors, errors)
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
