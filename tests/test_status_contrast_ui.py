"""Light-theme success/warning status text clears WCAG AA on soft fills.

Expected values, written before running:
- WCAG 2.2 SC 1.4.3 (AA): normal-size text (including 12-13px status labels)
  needs >= 4.5:1 unrounded against the effective background after
  compositing translucent fills over each surface.
- Light --success and --warn on their own --success-soft / --warn-soft over
  --bg, --surface, --surface-2 and --card must clear 4.5:1; existing light
  --primary, --danger and --violet stay >= 4.5:1 on their soft fills over
  --bg/--card; dark status tokens stay >= 4.5:1.
- Rendered samples at 375x812 and 1280x800 light/dark: the connection
  banner `.conn` (warn) and the archived project "done" status chip
  (.chip[data-status="done"], success) must measure >= 4.5:1.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

from journey_kit import Env, ROOT
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None
SURFACES = ("--bg", "--surface", "--surface-2", "--card")


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def parse_tokens(text):
    def block(sel):
        m = re.search(sel + r"\s*\{(.*?)\}", text, re.S)
        if not m:
            raise SystemExit(f"missing {sel} block")
        return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", m.group(1)))
    light = block(r":root")
    dark = dict(light)
    dark.update(block(r"html\.dark"))
    return {"light": light, "dark": dark}


def parse_color(value):
    value = value.strip()
    if value.startswith("#"):
        h = value[1:]
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + (1.0,)
    m = re.match(r"rgba?\(([^)]+)\)", value)
    if m:
        p = [float(x.strip()) for x in m.group(1).split(",")]
        return (p[0], p[1], p[2], p[3] if len(p) > 3 else 1.0)
    raise SystemExit(f"unparsed color {value!r}")


def over(top, bottom):
    a = top[3]
    return tuple(top[i] * a + bottom[i] * (1 - a) for i in range(3)) + (1.0,)


def luminance(c):
    f = lambda v: v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (f(c[0] / 255), f(c[1] / 255), f(c[2] / 255))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a, b):
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def token_checks():
    t = parse_tokens((ROOT / "web/css/tokens.css").read_text())
    for theme in ("light", "dark"):
        tok = t[theme]
        surfaces = {s: parse_color(tok[s]) for s in SURFACES}
        for name in ("--success", "--warn"):
            fg = parse_color(tok[name])
            soft = parse_color(tok[name + "-soft"])
            for sname, sbg in surfaces.items():
                bg = over(soft, sbg)
                r = ratio(fg, bg)
                check(f"token [{theme}] {name} on {name}-soft over {sname}",
                      r >= 4.5, f"{r:.3f}:1")
        if theme == "light":
            for name in ("--primary", "--danger", "--violet"):
                fg = parse_color(tok[name])
                soft = parse_color(tok[name + "-soft"])
                for sname in ("--bg", "--card"):
                    bg = over(soft, parse_color(tok[sname]))
                    r = ratio(fg, bg)
                    check(f"token [light] {name} on {name}-soft over {sname}",
                          r >= 4.5, f"{r:.3f}:1")


CONTRAST_JS = r"""(selector) => {
  const el = document.querySelector(selector);
  if (!el) return {error: 'missing ' + selector};
  const parse = s => {
    const m = s.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[ ,/]+/).filter(Boolean).map(Number);
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const over = (top, bottom) => ({
    r: top.r * top.a + bottom.r * (1 - top.a),
    g: top.g * top.a + bottom.g * (1 - top.a),
    b: top.b * top.a + bottom.b * (1 - top.a),
    a: 1,
  });
  const lum = c => {
    const f = v => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const cs = getComputedStyle(el);
  const fg = parse(cs.color);
  if (!fg) return {error: 'unparsed fg ' + cs.color};
  const layers = [];
  for (let cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
    const b = parse(getComputedStyle(cur).backgroundColor);
    if (b && b.a > 0) layers.push(b);
  }
  let bg = {r: 255, g: 255, b: 255, a: 1};
  for (let i = layers.length - 1; i >= 0; i--) bg = over(layers[i], bg);
  const l1 = lum(fg), l2 = lum(bg);
  return {ratio: (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05),
          fg: `rgb(${Math.round(fg.r)}, ${Math.round(fg.g)}, ${Math.round(fg.b)})`,
          bg: `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`,
          text: el.textContent.trim().slice(0, 40), size: cs.fontSize};
}"""


def measure(page, selector, label):
    out = page.evaluate(CONTRAST_JS, selector)
    if out.get("error"):
        check(f"[{label}] {selector} rendered", False, out["error"])
        return out
    check(f"[{label}] {selector} >= 4.5:1", out["ratio"] >= 4.5,
          f"{out['ratio']:.3f}:1 fg={out['fg']} bg={out['bg']} size={out['size']}")
    return out


def seed(store, uid, anchor):
    p = store.project_add(uid, "Done project", "Spec", time.time())
    store.project_set(p["id"], {"status": "done"})
    store.project_archive(uid, p["id"])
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
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)

    page.evaluate("setConn('reconnecting…')")
    page.wait_for_selector(".conn:not([hidden])", timeout=8000)
    measure(page, ".conn", label)
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"banner-{width}-{'dark' if dark else 'light'}.png"))

    page.evaluate("nav('projects')")
    page.wait_for_selector("button:has-text('Show archived')", timeout=15000)
    page.locator("button:has-text('Show archived')").click()
    page.wait_for_selector('.project-card .chip[data-status="done"]', timeout=15000)
    out = measure(page, '.project-card .chip[data-status="done"]', label)
    check(f"[{label}] done chip text is 'done'", out.get("text") == "done",
          out.get("text"))
    if SHOTS is not None:
        page.screenshot(path=str(SHOTS / f"projects-{width}-{'dark' if dark else 'light'}.png"))

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    check(f"[{label}] no page errors", not errors, errors)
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
