"""Chatbar text controls keep AA contrast at rest and under hover/focus.

Expected values, written before running (WCAG 2.2 SC 1.4.3 AA = 4.5:1 for
normal 12px text):
- At rest, `label.chatbar__lab` and `select.chatbar__sel` effective rendered
  colors (text color and background composited with the `.chatbar` group
  opacity over the page backdrop) have contrast >= 4.5:1 in light and dark
  at 375x812, 1280x800 and 320x568 light.
  Pre-fix, `.chatbar { opacity: 0.78 }` gives light label 3.48, light select
  3.59, dark label 3.94; post-fix opacity 1 gives light label 5.56, select
  5.87, dark label 5.77 (all >= 4.5).
- Hover and keyboard focus states also stay >= 4.5:1 and do not move the
  label/select (no layout shift).
- The Reasoning select still changes value and the Keyboard shortcuts help
  control still opens/closes its overlay; mobile select/help stay >=44px
  high, desktop select stays ~26px; no horizontal overflow or page errors.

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


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.chat_create(uid, "Side task", "side")
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


CONTRAST_JS = r"""(selector) => {
  const parse = (s) => {
    const m = /rgba?\(([^)]+)\)/.exec(String(s || ''));
    if (!m) return null;
    const p = m[1].split(/[,\s/]+/).filter(Boolean).map(Number);
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const mix = (src, dst, alpha) => ({
    r: src.r * alpha + dst.r * (1 - alpha),
    g: src.g * alpha + dst.g * (1 - alpha),
    b: src.b * alpha + dst.b * (1 - alpha),
    a: 1,
  });
  const comp = (fg, bg) => mix(fg, bg, fg.a);
  const lum = (c) => {
    const f = (v) => {
      const x = v / 255;
      return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const ratio = (a, b) => {
    const la = lum(a), lb = lum(b);
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
  };
  const rgb = (c) => `rgb(${Math.round(c.r)}, ${Math.round(c.g)}, ${Math.round(c.b)})`;
  const el = document.querySelector(selector);
  if (!el) return null;
  const cs = getComputedStyle(el);
  const fg = parse(cs.color);
  const bodyBg = parse(getComputedStyle(document.body).backgroundColor);
  // Ancestor background behind the element's opacity group (root -> parent).
  const chain = [];
  for (let n = el.parentElement; n && n !== document.documentElement; n = n.parentElement) chain.push(n);
  chain.reverse();
  let backdrop = bodyBg;
  for (const a of chain) {
    const bg = parse(getComputedStyle(a).backgroundColor);
    if (bg && bg.a > 0) backdrop = comp(bg, backdrop);
  }
  // Product of opacity along the ancestor chain including the element.
  let op = 1;
  for (let n = el; n && n !== document.documentElement; n = n.parentElement) {
    const o = parseFloat(getComputedStyle(n).opacity);
    if (!Number.isNaN(o)) op *= o;
  }
  const ownBg = parse(cs.backgroundColor);
  const localBg = ownBg && ownBg.a > 0 ? comp(ownBg, backdrop) : backdrop;
  const effBg = mix(localBg, backdrop, op);
  const fgLocal = comp(fg, localBg);
  const effFg = mix(fgLocal, backdrop, op);
  const rect = el.getBoundingClientRect();
  return {
    ratio: +ratio(effFg, effBg).toFixed(2),
    fg: rgb(effFg), bg: rgb(effBg),
    opacity: +op.toFixed(3),
    rect: {x: +rect.x.toFixed(2), y: +rect.y.toFixed(2),
           w: +rect.width.toFixed(2), h: +rect.height.toFixed(2)},
    scrollW: el.scrollWidth, clientW: el.clientWidth,
  };
}"""


def contrast(page, selector):
    return page.evaluate(CONTRAST_JS, selector)


def rects(page):
    return page.evaluate("""() => {
      const r = (s) => { const e = document.querySelector(s); if (!e) return null;
        const b = e.getBoundingClientRect();
        return [ +b.x.toFixed(2), +b.y.toFixed(2), +b.width.toFixed(2), +b.height.toFixed(2) ]; };
      return {bar: r('.chatbar'), label: r('.chatbar__lab'), sel: r('.chatbar__sel'),
              help: r('.chatbar__help')};
    }""")


def same_rect(a, b):
    if not a or not b:
        return False
    for k in a:
        if a[k] is None or b[k] is None:
            if a[k] != b[k]:
                return False
            continue
        if any(abs(x - y) > 0.1 for x, y in zip(a[k], b[k])):
            return False
    return True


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
    page.wait_for_selector(".chatbar__sel", timeout=15000)
    page.wait_for_timeout(600)
    page.mouse.move(0, 0)
    page.evaluate("() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); }")
    page.wait_for_timeout(250)

    # 1. Rest state contrast.
    r_label = contrast(page, ".chatbar__lab")
    r_sel = contrast(page, ".chatbar__sel")
    check(f"1. [{label}] Reasoning label contrast >= 4.5 at rest",
          bool(r_label) and r_label["ratio"] >= 4.5, r_label)
    check(f"1. [{label}] Reasoning select contrast >= 4.5 at rest",
          bool(r_sel) and r_sel["ratio"] >= 4.5, r_sel)
    rest_rects = rects(page)
    shot(page, "chatbar-contrast", width, dark)

    # 2. Hover state: still readable, no layout shift.
    page.locator(".chatbar__sel").hover()
    page.wait_for_timeout(300)
    h_label = contrast(page, ".chatbar__lab")
    h_sel = contrast(page, ".chatbar__sel")
    hover_rects = rects(page)
    check(f"2. [{label}] hover keeps label/select >= 4.5",
          bool(h_label) and bool(h_sel) and h_label["ratio"] >= 4.5 and h_sel["ratio"] >= 4.5,
          {"label": h_label, "select": h_sel})
    check(f"2. [{label}] hover causes no layout shift",
          same_rect(rest_rects, hover_rects),
          {"rest": rest_rects, "hover": hover_rects})
    page.mouse.move(0, 0)
    page.wait_for_timeout(250)

    # 3. Keyboard focus state: readable, no shift, select still works.
    page.locator(".chatbar__sel").focus()
    page.wait_for_timeout(200)
    f_label = contrast(page, ".chatbar__lab")
    f_sel = contrast(page, ".chatbar__sel")
    focus_rects = rects(page)
    check(f"2. [{label}] keyboard focus keeps label/select >= 4.5",
          bool(f_label) and bool(f_sel) and f_label["ratio"] >= 4.5 and f_sel["ratio"] >= 4.5,
          {"label": f_label, "select": f_sel})
    check(f"2. [{label}] focus causes no layout shift",
          same_rect(rest_rects, focus_rects),
          {"rest": rest_rects, "focus": focus_rects})
    sel = page.locator(".chatbar__sel")
    initial = sel.input_value()
    options = sel.locator("option").evaluate_all("os => os.map(o => o.value)")
    target = next((o for o in options if o != initial), None)
    if target is not None:
        sel.select_option(target)
        page.wait_for_timeout(350)
        current = page.locator(".chatbar__sel").input_value()
        check(f"2. [{label}] Reasoning select still changes value",
              current == target, f"{initial}->{current} expected {target}")
        if page.locator(".chatbar__sel").count() and page.locator(".chatbar__sel").input_value() != initial:
            page.locator(".chatbar__sel").select_option(initial)
            page.wait_for_timeout(250)
    else:
        check(f"2. [{label}] Reasoning select still changes value", False, options)

    # 4. Help control still opens/closes shortcuts overlay.
    help_btn = page.locator(".chatbar__help").first
    help_btn.click()
    page.wait_for_selector(".overlay", timeout=5000)
    ov_text = page.locator(".overlay").first.text_content() or ""
    check(f"2. [{label}] help control opens shortcuts overlay",
          "Alt+A" in ov_text, ov_text[:80])
    page.keyboard.press("Escape")
    page.wait_for_selector(".overlay", state="detached", timeout=5000)
    page.wait_for_timeout(200)

    # 5. Geometry: target sizes, clipping, overflow.
    geo = page.evaluate("""() => {
      const h = (s) => { const e = document.querySelector(s); return e ? +e.getBoundingClientRect().height.toFixed(1) : null; };
      const bar = document.querySelector('.chatbar');
      const sel = document.querySelector('.chatbar__sel');
      return {selH: h('.chatbar__sel'), helpH: h('.chatbar__help'),
        selClip: sel.scrollWidth - sel.clientWidth,
        barClip: bar.scrollWidth - bar.clientWidth,
        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth};
    }""")
    if mobile:
        check(f"3. [{label}] mobile select/help stay >= 44px high",
              geo["selH"] is not None and geo["helpH"] is not None
              and geo["selH"] >= 44 and geo["helpH"] >= 44, geo)
    else:
        check(f"3. [{label}] desktop select stays compact (~26px)",
              geo["selH"] is not None and abs(geo["selH"] - 26) < 1.5, geo)
    check(f"3. [{label}] no clipped controls or horizontal overflow",
          geo["selClip"] <= 0 and geo["barClip"] <= 0 and geo["overflow"] <= 0, geo)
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
