"""WCAG 2.2 AA contrast for tertiary (--muted-2) text and placeholders.

Expected values, written before running (WCAG 2.2 SC 1.4.3, AA):
- Normal-size text and placeholder text need an unrounded contrast ratio
  of at least 4.5:1 against the surface it is drawn on.
- tokens.css declares one light and one dark palette; --muted-2 drives
  timestamps, metadata, hints and placeholders across the app.
- --muted-2 must clear 4.5:1 on --bg, --surface, --surface-2 and --card
  in both themes, stay dimmer than --muted in each theme, and rendered
  muted-2 samples must measure >= 4.5:1 at 375x812 and 1280x800 in light
  and dark.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from journey_kit import Env, ROOT
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None
SURFACES = ("--bg", "--surface", "--surface-2", "--card")


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def parse_tokens(text):
    def block(sel):
        m = re.search(sel + r"\s*\{(.*?)\}", text, re.S)
        if not m:
            raise SystemExit(f"missing {sel} block in tokens.css")
        return dict(re.findall(r"(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{6})\s*;",
                               m.group(1)))
    return {"light": block(":root"), "dark": block(r"html\.dark")}


def luminance(hexc):
    h = hexc.lstrip("#")
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
           for v in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def token_checks():
    tokens = parse_tokens((ROOT / "web/css/tokens.css").read_text())
    for theme in ("light", "dark"):
        t = tokens[theme]
        for surface in SURFACES:
            ratio = contrast(t["--muted-2"], t[surface])
            check(f"token [{theme}] --muted-2 >= 4.5:1 on {surface}",
                  ratio >= 4.5, f"{ratio:.3f}:1 ({t['--muted-2']} on {t[surface]})")
        # tertiary stays closer to the background than secondary (dimmer)
        muted2_l, muted_l = luminance(t["--muted-2"]), luminance(t["--muted"])
        dimmer = muted2_l > muted_l if theme == "light" else muted2_l < muted_l
        check(f"token [{theme}] --muted-2 stays dimmer than --muted",
              t["--muted-2"].lower() != t["--muted"].lower() and dimmer,
              f"muted-2={t['--muted-2']} muted={t['--muted']}")


CONTRAST_JS = r"""(args) => {
  const [selector, pseudo] = args;
  const el = document.querySelector(selector);
  if (!el) return {error: 'missing ' + selector};
  const parse = s => {
    const m = s.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[ ,/]+/).filter(Boolean).map(Number);
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const toHex = c => '#' + [c.r, c.g, c.b].map(v => Math.round(v).toString(16).padStart(2, '0')).join('');
  const lum = c => {
    const f = v => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const cs = getComputedStyle(el, pseudo || null);
  const fg = parse(cs.color);
  if (!fg) return {error: 'unparsed fg ' + cs.color};
  let cur = el, bg = null;
  while (cur && cur.nodeType === 1) {
    const b = parse(getComputedStyle(cur).backgroundColor);
    if (b && b.a >= 0.99) { bg = b; break; }
    cur = cur.parentElement;
  }
  if (!bg) {
    const b = parse(getComputedStyle(document.body).backgroundColor);
    bg = b && b.a > 0 ? b : {r: 255, g: 255, b: 255, a: 1};
  }
  const l1 = lum(fg), l2 = lum(bg);
  return {ratio: (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05),
          fg: toHex(fg), bg: toHex(bg), color: cs.color, size: cs.fontSize};
}"""


def measure(page, selector, pseudo=None):
    out = page.evaluate(CONTRAST_JS, [selector, pseudo])
    if out.get("error"):
        return out
    check(f"rendered [{page._ux_label}] {selector}{pseudo or ''} >= 4.5:1",
          out["ratio"] >= 4.5,
          f"{out['ratio']:.3f}:1 fg={out['fg']} bg={out['bg']} size={out['size']}")
    return out


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.feed_add(uid, "post", "A feed item",
                   "Body of the feed item with some text to read.",
                   sources=[{"url": "https://example.test/news"}])
    store.idea_add(uid, "Idea one", "Some details")
    store.claim_greeting(uid)


def run_combo(browser, env, width, dark):
    label = f"{width}px {'dark' if dark else 'light'}"
    height = 812 if width == 375 else 800
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width == 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    page._ux_label = label
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".b__meta span", timeout=15000)
    measure(page, ".b__meta span")
    if width > 600:
        measure(page, ".composer__hint")

    page.evaluate("nav('ideas')")
    page.wait_for_selector(".card__meta", timeout=15000)
    measure(page, ".card__meta")
    measure(page, ".create-row input", "::placeholder")
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"ideas-{width}-{'dark' if dark else 'light'}.png"))

    page.evaluate("nav('feed')")
    page.wait_for_selector(".feed-date", timeout=15000)
    measure(page, ".feed-date")

    page.evaluate("nav('settings')")
    page.locator(".settings-nav button:has-text('Memory files')").click()
    page.wait_for_selector(".mem-stamp", timeout=15000)
    measure(page, ".mem-stamp")
    if SHOTS is not None:
        page.screenshot(path=str(SHOTS / f"memory-{width}-{'dark' if dark else 'light'}.png"))

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"layout [{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    check(f"no page errors [{label}]", not errors, errors)
    ctx.close()


token_checks()
env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            for dark in (False, True):
                run_combo(browser, env, width, dark)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
