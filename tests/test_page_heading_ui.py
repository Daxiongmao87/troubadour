"""Every view exposes one accessible level-one page heading.

Expected values, written before running:

1. At 375x812 and 1280x800 light/dark (plus 320x568 light) each of
   Chat, Feed, Ideas, Goals, Library, Approvals, Projects and Settings
   has exactly one h1 whose text matches the view title:
   - seven views render the visible `.page-head` title as h1.section__title
     with the previous visual style (font-size 21px, weight 700,
     letter-spacing -0.42px, margin 0, block, top 68 at 375 / top 80 at
     1280, height 31.5, no clipping);
   - Chat has no visual page head by design; its header/active tab names
     the view, so it carries a screen-reader-visible h1.sr-only "Chat"
     (not display:none/hidden).
2. On-page heading levels descend with no skipped levels: Ideas has
   h2 Suggestions / Your ideas; Goals has h2 Tracking / Goals with the
   previous 14px/650 flex style; Projects has h2 Acceptance ledger with
   its previous 12px/700 uppercase style; Settings has h2 groups
   (LLM endpoint, Extensions, Agent, Proactive, Interests, Memory files,
   Secrets, Access & invites, Notifications, Nodes, System, Android app,
   Appearance) and h3 subsections (Agent identity, Subagent model,
   optional, Sharing the model, Skills, Sandbox desktop, Scheduled)
   with their previous 17px/14px styles; the Sandbox pane heading is h2
   with its previous 14px style.
3. No page errors, horizontal overflow or clipped titles; screenshots
   at 375 and 1280 light/dark inspected.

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

VIEWS = ["chat", "feed", "ideas", "goals", "library", "approvals", "projects", "settings"]
TITLES = {"chat": "Chat", "feed": "Feed", "ideas": "Ideas", "goals": "Goals",
          "library": "Library", "approvals": "Approvals", "projects": "Projects",
          "settings": "Settings"}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.events_append(anchor, "card", {"source": "Agent", "spec": {
        "version": 1, "title": "Deployment Preferences", "size": "normal",
        "components": [{"type": "text", "text": "Choose a tier.", "style": "heading"}]}})
    store.feed_add(uid, "post", "A feed item", "Body of the feed item.",
                   sources=[{"url": "https://example.test/news"}])
    store.idea_add(uid, "Idea one", "Some details")
    store.goal_add(uid, "Goal one", "details")
    store.chat_create(uid, "Side task", "side")
    p = store.project_add(uid, "Running project", "Spec", time.time())
    store.project_set(p["id"], {"status": "running"})
    store.claim_greeting(uid)


HEADINGS_JS = r"""() => {
  const all = [];
  for (const el of document.querySelectorAll('h1,h2,h3,h4,h5,h6')) {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || el.hidden
        || el.closest('[hidden],[aria-hidden="true"]')) continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    // Drop headings inside the closed Sandbox pane (off-canvas on mobile).
    const pane = el.closest('.pane');
    if (pane && !pane.classList.contains('open')) continue;
    all.push({
      level: +el.tagName.slice(1),
      tag: el.tagName,
      text: (el.textContent || '').trim().replace(/\s+/g, ' '),
      cls: el.className,
      sr: r.width <= 1.5 && r.height <= 1.5,
      fs: cs.fontSize, fw: cs.fontWeight, ls: cs.letterSpacing,
      margin: cs.margin, display: cs.display, gap: cs.gap,
      rect: {x: +r.x.toFixed(1), y: +r.y.toFixed(1), w: +r.width.toFixed(1), h: +r.height.toFixed(1)},
      clip: el.scrollWidth - el.clientWidth,
    });
  }
  const ph = document.querySelector('.page-head .section__title');
  const phInfo = ph ? (() => {
    const cs = getComputedStyle(ph), r = ph.getBoundingClientRect();
    return {tag: ph.tagName, fs: cs.fontSize, fw: cs.fontWeight, ls: cs.letterSpacing,
      margin: cs.margin, display: cs.display,
      rect: {x: +r.x.toFixed(1), y: +r.y.toFixed(1), w: +r.width.toFixed(1), h: +r.height.toFixed(1)},
      clip: ph.scrollWidth - ph.clientWidth};
  })() : null;
  const goalSec = document.querySelector('.section .section .section__title');
  const goalInfo = goalSec ? (() => {
    const cs = getComputedStyle(goalSec), r = goalSec.getBoundingClientRect();
    return {tag: goalSec.tagName, fs: cs.fontSize, fw: cs.fontWeight, ls: cs.letterSpacing,
      margin: cs.margin, display: cs.display, gap: cs.gap, h: +r.height.toFixed(1)};
  })() : null;
  const ledger = document.querySelector('.acceptance-ledger__title');
  const ledgerInfo = ledger ? (() => {
    const cs = getComputedStyle(ledger), r = ledger.getBoundingClientRect();
    return {tag: ledger.tagName, fs: cs.fontSize, fw: cs.fontWeight, ls: cs.letterSpacing,
      margin: cs.margin, display: cs.display, h: +r.height.toFixed(1)};
  })() : null;
  const setHead = document.querySelector('.settings-group h2');
  const setSub = document.querySelector('.settings-group h3');
  const style = (e) => {
    if (!e) return null;
    const cs = getComputedStyle(e);
    return {tag: e.tagName, fs: cs.fontSize, fw: cs.fontWeight, ls: cs.letterSpacing,
      margin: cs.margin, display: cs.display};
  };
  const pane = document.querySelector('.pane__head h2, .pane__head h3');
  const paneInfo = pane ? (() => {
    const cs = getComputedStyle(pane);
    return {tag: pane.tagName, text: (pane.textContent || '').trim(), fs: cs.fontSize,
      fw: cs.fontWeight, margin: cs.margin};
  })() : null;
  return {
    headings: all, pageHead: phInfo, goal: goalInfo, ledger: ledgerInfo,
    settingsHead: style(setHead), settingsSub: style(setSub), pane: paneInfo,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    errors: window.__tbErrors || [],
  };
}"""


def shot(page, view, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"page-heading-{view}-{width}-{'dark' if dark else 'light'}.png"))


def no_skip(levels):
    if not levels or levels[0] != 1:
        return False
    return all(b <= a + 1 for a, b in zip(levels, levels[1:]))


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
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
    page.wait_for_timeout(650)

    for view in VIEWS:
        page.evaluate(f"nav('{view}')")
        if view == "chat":
            page.wait_for_selector(".composer__ta", timeout=15000)
        elif view == "settings":
            page.wait_for_selector(".settings-nav button", timeout=15000)
        else:
            page.wait_for_selector(".page-head .section__title", timeout=15000)
        page.wait_for_timeout(750)
        info = page.evaluate(HEADINGS_JS)
        hs = info["headings"]
        h1s = [h for h in hs if h["level"] == 1]
        by = {(h["level"], h["text"]) for h in hs}
        title = TITLES[view]
        check(f"1. [{label}] {view}: exactly one h1 titled {title!r}",
              len(h1s) == 1 and h1s[0]["text"] == title, h1s)
        if view == "chat":
            check(f"1. [{label}] chat h1 is the screen-reader heading",
                  len(h1s) == 1 and h1s[0]["sr"] and "sr-only" in h1s[0]["cls"],
                  h1s)
            check(f"2. [{label}] chat card title/heading nest as h2 then h3",
                  (2, "Deployment Preferences") in by and (3, "Choose a tier.") in by,
                  sorted(by))
        else:
            ph = info["pageHead"]
            check(f"1. [{label}] {view}: visible page h1 keeps prior style",
                  bool(ph) and ph["tag"] == "H1"
                  and ph["fs"] == "21px" and ph["fw"] == "700"
                  and ph["ls"] == "-0.42px" and ph["margin"] == "0px"
                  and ph["display"] == "block"
                  and abs(ph["rect"]["x"] - (10 if width < 768 else 336)) <= 1
                  and abs(ph["rect"]["y"] - (68 if width < 768 else 80)) <= 1
                  and abs(ph["rect"]["h"] - 31.5) <= 0.6
                  and ph["rect"]["w"] > 200 and ph["clip"] <= 0,
                  ph)
        levels = [h["level"] for h in hs]
        check(f"2. [{label}] {view}: heading order starts at h1 and skips no level",
              no_skip(levels), [(h["level"], h["text"]) for h in hs])
        if view == "ideas":
            check(f"2. [{label}] ideas: h2 Suggestions and Your ideas kept",
                  (2, "Suggestions") in by and (2, "Your ideas") in by, sorted(by))
        elif view == "goals":
            check(f"2. [{label}] goals: h2 Tracking and Goals kept with prior style",
                  (2, "Tracking") in by and (2, "Goals") in by
                  and info["goal"] and info["goal"]["tag"] == "H2"
                  and info["goal"]["fs"] == "14px" and info["goal"]["fw"] == "650"
                  and info["goal"]["ls"] == "-0.168px"
                  and info["goal"]["margin"] == "8px 0px 12px"
                  and info["goal"]["display"] == "flex" and info["goal"]["gap"] == "8px"
                  and abs(info["goal"]["h"] - 21) <= 0.6,
                  {"headings": sorted(by), "goal": info["goal"]})
        elif view == "projects":
            check(f"2. [{label}] projects: h2 Acceptance ledger keeps prior style",
                  (2, "Acceptance ledger") in by and info["ledger"]
                  and info["ledger"]["tag"] == "H2"
                  and info["ledger"]["fs"] == "12px" and info["ledger"]["fw"] == "700"
                  and info["ledger"]["ls"] == "0.72px"
                  and info["ledger"]["margin"] == "20px 0px 8px"
                  and info["ledger"]["display"] == "flex"
                  and abs(info["ledger"]["h"] - 18) <= 0.6,
                  {"headings": sorted(by), "ledger": info["ledger"]})
        elif view == "settings":
            groups = ["LLM endpoint", "Extensions", "Agent", "Proactive", "Interests",
                      "Memory files", "Secrets", "Access & invites", "Notifications",
                      "Nodes", "System", "Android app", "Recording", "Appearance"]
            missing = [g for g in groups if (2, g) not in by]
            subs = ["Agent identity", "Subagent model (optional)",
                    "Sharing the model", "Skills", "Sandbox desktop", "Scheduled"]
            miss_sub = [s for s in subs if (3, s) not in by]
            check(f"2. [{label}] settings: h2 groups and h3 subsections kept",
                  not missing and not miss_sub,
                  {"missingGroups": missing, "missingSubs": miss_sub})
            check(f"2. [{label}] settings: group/sub heading styles unchanged",
                  info["settingsHead"] and info["settingsHead"]["tag"] == "H2"
                  and info["settingsHead"]["fs"] == "17px"
                  and info["settingsHead"]["fw"] == "650"
                  and info["settingsHead"]["ls"] == "-0.204px"
                  and info["settingsHead"]["margin"] == "0px 0px 4px"
                  and info["settingsSub"] and info["settingsSub"]["tag"] == "H3"
                  and info["settingsSub"]["fs"] == "14px"
                  and info["settingsSub"]["fw"] == "650"
                  and info["settingsSub"]["ls"] == "-0.168px"
                  and info["settingsSub"]["margin"] == "0px 0px 8px",
                  {"head": info["settingsHead"], "sub": info["settingsSub"]})
        check(f"2. [{label}] {view}: Sandbox pane heading is h2 with prior style",
              info["pane"] and info["pane"]["tag"] == "H2"
              and info["pane"]["text"] == "Sandbox desktop"
              and info["pane"]["fs"] == "14px"
              and info["pane"]["fw"] == "650"
              and info["pane"]["margin"] == "0px",
              info["pane"])
        check(f"3. [{label}] {view}: no horizontal overflow",
              info["overflow"] <= 0, f"overflow={info['overflow']}")
        if screenshot_views(view, width, dark):
            shot(page, view, width, dark)

    check(f"3. [{label}] no page errors", not errors, errors)
    ctx.close()


def screenshot_views(view, width, dark):
    # Capture the heading-rich representative views; all are captured at
    # 375/1280 light/dark and the extra 320 light combo.
    return view in ("chat", "feed", "ideas", "goals", "projects", "settings")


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
