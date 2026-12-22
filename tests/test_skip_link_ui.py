"""The app shell exposes a first-focusable Skip to content link.

Expected values, written before running:
- On a freshly loaded signed-in shell at 375x812 and 1280x800
  (light/dark), the first focusable element in DOM order is an anchor
  `.skip-link` with text "Skip to content" and href "#main-content",
  before the sidebar, header and tabs.
- Unfocused, the fixed link sits off-screen (bottom <= 0) and changes no
  layout; after a keyboard Tab from the top of the document it is fully
  inside the viewport (>=44px high, visible outline) without moving the
  header/content boxes.
- Enter moves focus to `.content#main-content`, prevents/as no SPA hash
  (`location.hash` empty), resets .content scrollTop to 0 so the page
  heading is visible, hides the skip link again, and the next Tab lands
  on the first focusable control inside .content (or, for an empty view
  with no content controls, does not jump back into sidebar/header/tab
  chrome).
- This works on all eight views (Chat, Feed, Ideas, Goals, Library,
  Approvals, Projects, Settings); no duplicate links, no overflow or
  page errors; 320x568 light carries the same focused-link visibility.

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
VIEWS = ["chat", "feed", "ideas", "goals", "library", "approvals", "projects", "settings"]
VIEW_READY = {
    "chat": ".composer__ta", "feed": ".feed-react", "ideas": ".create-row",
    "goals": ".goal-row", "library": ".section", "approvals": ".section",
    "projects": ".section", "settings": ".settings-nav button",
}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.feed_add(uid, "post", "A feed item", "Body of the feed item.",
                   sources=[{"url": "https://example.test/news"}])
    store.idea_add(uid, "Idea one", "Some details")
    store.goal_add(uid, "Goal one", "details")


FOCUSABLE_JS = """() => {
  const sel = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[tabindex]';
  return [...document.querySelectorAll(sel)].filter(el => {
    if (el.tabIndex < 0) return false;
    if (el.disabled || el.closest('[inert]') || el.hidden) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }).map(el => ({
    tag: el.tagName, cls: String(el.className || ''), id: el.id || '',
    text: (el.getAttribute('aria-label') || el.innerText || el.value || el.title || '')
      .trim().replace(/\\s+/g, ' ').slice(0, 40),
  }));
}"""


def reset_tab_start(page):
    """Put sequential focus navigation at the top of the document."""
    page.evaluate("""() => {
      const ae = document.activeElement;
      if (ae && ae !== document.body && ae.blur) ae.blur();
      document.body.tabIndex = -1;
      document.body.focus({ preventScroll: true });
    }""")


def skip_info(page):
    return page.evaluate("""() => {
      const s = document.querySelector('.skip-link');
      if (!s) return {missing: true};
      const r = s.getBoundingClientRect();
      const cs = getComputedStyle(s);
      const c = document.querySelector('.content');
      const cr = c ? c.getBoundingClientRect() : null;
      const h = document.querySelector('.header');
      const hr = h ? h.getBoundingClientRect() : null;
      return {missing: false, tag: s.tagName, href: s.getAttribute('href'),
        text: s.textContent.trim(), top: r.top, bottom: r.bottom, left: r.left,
        right: r.right, w: r.width, h: r.height,
        outlineStyle: cs.outlineStyle,
        outlineWidth: parseFloat(cs.outlineWidth) || 0,
        content: cr ? {top: cr.top, left: cr.left, h: cr.height} : null,
        header: hr ? {top: hr.top, h: hr.height} : null,
        count: document.querySelectorAll('.skip-link').length,
        hash: location.hash};
    }""")


def reset_and_tab(page, label, tag):
    reset_tab_start(page)
    page.keyboard.press("Tab")
    active = page.evaluate("""() => {
      const a = document.activeElement;
      return a ? {tag: a.tagName, cls: String(a.className || ''), id: a.id || '',
        text: (a.textContent || '').trim().slice(0, 40)} : null;
    }""")
    check(f"[{label}] {tag}: first Tab focuses the Skip to content link",
          bool(active) and "skip-link" in active["cls"].split()
          and active["text"] == "Skip to content",
          active)
    return bool(active) and "skip-link" in active["cls"].split()


def run_combo(browser, env, width, height, dark, full_views=True, screenshot=True):
    label = f"{width}px {'dark' if dark else 'light'}"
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

    def shot(name):
        if SHOTS is not None and screenshot:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))

    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".content .chat", timeout=15000)
    page.wait_for_timeout(500)

    # 1. First focusable in DOM order is the skip link before all chrome.
    focusables = page.evaluate(FOCUSABLE_JS)
    first = focusables[0] if focusables else None
    check(f"[{label}] first focusable in DOM is .skip-link before sidebar/header/tabs",
          bool(first) and "skip-link" in first["cls"].split()
          and first["text"] == "Skip to content",
          f"first={first} total={len(focusables)}")
    info = skip_info(page)
    if info.get("missing"):
        check(f"[{label}] skip link exists", False, info)
        overflow = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        check(f"[{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
        check(f"[{label}] no page errors", not errors, errors)
        ctx.close()
        return

    check(f"[{label}] skip link anchor label and href",
          info["tag"] == "A" and info["href"] == "#main-content"
          and info["text"] == "Skip to content", info)
    check(f"[{label}] skip link is hidden off-screen before focus",
          info["bottom"] <= 0 or info["top"] >= height or info["right"] <= 0,
          f"rect=({info['left']},{info['top']},{info['right']},{info['bottom']})")
    before_content = info["content"]
    before_header = info["header"]

    # 2. Keyboard Tab reaches the link first; it is visible and >=44px high.
    got_skip = reset_and_tab(page, label, "focus")
    if not got_skip:
        overflow = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        check(f"[{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
        check(f"[{label}] no page errors", not errors, errors)
        ctx.close()
        return
    info = skip_info(page)
    check(f"[{label}] focused skip link fully visible in viewport",
          info["top"] >= 0 and info["left"] >= 0
          and info["right"] <= width + 0.5 and info["bottom"] <= height + 0.5,
          f"rect=({info['left']},{info['top']},{info['right']},{info['bottom']})")
    check(f"[{label}] focused skip link is at least 44px high", info["h"] >= 44,
          f"h={info['h']} w={info['w']}")
    check(f"[{label}] focused skip link shows a focus indicator",
          info["outlineStyle"] != "none" and info["outlineWidth"] >= 2, info)
    check(f"[{label}] showing skip link does not shift header/content layout",
          before_content and info["content"]
          and abs(before_content["top"] - info["content"]["top"]) <= 0.5
          and abs(before_content["h"] - info["content"]["h"]) <= 0.5
          and before_header and info["header"]
          and abs(before_header["top"] - info["header"]["top"]) <= 0.5
          and abs(before_header["h"] - info["header"]["h"]) <= 0.5,
          f"before={before_content}/{before_header} after={info['content']}/{info['header']}")
    shot("skip-focused")

    # 3. Scrolled Settings: Enter focuses #main-content, resets scroll, cleans hash.
    page.evaluate("nav('settings')")
    page.wait_for_selector(".settings-nav button", timeout=15000)
    page.wait_for_timeout(400)
    page.evaluate("() => { document.querySelector('.content').scrollTop = 1500; }")
    page.wait_for_timeout(150)
    deep = page.evaluate("document.querySelector('.content').scrollTop")
    check(f"[{label}] settings scrolled before skip activation", deep >= 1000, f"scrollTop={deep}")
    got_skip = reset_and_tab(page, label, "settings scroll")
    if got_skip:
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        after = page.evaluate("""() => {
          const a = document.activeElement;
          const c = document.querySelector('.content');
          const h = c.querySelector('h1, h2');
          const hr = h ? h.getBoundingClientRect() : null;
          const cr = c.getBoundingClientRect();
          const s = document.querySelector('.skip-link');
          const sr = s ? s.getBoundingClientRect() : null;
          return {tag: a ? a.tagName : null, id: a ? a.id : null,
            cls: a ? String(a.className || '') : null,
            hash: location.hash, scrollTop: c.scrollTop,
            headingVisible: !!hr && hr.top >= cr.top - 1 && hr.bottom <= cr.bottom + 1,
            skipBottom: sr ? sr.bottom : null,
            count: document.querySelectorAll('.skip-link').length};
        }""")
        check(f"[{label}] Enter moves focus to #main-content",
              after["id"] == "main-content" and "content" in (after["cls"] or "").split(),
              after)
        check(f"[{label}] skip activation does not write an SPA hash",
              after["hash"] == "", f"hash={after['hash']!r}")
        check(f"[{label}] skip activation resets content scroll to top",
              after["scrollTop"] == 0, f"scrollTop={after['scrollTop']}")
        check(f"[{label}] content heading is visible at the top after skip",
              after["headingVisible"], after)
        check(f"[{label}] skip link hides again after activation",
              after["skipBottom"] is not None and after["skipBottom"] <= 0, after)
        check(f"[{label}] exactly one skip link after render", after["count"] == 1, after)
        # Next Tab must land on the first focusable control inside content.
        page.keyboard.press("Tab")
        nxt = page.evaluate("""() => {
          const a = document.activeElement;
          return a ? {tag: a.tagName, cls: String(a.className || ''),
            text: (a.getAttribute('aria-label') || a.innerText || a.value || '')
              .trim().replace(/\\s+/g, ' ').slice(0, 40),
            inside: !!a.closest('.content'),
            chrome: !!a.closest('.sidebar, .header')} : null;
        }""")
        inside = page.evaluate("""() => {
          const c = document.querySelector('.content');
          const sel = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[tabindex]';
          return [...c.querySelectorAll(sel)].some(el => {
            if (el.tabIndex < 0 || el.disabled || el.closest('[inert]') || el.hidden) return false;
            const s = getComputedStyle(el);
            if (s.display === 'none' || s.visibility === 'hidden') return false;
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
          });
        }""")
        if inside:
            check(f"[{label}] next Tab stays inside .content after skip",
                  bool(nxt) and nxt["inside"], nxt)
        else:
            check(f"[{label}] next Tab does not return to sidebar/header/tab chrome",
                  bool(nxt) and not nxt["chrome"], nxt)
        shot("skip-after-enter-settings")

    if full_views:
        # 4. Every main view: first Tab is the skip link; Enter focuses content;
        #    next Tab stays in content when the view has controls.
        for view in VIEWS:
            page.evaluate("(v) => nav(v)", view)
            page.wait_for_selector(f".content {VIEW_READY[view]}", timeout=15000)
            page.wait_for_timeout(450)
            if not reset_and_tab(page, label, view):
                continue
            page.keyboard.press("Enter")
            page.wait_for_timeout(150)
            out = page.evaluate("""() => {
              const a = document.activeElement;
              const c = document.querySelector('.content');
              const sel = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[tabindex]';
              const has = [...c.querySelectorAll(sel)].some(el => {
                if (el.tabIndex < 0 || el.disabled || el.closest('[inert]') || el.hidden) return false;
                const s = getComputedStyle(el);
                if (s.display === 'none' || s.visibility === 'hidden') return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              });
              return {id: a ? a.id : null, hash: location.hash,
                inside: !!(a && a.closest('.content')), has};
            }""")
            check(f"[{label}] {view}: Enter focuses #main-content with clean hash",
                  out["id"] == "main-content" and out["hash"] == "", out)
            page.keyboard.press("Tab")
            nxt = page.evaluate("""() => {
              const a = document.activeElement;
              return a ? {inside: !!a.closest('.content'),
                chrome: !!a.closest('.sidebar, .header'),
                cls: String(a.className || ''), text: (a.innerText || a.getAttribute('aria-label') || '')
                  .trim().replace(/\\s+/g, ' ').slice(0, 30)} : null;
            }""")
            if out["has"]:
                check(f"[{label}] {view}: next Tab stays inside .content",
                      bool(nxt) and nxt["inside"], nxt)
            else:
                check(f"[{label}] {view}: next Tab does not return to chrome",
                      bool(nxt) and not nxt["chrome"], nxt)

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    check(f"[{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for dark in (False, True):
            run_combo(browser, env, 375, 812, dark, full_views=True, screenshot=True)
            run_combo(browser, env, 1280, 800, dark, full_views=True, screenshot=True)
        run_combo(browser, env, 320, 568, False, full_views=False, screenshot=False)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
