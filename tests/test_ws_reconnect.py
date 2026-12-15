"""The chat socket backs off, obeys its close code and resumes
(reliability audit W-3).

Mechanism pinned in web/app.js connectWs/scheduleReconnect:

  A  a dropped socket retried every 2 s for ever (the live journal held
     ~2,900 rejected upgrades in two hours from one dead tab). The wait
     now follows 1, 2, 4, 8, 15, 30 s (+-20 %), so two minutes of
     outage cost about nine attempts, not sixty.
  B  close code 4401 means "your session is gone": the tab shows the
     sign-in card and stops dialling.
  C  close code 4404 means "that chat does not exist": the tab says so
     once and lands on the anchor chat instead of knocking again.
  D  a reconnect asks only for what it missed (``?after=<newest seq>``)
     rather than replaying the whole transcript every time.

Time is Playwright's fake clock, so a two-minute outage runs instantly;
the failing/refusing sockets are an init-script stand-in for the
browser's WebSocket (the server's own close codes are pinned in
tests/test_ws_contract.py). Part D uses the real socket.

Script-style like the other tests/: PASS/FAIL per check, non-zero exit
on any FAIL. Private server on $TB_PORT with a temp DB; no sandbox.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="tbwsr-", dir=os.environ.get("TMPDIR")))
os.environ["TROUBADOUR_SANDBOX_ROOT"] = str(TMP / "sandboxes")

from server.db import Store  # noqa: E402

PORT = int(os.environ.get("TB_PORT", "8975"))
BASE = f"http://127.0.0.1:{PORT}"
RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


store = Store(str(TMP / "d.db"))
uid = store.create_user("wsr@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://127.0.0.1:1/v1",
                         "model": "m", "context_window": 16384})
anchor = store.assistant_chat(uid)
for i in range(7):
    store.events_append(anchor, "assistant_message", {"text": f"row {i}"})
side = store.chat_create(uid, "Elsewhere", "side")["id"]
# a side chat needs a human turn, or the boot migration files it as an
# agent transcript and hides it behind the toggle
store.events_append(side, "user_message", {"text": "side question"})
store.events_append(side, "assistant_message", {"text": "side row"})
cookie = store.new_session(uid)

stub = TMP / "bin"
stub.mkdir()
(stub / "docker").write_text("#!/usr/bin/env bash\nexit 0\n")
(stub / "docker").chmod(0o755)
env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}",
           TROUBADOUR_PORT=str(PORT), TROUBADOUR_DB_PATH=str(TMP / "d.db"),
           TROUBADOUR_CRON_ENABLED="false",
           TROUBADOUR_NIGHTLY_ENABLED="false",
           TROUBADOUR_HEARTBEAT_ENABLED="false",
           TROUBADOUR_SANDBOX_MODE="elastic")
proc = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                        cwd=str(ROOT), stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
for _ in range(80):
    time.sleep(0.25)
    try:
        if requests.get(f"{BASE}/", timeout=1).status_code == 200:
            break
    except requests.RequestException:
        pass
else:
    proc.terminate()
    raise SystemExit("private server did not boot")

#: Replaces window.WebSocket. mode "real" passes through; "fail" returns
#: a socket that closes at once with window.__ws.code; "chat" fails with
#: 4404 only for the chat id in window.__ws.dead and is real otherwise.
FAKE = """
(() => {
  const Real = window.WebSocket;
  window.__ws = { attempts: [], mode: 'real', code: 1006, dead: null };
  window.WebSocket = function (url, protocols) {
    const id = Number((url.match(/\\/ws\\/chat\\/(\\d+)/) || [])[1]);
    window.__ws.attempts.push({ url, id, t: Date.now() });
    const w = window.__ws;
    const refuse = w.mode === 'fail' || (w.mode === 'chat' && id === w.dead);
    if (!refuse) return new Real(url, protocols);
    const fake = { readyState: 0, close() {}, send() {},
                   onopen: null, onclose: null, onmessage: null };
    setTimeout(() => {
      fake.readyState = 3;
      if (fake.onclose) fake.onclose({ code: w.mode === 'chat' ? 4404
                                            : w.code });
    }, 0);
    return fake;
  };
  window.WebSocket.prototype = Real.prototype;
})();
"""


def attempts(pg):
    return pg.evaluate("window.__ws.attempts")


try:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        b = pw.chromium.launch()

        def page(mode, code=1006):
            ctx = b.new_context(bypass_csp=True, viewport={"width": 1280, "height": 800})
            ctx.add_cookies([{"name": "tb_session", "value": cookie,
                              "url": BASE}])
            pg = ctx.new_page()
            pg.clock.install()
            pg.add_init_script(FAKE + f"window.__ws.mode={mode!r};"
                               f"window.__ws.code={code};")
            pg.goto(BASE, wait_until="domcontentloaded")
            return ctx, pg

        # ---- A: backoff ------------------------------------------------
        ctx, pg = page("fail")
        pg.wait_for_selector(".sidebar", timeout=8000)
        pg.clock.run_for(120_000)
        at = attempts(pg)
        gaps = [at[i + 1]["t"] - at[i]["t"] for i in range(len(at) - 1)]
        check("A two minutes of outage costs at most 12 attempts",
              len(at) <= 12, f"{len(at)} attempts")
        check("A it did retry (the ladder is not 'give up')",
              len(at) >= 6, f"{len(at)} attempts")
        check("A gaps grow: each is at least 0.75x the one before while "
              "below the ceiling",
              all(gaps[i + 1] >= 0.75 * gaps[i] or gaps[i] >= 24000
                  for i in range(len(gaps) - 1)), str([round(g) for g in
                                                       gaps]))
        # The first rung is 1 s; the next is 2 s. A loaded host adds latency
        # to the measured gap, so the window stops short of the next rung
        # instead of at 1.2 s (1218 ms was measured at load 40).
        check("A the first retry waits about a second (0.8-1.5 s)",
              800 <= gaps[0] <= 1500, str(round(gaps[0])))
        check("A the wait reaches the ~30 s ceiling",
              max(gaps) >= 24000, str(round(max(gaps))))
        banner = pg.text_content("#conn-banner") or ""
        check("A the banner says it is retrying and when",
              "reconnecting" in banner, banner)
        ctx.close()

        # ---- B: 4401 -> sign-in ---------------------------------------
        ctx, pg = page("fail", 4401)
        pg.wait_for_selector(".auth", timeout=8000)
        n0 = len(attempts(pg))
        pg.clock.run_for(60_000)
        check("B a signed-out close shows the sign-in card",
              pg.locator(".auth__card").count() == 1)
        check("B ...and stops dialling", len(attempts(pg)) == n0 == 1,
              f"{n0} -> {len(attempts(pg))}")
        ctx.close()

        # ---- C: 4404 -> anchor ----------------------------------------
        ctx, pg = page("chat")
        pg.wait_for_selector(".sidebar", timeout=8000)
        pg.evaluate(f"window.__ws.dead = {side}")
        pg.click(".thread__title:text-is('Elsewhere')")
        pg.clock.run_for(3000)
        pg.wait_for_timeout(600)
        pg.clock.run_for(3000)
        active = (pg.text_content(".thread.is-active .thread__title")
                  or "")
        tries = [a for a in attempts(pg) if a["id"] == side]
        check("C a missing chat is tried once, not for ever",
              len(tries) == 1, f"{len(tries)} attempts")
        check("C the tab lands on the anchor chat", active == "Main Chat",
              active)
        toasts = pg.locator(".toast").all_text_contents()
        check("C one toast says the chat is gone",
              any("no longer exists" in t for t in toasts), str(toasts))
        ctx.close()

        # ---- D: resume from the newest seq ----------------------------
        ctx, pg = page("real")
        pg.wait_for_selector(".bubble", timeout=8000)
        first = attempts(pg)[0]["url"]
        pg.wait_for_function("state.ws?.readyState === 1 && maxSeq(state.chatId) >= 7")
        newest = max(e["seq"] for e in pg.evaluate("state.events")
                     if e["chat_id"] == anchor)
        pg.evaluate("state.ws.close()")
        # A real close crosses the network. Advancing virtual time before
        # onclose schedules its timer can skip the entire retry interval.
        pg.wait_for_function("state.wsTries > 0 || window.__ws.attempts.length >= 2")
        pg.clock.run_for(1500)
        at = attempts(pg)
        check("D the first connect replays from the start",
              first.endswith("?after=0"), first)
        check("D a reconnect happened", len(at) >= 2, str(len(at)))
        check("D the reconnect asks only for what it missed",
              len(at) >= 2 and at[1]["url"].endswith(f"?after={newest}")
              and newest >= 7, f"{at[1]['url'] if len(at) > 1 else None}"
                               f" newest={newest}")
        ctx.close()
        b.close()
finally:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
