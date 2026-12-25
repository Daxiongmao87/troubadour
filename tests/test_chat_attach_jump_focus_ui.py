"""Regression test for #232: attachment-remove target/label/focus and Jump-to-latest focus.

Expected values, written before implementing the fix:
- Desktop 1280x800 (light & dark): `.attach-chip__x` measures >= 24x24 CSS px.
- Mobile 375x812 and 320x568 (light & dark): `.attach-chip__x` measures >= 44x44 CSS px
  with zero horizontal overflow even with a long filename.
- Every `.attach-chip__x` carries `type="button"` and `aria-label="Remove <filename>"`.
- Removing a pending attachment via keyboard moves `document.activeElement` off `BODY`
  to the adjacent remaining chip's remove button (next, else previous), or to
  `.composer__clip` / `.composer__ta` when the tray empties, without stealing focus if
  focus was outside the removed button.
- Activating `.newmsg` ("Jump to latest") via keyboard hides the pill, pins `.content`
  to the bottom, and moves `document.activeElement` off `BODY` to visible, unobscured
  `.composer__ta` (without stealing focus when `.newmsg` hides while unfocused).

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

LONG_NAME = "very-long-attachment-filename-that-must-truncate-cleanly-without-overflow.txt"
FILES = [
    ("alpha.txt", b"alpha content\n"),
    (LONG_NAME, b"long filename content\n"),
    ("gamma.txt", b"gamma content\n"),
]

ACTIVE_INFO_JS = """() => {
  const a = document.activeElement;
  if (!a) return {tag: null, cls: '', aria: '', visible: false, rect: null};
  const r = a.getBoundingClientRect();
  const visible = r.width > 0 && r.height > 0 &&
    (!a.checkVisibility || a.checkVisibility({checkVisibilityCSS: true, checkOpacity: false}));
  return {
    tag: a.tagName,
    cls: a.className || '',
    aria: a.getAttribute('aria-label') || '',
    type: a.getAttribute('type') || '',
    visible,
    rect: {top: +r.top.toFixed(1), bottom: +r.bottom.toFixed(1),
           left: +r.left.toFixed(1), right: +r.right.toFixed(1),
           w: +r.width.toFixed(1), h: +r.height.toFixed(1)},
  };
}"""

CHIPS_INFO_JS = """() => Array.from(document.querySelectorAll('.attach-chip')).map(chip => {
  const cr = chip.getBoundingClientRect();
  const x = chip.querySelector('.attach-chip__x');
  const xr = x ? x.getBoundingClientRect() : null;
  const xClipped = x ? (x.scrollWidth > x.clientWidth + 1 || x.scrollHeight > x.clientHeight + 1) : true;
  return {
    name: (chip.querySelector('.attach-chip__name')?.textContent || '').trim(),
    chipRight: +cr.right.toFixed(1),
    chipW: +cr.width.toFixed(1),
    typeAttr: x ? x.getAttribute('type') : null,
    ariaLabel: x ? x.getAttribute('aria-label') : null,
    xW: xr ? +xr.width.toFixed(2) : 0,
    xH: xr ? +xr.height.toFixed(2) : 0,
    xClipped,
  };
})"""


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def seed(store, uid, anchor):
    for i in range(45):
        store.events_append(anchor, "user_message",
                            {"text": f"Question {i}: checking chat scroll and jump-to-latest focus."})
        store.events_append(anchor, "assistant_message",
                            {"text": f"Answer {i}: response line to ensure multi-viewport history."})
    store.claim_greeting(uid)


def unobscured_in_viewport(page, rect: dict, width: int, height: int) -> tuple[bool, str]:
    bounds = page.evaluate("""() => {
      const h = document.querySelector('.header');
      const tabs = document.querySelector('.header__tabs');
      const hr = h ? h.getBoundingClientRect() : null;
      const tr = tabs ? tabs.getBoundingClientRect() : null;
      const tabsFixedBottom = tabs ? getComputedStyle(tabs).position === 'fixed' : false;
      return {
        headerBottom: hr ? hr.bottom : 0,
        tabbarTop: (tr && tabsFixedBottom) ? tr.top : null,
      };
    }""")
    top_limit = bounds["headerBottom"] - 1
    bottom_limit = (bounds["tabbarTop"] if bounds["tabbarTop"] is not None else height) + 1
    ok = (rect["top"] >= top_limit and rect["bottom"] <= bottom_limit
          and rect["left"] >= -1 and rect["right"] <= width + 1)
    return ok, f"rect={rect} limits=[{top_limit:.1f}, {bottom_limit:.1f}]"


def run_combo(browser, env, tmp_files: dict[str, str], width: int, height: int, dark: bool) -> None:
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    mobile = width < 768
    min_target = 44 if mobile else 24

    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile,
        bypass_csp=True,
        service_workers="block",
        color_scheme=theme,
    )
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_function("() => document.querySelectorAll('.chat__inner .bubble').length >= 80",
                           timeout=20000)

    def shot(tag: str) -> None:
        if SHOTS is not None:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"{tag}-{width}-{theme}.png"))

    # --- 1. Stage 3 attachments and verify target size, attributes, and overflow ---
    page.locator(".composer__file").set_input_files([tmp_files[name] for name, _ in FILES])
    page.wait_for_function("() => document.querySelectorAll('.attach-chip').length === 3",
                           timeout=15000)
    chips = page.evaluate(CHIPS_INFO_JS)
    expected_names = [name for name, _ in FILES]

    all_sized = (len(chips) == 3
                 and all(c["xW"] >= min_target and c["xH"] >= min_target and not c["xClipped"]
                         for c in chips))
    check(f"[{label}] .attach-chip__x >= {min_target}x{min_target} unclipped",
          all_sized,
          [(c["name"][:18], c["xW"], c["xH"], c["xClipped"]) for c in chips])

    all_attrs = (len(chips) == 3
                 and all(c["typeAttr"] == "button" and c["ariaLabel"] == f"Remove {n}"
                         for c, n in zip(chips, expected_names)))
    check(f"[{label}] .attach-chip__x type='button' and aria-label='Remove <file>'",
          all_attrs,
          [(c["typeAttr"], c["ariaLabel"]) for c in chips])

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    chips_fit = all(c["chipRight"] <= width + 0.5 for c in chips)
    check(f"[{label}] attachment tray zero horizontal overflow",
          overflow <= 0 and chips_fit,
          f"overflow={overflow} rights={[c['chipRight'] for c in chips]}")

    # Focus first chip remove button for screenshot evidence of ring & layout
    page.locator(".attach-chip__x").nth(0).focus()
    shot("attach-tray")

    # --- 2. Keyboard removal focus sequence: first -> next, last -> prev, sole -> clip/ta ---
    page.locator(".attach-chip__x").nth(0).focus()
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.querySelectorAll('.attach-chip').length === 2",
                           timeout=5000)
    info = page.evaluate(ACTIVE_INFO_JS)
    check(f"[{label}] remove first chip via Enter focuses next chip remove",
          info["tag"] == "BUTTON" and "attach-chip__x" in info["cls"]
          and info["aria"] == f"Remove {LONG_NAME}" and info["visible"],
          info)

    # Remove last chip (gamma.txt, now index 1) via Space -> focuses previous (LONG_NAME)
    page.locator(".attach-chip__x").nth(1).focus()
    page.keyboard.press("Space")
    page.wait_for_function("() => document.querySelectorAll('.attach-chip').length === 1",
                           timeout=5000)
    info = page.evaluate(ACTIVE_INFO_JS)
    check(f"[{label}] remove last chip via Space focuses previous chip remove",
          info["tag"] == "BUTTON" and "attach-chip__x" in info["cls"]
          and info["aria"] == f"Remove {LONG_NAME}" and info["visible"],
          info)

    # Remove sole remaining chip via Enter -> focuses .composer__clip or .composer__ta
    if not (info["tag"] == "BUTTON" and "attach-chip__x" in info["cls"]):
        page.locator(".attach-chip__x").nth(0).focus()
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.querySelectorAll('.attach-chip').length === 0",
                           timeout=5000)
    info = page.evaluate(ACTIVE_INFO_JS)
    on_composer = ("composer__clip" in info["cls"] or "composer__ta" in info["cls"])
    check(f"[{label}] remove final chip via Enter focuses composer clip/textarea",
          info["tag"] in ("BUTTON", "TEXTAREA") and on_composer and info["visible"],
          info)

    # Non-steal: click remove programmatically while focus sits in .composer__ta
    page.locator(".composer__file").set_input_files([tmp_files["alpha.txt"]])
    page.wait_for_function("() => document.querySelectorAll('.attach-chip').length === 1",
                           timeout=15000)
    page.locator(".composer__ta").focus()
    page.evaluate("""() => {
      const x = document.querySelector('.attach-chip__x');
      x.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    page.wait_for_function("() => document.querySelectorAll('.attach-chip').length === 0",
                           timeout=5000)
    info = page.evaluate(ACTIVE_INFO_JS)
    check(f"[{label}] unfocused chip removal does not steal focus from composer",
          info["tag"] == "TEXTAREA" and "composer__ta" in info["cls"],
          info)

    # --- 3. Keyboard Jump to latest (.newmsg) hides pill, pins bottom, focuses .composer__ta ---
    page.evaluate("""() => {
      const sc = document.querySelector('.content');
      sc.scrollTop = 0;
      sc.dispatchEvent(new Event('scroll'));
    }""")
    page.wait_for_selector(".newmsg:not([hidden])", timeout=8000)
    pill_type = page.evaluate("() => document.querySelector('.newmsg')?.getAttribute('type')")
    check(f"[{label}] .newmsg has type='button'", pill_type == "button", f"type={pill_type}")

    page.locator(".newmsg").focus()
    if width in (375, 1280):
        shot("jump-pill")
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.querySelector('.newmsg')?.hidden === true",
                           timeout=5000)
    dist = page.evaluate("""() => {
      const sc = document.querySelector('.content');
      return sc.scrollHeight - sc.scrollTop - sc.clientHeight;
    }""")
    info = page.evaluate(ACTIVE_INFO_JS)
    in_view, view_detail = unobscured_in_viewport(page, info["rect"], width, height) if info["rect"] else (False, "no rect")
    check(f"[{label}] Jump to latest via Enter hides pill, pins bottom, focuses visible .composer__ta",
          dist < 60 and info["tag"] == "TEXTAREA" and "composer__ta" in info["cls"]
          and info["visible"] and in_view,
          f"dist={dist:.1f} active={info} {view_detail}")
    if width in (375, 1280):
        shot("after-jump")

    # Non-steal: scrolling back to bottom while focus sits on .composer__clip keeps focus there
    page.evaluate("""() => {
      const sc = document.querySelector('.content');
      sc.scrollTop = 0;
      sc.dispatchEvent(new Event('scroll'));
    }""")
    page.wait_for_selector(".newmsg:not([hidden])", timeout=8000)
    page.locator(".composer__clip").first.focus()
    page.evaluate("""() => {
      const sc = document.querySelector('.content');
      sc.scrollTop = sc.scrollHeight;
      sc.dispatchEvent(new Event('scroll'));
    }""")
    page.wait_for_function("() => document.querySelector('.newmsg')?.hidden === true",
                           timeout=5000)
    info = page.evaluate(ACTIVE_INFO_JS)
    check(f"[{label}] pillSync hiding unfocused pill does not steal focus",
          info["tag"] == "BUTTON" and "composer__clip" in info["cls"],
          info)

    check(f"[{label}] zero page errors", not errors, errors)
    ctx.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp_files = {}
            for name, content in FILES:
                p = Path(td) / name
                p.write_bytes(content)
                tmp_files[name] = str(p)
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                for width, height in ((1280, 800), (375, 812), (320, 568)):
                    for dark in (False, True):
                        run_combo(browser, env, tmp_files, width, height, dark)
                browser.close()
    finally:
        env.stop()

    failed = [name for name, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
