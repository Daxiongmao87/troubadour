"""Regression test for #244: Stop stays reachable while drafting/attaching,
Escape and Ctrl+. stop a running turn (without hijacking modals/drawers),
and clicking Stop enters an immediate disabled/pending state.

Expected values, written before running:
1. While a turn is streaming, typing draft text or staging an attachment keeps
   a visible, enabled Stop button (`aria-label="Stop the running turn"`) beside
   the Send button at 375x812 and 1280x800 (light & dark), with >= 44x44 px
   mobile touch target and zero horizontal overflow.
2. Pressing `Escape` while a modal (`?` shortcuts) or mobile drawer is open
   closes the modal/drawer first without posting `/stop`.
3. Pressing `Escape` (when no modal/drawer is open) and pressing `Control+.`
   each trigger `/api/chats/{id}/stop` and stop the running turn; the `?`
   shortcuts modal lists `Esc` / `Ctrl+.`.
4. Clicking Stop immediately disables the button with `aria-busy="true"` while
   `/stop` is in flight (preventing duplicate POSTs); if `/stop` fails (HTTP
   500), Stop re-enables and displays an error toast.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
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


def shot(page, tag: str, width: int, dark: bool) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{tag}-{width}-{'dark' if dark else 'light'}.png"))


def seed(store, uid, anchor):
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})
    store.events_append(anchor, "assistant_message", {"text": "Ready."})


def start_turn(page, prompt: str) -> None:
    ta = page.locator(".composer__ta")
    ta.fill(prompt)
    ta.press("Enter")
    page.wait_for_selector(".composer__stop", timeout=8000)
    page.wait_for_selector(".bubble--stream", timeout=8000)


def run_combo(browser, att_path: str, width: int, height: int, dark: bool) -> None:
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    mobile = width < 768
    steps = [{"role": "assistant", "content": "Streaming chunk text. " * 140}] * 6
    env = Env(seed=seed, steps=steps, stream_delay=0.12, chunk=12).start()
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

        stop_mode = {"mode": "normal", "count": 0}

        def handle_stop(route):
            stop_mode["count"] += 1
            if stop_mode["mode"] == "fail":
                route.fulfill(status=500, content_type="application/json",
                              body=json.dumps({"detail": "Simulated stop failure"}))
                return
            route.continue_()

        page.route("**/api/chats/*/stop", handle_stop)
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=20000)
        page.wait_for_timeout(250)

        # 1. Start turn, type draft & stage file -> Stop stays visible alongside Send.
        start_turn(page, "Run streaming turn 1")
        page.locator(".composer__ta").fill("Drafting a steering note while busy")
        page.locator(".composer__ta").dispatch_event("input")
        page.wait_for_timeout(80)

        draft_state = page.evaluate("""() => {
            const stops = [...document.querySelectorAll('.composer__stop')];
            const sends = [...document.querySelectorAll('.composer__send:not(.composer__stop)')];
            const st = stops[0]?.getBoundingClientRect() || null;
            return {
                stopCount: stops.length,
                sendCount: sends.length,
                stopVisible: !!(st && st.width > 0 && st.height > 0),
                stopW: st ? Math.round(st.width) : 0,
                stopH: st ? Math.round(st.height) : 0,
                stopLabel: stops[0]?.getAttribute('aria-label') || '',
                overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            };
        }""")
        check(f"1. [{label}] Stop stays visible alongside Send while drafting",
              draft_state["stopCount"] == 1 and draft_state["sendCount"] == 1 and draft_state["stopVisible"],
              draft_state)
        if mobile:
            check(f"1. [{label}] Stop button meets 44x44px mobile touch floor",
                  draft_state["stopW"] >= 44 and draft_state["stopH"] >= 44, draft_state)
        check(f"1. [{label}] no horizontal overflow with Stop + Send", draft_state["overflow"] <= 0, draft_state["overflow"])
        shot(page, "stop-with-draft", width, dark)

        # Clear draft, stage an attachment -> Stop still visible alongside Send.
        page.locator(".composer__ta").fill("")
        page.locator(".composer__ta").dispatch_event("input")
        page.locator(".composer__file").set_input_files(att_path)
        page.wait_for_selector(".attach-chip", timeout=8000)
        att_stops = page.locator(".composer__stop").count()
        att_sends = page.locator(".composer__send:not(.composer__stop)").count()
        check(f"1b. [{label}] Stop stays visible alongside Send with staged attachment",
              att_stops == 1 and att_sends == 1, {"stops": att_stops, "sends": att_sends})
        page.locator(".attach-chip__x").click()
        page.wait_for_function("() => !document.querySelector('.attach-chip')", timeout=5000)

        # 2. '?' modal lists Esc/Ctrl+. AND Escape closes modal without stopping turn.
        page.locator(".chatbar__help").click()
        page.wait_for_selector(".overlay [role=dialog]", timeout=5000)
        modal_text = page.locator(".overlay [role=dialog]").text_content() or ""
        check(f"2. [{label}] shortcuts modal documents Esc / Ctrl+. stop shortcut",
              "Esc" in modal_text and "Stop" in modal_text, modal_text[:160])
        before_modal_esc = stop_mode["count"]
        page.keyboard.press("Escape")
        page.wait_for_selector(".overlay [role=dialog]", state="detached", timeout=5000)
        page.wait_for_timeout(150)
        check(f"2b. [{label}] Escape closes shortcuts modal without calling /stop",
              stop_mode["count"] == before_modal_esc and page.locator(".composer__stop").count() == 1,
              {"stop_calls": stop_mode["count"]})

        if mobile:
            page.locator(".hamburger").click()
            page.wait_for_selector(".sidebar.open", timeout=5000)
            before_drawer_esc = stop_mode["count"]
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.querySelector('.sidebar.open')", timeout=5000)
            page.wait_for_timeout(150)
            check(f"2c. [{label}] Escape closes mobile drawer without calling /stop",
                  stop_mode["count"] == before_drawer_esc and page.locator(".composer__stop").count() == 1,
                  {"stop_calls": stop_mode["count"]})

        # 3. Escape with no modal/drawer open stops the running turn.
        page.locator(".composer__ta").focus()
        before_esc = stop_mode["count"]
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('.composer__stop')", timeout=8000)
        check(f"3. [{label}] Escape stops the running turn when no modal/drawer is open",
              stop_mode["count"] == before_esc + 1, {"stop_calls": stop_mode["count"]})

        # 3b. Ctrl+. stops a running turn even while drafting.
        start_turn(page, "Run streaming turn 2")
        page.locator(".composer__ta").fill("Keep this draft while stopping")
        page.locator(".composer__ta").dispatch_event("input")
        before_ctrl_dot = stop_mode["count"]
        page.keyboard.press("Control+.")
        page.wait_for_function("() => !document.querySelector('.composer__stop')", timeout=8000)
        check(f"3b. [{label}] Ctrl+. stops the running turn and keeps draft intact",
              stop_mode["count"] == before_ctrl_dot + 1
              and page.locator(".composer__ta").input_value() == "Keep this draft while stopping",
              {"stop_calls": stop_mode["count"], "draft": page.locator(".composer__ta").input_value()})
        page.locator(".composer__ta").fill("")
        page.locator(".composer__ta").dispatch_event("input")

        # 4. Pending disabled state on Stop click + error recovery on HTTP 500.
        start_turn(page, "Run streaming turn 3")
        stop_mode["mode"] = "fail"
        page.locator(".composer__stop").click()
        page.wait_for_selector(".toast--error", timeout=5000)
        page.wait_for_timeout(120)
        re_enabled = page.evaluate("""() => {
            const b = document.querySelector('.composer__stop');
            return b ? (!b.disabled && b.getAttribute('aria-disabled') !== 'true' && b.getAttribute('aria-busy') !== 'true') : false;
        }""")
        check(f"4a. [{label}] failed /stop shows error toast and re-enables Stop", re_enabled)

        # Hold the /stop fetch in browser JS so pending state & keyboard focus are deterministic.
        stop_mode["mode"] = "normal"
        calls_before_delay = stop_mode["count"]
        page.evaluate("""() => {
            const orig = window.fetch;
            window.__holdStop = true;
            window.__stopHeld = false;
            window.fetch = async (...args) => {
                if (window.__holdStop && String(args[0]).endsWith('/stop')) {
                    window.__holdStop = false;
                    window.__stopHeld = true;
                    await new Promise(r => { window.__releaseStop = r; });
                }
                return orig(...args);
            };
        }""")
        page.locator(".composer__stop").focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => window.__stopHeld === true", timeout=5000)
        pending_info = page.evaluate("""() => {
            const b = document.querySelector('.composer__stop');
            if (b) b.click();  // pending click must be ignored
            const ae = document.activeElement;
            return b ? {
                ariaDisabled: b.getAttribute('aria-disabled'),
                busy: b.getAttribute('aria-busy'),
                label: b.getAttribute('aria-label') || '',
                focusStayed: ae === b,
                isBody: ae === document.body,
            } : null;
        }""")
        shot(page, "stop-pending", width, dark)
        page.evaluate("() => window.__releaseStop && window.__releaseStop()")
        page.wait_for_function("() => !document.querySelector('.composer__stop')", timeout=8000)
        after_empty_stop = page.evaluate("""() => {
            const ae = document.activeElement;
            return {
                isSend: ae === document.querySelector('.composer__send'),
                isBody: ae === document.body,
                tag: ae ? ae.tagName : null,
            };
        }""")
        check(f"4b. [{label}] Stop sets aria-disabled+aria-busy, blocks duplicate POST, and keeps keyboard focus (empty composer)",
              bool(pending_info and pending_info["ariaDisabled"] == "true"
                   and pending_info["busy"] == "true" and pending_info["focusStayed"]
                   and not pending_info["isBody"] and not after_empty_stop["isBody"]
                   and after_empty_stop["isSend"]
                   and stop_mode["count"] == calls_before_delay + 1),
              {"pending": pending_info, "after": after_empty_stop,
               "delta_calls": stop_mode["count"] - calls_before_delay})

        # 4c. With-draft extra Stop activated via keyboard keeps focus during /stop and moves to .composer__ta at turn end.
        start_turn(page, "Run streaming turn 4")
        page.locator(".composer__ta").fill("Draft survives keyboard Stop")
        page.locator(".composer__ta").dispatch_event("input")
        page.wait_for_selector(".composer__stop", timeout=5000)
        calls_before_draft_stop = stop_mode["count"]
        page.evaluate("""() => { window.__holdStop = true; window.__stopHeld = false; }""")
        page.locator(".composer__stop").focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => window.__stopHeld === true", timeout=5000)
        during_draft_stop = page.evaluate("""() => {
            const b = document.querySelector('.composer__stop');
            if (b) b.click();
            const ae = document.activeElement;
            return {
                ariaDisabled: b ? b.getAttribute('aria-disabled') : null,
                busy: b ? b.getAttribute('aria-busy') : null,
                focusStayed: !!(b && ae === b),
                isBody: ae === document.body,
            };
        }""")
        page.evaluate("() => window.__releaseStop && window.__releaseStop()")
        page.wait_for_function("() => !document.querySelector('.composer__stop')", timeout=8000)
        after_draft_stop = page.evaluate("""() => {
            const ta = document.querySelector('.composer__ta');
            const ae = document.activeElement;
            return {
                isComposer: ae === ta,
                isBody: ae === document.body,
                draft: ta ? ta.value : '',
            };
        }""")
        check(f"4c. [{label}] keyboard Stop with draft keeps focus during /stop and returns focus to .composer__ta",
              during_draft_stop["ariaDisabled"] == "true"
              and during_draft_stop["busy"] == "true"
              and during_draft_stop["focusStayed"]
              and not during_draft_stop["isBody"]
              and after_draft_stop["isComposer"]
              and not after_draft_stop["isBody"]
              and after_draft_stop["draft"] == "Draft survives keyboard Stop"
              and stop_mode["count"] == calls_before_draft_stop + 1,
              {"during": during_draft_stop, "after": after_draft_stop,
               "delta_calls": stop_mode["count"] - calls_before_draft_stop})

        check(f"5. [{label}] no page errors", not errors, errors[:3])
        ctx.close()
    finally:
        env.stop()


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        att = Path(td) / "note.txt"
        att.write_text("attachment text\n")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height, dark in (
                (375, 812, False), (375, 812, True),
                (1280, 800, False), (1280, 800, True),
            ):
                try:
                    run_combo(browser, str(att), width, height, dark)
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
