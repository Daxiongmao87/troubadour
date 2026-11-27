"""Regression tests for gh #24: messages sent during a running turn
are queued and drained in order, instead of bounced with an error.

Mechanism pinned (red on HEAD where submit bounces with
"already running in this chat"):
  1. mid-turn send emits a transient queued frame, never an error, and
     the text is not stored as user_message until it actually runs.
  2. when the turn ends the queued message starts the next turn (FIFO),
     stored exactly once, and its reply completes.
  3. force: POST /queue/{qid}/force stops the running turn promptly and
     runs the forced message first.
  4. cancel: DELETE /queue/{qid} drops the message; the engine stays
     healthy; the GET /queue snapshot shows the pending item beforehand.
  5. UI: a pending row with Send-now / cancel controls renders for the
     queued message; cancel removes it and the message never runs;
     reload shows no stale rows.
Controls: queued/unqueued frames are never stored; user_message rows
exist exactly once each; every chat returns to not-busy.
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time

import requests
from _boot import wait_up  # noqa: E402
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("TB_PORT", "8128"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8104"))
BASE = f"http://127.0.0.1:{PORT}"

LONG1 = ("alpha bravo charlie delta echo foxtrot golf hotel india "
         "juliet kilo lima ")                       # 60 chars -> 20 chunks
LONG2 = ("charlie delta echo foxtrot golf hotel india juliet kilo lima "
         "mike november ")                          # 74 chars
LONG3 = ("echo foxtrot golf hotel india juliet kilo lima mike november "
         "oscar papa ")                             # 71 chars
LONG4 = ("uniform victor whiskey xray yankee zulu alpha bravo charlie "
         "delta echo ")                             # 70 chars
STEPS = [
    {"role": "assistant", "content": LONG1},        # "one"
    {"role": "assistant", "content": "beta answer"},   # drained "two"
    {"role": "assistant", "content": LONG2},        # "three"
    {"role": "assistant", "content": "delta answer"},  # forced "four"
    {"role": "assistant", "content": LONG3},        # "five"
    {"role": "assistant", "content": "seven ok"},   # "seven"
    {"role": "assistant", "content": LONG4},        # "ui one"
]

results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" [{extra}]" if extra else ""))


def _free(port):
    # Back-to-back runs race the previous server's teardown; wait it
    # out before failing loudly.
    for _ in range(15):
        try:
            with socket.socket() as s:
                # uvicorn binds with SO_REUSEADDR (config.py:534, 0.41.0);
                # the probe must agree or TIME_WAIT fakes a busy port.
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", port))
            return
        except OSError:
            time.sleep(1)
    raise RuntimeError(f"port {port} still busy after 15s")


def main():
    _free(PORT)
    _free(FAKE_PORT)
    run_root = f"/tmp/tb_queue_sb_{os.getpid()}"
    os.makedirs(run_root, exist_ok=True)
    env = dict(os.environ, FAKE_STEPS=json.dumps(STEPS),
               FAKE_STREAM_CHUNK="3", FAKE_STREAM_DELAY_S="0.1")
    fake = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", str(FAKE_PORT), "--log-level", "warning"],
        cwd=ROOT, env=env)
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=dict(env,
                           TROUBADOUR_DB_PATH=f"/tmp/tb_queue_{os.getpid()}.db",
                           TROUBADOUR_SANDBOX_ROOT=run_root,
                           # TB_DB_PATH was read by nothing; these boots
                           # ran on the shared ./data/troubadour.db and
                           # gh #39's warm-start touched live users.
                           # Elastic per the vault_pixel precedent.
                           TROUBADOUR_SANDBOX_MODE="elastic",
                           TROUBADOUR_CRON_ENABLED="false",
                           TROUBADOUR_NIGHTLY_ENABLED="false"))
    try:
        wait_up(BASE)
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"q{int(time.time())}@x.io",
                         "password": "pass-123"}, timeout=10)
        assert r.status_code == 201, r.text
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-q", "model": "fake", "policy": "standard"},
            timeout=10)
        cookie = s.cookies.get("tb_session")

        import websockets.sync.client as wsc

        def connect(cid):
            return wsc.connect(
                f"ws://127.0.0.1:{PORT}/ws/chat/{cid}",
                additional_headers={"Cookie": f"tb_session={cookie}"},
                open_timeout=10)

        def until(ws, pred, send=None, timeout=15.0, stop_pred=None):
            """Collect frames until pred(frame) is truthy; returns list."""
            if send:
                ws.send(json.dumps(send))
            frames, deadline = [], time.time() + timeout
            while time.time() < deadline:
                try:
                    ev = json.loads(ws.recv(
                        timeout=max(0.05, deadline - time.time())))
                except TimeoutError:
                    break
                frames.append(ev)
                if pred(ev):
                    break
                if stop_pred and stop_pred(ev):
                    break
            return frames

        def kind_text(ev):
            return (ev.get("type"), (ev.get("payload") or {}).get("text"))

        # -- 1+2: queue during a running turn drains in order ----------
        cid = s.post(f"{BASE}/api/chats", json={"title": "Q1"},
                     timeout=10).json()["id"]
        ws1 = connect(cid)
        until(ws1, lambda e: e["type"] == "assistant_delta",
              {"type": "user_message", "text": "one"})
        frames_two = until(ws1, lambda e: e["type"] == "queued",
                           {"type": "user_message", "text": "two"})
        qid2 = next((e["payload"]["qid"] for e in frames_two
                     if e["type"] == "queued"), None)
        err_bounce = any(e["type"] == "error" and "already running" in
                         json.dumps(e) for e in frames_two)
        check("mid-turn send queues instead of bouncing (gh #24)",
              qid2 is not None and not err_bounce,
              f"qid={qid2} bounce={err_bounce}")
        to_final = until(ws1, lambda e: e["type"] == "assistant_message")
        drained = until(
            ws1, lambda e: kind_text(e) == ("assistant_message",
                                            "beta answer"))
        types2 = [kind_text(e) for e in to_final + drained]
        try:
            i_final1 = types2.index(("assistant_message", LONG1))
        except ValueError:
            i_final1 = -1
        i_um2 = next((i for i, (t, x) in enumerate(types2)
                      if t == "user_message" and x == "two"), -1)
        i_final2 = next((i for i, k in enumerate(types2)
                         if k == ("assistant_message", "beta answer")),
                        -1)
        check("queued message starts the next turn after the final",
              0 <= i_final1 < i_um2 < i_final2,
              f"f1={i_final1} um={i_um2} f2={i_final2}")
        ws1.close()

        # -- 3: force-send-through stops the turn and runs it first ----
        cid2 = s.post(f"{BASE}/api/chats", json={"title": "Q2"},
                      timeout=10).json()["id"]
        ws2 = connect(cid2)
        until(ws2, lambda e: e["type"] == "assistant_delta",
              {"type": "user_message", "text": "three"})
        fq = until(ws2, lambda e: e["type"] == "queued",
                   {"type": "user_message", "text": "four"})
        qid4 = next((e["payload"]["qid"] for e in fq if e["type"] == "queued"),
                    None)
        t_force = time.time()
        r_force = s.post(f"{BASE}/api/chats/{cid2}/queue/{qid4}/force",
                         timeout=10)
        stopped = None
        frames4, deadline = [], time.time() + 12
        while time.time() < deadline and stopped is None:
            try:
                ev = json.loads(ws2.recv(
                    timeout=max(0.05, deadline - time.time())))
            except TimeoutError:
                break
            frames4.append(ev)
            if ev["type"] == "assistant_message":
                if stopped is None:
                    stopped = ev
        final4 = until(ws2, lambda e: kind_text(e) == (
            "assistant_message", "delta answer"))
        seq4 = [kind_text(e) for e in frames4 + final4]
        i_stop = next((i for i, (t, x) in enumerate(seq4)
                       if t == "assistant_message" and x == "Stopped."), -1)
        i_um4 = next((i for i, (t, x) in enumerate(seq4)
                      if t == "user_message" and x == "four"), -1)
        i_fd = seq4.index(("assistant_message", "delta answer"))
        check("force-send-through: turn stops promptly, forced msg first",
              r_force.status_code == 200 and 0 <= i_stop < i_um4 < i_fd
              and stopped is not None
              and time.time() - t_force < 6.0,
              f"rc={r_force.status_code} stop={i_stop} um={i_um4}")
        ws2.close()

        # -- 4: cancel drops the queued message; engine stays healthy --
        cid3 = s.post(f"{BASE}/api/chats", json={"title": "Q3"},
                      timeout=10).json()["id"]
        ws3 = connect(cid3)
        until(ws3, lambda e: e["type"] == "assistant_delta",
              {"type": "user_message", "text": "five"})
        fq6 = until(ws3, lambda e: e["type"] == "queued",
                    {"type": "user_message", "text": "six"})
        qid6 = next((e["payload"]["qid"] for e in fq6 if e["type"] == "queued"),
                    None)
        snap = s.get(f"{BASE}/api/chats/{cid3}/queued", timeout=10).json()
        snap_ok = any(i.get("text") == "six"
                      for i in (snap if isinstance(snap, list)
                                else snap.get("queued", [])))
        r_del = s.delete(f"{BASE}/api/chats/{cid3}/queue/{qid6}", timeout=10)
        unq = until(ws3, lambda e: e["type"] == "unqueued")
        check("cancel removes the pending item (snapshot + unqueued frame)",
              snap_ok and r_del.status_code == 200
              and any(e["type"] == "unqueued" for e in unq),
              f"snap={snap_ok} rc={r_del.status_code}")
        until(ws3, lambda e: e["type"] == "assistant_message")
        after = until(ws3, lambda e: False, timeout=1.5)
        six_leaked = any(kind_text(e) == ("user_message", "six")
                         for e in after)
        seven = until(ws3, lambda e: kind_text(e) == (
            "assistant_message", "seven ok"),
            {"type": "user_message", "text": "seven"})
        seven_ok = any(kind_text(e) == ("assistant_message", "seven ok")
                       for e in seven)
        check("cancelled message never runs; engine stays healthy",
              not six_leaked and seven_ok,
              f"six_leaked={six_leaked} seven_ok={seven_ok}")
        ws3.close()

        # -- controls: nothing transient stored; rows stored once ------
        def evs_of(cid_):
            e = s.get(f"{BASE}/api/chats/{cid_}/events", timeout=10).json()
            return e if isinstance(e, list) else e.get("events", [])

        all_evs = evs_of(cid) + evs_of(cid2) + evs_of(cid3)
        n_trans = sum(1 for e in all_evs
                      if e.get("type") in ("queued", "unqueued",
                                           "assistant_delta"))
        texts = [json.dumps(e) for e in all_evs
                 if e.get("type") == "user_message"]
        one_ok = sum("one" in t for t in texts) == 1
        two_ok = sum('"two"' in t for t in texts) == 1
        six_ok = sum('"six"' in t for t in texts) == 0
        busy = [c.get("busy") for c in s.get(f"{BASE}/api/chats",
                                             timeout=10).json()]
        check("control: no transient rows stored; user rows stored once",
              n_trans == 0 and one_ok and two_ok and six_ok,
              f"trans={n_trans} one={one_ok} two={two_ok} six={six_ok}")
        check("control: every chat returns to not-busy",
              not any(busy), f"busy={busy}")

        # -- 5: UI pending row with working cancel ---------------------
        cidu = s.post(f"{BASE}/api/chats", json={"title": "UQ"},
                      timeout=10).json()["id"]
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_context(bypass_csp=True, viewport={"width": 1280, "height": 800}).new_page()
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        cookie)
            pg.goto(BASE, wait_until="networkidle")
            pg.locator(f".thread__title:has-text('UQ')").first.click()
            time.sleep(0.8)
            pg.fill(".composer__ta", "ui one")
            pg.keyboard.press("Enter")
            pg.wait_for_function(
                "document.querySelector('.bubble--stream, .bubble--agent')",
                timeout=8000)
            pg.fill(".composer__ta", "ui two")
            pg.keyboard.press("Enter")
            row_ok = False
            try:
                pg.wait_for_selector(".queued-row", timeout=5000)
                row_ok = "ui two" in (pg.locator(".queued-row").first
                                      .text_content() or "")
            except Exception:
                pass
            check("UI shows a pending row for the queued message",
                  row_ok, f"row={row_ok}")
            if row_ok:
                pg.locator(".queued-row button", has_text="✕").first.click()
                pg.wait_for_function(
                    "!document.querySelector('.queued-row')", timeout=5000)
            for _ in range(60):
                time.sleep(0.25)
                if pg.locator(".bubble--stream").count() == 0:
                    break
            time.sleep(0.5)
            agent_n = pg.locator(".bubble--agent").count()
            pg.reload(wait_until="networkidle")
            time.sleep(1.0)
            reload_rows = pg.locator(".queued-row").count()
            check("UI cancel drops the row; message never runs; reload clean",
                  agent_n == 1 and reload_rows == 0,
                  f"agents={agent_n} rows={reload_rows}")
            # gh #24 pixels pass found it: the hover-revealed ✎ sat in the
            # row's center strip, so a plain open-chat click opened the
            # rename modal. Click the row center; no overlay may appear.
            pg.locator(".thread").first.click()
            time.sleep(0.5)
            overlay_n = pg.locator(".overlay").count()
            if overlay_n:
                pg.keyboard.press("Escape")
            check("control: clicking a thread row opens the chat, not a"
                  " modal", overlay_n == 0, f"overlay={overlay_n}")
            b.close()
        return 0
    finally:
        for pr in (fake, srv):
            pr.terminate()
            try:
                pr.wait(5)
            except Exception:
                pr.kill()


if __name__ == "__main__":
    main()
    sys.exit(0 if results and all(results) else 1)
