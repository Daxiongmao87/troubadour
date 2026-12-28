"""Dark-mode solid danger/warn fills vs their ink (WCAG 2.2 AA). gh #231.

Expected values, written before running:
- Five controls pair a solid fill with ink: .btn--danger, .toast--error::before,
  .composer__send.composer__stop (glyph painted by the ::before mask from
  currentColor), html.dark .tab__badge and .pane__takeover.is-on. On the
  unpatched base (35ab060) dark mode computes white ink on the brightened text
  tokens at 2.522:1 (btn / toast / stop), 1.867:1 (takeover on --warn #f2b24c)
  and 3.914:1 (badge on --danger-fill #e5484d) - every one below the 4.5:1
  text threshold, so the dark checks FAIL here before the fix.
- The fix deepens dark --danger-fill to #c9332b (white ink 5.261:1; >= 3.0:1
  against --bg/--surface/--surface-2/--card) and adds --on-warn-fill (light:
  var(--on-fill); dark: var(--bg) #0f1115 on --warn = 10.121:1). The four
  danger controls route through --danger-fill; the takeover keeps the bright
  --warn fill and takes its ink from --on-warn-fill.
- Light mode is unchanged by construction: light --danger-fill is
  var(--danger) #c4281c (white 5.726:1) and light --on-warn-fill stays white
  on #914d00 (6.431:1). Every light runtime check passes on base AND after
  the fix; only the dark runtime checks and the --on-warn-fill token checks
  are red on base.
- Runtime: getComputedStyle fg/bg with translucent-layer compositing, ratio
  >= 4.5:1 for each control at 375x812 and 1280x800, both themes (the stop
  glyph's >= 3.0:1 non-text floor is subsumed by the 4.5:1 assertion).
  Token checks pin ink >= 4.5:1 and fill-vs-surface >= 3.0:1 per theme.
- Screenshots go to TB_UX_SHOTS for the reviewer's visual tier.

Trigger notes: the error toast (toast(msg, {error: true})), the approval
badge (setApprovalBadge) and the takeover state (state.takeover +
paintTakeover) are driven through the real app globals; .btn--danger is
probe-injected because a solid danger button only renders inside an inline
card with a danger action (cards.js), matching the #contrast-probe precedent
in test_dark_primary_contrast_ui.py. The takeover button may render disabled
(no live sandbox in CI); .btn:disabled sets opacity only, which does not
change computed colors, and the suite re-enables it so the screenshot is not
washed out. The app's own 8 s sandbox/desktop and approval polls would paint
the server state back over the takeover/badge state under test
mid-measurement (observed at 375 px: the takeover measured as the un-pressed
.btn--ghost pair), so each state is frozen with a no-op stub right after the
real setter runs. The takeover measurement also waits out .btn's 0.12 s
color/background transition: getComputedStyle returns interpolated values
mid-transition, which read as the un-pressed pair. The horizontal-overflow
check runs before the pane is opened, so it measures the ordinary layout.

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
        ink = parse_color(tok.get("--on-fill", "#ffffff"), tok)
        if "--danger-fill" not in tok:
            check(f"token [{theme}] --danger-fill defined", False)
        else:
            fill = parse_color(tok["--danger-fill"], tok)
            r = ratio(ink, fill)
            check(f"token [{theme}] --on-fill >= 4.5:1 on --danger-fill",
                  r >= 4.5, f"{r:.3f}:1 {rgb_string(ink)} on {rgb_string(fill)}")
            for surface in SURFACES:
                bg = parse_color(tok[surface], tok)
                rs = ratio(fill, bg)
                check(f"token [{theme}] --danger-fill >= 3.0:1 vs {surface}",
                      rs >= 3.0, f"{rs:.3f}:1 {tok[surface]}")
        if "--on-warn-fill" not in tok:
            check(f"token [{theme}] --on-warn-fill defined", False)
        else:
            on_warn = parse_color(tok["--on-warn-fill"], tok)
            warn = parse_color(tok["--warn"], tok)
            r = ratio(on_warn, warn)
            check(f"token [{theme}] --on-warn-fill >= 4.5:1 on --warn",
                  r >= 4.5, f"{r:.3f}:1 {rgb_string(on_warn)} on {rgb_string(warn)}")
            for surface in SURFACES:
                bg = parse_color(tok[surface], tok)
                rs = ratio(warn, bg)
                check(f"token [{theme}] --warn >= 3.0:1 vs {surface}",
                      rs >= 3.0, f"{rs:.3f}:1 {tok[surface]}")


MEASURE_JS = r"""([selector, pseudo, fgSource, bgSource]) => {
  const el = document.querySelector(selector);
  if (!el) return {error: 'missing ' + selector};
  const parse = s => {
    const m = String(s).match(/rgba?\(([^)]+)\)/);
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
  const elCS = getComputedStyle(el);
  const psCS = pseudo ? getComputedStyle(el, pseudo) : null;
  const pick = source => {
    if (source === 'el-color') return parse(elCS.color);
    if (source === 'pseudo-color') return psCS ? parse(psCS.color) : null;
    if (source === 'pseudo-bg') return psCS ? parse(psCS.backgroundColor) : null;
    return parse(elCS.backgroundColor);
  };
  const fg = pick(fgSource);
  if (!fg) return {error: 'unparsed fg from ' + fgSource};
  let bg = pick(bgSource);
  if (!bg || bg.a < 1) {
    const layers = [];
    for (let cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
      const b = parse(getComputedStyle(cur).backgroundColor);
      if (b && b.a > 0) layers.push(b);
    }
    bg = {r: 255, g: 255, b: 255, a: 1};
    for (let i = layers.length - 1; i >= 0; i--) bg = over(layers[i], bg);
  }
  const l1 = lum(fg), l2 = lum(bg);
  return {ratio: (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05),
          fg: `rgb(${Math.round(fg.r)}, ${Math.round(fg.g)}, ${Math.round(fg.b)})`,
          bg: `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`,
          size: (psCS || elCS).fontSize};
}"""


def measure(page, label, selector, pseudo, fg_source, bg_source, shot_stem):
    out = page.evaluate(MEASURE_JS, [selector, pseudo, fg_source, bg_source])
    if out.get("error"):
        check(f"{label} [{page._ux_label}] {selector}", False, out["error"])
        return
    check(f"{label} [{page._ux_label}] {selector} >= 4.5:1",
          out["ratio"] >= 4.5,
          f"{out['ratio']:.3f}:1 fg={out['fg']} bg={out['bg']} size={out['size']}")
    if SHOTS is not None:
        try:
            el = page.query_selector(selector)
            if el:
                el.screenshot(path=str(SHOTS / shot_stem))
        except Exception as exc:
            print(f"INFO shot skipped {shot_stem}: {exc}")


def run_combo(browser, env, width, dark):
    label = f"{width}px {'dark' if dark else 'light'}"
    theme_name = "dark" if dark else "light"
    height = 812 if width == 375 else 800
    stem = f"fill-{width}-{theme_name}"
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

    page.evaluate("toast('Probe failed', {error: true})")
    page.wait_for_selector(".toast--error", timeout=8000)
    measure(page, "error toast glyph", ".toast--error", "::before",
            "pseudo-color", "pseudo-bg", f"{stem}-toast.png")

    page.evaluate("setApprovalBadge(3); window.refreshApprovalBadge = () => {};")
    page.wait_for_selector(".tab__badge:not([hidden])", timeout=8000)
    measure(page, "tab badge", ".tab__badge:not([hidden])", None, "el-color", "el-bg",
            f"{stem}-badge.png")

    page.evaluate("() => document.querySelector('.composer__send')"
                  ".classList.add('composer__stop')")
    measure(page, "composer stop glyph", ".composer__send.composer__stop",
            "::before", "pseudo-bg", "el-bg", f"{stem}-stop.png")

    page.evaluate("""() => {
      const host = document.createElement('div');
      host.id = 'c231-probe';
      const b = document.createElement('button');
      b.className = 'btn btn--danger';
      b.id = 'c231-danger';
      b.textContent = 'Delete';
      host.appendChild(b);
      document.querySelector('.content').appendChild(host);
    }""")
    page.wait_for_selector("#c231-danger", timeout=8000)
    measure(page, "danger button", "#c231-danger", None, "el-color", "el-bg",
            f"{stem}-btn.png")

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"layout [{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")

    page.evaluate("""() => {
      document.querySelector('.pane').classList.add('open');
      state.takeover = true;
      paintTakeover(true);
      const tk = document.querySelector('.pane__takeover');
      if (tk) tk.disabled = false;
      /* Freeze the app's repainters: the 8 s sandbox/desktop poll would
         paint the server's takeover=false back over the state under test
         between setup, measurement and the screenshot. */
      window.paintTakeover = () => {};
    }""")
    page.wait_for_selector(".pane__takeover.is-on", timeout=8000)
    # .btn transitions color/background over 0.12s when is-on lands, and
    # getComputedStyle returns the interpolated (un-pressed ghost) pair
    # mid-transition; settle past the transition before measuring or shooting.
    page.wait_for_timeout(400)
    measure(page, "takeover", ".pane__takeover.is-on", None, "el-color", "el-bg",
            f"{stem}-takeover.png")
    if SHOTS is not None:
        page.screenshot(path=str(SHOTS / f"{stem}-full.png"))

    check(f"no page errors [{label}]", not errors, errors)
    ctx.close()


def seed(store, uid, anchor):
    store.claim_greeting(uid)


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