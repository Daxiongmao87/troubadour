"""Pasting or dropping a file stages it like the paperclip does (gh #249).

Expected values, written before running:

1. A paste event on `.composer__ta` whose clipboardData carries a PNG file
   uploads it and shows an `.attach-chip` with its name; the paste's
   default is prevented (no filename text lands in the box). On base
   32d1fe9 nothing listens for paste: no chip, so FAIL on base.
2. A screenshot pasted with no file name stages as "pasted.png".
3. A paste of plain text only is left alone: default not prevented, no
   chip, the draft is unchanged.
4. Dragging files over the chat column adds `chat--drop` and shows the
   "Drop files to attach" outline. Entering a second child and leaving the
   first keeps it; leaving the last child clears it (the depth count). A
   drag of plain text (no Files) never highlights.
5. Dropping a PNG stages its chip and clears the highlight. Dropping a
   file type the server refuses (.exe) shows an error toast and stages
   nothing (the existing validation path).
6. No page errors. Run at 1280x800 and 375x812, light and dark;
   screenshots of the drop outline when TB_UX_SHOTS is set.
Script-style PASS/FAIL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None
PNG_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")

# Build a DataTransfer in the page: kind "png", "nameless", "exe" or "text".
DT_JS = r"""
window.__dt = (kind) => {
  const dt = new DataTransfer();
  const png = () => Uint8Array.from(atob('%s'), (c) => c.charCodeAt(0));
  if (kind === 'png') dt.items.add(new File([png()], 'shot.png', { type: 'image/png' }));
  if (kind === 'nameless') dt.items.add(new File([png()], '', { type: 'image/png' }));
  if (kind === 'exe') dt.items.add(new File(['MZ'], 'tool.exe', { type: 'application/x-msdownload' }));
  if (kind === 'text') dt.setData('text/plain', 'just words');
  return dt;
};
""" % PNG_B64

PASTE_JS = r"""(kind) => {
  const ta = document.querySelector('.composer__ta');
  const ev = new ClipboardEvent('paste', { clipboardData: window.__dt(kind), bubbles: true, cancelable: true });
  ta.dispatchEvent(ev);
  return ev.defaultPrevented;
}"""

DRAG_JS = r"""([type, sel, kind]) => {
  const target = document.querySelector(sel);
  const ev = new DragEvent(type, { dataTransfer: window.__dt(kind), bubbles: true, cancelable: true });
  target.dispatchEvent(ev);
  const chat = document.querySelector('.chat');
  return { prevented: ev.defaultPrevented, drop: chat.classList.contains('chat--drop'),
           label: getComputedStyle(chat, '::after').content };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "user_message", {"text": "hello there"})
    store.events_append(anchor, "assistant_message", {"text": "hi, how can I help?"})
    store.claim_greeting(uid)


def clear_tray(page):
    while page.locator(".attach-chip__x").count():
        page.locator(".attach-chip__x").first.click()


def run(browser, env, w, h, dark):
    theme = "dark" if dark else "light"
    label = f"{w}x{h} {theme}"
    ctx = browser.new_context(viewport={"width": w, "height": h}, bypass_csp=True,
                              service_workers="block", color_scheme=theme)
    ctx.add_init_script(DT_JS)
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".chat__inner .bubble", timeout=30000)

    # 1: paste an image
    prevented = page.evaluate(PASTE_JS, "png")
    try:
        page.wait_for_selector(".attach-chip:has-text('shot.png')", timeout=8000)
        chip = True
    except Exception:
        chip = False
    check(f"[{label}] pasted PNG stages a chip and the paste default is prevented",
          chip and prevented and page.input_value(".composer__ta") == "",
          f"chip={chip} prevented={prevented}")
    clear_tray(page)

    # 2: nameless screenshot
    page.evaluate(PASTE_JS, "nameless")
    try:
        page.wait_for_selector(".attach-chip:has-text('pasted.png')", timeout=8000)
        ok = True
    except Exception:
        ok = False
    check(f"[{label}] nameless pasted image stages as pasted.png", ok,
          page.locator(".attach-chip").all_inner_texts())
    clear_tray(page)

    # 3: text paste untouched
    page.fill(".composer__ta", "draft")
    prevented = page.evaluate(PASTE_JS, "text")
    page.wait_for_timeout(300)
    check(f"[{label}] plain-text paste is left to the browser, no chip",
          not prevented and page.locator(".attach-chip").count() == 0
          and page.input_value(".composer__ta") == "draft", f"prevented={prevented}")
    page.fill(".composer__ta", "")

    # 4: drag highlight and depth count
    a = page.evaluate(DRAG_JS, ["dragenter", ".chat__inner .bubble", "png"])
    b = page.evaluate(DRAG_JS, ["dragenter", ".composer__ta", "png"])
    c = page.evaluate(DRAG_JS, ["dragleave", ".chat__inner .bubble", "png"])
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"drop-{w}-{theme}.png"))
    d = page.evaluate(DRAG_JS, ["dragleave", ".composer__ta", "png"])
    check(f"[{label}] dragging files highlights the chat with a drop label",
          a["drop"] and a["prevented"] and "Drop files to attach" in a["label"], a)
    check(f"[{label}] moving between children keeps the highlight, leaving clears it",
          b["drop"] and c["drop"] and not d["drop"], f"b={b['drop']} c={c['drop']} d={d['drop']}")
    t = page.evaluate(DRAG_JS, ["dragenter", ".chat__inner .bubble", "text"])
    check(f"[{label}] a plain-text drag does not highlight", not t["drop"] and not t["prevented"], t)

    # 5: drop
    page.evaluate(DRAG_JS, ["dragenter", ".chat__inner .bubble", "png"])
    r = page.evaluate(DRAG_JS, ["drop", ".chat__inner .bubble", "png"])
    try:
        page.wait_for_selector(".attach-chip:has-text('shot.png')", timeout=8000)
        ok = True
    except Exception:
        ok = False
    check(f"[{label}] dropped PNG stages a chip and clears the highlight",
          ok and r["prevented"] and not r["drop"], r)
    clear_tray(page)
    page.evaluate(DRAG_JS, ["drop", ".composer__ta", "exe"])
    try:
        page.wait_for_selector(".toast--error, .toast.is-error, .toast[role=alert]", timeout=8000)
        toast = page.locator(".toast").last.inner_text()
    except Exception:
        toast = None
    page.wait_for_timeout(300)
    check(f"[{label}] a refused file type shows an error toast and stages nothing",
          bool(toast) and page.locator(".attach-chip").count() == 0, toast)
    check(f"[{label}] no page errors", not errors, errors[:3])
    ctx.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for w, h in ((1280, 800), (375, 812)):
                for dark in (False, True):
                    try:
                        run(browser, env, w, h, dark)
                    except Exception as e:  # keep going; record the failure
                        check(f"run [{w}x{h} {'dark' if dark else 'light'}] completed", False,
                              str(e).splitlines()[0])
            browser.close()
    finally:
        env.stop()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
