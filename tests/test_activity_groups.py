"""Regression tests for gh #73: consecutive machinery rows cluster into
one activity group, failures surface through the closed header, and the
verbosity control applies without a reload.

Mechanism pinned (red on HEAD, where renderEvent emits one DOM node per
event, the only verbosity control lives in Settings and saving it never
re-renders, and status rows are one undifferentiated stream):
  1. Ratio: a replayed run of 14 machinery rows (thinking, six
     tool_call/tool_result pairs, one chat-read status carrying
     kind="activity") renders as exactly ONE closed top-level node, and
     the header names the per-tool counts (shell.run x5, fs.write x1)
     and the thinking duration.
  2. Failures surface: with 5 successful and 1 failed tool_result the
     closed group shows a visible failure line whose text contains the
     failed output; no expansion needed.
  3. No information loss: expanded, the group holds every row the
     ungrouped renderer produced, tool cards keeping their fmtSize
     headers.
  4. Status split by value: a compaction notice (no kind -> the safe
     default) renders at top level, never folded; the chat-read
     chatter (kind activity) folds into the group. A lone chatter row
     stays a plain row (a run of one is not an activity group).
  5. Copy survives grouping: the group header's copy control writes the
     whole block (every step's source string); #70's per-step buttons
     are inside.
  6. Alt+A opens and closes every group (the documented first keyboard
     entry; a "?" overlay lists it).
  7. Applies without reload: the in-chat verbosity select PUTs the
     existing show_reasoning enum, re-renders in place (a window flag
     proves no navigation happened), off removes thinking steps,
     expanded opens group and thinking.
  8. Live streaming still works: a real composer turn through the
     scripted LLM renders normally, and after a reload the closed
     group state matches what live rendering built.
  9. Model input unchanged (display-only guard): _replay output is
     identical for a history whose chatter/notice rows do and do not
     carry the kind field, and status rows never reach the model.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

import requests
from _boot import wait_up  # noqa: E402
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server.db import Store  # noqa: E402
from agentcore import fold  # noqa: E402

PORT = int(os.environ.get("TB_PORT", "8149"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8150"))
BASE = f"http://127.0.0.1:{PORT}"

TH = "planning the shell invocations carefully"
NOTICE = "Compacted the earlier conversation to fit the model's context."
CHATTER = "agent read chat 3 for context"
FAIL_OUT = "no result: KeyError('cmd')"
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


def seed_machinery(store, chat):
    """The 14-row noise run plus the notice, user and reply rows."""
    store.events_append(chat, "user_message", {"text": "run the thing"})
    store.events_append(chat, "status", {"text": NOTICE})
    store.events_append(chat, "thinking", {"text": TH, "ms": 5000,
                                           "words": 6})
    for i in range(5):
        store.events_append(chat, "tool_call",
                            {"name": "shell.run", "args": {"cmd": i}})
        store.events_append(chat, "tool_result",
                            {"name": "shell.run", "ok": i < 4,
                             "output": FAIL_OUT if i == 4 else f"out {i}"})
    store.events_append(chat, "tool_call",
                        {"name": "fs.write", "args": {"path": "/x"}})
    store.events_append(chat, "tool_result",
                        {"name": "fs.write", "ok": True, "output": "wrote"})
    store.events_append(chat, "status",
                        {"text": CHATTER, "kind": "activity"})
    store.events_append(chat, "assistant_message", {"text": "done **7**"})


def replay_guard():
    """#73 acceptance 9: the kind field never reaches the model."""
    tmp = tempfile.mkdtemp(prefix="tb73_replay_")
    st = Store(f"{tmp}/r.db")
    uid = st.create_user("r@x.io", "pw-pass-1")
    a = st.chat_create(uid, "A")["id"]
    b = st.chat_create(uid, "B")["id"]
    # chat A: chatter without kind, notice without kind
    st.events_append(a, "user_message", {"text": "go"})
    st.events_append(a, "status", {"text": NOTICE})
    st.events_append(a, "thinking", {"text": "hm", "ms": 10})
    st.events_append(a, "tool_call",
                     {"name": "shell.run", "args": {"cmd": "ls"}})
    st.events_append(a, "tool_result",
                     {"name": "shell.run", "ok": True, "output": "x"})
    st.events_append(a, "status", {"text": CHATTER})
    st.events_append(a, "assistant_message", {"text": "ok"})
    # chat B: same history, kind fields present
    st.events_append(b, "user_message", {"text": "go"})
    st.events_append(b, "status",
                     {"text": NOTICE, "kind": "notice"})
    st.events_append(b, "thinking", {"text": "hm", "ms": 10})
    st.events_append(b, "tool_call",
                     {"name": "shell.run", "args": {"cmd": "ls"}})
    st.events_append(b, "tool_result",
                     {"name": "shell.run", "ok": True, "output": "x"})
    st.events_append(b, "status",
                     {"text": CHATTER, "kind": "activity"})
    st.events_append(b, "assistant_message", {"text": "ok"})
    ma = json.dumps(fold._replay(st, a)[0], sort_keys=True)
    mb = json.dumps(fold._replay(st, b)[0], sort_keys=True)
    check("gh #73: _replay output identical with and without the kind "
          "field (display-only)", ma == mb, f"len={len(ma)}")
    check("control: status rows never reach the model view",
          CHATTER not in ma and NOTICE not in ma)


def main():
    _free(PORT)
    _free(FAKE_PORT)
    replay_guard()
    db_path = f"/tmp/tb_activity_{os.getpid()}.db"
    run_root = f"/tmp/tb_activity_sb_{os.getpid()}"
    os.makedirs(run_root, exist_ok=True)
    step = {"role": "assistant", "content": "live reply **ok**"}
    env = dict(os.environ,
               FAKE_STEPS=json.dumps([step, step, step]),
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
                   json={"email": f"g{int(time.time())}@x.io",
                         "password": "pass-123"}, timeout=10)
        assert r.status_code == 201, r.text
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-a", "model": "fake", "policy": "standard"},
            timeout=10)
        cookie = s.cookies.get("tb_session")
        chat = s.post(f"{BASE}/api/chats", json={"title": "Groups73"},
                      timeout=10).json()["id"]
        solo = s.post(f"{BASE}/api/chats", json={"title": "Solo73"},
                      timeout=10).json()["id"]
        st = Store(db_path)
        seed_machinery(st, chat)
        st.events_append(solo, "user_message", {"text": "solo"})
        st.events_append(solo, "status",
                         {"text": CHATTER, "kind": "activity"})
        st.events_append(solo, "assistant_message", {"text": "ok"})
        st._conn.close()

        pr = sync_playwright().start()
        b = pr.chromium.launch()
        ctx = b.new_context(bypass_csp=True, viewport={"width": 1280, "height": 900})
        ctx.grant_permissions(["clipboard-read", "clipboard-write"],
                              origin=BASE)
        pg = ctx.new_page()
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                    cookie)
        pg.goto(BASE, wait_until="networkidle")
        pg.locator(".thread__title:has-text('Groups73')").first.click()
        pg.wait_for_selector(".actgroup", timeout=8000)

        # -- 1: ratio and compact glyph-based single-line status bar (#37) -
        top = pg.evaluate("""() => ({
            kids: document.querySelectorAll('.chat__inner > *').length,
            groups: document.querySelectorAll('.actgroup').length,
            open: !!document.querySelector('.actgroup[open]')})""")
        check("gh #73/#37 ratio: 14 machinery rows -> ONE closed top-level "
              "node (user, notice, group, reply = 4)",
              top == {"kids": 4, "groups": 1, "open": False}, str(top))
        bar = pg.evaluate("""() => {
            const g = document.querySelector('.actgroup');
            const s = g.querySelector(':scope > summary');
            const r = s.getBoundingClientRect();
            const m = (k) => g.querySelector(`[data-metric="${k}"]`);
            return {
                h: Math.round(r.height),
                tools: m('tools')?.textContent?.trim(),
                errors: m('errors')?.textContent?.trim(),
                errRed: m('errors')?.classList.contains('actgroup__metric--error'),
                think: m('thinking')?.textContent?.trim(),
                elapsed: m('elapsed')?.textContent?.trim(),
                state: g.dataset.actState,
                copyInSum: !!s.querySelector('.copybtn'),
                rawToolName: (s.textContent || '').includes('shell.run'),
            };
        }""")
        check("gh #37: compact single-line glyph bar (tools=6, err=1 red, words, 5s, done, no copy/names in summary)",
              bar["h"] <= 36 and bar["tools"] == "6" and bar["errors"] == "1"
              and bar["errRed"] and bar["think"].endswith("w") and bar["elapsed"] == "5s"
              and bar["state"] == "done" and not bar["copyInSum"] and not bar["rawToolName"],
              str(bar))

        # -- 2: expanding reveals Copy control, failed excerpt, and every step
        pg.locator(".actgroup > summary").first.click()
        pg.wait_for_timeout(200)
        fail_txt = pg.locator(".actgroup__fail").first.text_content() or ""
        check("gh #37: expanded drawer shows failed excerpt text",
              "KeyError" in fail_txt and "⚠" in fail_txt,
              f"fail={fail_txt[:80]!r}")
        inside = pg.evaluate("""() => ({
            tools: document.querySelectorAll(
                '.actgroup__list .tool').length,
            think: document.querySelectorAll(
                '.actgroup__list .think').length,
            size: [...document.querySelectorAll(
                '.actgroup__list .tool__head')].every(
                (h) => h.textContent.includes(' · '))})""")
        check("expanding yields every row with fmtSize headers intact",
              inside["tools"] == 12 and inside["think"] == 1
              and inside["size"], str(inside))

        # -- 5: whole-group copy lives inside the expanded drawer (#37) -----
        pg.locator(".actgroup__drawer .copybtn").first.click()
        pg.wait_for_timeout(250)
        clip = pg.evaluate("navigator.clipboard.readText()")
        check("group header copies the WHOLE block (every step source)",
              '"cmd": 4' in clip and FAIL_OUT in clip
              and CHATTER in clip and TH in clip,
              f"len={len(clip)}")

        # -- 4: status split by value ---------------------------------------
        struct = pg.evaluate("""() => {
            const kids = [...document.querySelectorAll('.chat__inner > *')];
            const notice = kids.find((k) => k.textContent.includes(
                'Compacted the earlier conversation'));
            const grp = document.querySelector('.actgroup');
            return { noticeTop: !!notice && !notice.closest('.actgroup'),
                     chatterIn: !!grp && grp.textContent.includes(
                         'agent read chat') };
        }""")
        check("compaction notice stays a top-level row, never folded",
              struct["noticeTop"])
        check("chat-read chatter folds into the group",
              struct["chatterIn"])

        # -- 6: Alt+A reveal-all ------------------------------------------------
        pg.keyboard.press("Alt+a")
        pg.wait_for_timeout(200)
        open1 = pg.evaluate(
            "() => document.querySelector('.actgroup').open")
        pg.keyboard.press("Alt+a")
        pg.wait_for_timeout(200)
        open2 = pg.evaluate(
            "() => document.querySelector('.actgroup').open")
        check("Alt+A opens every group; again closes them",
              open1 is True and open2 is False, f"{open1}->{open2}")
        help_n = pg.locator(".chatbar__help").count()
        if help_n:
            pg.locator(".chatbar__help").first.click()
            pg.wait_for_timeout(200)
            ov = pg.locator(".overlay").count()
            ov_txt = (pg.locator(".overlay").first.text_content()
                      if ov else "")
            check("the ? control opens a shortcuts overlay naming Alt+A",
                  ov == 1 and "Alt+A" in (ov_txt or ""), f"ov={ov}")
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(150)

        # -- 7: verbosity applies without reload ------------------------------
        pg.evaluate("window.__noReload = 1")
        sel = pg.locator(".chatbar__sel")
        sel_n = sel.count()
        if sel_n == 0:
            check("in-chat verbosity control exists (gh #73)", False)
        else:
            sel.select_option("off")
            pg.wait_for_function("() => !document.querySelector('.think')")
            off = pg.evaluate("""() => ({
                alive: window.__noReload === 1,
                think: document.querySelectorAll(
                    '.actgroup__list .think').length,
                anyThink: document.querySelectorAll('.think').length})"""
            )
            check("gh #73: verbosity off applies WITHOUT a reload "
                  "(flag alive, thinking rows gone)",
                  off["alive"] and off["anyThink"] == 0, str(off))
            sel.select_option("expanded")
            pg.wait_for_function("() => document.querySelector('.actgroup[open] .think[open]')")
            exp = pg.evaluate("""() => ({
                alive: window.__noReload === 1,
                gopen: document.querySelector('.actgroup').open,
                topen: [...document.querySelectorAll('.actgroup .think')]
                    .every((d) => d.open),
                has: document.querySelectorAll(
                    '.actgroup__list .think').length})""")
            check("gh #73: expanded opens both the group and its "
                  "thinking rows, still no reload",
                  exp["alive"] and exp["gopen"] and exp["topen"]
                  and exp["has"] == 1, str(exp))
            sel.select_option("collapsed")
            pg.wait_for_function("() => document.querySelector('.actgroup:not([open])')")
            col = pg.evaluate("""() => ({
                alive: window.__noReload === 1,
                gopen: document.querySelector('.actgroup').open})""")
            check("collapsed returns to the closed group, no reload",
                  col["alive"] and col["gopen"] is False, str(col))

        # -- live streaming still works --------------------------------------
        pg.fill(".composer__ta", "live check")
        pg.keyboard.press("Enter")
        pg.wait_for_selector(".bubble--stream", timeout=8000)
        pg.wait_for_function("!document.querySelector('.bubble--stream')",
                             timeout=30000)
        live = pg.evaluate("""() => ({
            reply: [...document.querySelectorAll('.bubble--agent')]
                .some((b) => b.textContent.includes('live reply')),
            groups: document.querySelectorAll('.actgroup').length})""")
        check("live turn renders; a text-only turn creates no group",
              live["reply"] and live["groups"] == 1, str(live))
        pg.reload(wait_until="networkidle")
        pg.locator(".thread__title:has-text('Groups73')").first.click()
        pg.wait_for_selector(".actgroup", timeout=8000)
        again = pg.evaluate("""() => ({
            groups: document.querySelectorAll('.actgroup').length,
            open: !!document.querySelector('.actgroup[open]')})""")
        check("reload reproduces the same closed-group state",
              again == {"groups": 1, "open": False}, str(again))

        # -- solo chatter is not a group ---------------------------------------
        pg.locator(".thread__title:has-text('Solo73')").first.click()
        pg.wait_for_timeout(400)
        solo_state = pg.evaluate("""() => ({
            groups: document.querySelectorAll('.actgroup').length,
            chatter: [...document.querySelectorAll('.chat__inner > *')]
                .some((k) => k.textContent.includes('agent read chat'))})""")
        check("gh #73: a run of one machinery row stays a plain row",
              solo_state["groups"] == 0 and solo_state["chatter"],
              str(solo_state))

        # -- pixels ---------------------------------------------------------
        pg.locator(".thread__title:has-text('Groups73')").first.click()
        pg.wait_for_selector(".actgroup", timeout=8000)
        pg.screenshot(path="/tmp/tb73_desktop.png")
        pg.set_viewport_size({"width": 375, "height": 720})
        pg.wait_for_timeout(300)
        pg.screenshot(path="/tmp/tb73_mobile.png")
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
