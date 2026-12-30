"""The Sandbox pane hint's Retry button is themed and meets AA contrast.

Expected values, written before running:

1. With the Sandbox pane open in the "Could not reach the desktop." hint
   state, the Retry button in `.pane__hint` carries the project's ghost
   button variant (`btn btn--sm btn--ghost`), paints on a themed surface
   (not the user-agent gray) and its text/background pair meets WCAG 2.2
   SC 1.4.3 AA (>= 4.5:1) in every combo.
2. The hint sentence and Retry button do not overlap, the button is
   on-screen inside the pane, and the page has no horizontal overflow.
3. Retry is keyboard reachable with a visible focus ring and activating it
   issues another viewer probe request and can recover the hint state.
4. No page errors; closed and open hint screenshots saved for inspection.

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


CONTRAST_JS = r"""() => {
  const hint = document.querySelector('.pane__hint');
  const b = hint && hint.querySelector('button');
  if (!b) return null;
  const parse = (c) => {
    const m = c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map(x => parseFloat(x.trim()));
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  // Composite a colour over its ancestors' opaque backgrounds.
  const effectiveBg = (el) => {
    const layers = [];
    let n = el;
    while (n && n.nodeType === 1) {
      const c = parse(getComputedStyle(n).backgroundColor);
      if (c && c.a > 0) layers.push(c);
      if (c && c.a >= 1) break;
      n = n.parentElement;
    }
    let out = {r: 255, g: 255, b: 255};
    for (let i = layers.length - 1; i >= 0; i--) {
      const l = layers[i];
      out = {r: l.r * l.a + out.r * (1 - l.a),
             g: l.g * l.a + out.g * (1 - l.a),
             b: l.b * l.a + out.b * (1 - l.a)};
    }
    return out;
  };
  const lin = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const lum = (c) => 0.2126 * lin(c.r) + 0.7152 * lin(c.g) + 0.0722 * lin(c.b);
  const ratio = (a, b) => {
    const la = lum(a), lb = lum(b);
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
  };
  const cs = getComputedStyle(b);
  const fg = parse(cs.color);
  const bg = effectiveBg(b);
  const ownBg = parse(cs.backgroundColor);
  const r = b.getBoundingClientRect();
  const pr = hint.getBoundingClientRect();
  // First text-node rect of the hint, for overlap/separation.
  const walker = document.createTreeWalker(hint, NodeFilter.SHOW_TEXT);
  let textRect = null;
  for (let t = walker.nextNode(); t; t = walker.nextNode()) {
    if (!t.textContent.trim()) continue;
    const rg = document.createRange(); rg.selectNodeContents(t);
    textRect = rg.getBoundingClientRect();
    break;
  }
  const overlap = textRect && !(textRect.right <= r.left || r.right <= textRect.left
                                || textRect.bottom <= r.top || r.bottom <= textRect.top);
  const gap = textRect ? Math.round(r.left - textRect.right) : null;
  return {
    text: b.textContent.trim(), cls: b.className,
    fg: cs.color, bg: `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`,
    fgRgb: [Math.round(fg.r), Math.round(fg.g), Math.round(fg.b)],
    bgRgb: [Math.round(bg.r), Math.round(bg.g), Math.round(bg.b)],
    ownBgAlpha: ownBg ? ownBg.a : 0,
    contrast: Math.round(ratio(fg, bg) * 100) / 100,
    border: cs.borderStyle + ' ' + cs.borderWidth + ' ' + cs.borderColor,
    rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
    textRect: textRect ? [Math.round(textRect.x), Math.round(textRect.y),
                          Math.round(textRect.width), Math.round(textRect.height)] : null,
    overlap, gap, pane: [Math.round(pr.x), Math.round(pr.y), Math.round(pr.width), Math.round(pr.height)],
    visible: r.width > 0 && r.height > 0 && r.top >= 0 && r.left >= 0
             && r.bottom <= innerHeight && r.right <= innerWidth,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    probes = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: probes.append(r.url) if ("/desktop/vnc.html" in r.url or "/api/desktop/available" in r.url) else None)
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_timeout(650)
    page.locator(".header__toggle").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".pane.open", timeout=6000)
    page.wait_for_selector(".pane__hint button", timeout=12000)
    page.wait_for_timeout(300)
    st = page.evaluate(CONTRAST_JS)
    check(f"1. [{label}] hint Retry uses the ghost button variant",
          st and "btn--ghost" in st["cls"] and "btn--sm" in st["cls"] and "btn" in st["cls"].split(),
          st and st["cls"])
    check(f"1. [{label}] Retry text meets WCAG 1.4.3 AA 4.5:1 on its painted background",
          st and st["contrast"] >= 4.5, st and {"ratio": st["contrast"], "fg": st["fg"], "bg": st["bg"]})
    check(f"1. [{label}] Retry paints its own themed opaque surface",
          st and st["ownBgAlpha"] >= 1 and st["border"].split()[0] != "none", st and st["border"])
    check(f"2. [{label}] hint text and Retry do not overlap",
          st and st["overlap"] is False and st["gap"] is not None and st["gap"] >= 6,
          st and {"textRect": st["textRect"], "button": st["rect"], "gap": st["gap"]})
    check(f"2. [{label}] Retry is on-screen inside the open pane",
          st and st["visible"] and st["rect"][1] >= 0 and st["rect"][2] > 0 and st["rect"][3] > 0,
          st and {"rect": st["rect"], "pane": st["pane"]})
    check(f"2. [{label}] no horizontal overflow", st and st["overflow"] <= 0, st and st["overflow"])
    shot(page, "pane-retry", width, dark)

    # 3. Keyboard: Tab from the toggle to Retry and activate it.
    reached = False
    focus_ring = None
    for _ in range(40):
        page.keyboard.press("Tab")
        page.wait_for_timeout(30)
        info = page.evaluate("""() => {
          const e = document.activeElement;
          const b = document.querySelector('.pane__hint button');
          const cs = getComputedStyle(e);
          return {on: e === b, outline: cs.outlineStyle + ' ' + cs.outlineWidth,
                  shadow: cs.boxShadow,
                  ring: (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0)
                        || cs.boxShadow !== 'none'};
        }""")
        if info["on"]:
            reached = True
            focus_ring = info
            break
    check(f"3. [{label}] Retry is keyboard reachable with a visible focus ring",
          reached and focus_ring and focus_ring["ring"], focus_ring)
    if reached:
        shot(page, "pane-retry-focus", width, dark)
        before = len(probes)
        page.keyboard.press("Enter")
        page.wait_for_timeout(1100)
        after = len(probes)
        hint_back = page.locator(".pane__hint button").count() == 1 and \
            page.locator(".pane__hint button").inner_text().strip() == "Retry"
        check(f"3. [{label}] activating Retry probes the viewer again",
              after > before and hint_back, {"before": before, "after": after, "hint": hint_back})
    else:
        check(f"3. [{label}] activating Retry probes the viewer again", False, "not reached")
    check(f"4. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height, dark in ((375, 812, False), (375, 812, True),
                                    (320, 568, False), (320, 568, True),
                                    (1280, 800, False), (1280, 800, True)):
            run_combo(browser, env, width, height, dark)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
