"""Regression test for #245: live working status during slow TTFT and active
tool name surfaced inline in the collapsed `.actgroup > summary`.

Expected values, written before running:
1. Immediately after sending a prompt while the model takes ~1.5 s before its
   first token (TTFT), `.avatar__status` leaves `'ready'` AND a visible
   `.turn-working[role='status']` indicator appears in `.chat__inner` at
   375x812 and 1280x800 (light & dark).
2. When the model issues a `shell` tool call under default `Reasoning: collapsed`,
   the collapsed `.actgroup > summary` surfaces `'shell'` inline (and in its
   `aria-label`) without expanding the drawer, `.turn-working` is gone, and
   `.avatar__status` reflects active work (not `'ready'`).
3. Once the turn completes with a final reply, `.turn-working` is gone,
   `.actgroup__step` clears/hides on the settled activity group, and
   `.avatar__status` returns to `'ready'`.
4. Stopping a turn mid-TTFT clears `.turn-working` and returns `.avatar__status`
   to `'ready'`.
5. Zero horizontal overflow and zero page errors across all 4 viewport/theme
   combinations.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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


class ScriptedSlowLLM:
    """In-process OpenAI-compatible server with controlled per-step TTFT delay."""

    def __init__(self):
        self.lock = threading.Lock()
        self.steps: list[tuple[float, dict]] = []
        self.idx = 0
        self._srv = None
        self.port = 0

    def reset(self, steps: list[tuple[float, dict]]) -> None:
        with self.lock:
            self.steps = list(steps)
            self.idx = 0

    def start(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                with parent.lock:
                    i = parent.idx
                    parent.idx += 1
                    delay_s, msg = (
                        parent.steps[i]
                        if i < len(parent.steps)
                        else (0.1, {"role": "assistant", "content": "Done."})
                    )
                if delay_s > 0:
                    time.sleep(delay_s)
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    try:
                        if msg.get("content"):
                            chunk = json.dumps({"choices": [{"delta": {"content": msg["content"]}}]})
                            self.wfile.write(f"data: {chunk}\n\n".encode("utf-8"))
                            self.wfile.flush()
                        if msg.get("tool_calls"):
                            for idx, tc in enumerate(msg["tool_calls"]):
                                delta_tc = {
                                    "index": idx,
                                    "id": tc.get("id", f"c_{i}_{idx}"),
                                    "function": tc["function"],
                                }
                                chunk = json.dumps({"choices": [{"delta": {"tool_calls": [delta_tc]}}]})
                                self.wfile.write(f"data: {chunk}\n\n".encode("utf-8"))
                                self.wfile.flush()
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    except BrokenPipeError:
                        pass
                else:
                    payload = json.dumps({
                        "id": f"st-{i}", "object": "chat.completion", "model": "fake",
                        "choices": [{
                            "index": 0, "message": msg,
                            "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop",
                        }],
                        "usage": {"prompt_tokens": 0, "completion_tokens": 0},
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    try:
                        self.wfile.write(payload)
                    except BrokenPipeError:
                        pass

            def log_message(self, *args):
                pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return self

    def stop(self):
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()


def seed(store, uid, anchor):
    store.claim_greeting(uid)
    store.settings_put(uid, {"policy": "standard", "context_window": 32768})
    store.events_append(anchor, "assistant_message", {"text": "Ready for task."})


def run_combo(browser, llm: ScriptedSlowLLM, width: int, height: int, dark: bool) -> None:
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    mobile = width < 768
    env = Env(seed=seed).start()
    try:
        env.store.settings_put(env.uid, {
            "base_url": f"http://127.0.0.1:{llm.port}/v1",
            "api_key": "sk-live-status", "model": "fake", "policy": "standard",
        })
        llm.reset([
            (1.6, {"role": "assistant", "content": None, "tool_calls": [
                {"id": "tc1", "function": {"name": "shell", "arguments": json.dumps({"cmd": "echo step1"})}},
            ]}),
            (1.6, {"role": "assistant", "content": "All steps completed cleanly."}),
            (2.5, {"role": "assistant", "content": "Should be stopped before finishing."}),
        ])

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

        # 1. Slow TTFT: header leaves 'ready' AND visible .turn-working indicator appears.
        ta = page.locator(".composer__ta")
        ta.fill("Run a tool step")
        ta.press("Enter")
        page.wait_for_selector(".composer__stop", timeout=8000)
        page.wait_for_timeout(350)

        ttft_state = page.evaluate("""() => {
            const st = document.querySelector('.avatar__status');
            const w = document.querySelector('.turn-working');
            const wr = w ? w.getBoundingClientRect() : null;
            return {
                headerStatus: st ? (st.textContent || '').trim() : '',
                hasWorking: !!w,
                workingRole: w ? w.getAttribute('role') : null,
                workingVisible: !!(wr && wr.width > 0 && wr.height > 0),
                workingText: w ? (w.textContent || '').trim() : '',
                overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            };
        }""")
        check(f"1. [{label}] header leaves 'ready' during TTFT",
              bool(ttft_state["headerStatus"]) and ttft_state["headerStatus"].lower() != "ready",
              ttft_state)
        check(f"1b. [{label}] visible .turn-working[role='status'] appears during TTFT",
              ttft_state["hasWorking"] and ttft_state["workingRole"] == "status" and ttft_state["workingVisible"],
              ttft_state)
        check(f"1c. [{label}] no overflow during TTFT", ttft_state["overflow"] <= 0, ttft_state["overflow"])
        shot(page, "ttft-working", width, dark)

        # 2. Tool call active under collapsed Reasoning: collapsed summary surfaces 'shell'.
        page.wait_for_selector(".actgroup > summary", timeout=8000)
        page.wait_for_timeout(200)
        tool_state = page.evaluate("""() => {
            const det = document.querySelector('.actgroup');
            const sum = det ? det.querySelector('summary') : null;
            const step = sum ? sum.querySelector('.actgroup__step') : null;
            const st = document.querySelector('.avatar__status');
            return {
                collapsed: det ? !det.open : false,
                summaryText: sum ? (sum.textContent || '').trim() : '',
                summaryAria: sum ? (sum.getAttribute('aria-label') || '') : '',
                stepVisible: !!(step && !step.hidden && step.getBoundingClientRect().width > 0),
                stepText: step ? (step.textContent || '').trim() : '',
                workingGone: !document.querySelector('.turn-working'),
                headerStatus: st ? (st.textContent || '').trim() : '',
                overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            };
        }""")
        check(f"2. [{label}] collapsed .actgroup surfaces active tool 'shell' inline & in aria-label",
              tool_state["collapsed"] and tool_state["stepVisible"]
              and "shell" in tool_state["stepText"].lower()
              and "shell" in tool_state["summaryAria"].lower(),
              tool_state)
        check(f"2b. [{label}] .turn-working clears once activity group mounts",
              tool_state["workingGone"], tool_state)
        check(f"2c. [{label}] no overflow with inline active step",
              tool_state["overflow"] <= 0, tool_state["overflow"])
        shot(page, "active-tool-step", width, dark)

        # 3. Turn completes: settled .actgroup hides step, .turn-working gone, header back to 'ready'.
        page.wait_for_function("() => !document.querySelector('.composer__stop')", timeout=10000)
        page.wait_for_timeout(200)
        settled_state = page.evaluate("""() => {
            const step = document.querySelector('.actgroup .actgroup__step');
            const st = document.querySelector('.avatar__status');
            return {
                headerStatus: st ? (st.textContent || '').trim() : '',
                workingGone: !document.querySelector('.turn-working'),
                stepCleared: !step || step.hidden || !(step.textContent || '').trim(),
                actState: document.querySelector('.actgroup')?.dataset.actState || '',
            };
        }""")
        check(f"3. [{label}] settled turn clears working indicator, hides step, and returns header to 'ready'",
              settled_state["headerStatus"].lower() == "ready"
              and settled_state["workingGone"]
              and settled_state["stepCleared"]
              and settled_state["actState"] == "done",
              settled_state)

        # 4. Stop mid-TTFT clears .turn-working and returns header to 'ready'.
        ta.fill("Second prompt to stop")
        ta.press("Enter")
        page.wait_for_selector(".composer__stop", timeout=8000)
        page.wait_for_timeout(250)
        page.locator(".composer__stop").click()
        page.wait_for_function("() => !document.querySelector('.composer__stop')", timeout=10000)
        page.wait_for_timeout(200)
        stop_state = page.evaluate("""() => {
            const st = document.querySelector('.avatar__status');
            return {
                headerStatus: st ? (st.textContent || '').trim() : '',
                workingGone: !document.querySelector('.turn-working'),
            };
        }""")
        check(f"4. [{label}] stopping mid-TTFT clears .turn-working and restores header 'ready'",
              stop_state["workingGone"] and stop_state["headerStatus"].lower() == "ready",
              stop_state)

        check(f"5. [{label}] no page errors", not errors, errors[:3])
        ctx.close()
    finally:
        env.stop()


def main() -> int:
    llm = ScriptedSlowLLM().start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height, dark in (
                (375, 812, False), (375, 812, True),
                (1280, 800, False), (1280, 800, True),
            ):
                try:
                    run_combo(browser, llm, width, height, dark)
                except Exception as e:
                    check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed",
                          False, str(e).splitlines()[0])
            browser.close()
    finally:
        llm.stop()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
