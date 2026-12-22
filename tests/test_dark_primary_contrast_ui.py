"""Dark-mode primary-tinted text/action contrast (WCAG 2.2 AA).

Expected values, written before running:
- Normal text (and toast actions / labels / badges) need >= 4.5:1 against the
  actual rendered background (compositing translucent layers); status icons
  need >= 3:1, and we assert >= 4.5:1 for the same labels.
- Dark --primary #3a66e8 is a fill color (white on it is 4.95:1); text uses on
  dark surfaces must resolve to --accent-ink, and the inverted dark toast
  reads --toast-action against its light --text background.
- Light theme behavior and colors stay unchanged.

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


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def parse_tokens(text):
    def block(sel):
        m = re.search(sel + r"\s*\{(.*?)\}", text, re.S)
        if not m:
            raise SystemExit(f"missing {sel} block in tokens.css")
        return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", m.group(1)))
    light = block(r":root")
    dark = dict(light)
    dark.update(block(r"html\.dark"))
    return {"light": light, "dark": dark}


def parse_color(value, tokens, depth=0):
    value = value.strip()
    if value.startswith("var(") and depth < 5:
        name = re.search(r"var\((--[\w-]+)\)", value).group(1)
        return parse_color(tokens[name], tokens, depth + 1)
    if value.startswith("#"):
        h = value[1:]
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + (1.0,)
    m = re.match(r"rgba?\(([^)]+)\)", value)
    if m:
        p = [x.strip() for x in m.group(1).split(",")]
        return (float(p[0]), float(p[1]), float(p[2]),
                float(p[3]) if len(p) > 3 else 1.0)
    raise SystemExit(f"cannot parse color {value!r}")


def over(top, bottom):
    a = top[3]
    return tuple(top[i] * a + bottom[i] * (1 - a) for i in range(3)) + (1.0,)


def luminance(c):
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
           for v in (c[0] / 255, c[1] / 255, c[2] / 255)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a, b):
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def rgb_string(c):
    return f"rgb({round(c[0])}, {round(c[1])}, {round(c[2])})"


def token_checks():
    t = parse_tokens((ROOT / "web/css/tokens.css").read_text())
    for theme in ("light", "dark"):
        tok = t[theme]
        if "--toast-action" not in tok:
            check(f"token [{theme}] --toast-action defined", False)
            continue
        action = parse_color(tok["--toast-action"], tok)
        toast_bg = parse_color(tok["--text"], tok)
        r = ratio(action, toast_bg)
        check(f"token [{theme}] --toast-action >= 4.5:1 on toast --text",
              r >= 4.5, f"{r:.3f}:1 {rgb_string(action)} on {rgb_string(toast_bg)}")
    d = t["dark"]
    accent = parse_color(d["--accent-ink"], d)
    primary = parse_color(d["--primary"], d)
    check("token [dark] --accent-ink differs from fill --primary",
          rgb_string(accent) != rgb_string(primary),
          f"accent={rgb_string(accent)} primary={rgb_string(primary)}")
    for surface in ("--bg", "--surface", "--surface-2", "--card"):
        bg = parse_color(d[surface], d)
        check(f"token [dark] --accent-ink >= 4.5:1 on {surface}",
              ratio(accent, bg) >= 4.5,
              f"{ratio(accent, bg):.3f}:1 on {d[surface]}")
    soft = parse_color(d["--primary-soft"], d)
    for surface in ("--bg", "--surface", "--card"):
        bg = over(soft, parse_color(d[surface], d))
        check(f"token [dark] --accent-ink >= 4.5:1 on --primary-soft over {surface}",
              ratio(accent, bg) >= 4.5,
              f"{ratio(accent, bg):.3f}:1")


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
          size: cs.fontSize};
}"""

FIXED_SELECTORS = (
    ".cycle-crit__origin",
    ".file-card--html .file-card__badge",
    ".fprev__badge--html",
    ".panel__text code",
)


def measure(page, selector, label):
    out = page.evaluate(CONTRAST_JS, selector)
    if out.get("error"):
        check(f"{label} [{page._ux_label}] {selector}", False, out["error"])
        return out
    check(f"{label} [{page._ux_label}] {selector} >= 4.5:1",
          out["ratio"] >= 4.5,
          f"{out['ratio']:.3f}:1 fg={out['fg']} bg={out['bg']} size={out['size']}")
    return out


def seed(store, uid, anchor):
    p1 = store.project_add(uid, "Running project", "Spec", time.time())
    store.project_set(p1["id"], {"status": "running"})
    p2 = store.project_add(uid, "Review project", "Spec", time.time())
    store.project_set(p2["id"], {"status": "review"})
    store.claim_greeting(uid)


def run_combo(browser, env, width, dark, tokens):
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

    page.evaluate("toast('Saved to memory', {action: {label: 'Undo', fn: () => {}}})")
    page.wait_for_selector(".toast__action", timeout=8000)
    out = measure(page, ".toast__action", "toast action")
    theme = tokens["dark" if dark else "light"]
    expected_action = rgb_string(parse_color(theme["--toast-action"], theme))
    check(f"toast action color [{label}] uses --toast-action",
          out.get("fg") == expected_action, f"fg={out.get('fg')} want={expected_action}")
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"toast-{width}-{'dark' if dark else 'light'}.png"))

    page.evaluate("nav('projects')")
    page.wait_for_selector(".project-card .chip", timeout=15000)
    expected_ink = rgb_string(parse_color(
        tokens["dark" if dark else "light"]["--accent-ink" if dark else "--primary"],
        theme))
    for status in ("running", "review"):
        sel = f".project-card .chip[data-status='{status}']"
        out = measure(page, sel, f"{status} chip")
        check(f"{status} chip color [{label}] uses theme text token",
              out.get("fg") == expected_ink,
              f"fg={out.get('fg')} want={expected_ink}")
    if SHOTS is not None:
        page.screenshot(path=str(SHOTS / f"projects-{width}-{'dark' if dark else 'light'}.png"))

    if dark:
        # Exercise the remaining fixed selectors in the real page stylesheet.
        page.evaluate("""() => {
          const host = document.createElement('div');
          host.id = 'contrast-probe';
          host.className = 'card';
          host.innerHTML = `
            <span class="cycle-crit__origin">You asked</span>
            <div class="file-card file-card--html"><span class="file-card__badge">HTML</span></div>
            <span class="fprev__badge fprev__badge--html">HTML</span>
            <div class="panel__text"><code>code</code></div>`;
          document.querySelector('.content').appendChild(host);
        }""")
        page.wait_for_selector("#contrast-probe .cycle-crit__origin")
        for sel in FIXED_SELECTORS:
            out = measure(page, f"#contrast-probe {sel}", "fixed selector")
            check(f"fixed selector [{label}] {sel} uses --accent-ink",
                  out.get("fg") == rgb_string(parse_color(tokens["dark"]["--accent-ink"],
                                                           tokens["dark"])),
                  f"fg={out.get('fg')}")
        page.evaluate("() => document.getElementById('contrast-probe').remove()")

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"layout [{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    check(f"no page errors [{label}]", not errors, errors)
    ctx.close()


tokens = parse_tokens((ROOT / "web/css/tokens.css").read_text())
token_checks()
env = Env(seed=seed).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            for dark in (False, True):
                run_combo(browser, env, width, dark, tokens)
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
