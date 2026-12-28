"""Regression test for #246: queued message recall to composer (Edit & ArrowUp),
descriptive aria-labels on all queued/failed/offline cancel buttons, and keyboard
focus retention when cancelling/dropping queued rows.

Expected values, written before running:
1. Every `.queued-row__btn` `✕` button (queued, failed, offline) has a
   descriptive `aria-label` (not empty, not bare `✕`).
2. Pressing `ArrowUp` in an empty `.composer__ta` recalls the last queued
   message from the engine queue into `.composer__ta` and keeps focus on the
   textarea.
3. Clicking `Edit` on a queued row removes it from the engine queue and loads
   its text into `.composer__ta` with focus on the textarea.
4. Cancelling queued, failed, and offline rows via keyboard never drops
   `document.activeElement` to `document.body` (moves to an adjacent queued
   row button, or to `.composer__ta` when the last row is removed).
5. Mobile targets stay >= 44x44 unclipped (`375x812` & `320x568`), desktop
   buttons stay compact (~26px), zero horizontal overflow, zero page errors.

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

LONG_REPLY = ("Working carefully through the multi-step plan so the turn "
              "stays active while we exercise queue recall and focus. ") * 6


def check(name: str, ok: bool, detail="") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def shot(page, tag: str, width: int, dark: bool) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{tag}-{width}-{'dark' if dark else 'light'}.png"))


def seed(store, uid, anchor):
    store.claim_greeting(uid)
    store.settings_put(uid, {"policy": "standard", "context_window": 32768})
    store.events_append(anchor, "assistant_message", {"text": "Ready when you are."})


def run_combo(browser, width: int, height: int, dark: bool, full: bool = True) -> None:
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    mobile = width < 768
    env = Env(
        seed=seed,
        steps=[{"role": "assistant", "content": LONG_REPLY}],
        stream_delay=0.14,
        chunk=8,
    ).start()
    try:
        ctx = browser.new_context(
            viewport={"width": width, "height": height},
            has_touch=mobile, bypass_csp=True, service_workers="block",
            color_scheme=theme,
        )
        if dark:
            ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=20000)
        page.wait_for_timeout(250)

        ta = page.locator(".composer__ta")
        ta.fill("Start long turn")
        ta.press("Enter")
        page.wait_for_selector(".bubble--stream", timeout=10000)

        # Queue two messages while the turn streams.
        ta.fill("First queued note")
        ta.press("Enter")
        page.wait_for_function("() => document.querySelectorAll('.queued-row:not(.queued-row--sending)').length === 1", timeout=8000)
        ta.fill("Second queued note")
        ta.press("Enter")
        page.wait_for_function("() => document.querySelectorAll('.queued-row:not(.queued-row--sending)').length === 2", timeout=8000)
        page.wait_for_timeout(150)

        # 1. aria-labels, button geometry, overflow on queued rows.
        q_info = page.evaluate("""() => {
            const rows = [...document.querySelectorAll('.queued-row')];
            const btns = [...document.querySelectorAll('.queued-row__btn')];
            const xs = btns.filter((b) => (b.textContent || '').trim() === '✕');
            const vw = document.documentElement.clientWidth;
            return {
                rowCount: rows.length,
                xLabels: xs.map((b) => (b.getAttribute('aria-label') || '').trim()),
                hasEdit: btns.some((b) => (b.textContent || '').trim() === 'Edit'),
                boxes: btns.map((b) => {
                    const r = b.getBoundingClientRect();
                    return {
                        text: (b.textContent || '').trim(),
                        w: Math.round(r.width), h: Math.round(r.height),
                        clipped: r.left < 0 || r.right > vw + 0.5,
                    };
                }),
                overflow: document.documentElement.scrollWidth - vw,
            };
        }""")
        check(f"1. [{label}] queued ✕ buttons have descriptive aria-label",
              len(q_info["xLabels"]) == 2
              and all(lbl and lbl != "✕" and len(lbl) >= 6 for lbl in q_info["xLabels"]),
              q_info["xLabels"])
        if mobile:
            bad = [b for b in q_info["boxes"] if b["w"] < 44 or b["h"] < 44 or b["clipped"]]
            check(f"1b. [{label}] mobile queued buttons >= 44x44 and unclipped",
                  len(q_info["boxes"]) >= 4 and not bad, bad or q_info["boxes"][:4])
        else:
            bad = [b for b in q_info["boxes"] if abs(b["h"] - 26) > 2 or b["clipped"]]
            check(f"1b. [{label}] desktop queued buttons stay compact 26px",
                  len(q_info["boxes"]) >= 4 and not bad, bad or q_info["boxes"][:4])
        check(f"1c. [{label}] no overflow with queued rows", q_info["overflow"] <= 0, q_info["overflow"])
        if full:
            shot(page, "queued-rows", width, dark)
        if not full:
            check(f"6. [{label}] no page errors", not errors, errors[:3])
            ctx.close()
            return

        # 2. ArrowUp in empty composer recalls last queued message ("Second queued note").
        ta.focus()
        page.keyboard.press("ArrowUp")
        try:
            page.wait_for_function(
                "() => document.querySelectorAll('.queued-row').length === 1"
                " && document.querySelector('.composer__ta')?.value === 'Second queued note'",
                timeout=4000,
            )
        except Exception:
            pass
        up_state = page.evaluate("""() => ({
            rows: document.querySelectorAll('.queued-row').length,
            val: document.querySelector('.composer__ta')?.value || '',
            focused: document.activeElement === document.querySelector('.composer__ta'),
        })""")
        check(f"2. [{label}] ArrowUp in empty composer recalls last queued message & keeps focus",
              up_state["rows"] == 1 and up_state["val"] == "Second queued note" and up_state["focused"],
              up_state)
        ta.fill("")

        # 3. Clicking Edit on remaining queued row recalls "First queued note".
        edit_btn = page.locator(".queued-row__btn", has_text="Edit")
        if edit_btn.count() > 0:
            edit_btn.first.click()
            try:
                page.wait_for_function(
                    "() => document.querySelectorAll('.queued-row').length === 0"
                    " && document.querySelector('.composer__ta')?.value === 'First queued note'",
                    timeout=4000,
                )
            except Exception:
                pass
        edit_state = page.evaluate("""() => ({
            rows: document.querySelectorAll('.queued-row').length,
            val: document.querySelector('.composer__ta')?.value || '',
            focused: document.activeElement === document.querySelector('.composer__ta'),
        })""")
        check(f"3. [{label}] Edit button recalls queued message into focused composer",
              edit_state["rows"] == 0 and edit_state["val"] == "First queued note" and edit_state["focused"],
              edit_state)
        shot(page, "recalled-composer", width, dark)
        ta.fill("")

        # 4. Keyboard cancel (✕) keeps focus off document.body: row1 -> row2, row2 -> .composer__ta.
        ta.fill("Cancel me first")
        ta.press("Enter")
        page.wait_for_function("() => document.querySelectorAll('.queued-row:not(.queued-row--sending)').length === 1", timeout=8000)
        ta.fill("Keep me second")
        ta.press("Enter")
        page.wait_for_function("() => document.querySelectorAll('.queued-row:not(.queued-row--sending)').length === 2", timeout=8000)

        first_x = page.locator(".queued-row button", has_text="✕").first
        first_x.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelectorAll('.queued-row').length === 1", timeout=6000)
        after_first = page.evaluate("""() => {
            const ae = document.activeElement;
            return {
                tag: ae ? ae.tagName : null,
                cls: ae ? ae.className : '',
                inQueued: !!(ae && ae.closest && ae.closest('.queued-row')),
                isBody: ae === document.body,
            };
        }""")
        check(f"4a. [{label}] keyboard cancel of first queued row moves focus to surviving queued row",
              not after_first["isBody"] and after_first["inQueued"], after_first)

        last_x = page.locator(".queued-row button", has_text="✕").first
        last_x.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelectorAll('.queued-row').length === 0", timeout=6000)
        after_last = page.evaluate("""() => {
            const ae = document.activeElement;
            return {
                tag: ae ? ae.tagName : null,
                cls: ae ? ae.className : '',
                isComposer: ae === document.querySelector('.composer__ta'),
                isBody: ae === document.body,
            };
        }""")
        check(f"4b. [{label}] keyboard cancel of last queued row moves focus to .composer__ta",
              not after_last["isBody"] and after_last["isComposer"], after_last)

        # 5. Failed & offline rows: aria-labels + keyboard cancel focus retention.
        fo_labels = page.evaluate("""() => {
            state.queued.push({ qid: 990001, text: 'Failed item', chat: state.chatId, failed: true, attachments: [] });
            outboxAdd(state.chatId, 'Offline item', []);
            renderQueued();
            const xs = [...document.querySelectorAll('.queued-row--failed .queued-row__btn, .queued-row--offline .queued-row__btn')]
                .filter((b) => (b.textContent || '').trim() === '✕');
            return xs.map((b) => (b.getAttribute('aria-label') || '').trim());
        }""")
        check(f"5a. [{label}] failed and offline ✕ buttons have descriptive aria-label",
              len(fo_labels) == 2 and all(lbl and lbl != "✕" and len(lbl) >= 6 for lbl in fo_labels),
              fo_labels)

        page.locator(".queued-row--failed button", has_text="✕").first.focus()
        page.keyboard.press("Enter")
        after_failed = page.evaluate("""() => ({
            rows: document.querySelectorAll('.queued-row').length,
            inOffline: !!(document.activeElement && document.activeElement.closest('.queued-row--offline')),
            isBody: document.activeElement === document.body,
        })""")
        check(f"5b. [{label}] keyboard drop of failed row moves focus to remaining offline row",
              after_failed["rows"] == 1 and not after_failed["isBody"] and after_failed["inOffline"],
              after_failed)

        page.locator(".queued-row--offline button", has_text="✕").first.focus()
        page.keyboard.press("Enter")
        after_offline = page.evaluate("""() => ({
            rows: document.querySelectorAll('.queued-row').length,
            isComposer: document.activeElement === document.querySelector('.composer__ta'),
            isBody: document.activeElement === document.body,
        })""")
        check(f"5c. [{label}] keyboard cancel of last offline row moves focus to .composer__ta",
              after_offline["rows"] == 0 and not after_offline["isBody"] and after_offline["isComposer"],
              after_offline)

        check(f"6. [{label}] no page errors", not errors, errors[:3])
        ctx.close()
    finally:
        env.stop()


def main() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height, dark, full in (
            (375, 812, False, True), (375, 812, True, True),
            (1280, 800, False, True), (1280, 800, True, True),
            (320, 568, False, False),
        ):
            try:
                run_combo(browser, width, height, dark, full=full)
            except Exception as e:
                check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed",
                      False, str(e).splitlines()[0])
        browser.close()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
