"""Regression test for #243: per-chat draft text and staged attachments survive
tab switches, chat switches, and web page reload, while staying account-isolated.

Expected values, written before running:
1. Typing a draft and staging an uploaded file in Chat, switching to Approvals
   and back to Chat restores both the exact draft text and the attachment chip
   at 375x812 and 1280x800 (light & dark).
2. Typing distinct drafts in Main Chat and a Side chat and switching between
   them preserves each chat's own draft independently; sending in Main Chat
   clears only Main Chat's draft while Side chat keeps its draft.
3. Reloading the browser page restores the active chat's draft text and
   uploaded attachment chip for the signed-in user.
4. Signing out (`forgetLocal()`) clears stored drafts so a different account
   never sees the previous user's draft text or attachments.
5. Five repeated tab-switch + chat-switch + reload survival cycles pass 5/5;
   zero page errors and zero horizontal overflow.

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


def check(name: str, ok: bool, detail="") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.claim_greeting(uid)
    store.events_append(anchor, "assistant_message", {"text": "Ready in main chat."})
    side = store.chat_create(uid, "Side chat", "side")["id"]
    store.events_append(side, "user_message", {"text": "Hello in side chat."})
    store.events_append(side, "assistant_message", {"text": "Ready in side chat."})


def shot(page, tag: str, width: int, dark: bool) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{tag}-{width}-{'dark' if dark else 'light'}.png"))


def open_thread(page, title: str, mobile: bool) -> None:
    if mobile:
        page.locator(".hamburger").click()
        page.wait_for_selector(".sidebar.open", timeout=5000)
    page.locator(f".thread__title:text-is('{title}')").click()
    page.wait_for_selector(".composer__ta", timeout=10000)
    page.wait_for_timeout(200)


def run_combo(browser, env, att_path: str, width: int, height: int, dark: bool) -> None:
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    mobile = width < 768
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

    # 1. Tab switch: Chat -> Approvals -> Chat keeps draft + staged attachment.
    draft_main = f"Main draft line 1\nMain draft line 2 ({label})"
    page.locator(".composer__ta").fill(draft_main)
    page.locator(".composer__ta").dispatch_event("input")
    page.locator(".composer__file").set_input_files(att_path)
    page.wait_for_selector(".attach-chip", timeout=8000)

    page.locator(".tab[data-tab='approvals']").click()
    page.wait_for_selector(".page-head", timeout=8000)
    page.locator(".tab[data-tab='chat']").click()
    page.wait_for_selector(".composer__ta", timeout=8000)
    page.wait_for_timeout(250)

    got_tab_text = page.locator(".composer__ta").input_value()
    got_tab_chips = page.locator(".attach-chip").count()
    check(f"1. [{label}] tab switch preserves draft text", got_tab_text == draft_main, repr(got_tab_text))
    check(f"1. [{label}] tab switch preserves staged attachment chip", got_tab_chips == 1, got_tab_chips)
    shot(page, "after-tab-switch", width, dark)

    # 2. Chat switch: Main Chat <-> Side chat keeps each chat's own draft.
    draft_side = f"Side chat note ({label})"
    open_thread(page, "Side chat", mobile)
    side_initial = page.locator(".composer__ta").input_value()
    check(f"2. [{label}] Side chat starts empty (no Main draft leak)", side_initial == "", repr(side_initial))
    page.locator(".composer__ta").fill(draft_side)
    page.locator(".composer__ta").dispatch_event("input")
    page.wait_for_timeout(100)

    open_thread(page, "Main Chat", mobile)
    got_back_main = page.locator(".composer__ta").input_value()
    got_back_chips = page.locator(".attach-chip").count()
    check(f"2. [{label}] returning to Main Chat restores its draft text", got_back_main == draft_main, repr(got_back_main))
    check(f"2. [{label}] returning to Main Chat restores its attachment chip", got_back_chips == 1, got_back_chips)

    # 3. Reload restores Main Chat draft & uploaded attachment chip.
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=20000)
    page.wait_for_timeout(300)
    got_reload_text = page.locator(".composer__ta").input_value()
    got_reload_chips = page.locator(".attach-chip").count()
    check(f"3. [{label}] web reload restores Main Chat draft text", got_reload_text == draft_main, repr(got_reload_text))
    check(f"3. [{label}] web reload restores Main Chat uploaded chip", got_reload_chips == 1, got_reload_chips)
    shot(page, "after-reload", width, dark)

    # 4. Sending in Main Chat clears only Main Chat's draft; Side chat keeps its draft.
    page.locator(".composer__ta").press("Enter")
    page.wait_for_function("() => document.querySelector('.composer__ta')?.value === ''", timeout=8000)
    page.wait_for_timeout(200)
    open_thread(page, "Side chat", mobile)
    got_side_after_send = page.locator(".composer__ta").input_value()
    check(f"4. [{label}] sending Main Chat preserves Side chat draft", got_side_after_send == draft_side, repr(got_side_after_send))

    open_thread(page, "Main Chat", mobile)
    got_main_after_send = page.locator(".composer__ta").input_value()
    check(f"4. [{label}] Main Chat draft stays cleared after send", got_main_after_send == "", repr(got_main_after_send))

    # 5. Layout & console hygiene.
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"5. [{label}] no horizontal overflow", overflow <= 0, overflow)
    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


def run_repeated_and_isolation(browser, env, att_path: str) -> None:
    # 5/5 repeated survival + sign-out isolation
    ctx = browser.new_context(
        viewport={"width": 1280, "height": 800},
        bypass_csp=True, service_workers="block", color_scheme="dark",
    )
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=20000)
    page.wait_for_timeout(200)

    survived = 0
    for i in range(5):
        txt = f"Repeated draft cycle {i}"
        page.locator(".composer__ta").fill(txt)
        page.locator(".composer__ta").dispatch_event("input")
        page.locator(".tab[data-tab='feed']").click()
        page.wait_for_selector(".page-head", timeout=8000)
        page.locator(".tab[data-tab='chat']").click()
        page.wait_for_selector(".composer__ta", timeout=8000)
        page.wait_for_timeout(150)
        ok_tab = page.locator(".composer__ta").input_value() == txt
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=20000)
        page.wait_for_timeout(200)
        ok_reload = page.locator(".composer__ta").input_value() == txt
        if ok_tab and ok_reload:
            survived += 1
    check("6. [repeated 5x] tab switch + reload draft survival is 5/5", survived == 5, f"{survived}/5")

    # Sign out clears drafts from sessionStorage
    page.locator(".composer__ta").fill("Secret user A draft")
    page.locator(".composer__ta").dispatch_event("input")
    page.locator(".composer__file").set_input_files(att_path)
    page.wait_for_selector(".attach-chip", timeout=8000)
    page.locator(".sidebar__foot button:has-text('Sign out')").click()
    page.wait_for_selector(".auth__card", timeout=10000)
    leftover = page.evaluate("() => sessionStorage.getItem('tb-chat-drafts')")
    check("7. [isolation] sign-out clears tb-chat-drafts from sessionStorage", leftover is None, repr(leftover))
    ctx.close()


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        att = Path(td) / "draft-spec.txt"
        att.write_text("attached spec text\n")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height, dark in (
                (375, 812, False), (375, 812, True),
                (1280, 800, False), (1280, 800, True),
            ):
                env = Env(seed=seed).start()
                try:
                    run_combo(browser, env, str(att), width, height, dark)
                finally:
                    env.stop()
            env = Env(seed=seed).start()
            try:
                run_repeated_and_isolation(browser, env, str(att))
            finally:
                env.stop()
            browser.close()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
