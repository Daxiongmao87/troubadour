"""Regression tests for gh #70: every transcript row can be copied.

Mechanism pinned across the real transcript and clipboard:
  1. Each row type - user/assistant messages, tool_call, tool_result,
     thinking, system, error - renders one copy control, and the string
     it writes to the clipboard is the row's SOURCE, byte-identical:
     raw markdown for messages (never the rendered DOM text), the
     2-space pretty-printed args for tool_call (what the disclosure
     shows), the full output for tool_result.
  2. The control is a real <button> and keyboard activation works
     (focus + Enter flips it to Copied).
  3. The insecure-context path stays wired: with navigator.clipboard
     removed, the click still reports Copied via the execCommand
     fallback. Content of that copy is not provable headless (gh #70's
     own NOT VERIFIED note); the label feedback is what is pinned.
  4. Successful copy changes the label for about one second (#461).
  5. At 1280 px and 375 px, row and fenced-code copy controls are
     visible without hovering; the fenced control does not cover code.

Rows under test are seeded through the Store for the deterministic
types (tool_call/tool_result/thinking/system/error need an LLM turn
that cannot force those payloads) and produced by a real composer
send through the scripted LLM for the live types (user_message,
assistant_message). Both arrive through the app's real render path;
the copy interaction itself is driven end to end (hover, click,
keyboard, clipboard read-back through the granted permission).
"""
import json
import os
import socket
import subprocess
import sys
import time

import requests
from _boot import wait_up  # noqa: E402
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server.db import Store  # noqa: E402

PORT = int(os.environ.get("TB_PORT", "8147"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8148"))
BASE = f"http://127.0.0.1:{PORT}"

USER_MD = ("**bold** and `code` in a user turn\n\n"
           "| key | value |\n|---|---|\n| a | 1 |")
ASSIST_MD = ("Here is a table:\n\n| col1 | col2 |\n|---|---|\n| x | y |\n"
             "\nDone **fine**\n\n```text\ncopy this fenced code\n```")
THINK = "pondering alpha bravo charlie\ndeep second line"
ARGS = {"cmd": "ls -la /home/guest/workspace", "cwd": None}
ARGS_PRETTY = json.dumps(ARGS, indent=2)
OUTPUT = "\n".join(f"line {i} alpha bravo" for i in range(120))
SYS_TEXT = "nightly digest posted to the Feed"
ERR_TEXT = "LLM endpoint unreachable after 3 attempts"
results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" [{extra}]" if extra else ""))


def _free(port):
    for _ in range(15):
        try:
            with socket.socket() as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", port))
            return
        except OSError:
            time.sleep(1)
    raise RuntimeError(f"port {port} still busy after 15s")


def clip(pg):
    """Read the page clipboard; permission is granted per context."""
    pg.wait_for_timeout(250)
    return pg.evaluate("navigator.clipboard.readText()")


def copy_one(pg, locator, source, label):
    locator.hover() if locator.count() else None
    if not locator.count():
        check(f"{label}: copy control exists", False)
        return
    locator.click()
    got = clip(pg)
    check(f"{label}: clipboard byte-identical to the source string",
          got == source, f"got={got[:60]!r} want={source[:60]!r}")


def main():
    _free(PORT)
    _free(FAKE_PORT)
    db_path = f"/tmp/tb_copy_rows_{os.getpid()}.db"
    run_root = f"/tmp/tb_copy_rows_sb_{os.getpid()}"
    os.makedirs(run_root, exist_ok=True)
    # Every scripted reply is the same text: the fake hands steps out
    # in global call order, and engine-internal calls (summariser, any
    # probe) consume the sequence too. Identical steps keep the visible
    # turn deterministic no matter which call it lands on.
    step = {"role": "assistant", "content": ASSIST_MD}
    steps = [step, step, step]
    env = dict(os.environ, FAKE_STEPS=json.dumps(steps),
               FAKE_STREAM_CHUNK="3", FAKE_STREAM_DELAY_S="0.05")
    fake = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", str(FAKE_PORT), "--log-level", "warning"],
        cwd=ROOT, env=env)
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=dict(env,
                           TROUBADOUR_DB_PATH=db_path,
                           TROUBADOUR_SANDBOX_ROOT=run_root,
                           TROUBADOUR_SANDBOX_MODE="elastic",
                           TROUBADOUR_CRON_ENABLED="false",
                           TROUBADOUR_NIGHTLY_ENABLED="false"))
    pr = None
    try:
        wait_up(BASE)
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"c{int(time.time())}@x.io",
                         "password": "pass-123"}, timeout=10)
        assert r.status_code == 201, r.text
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-a", "model": "fake", "policy": "standard"},
            timeout=10)
        cookie = s.cookies.get("tb_session")
        chat = s.post(f"{BASE}/api/chats", json={"title": "Copy70"},
                      timeout=10).json()["id"]

        # Deterministic rows: seeded through the Store into the running
        # server's DB (same WAL file), so they ride the app's real
        # boot-load render path.
        st = Store(db_path)
        st.events_append(chat, "system", {"text": SYS_TEXT})
        st.events_append(chat, "error", {"text": ERR_TEXT})
        st.events_append(chat, "thinking",
                         {"text": THINK, "ms": 2000, "words": 5})
        st.events_append(chat, "tool_call", {"name": "shell.run",
                                             "args": ARGS})
        st.events_append(chat, "tool_result", {"name": "shell.run",
                                               "ok": True,
                                               "output": OUTPUT})
        st._conn.close()

        pr = sync_playwright().start()
        b = pr.chromium.launch()
        ctx = b.new_context(bypass_csp=True, viewport={"width": 1280, "height": 800})
        ctx.grant_permissions(["clipboard-read", "clipboard-write"],
                              origin=BASE)
        pg = ctx.new_page()
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                    cookie)
        pg.goto(BASE, wait_until="networkidle")
        pg.locator(".thread__title:has-text('Copy70')").first.click()
        # gh #73 collapses the seeded thinking+tool_call+tool_result run
        # into a closed .actgroup details. The per-row copy contract this
        # suite owns belongs to EXPANDED rows (the collapsed group carries
        # its own group-copy button, pinned by test_activity_groups), so
        # open groups as the boot fill draws them and wait for both tool
        # rows to exist in the DOM.
        pg.wait_for_function(
            """() => { document.querySelectorAll('details.actgroup')
                   .forEach(d => d.open = true);
                 return document.querySelectorAll('.tool').length === 2; }""",
            timeout=8000)

        # -- control: every seeded row rendered ------------------------
        counts = pg.evaluate("""() => ({
            tools: document.querySelectorAll('.tool').length,
            think: document.querySelectorAll('.think').length,
            sys: document.querySelectorAll('.bubble--system').length,
            err: document.querySelectorAll('.bubble--error').length})""")
        check("control: seeded rows all rendered (2 tools, think, system,"
              " error)", counts == {"tools": 2, "think": 1, "sys": 1,
                                    "err": 1}, str(counts))

        # #461 supersedes #70's hover-to-reveal behavior. Check every
        # rendered row control with the pointer outside the transcript.
        pg.mouse.move(0, 0)
        ops = pg.locator(".chat__inner .copybtn").evaluate_all(
            "nodes => nodes.map(e => getComputedStyle(e).opacity)")
        check("#461 desktop pointer: rendered row copy controls are visible at rest",
              bool(ops) and all(op == "1" for op in ops), str(ops))
        sys_btn = pg.locator(".bubble--system .copybtn")
        tone = sys_btn.evaluate("e => getComputedStyle(e).color")
        sys_btn.hover()
        pg.wait_for_timeout(200)  # let the shared button-color transition finish
        hover_tone = sys_btn.evaluate("e => getComputedStyle(e).color")
        check("#461 copy stays understated until the pointer reaches it",
              hover_tone != tone, f"rest={tone} hover={hover_tone}")

        # -- seeded rows, clipboard byte-compare -------------------------
        copy_one(pg, pg.locator(".tool").nth(0).locator(".copybtn"),
                 ARGS_PRETTY, "tool_call")
        copy_one(pg, pg.locator(".tool").nth(1).locator(".copybtn"),
                 OUTPUT, "tool_result")
        det_open = pg.locator(".tool__more").first.evaluate("e => e.open")
        check("control: long output still shows its disclosure",
              not det_open)
        pg.locator(".tool").nth(1).locator(".tool__body").first.click()
        sel_txt = pg.evaluate("getSelection().toString()")
        check("gh #70 req 5: clicking a tool payload selects all of it",
              sel_txt.startswith("line 0 alpha bravo")
              and len(sel_txt) > 550, f"len={len(sel_txt)}")
        was = pg.locator(".think").first.evaluate("e => e.open")
        copy_one(pg, pg.locator(".think summary .copybtn"), THINK,
                 "thinking")
        now = pg.locator(".think").first.evaluate("e => e.open")
        check("copy inside the summary does not toggle the disclosure",
              was == now == False, f"was={was} now={now}")
        copy_one(pg, pg.locator(".bubble--system .copybtn"), SYS_TEXT,
                 "system")
        copy_one(pg, pg.locator(".bubble--error .copybtn"), ERR_TEXT,
                 "error")

        # -- live rows through the real send path -------------------------
        pg.fill(".composer__ta", USER_MD)
        pg.keyboard.press("Enter")
        pg.wait_for_selector(".bubble--stream", timeout=8000)
        pg.wait_for_function("!document.querySelector('.bubble--stream')",
                             timeout=30000)
        copy_one(pg, pg.locator(".bubble--user .copybtn").last, USER_MD,
                 "user_message (raw markdown)")
        copy_one(pg, pg.locator(".bubble--agent .copybtn").last, ASSIST_MD,
                 "assistant_message (raw markdown)")

        # Fenced code uses a separate copy row, never covering the text.
        pg.mouse.move(0, 0)
        code_copy = pg.locator(".codeblock__copy").last
        code = pg.locator(".codeblock").last
        cp, pre = code_copy.bounding_box(), code.bounding_box()
        check("#461 fenced copy is visible without hover and doesn't cover code",
              cp and pre and cp["y"] + cp["height"] <= pre["y"]
              and code_copy.evaluate("e => getComputedStyle(e).opacity") == "1",
              f"button={cp} code={pre}")
        copy_one(pg, code_copy, "copy this fenced code", "fenced code")

        # Control the browser clock rather than relying on a loaded CI
        # worker to sleep for exactly the confirmation display interval.
        ub = pg.locator(".bubble--user .copybtn").last
        user_label = "() => document.querySelector('.bubble--user .copybtn').textContent"
        pg.wait_for_function(f"() => ({user_label})() === 'Copy'")
        # Real clipboard bytes were already checked above. A resolved
        # write here separates label timing from platform clipboard IPC.
        pg.evaluate("() => Object.defineProperty(navigator, 'clipboard',"
                    " { value: {writeText: () => Promise.resolve()}, configurable: true })")
        pg.clock.install()
        ub.click()
        pg.wait_for_function(f"() => ({user_label})() === 'Copied'")
        pg.clock.run_for(800)
        flipped = ub.text_content() == "Copied"
        pg.clock.run_for(300)
        back = ub.text_content() == "Copy"
        check("#461 Copy shows Copied for about one second",
              flipped and back, f"after 0.8s={flipped} reset by 1.1s={back}")

        # A new success owns its own confirmation interval. The
        # preceding click's timer cannot erase the more recent result.
        pg.wait_for_function(f"() => ({user_label})() === 'Copy'")
        ub.click()
        pg.wait_for_function(f"() => ({user_label})() === 'Copied'")
        pg.clock.run_for(550)
        ub.click()
        pg.clock.run_for(550)
        recent = ub.text_content() == "Copied"
        pg.clock.run_for(550)
        check("#461 clicking again restarts the visible confirmation",
              recent and ub.text_content() == "Copy")
        pg.evaluate("() => { delete navigator.clipboard; }")

        # -- keyboard reach -------------------------------------------------
        ab = pg.locator(".bubble--agent .copybtn").last
        tag = ab.evaluate("e => e.tagName + '|' + "
                          "!!(e.getAttribute('aria-label') || '').trim()")
        check("copy control is a named <button> (gh #70 req 3)",
              tag == "BUTTON|true", f"tag={tag}")
        ab = pg.locator(".bubble--agent .copybtn").last
        ab.focus()
        pg.keyboard.press("Enter")
        pg.wait_for_function("() => document.activeElement?.textContent === 'Copied'")
        check("Enter on a focused copy button copies (keyboard reach)",
              ab.text_content() == "Copied", ab.text_content())

        # -- insecure-context fallback ------------------------------------
        pg.evaluate("() => Object.defineProperty(navigator, 'clipboard',"
                    " { value: undefined, configurable: true })")
        ub = pg.locator(".bubble--user .copybtn").last
        ub.hover()
        ub.click()
        pg.wait_for_timeout(200)
        check("with navigator.clipboard gone the button still reports"
              " Copied via the execCommand path (gh #70 req 2)",
              ub.text_content() == "Copied", ub.text_content())

        pg.mouse.move(0, 0)
        pg.screenshot(path="/tmp/tb70_desktop.png")
        pg.evaluate("() => document.documentElement.classList.add('dark')")
        pg.screenshot(path="/tmp/tb70_desktop_dark.png")
        pg.evaluate("() => document.documentElement.classList.remove('dark')")

        # -- touch widths: controls visible without hover ------------------
        # Same-page resize, the test_compaction_pixel precedent: at 375
        # the sidebar is off-canvas, but the already-open chat stays
        # rendered, which is exactly the surface the control lives on.
        pg.set_viewport_size({"width": 375, "height": 720})
        pg.wait_for_timeout(300)
        mop = pg.eval_on_selector(".bubble--user .copybtn",
                                  "e => getComputedStyle(e).opacity")
        check("gh #70: at 375 px the copy controls are visible with no"
              " hover state (tap-accessible)", mop == "1", f"op={mop}")
        pg.screenshot(path="/tmp/tb70_mobile.png")
        pg.evaluate("() => document.documentElement.classList.add('dark')")
        pg.screenshot(path="/tmp/tb70_mobile_dark.png")
        pg.evaluate("() => { document.execCommand = () => false; }")
        ub.click()
        check("#461 a failed fallback copy does not claim success",
              ub.text_content() == "Failed", ub.text_content())
        b.close()
        return 0
    finally:
        srv.kill()
        fake.kill()
        if pr:
            pr.stop()


if __name__ == "__main__":
    main()
    sys.exit(0 if results and all(results) else 1)
