"""A compaction summary reads like a summary, not a giant centred blob.

Expected values, written before running (the owner's screenshots: a multi-paragraph
summary rendered inside a pill-shaped, centred, muted bubble):

1. the summary is one collapsed row, "Earlier conversation summarized", and its text
   is not on screen until opened
2. opened, the text is left-aligned, in a card with ordinary rounded corners (not a
   pill), and its bullets and code stay inside the column
3. a short system line ("... ran") keeps its quiet centred pill
4. at 375 px nothing scrolls sideways, opened or closed

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SUMMARY = (
    "**Setting / infrastructure (carry forward)**\n\n"
    "- **Sandbox shell**: uid 0, `HOME=/root`. gh creds at `/home/guest/.config/gh` (account example-user); "
    "plain `gh repo clone <private>` fails rc=4 -> `export HOME=/home/guest` first. **`rsync` is NOT installed**; "
    "`unzip`, `bc` absent (`bc: command not found`); tesseract installed today via apt (works).\n"
    "- **worker-node**: `ssh -i /home/guest/.ssh/id_ed25519 user@198.51.100.10`, user agent, 503 GB RAM.\n"
    "- **Troubadour**: my checkout `/home/guest/workspace/troubadour` (HEAD 1111111, **12 dirty files of owner's WIP** "
    "-- read only via `git show origin/main:`). Deployed HEAD = `2222222`, which is NOT a valid object in my clone.\n\n"
    "Open: the audit of the five asks, then the deploy.")


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def seed(store, uid, chat):
    store.events_append(chat, "user_message", {"text": "carry on"})
    store.events_append(chat, "summary", {"text": SUMMARY, "covers_to": 40})
    store.events_append(chat, "user_message", {"text": "Nightly review", "source": "engine", "label": "Nightly review"})
    store.events_append(chat, "assistant_message", {"text": "Continuing from the summary."})


env = Env(seed=seed, steps=[{"role": "assistant", "content": "ok"}]).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, label in ((1280, "desktop"), (375, "phone")):
            ctx = browser.new_context(viewport={"width": width, "height": 900}, bypass_csp=True,
                                      service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
            page = ctx.new_page()
            page.goto(env.base, wait_until="domcontentloaded")
            page.wait_for_selector(".bubble--agent", timeout=30000)
            page.wait_for_timeout(800)
            row = page.locator("details.bubble--summary")
            closed = row.count() == 1 and row.get_attribute("open") is None
            label_ok = closed and "Earlier conversation summarized" in row.locator("summary").text_content()
            hidden = closed and not row.locator(".b__body").is_visible()
            sw0 = page.evaluate("document.documentElement.scrollWidth")
            if width == 1280:
                check("1. the summary is one collapsed row with a plain label; its text is not on screen",
                      closed and label_ok and hidden, f"closed={closed} label={label_ok} hidden={hidden}")
            row.locator("summary").click()
            page.wait_for_timeout(300)
            body = row.locator(".b__body")
            st = body.evaluate("e => { const s = getComputedStyle(e); return {a: s.textAlign, r: parseFloat(s.borderTopLeftRadius)}; }")
            box = body.bounding_box()
            inside = box and box["x"] >= 0 and box["x"] + box["width"] <= width + 1
            li = row.locator("li").first
            li_align = li.evaluate("e => getComputedStyle(e).textAlign") if li.count() else ""
            if width == 1280:
                check("2. opened: left-aligned, ordinary rounded card (not a pill), inside the column",
                      st["a"] in ("left", "start") and st["r"] <= 16 and inside and li_align in ("left", "start"),
                      f"{st} li={li_align} box={box}")
                pill = page.locator(".bubble--system:has-text('Nightly review ran')")
                pr = pill.evaluate("e => parseFloat(getComputedStyle(e).borderTopLeftRadius)") if pill.count() else 0
                check("3. a short system line keeps its quiet pill", pill.count() == 1 and pr >= 100, f"radius={pr}")
            sw1 = page.evaluate("document.documentElement.scrollWidth")
            check(f"4. [{label}] nothing scrolls sideways, closed or opened", max(sw0, sw1) <= width, f"{sw0}/{sw1}")
            page.screenshot(path=str(Path(env.tmp) / f"summary_{width}.png"))
            ctx.close()
        print("shots in", env.tmp)
        browser.close()
finally:
    env.stop()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
