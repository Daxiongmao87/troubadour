"""Keyboard shortcuts dialog keeps every key beside its own description.

Expected values, written before running:

1. The dialog lists its shortcuts as a description list: one `dt` holding a
   `kbd` for each `dd`, at least two pairs, including Alt+A and Ctrl/Cmd+Z.
2. Each `kbd`'s top is within 4 px of the top of its description's first
   line, the key sits left of the description, and no description starts
   below its key. All keys share one left edge and all descriptions share
   another, so a wrapped description stays in its own column.
3. At least one description wraps to a second line at 375 px, so the wrap
   case is actually exercised, and its later lines do not run under the key.
4. The Close button row still sits at the card's right edge, below the
   list, and is at least 44 px tall.
5. No horizontal overflow of the page or the card, no page errors. Checked
   at 375x812 and 1280x800 in light and dark, and 320x568 light.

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
TOL = 4


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:400]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.claim_greeting(uid)


LAYOUT = r"""() => {
  const card = document.querySelector('.overlay .modal__card');
  if (!card) return null;
  const r = (n) => { const b = n.getBoundingClientRect();
    return {l: b.left, t: b.top, r: b.right, b: b.bottom, h: b.height}; };
  /* The first line box of the description, not its whole block. */
  const firstLine = (n) => { const range = document.createRange();
    range.selectNodeContents(n);
    const rects = [...range.getClientRects()].filter((x) => x.width > 0);
    return {first: rects.length ? {l: rects[0].left, t: rects[0].top, b: rects[0].bottom} : null,
            lines: new Set(rects.map((x) => Math.round(x.top))).size,
            minLeft: rects.length ? Math.min(...rects.map((x) => x.left)) : null}; };
  const pairs = [...card.querySelectorAll('kbd')].map((k) => {
    const term = k.closest('dt');
    const desc = term ? term.nextElementSibling : k.nextElementSibling;
    return {key: k.textContent, text: desc ? desc.textContent : '',
            descTag: desc ? desc.tagName : null, inDt: !!term,
            k: r(k), d: desc ? r(desc) : null, line: desc ? firstLine(desc) : null};
  });
  const close = card.querySelector('.modal__row .btn');
  const cs = getComputedStyle(card);
  return {pairs, card: r(card), padR: parseFloat(cs.paddingRight),
          close: close ? r(close) : null,
          list: card.querySelector('dl') ? r(card.querySelector('dl')) : null,
          cardOverflow: card.scrollWidth - card.clientWidth,
          overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth};
}"""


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
    page.wait_for_selector(".chatbar__help", timeout=15000)
    page.locator(".chatbar__help").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".modal__card", timeout=8000)
    page.wait_for_timeout(200)
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"shortcuts-{width}-{'dark' if dark else 'light'}.png"))
    st = page.evaluate(LAYOUT)
    pairs = st["pairs"]
    keys = [p["key"] for p in pairs]

    check(f"1. [{label}] shortcuts are dt/dd pairs naming Alt+A and Ctrl/Cmd+Z",
          len(pairs) >= 2 and "Alt+A" in keys and "Ctrl/Cmd+Z" in keys
          and all(p["inDt"] and p["descTag"] == "DD" and p["text"].strip() for p in pairs),
          [(p["key"], p["inDt"], p["descTag"]) for p in pairs])

    tops = [(p["key"], round(p["k"]["t"] - p["line"]["first"]["t"], 1)) for p in pairs
            if p["line"] and p["line"]["first"]]
    check(f"2. [{label}] every key's top is within {TOL}px of its description's first line",
          len(tops) == len(pairs) and all(abs(d) <= TOL for _, d in tops), tops)
    check(f"2. [{label}] every key sits left of its description, on the same line",
          all(p["d"] and p["k"]["r"] <= p["line"]["first"]["l"] + 0.5
              and p["line"]["first"]["t"] < p["k"]["b"] for p in pairs),
          [(p["key"], round(p["k"]["r"]), p["line"] and p["line"]["first"]) for p in pairs])
    key_lefts = {round(p["k"]["l"]) for p in pairs}
    desc_lefts = {round(p["d"]["l"]) for p in pairs if p["d"]}
    check(f"2. [{label}] keys share one left edge and descriptions another",
          len(key_lefts) == 1 and len(desc_lefts) == 1, {"keys": key_lefts, "descs": desc_lefts})

    wrapped = [p for p in pairs if p["line"] and p["line"]["lines"] > 1]
    if width <= 375:
        check(f"3. [{label}] at least one description wraps, so the case is exercised",
              len(wrapped) >= 1, [(p["key"], p["line"] and p["line"]["lines"]) for p in pairs])
    check(f"3. [{label}] wrapped lines stay in the description column, clear of the key",
          all(p["line"]["minLeft"] >= p["k"]["r"] - 0.5 for p in wrapped),
          [(p["key"], round(p["line"]["minLeft"]), round(p["k"]["r"])) for p in wrapped])

    close, card = st["close"], st["card"]
    last_bottom = max(p["d"]["b"] for p in pairs if p["d"])
    check(f"4. [{label}] Close stays right-aligned below the list, 44px tall",
          close and abs((card["r"] - st["padR"]) - close["r"]) <= 2
          and close["t"] >= last_bottom - 0.5 and close["h"] >= 44,
          {"close": close, "cardRight": card["r"], "padR": st["padR"], "lastBottom": last_bottom})

    check(f"5. [{label}] no horizontal overflow and no page errors",
          st["overflow"] <= 0 and st["cardOverflow"] <= 0 and not errors,
          {"page": st["overflow"], "card": st["cardOverflow"], "errors": errors})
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
