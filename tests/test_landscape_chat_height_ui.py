"""Regression test for #248: a landscape phone keeps a usable transcript.

At 667x375 the phone layout's fixed bottom tab bar (58px) plus the header
and composer left the chat transcript 134px of 375. Under
`(max-width: 767px) and (max-height: 520px)` the tabs move back into the
header row as 44px icons, so the bar is gone.

Expected values, written before running:
1. 667x375 light and dark: transcript (header bottom to composer top)
   >= 180px with an empty composer, >= 140px with a 3-line draft.
2. No horizontal overflow.
3. Seven tabs, each >= 44x44, inside the header row and the viewport,
   with an accessible name; header buttons not overlapped by the tabs.
   The active tab shows its label (touch has no title tooltip), the rest
   are icons. 568x320 (smallest common landscape phone) must hold the same
   row; its transcript height is printed, not gated.
4. Attach, Mic, Send and Pause extensions inside the viewport and the
   topmost element at their centre (not clipped or covered).
5. Jump to latest pill, when shown, sits inside the transcript, above the
   composer.
6. Portrait 375x812, 320x568 and 375x480 (a portrait phone whose keyboard
   shortened the viewport) keep the bottom tab bar (bar bottom at the
   viewport bottom, labels visible); desktop 1280x800 keeps the labelled
   tabs in the header. No overflow in any of them.
7. No page errors.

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

PROBE = """() => {
  const box = s => { const e = document.querySelector(s); if (!e) return null;
    const b = e.getBoundingClientRect();
    return {top: b.top, bottom: b.bottom, left: b.left, right: b.right, w: b.width, h: b.height}; };
  const vw = innerWidth, vh = innerHeight;
  const header = box('.header'), composer = box('.composer'), bar = box('.header__tabs');
  const tabs = [...document.querySelectorAll('.header__tabs .tab')].map(t => {
    const b = t.getBoundingClientRect(), lab = t.querySelector('.tab__label');
    return {w: b.width, h: b.height, top: b.top, bottom: b.bottom, left: b.left, right: b.right,
      name: (lab ? lab.textContent : '').trim(), active: t.classList.contains('is-active'),
      labelShown: lab ? lab.getBoundingClientRect().width > 4 : false};
  });
  const hit = s => { const e = document.querySelector(s); if (!e) return {sel: s, present: false};
    const b = e.getBoundingClientRect(), cx = b.left + b.width / 2, cy = b.top + b.height / 2;
    const inView = b.width > 0 && b.left >= 0 && b.right <= vw && b.top >= 0 && b.bottom <= vh;
    const top = inView ? document.elementFromPoint(cx, cy) : null;
    return {sel: s, present: true, inView, onTop: !!top && (top === e || e.contains(top))}; };
  const others = ['.hamburger', '.avatar', '.header__toggle'].map(box).filter(Boolean);
  const overlap = (a, b) => a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
  const pill = document.querySelector('.newmsg');
  return {vw, vh, header, composer, bar, tabs,
    transcript: Math.round(composer.top - header.bottom),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    controls: ['.composer__clip', '.composer__mic', '.composer__send', '.extension-quick button'].map(hit),
    tabsOverlapHeaderButtons: tabs.some(t => others.some(o => overlap(t, o))),
    pill: pill && !pill.hidden ? box('.newmsg') : null};
}"""


def check(name: str, ok: bool, detail="") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:240]}")


def seed(store, uid, chat):
    store.claim_greeting(uid)
    for i in range(40):
        store.events_append(chat, "user_message", {"text": f"backlog line {i}"})
        store.events_append(chat, "assistant_message", {"text": f"reply {i}"})


def open_page(browser, env: Env, w: int, h: int, dark: bool, touch: bool):
    theme = "dark" if dark else "light"
    ctx = browser.new_context(viewport={"width": w, "height": h}, has_touch=touch, bypass_csp=True,
                              service_workers="block", color_scheme=theme)
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_function("() => document.querySelectorAll('.chat__inner .bubble').length >= 40",
                           timeout=20000)
    page.wait_for_timeout(300)
    return ctx, page, errors


def shot(page, name: str) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / name))


def landscape(browser, env: Env, dark: bool, w: int = 667, h: int = 375) -> None:
    theme = "dark" if dark else "light"
    label = f"{w}x{h} {theme}"
    ctx, page, errors = open_page(browser, env, w, h, dark, True)
    p = page.evaluate(PROBE)
    if h >= 375:
        check(f"1a. [{label}] transcript >= 180px with empty composer", p["transcript"] >= 180, p["transcript"])
    else:
        print(f"INFO [{label}] transcript {p['transcript']}px (no floor set for this size)")
    check(f"2. [{label}] no horizontal overflow", p["overflow"] <= 0, p["overflow"])
    tabs, hd = p["tabs"], p["header"]
    check(f"3a. [{label}] seven tabs, each >= 44x44, named",
          len(tabs) == 7 and all(t["w"] >= 44 and t["h"] >= 44 and t["name"] for t in tabs),
          [(round(t["w"]), round(t["h"]), t["name"]) for t in tabs])
    check(f"3b. [{label}] tabs inside the header row and the viewport",
          all(t["top"] >= hd["top"] - 0.5 and t["bottom"] <= hd["bottom"] + 0.5
              and t["left"] >= 0 and t["right"] <= p["vw"] for t in tabs), hd)
    check(f"3c. [{label}] tabs do not overlap hamburger, avatar or pane toggle",
          not p["tabsOverlapHeaderButtons"])
    act = [t for t in tabs if t["active"]]
    check(f"3d. [{label}] active tab shows its label, the rest are icons",
          len(act) == 1 and act[0]["labelShown"] and not any(t["labelShown"] for t in tabs if not t["active"]),
          [(t["name"], t["active"], t["labelShown"]) for t in tabs])
    bad = [c for c in p["controls"] if not (c["present"] and c["inView"] and c["onTop"])]
    check(f"4. [{label}] Attach, Mic, Send, Pause extensions visible and on top", not bad, bad or p["controls"])
    shot(page, f"landscape-{w}-{theme}.png")

    page.evaluate("() => { document.querySelector('.content').scrollTop = 0; }")
    page.wait_for_timeout(400)
    pill = page.evaluate(PROBE)["pill"]
    check(f"5. [{label}] Jump to latest pill inside transcript, above composer",
          pill is not None and pill["top"] >= hd["bottom"] and pill["bottom"] <= p["composer"]["top"],
          pill)

    page.locator(".composer__ta").fill("first line\nsecond line\nthird line")
    page.wait_for_timeout(200)
    d = page.evaluate(PROBE)
    if h >= 375:
        check(f"1b. [{label}] transcript >= 140px with a 3-line draft", d["transcript"] >= 140, d["transcript"])
    shot(page, f"landscape-{w}-draft-{theme}.png")
    check(f"7. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


def other(browser, env: Env, w: int, h: int, desktop: bool) -> None:
    label = f"{w}x{h} light"
    ctx, page, errors = open_page(browser, env, w, h, False, not desktop)
    p = page.evaluate(PROBE)
    tabs = p["tabs"]
    if desktop:
        ok = all(t["bottom"] <= p["header"]["bottom"] + 0.5 and t["labelShown"] for t in tabs)
        check(f"6. [{label}] labelled tabs in the header", len(tabs) == 7 and ok, tabs[:2])
    else:
        ok = abs(p["bar"]["bottom"] - p["vh"]) <= 1 and all(t["labelShown"] for t in tabs)
        check(f"6. [{label}] bottom tab bar with labels kept", len(tabs) == 7 and ok, p["bar"])
    check(f"6. [{label}] no horizontal overflow", p["overflow"] <= 0, p["overflow"])
    check(f"7. [{label}] no page errors", not errors, errors[:3])
    shot(page, f"chat-{w}x{h}.png")
    ctx.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            runs = [("667x375 light", lambda: landscape(browser, env, False)),
                    ("667x375 dark", lambda: landscape(browser, env, True)),
                    ("568x320 light", lambda: landscape(browser, env, False, 568, 320)),
                    ("375x812", lambda: other(browser, env, 375, 812, False)),
                    ("375x480 portrait, keyboard open", lambda: other(browser, env, 375, 480, False)),
                    ("320x568", lambda: other(browser, env, 320, 568, False)),
                    ("1280x800", lambda: other(browser, env, 1280, 800, True))]
            for name, fn in runs:
                try:
                    fn()
                except Exception as e:
                    check(f"run [{name}] completed", False, str(e).splitlines()[0])
            browser.close()
    finally:
        env.stop()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
