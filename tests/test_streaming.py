"""gh #23 regression: replies stream live, finalize once, stop mid-stream.

Mechanism pinned (agentcore/loop.py on_delta wiring, engine's transient
assistant_delta routing, web/app.js live stream bubble):
 1. WS delivers >=2 assistant_delta frames before the final
    assistant_message (HEAD: zero; the reply is one buffered event).
 2. Delta texts concatenate to exactly the final message text.
 3. assistant_delta is transient: zero rows in the stored event log.
 4. Stop during a stream finalizes within 1.5 s as "Stopped." — not
    after the whole SSE body drains (HEAD: stop only checked at loop top).
 5. UI paints one provisional .bubble--stream bubble mid-turn; the final
    renders exactly once; a reload shows exactly one bubble.

Negative controls (pass pre- and post-fix): the final text equals the
scripted reply; a stop leaves the engine sane (next turn completes);
every user_message is stored exactly once.
"""
import json
import os
import signal
import socket
import subprocess
import sys
import time

import requests
from _boot import wait_up  # noqa: E402
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("TB_PORT", "8126"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8101"))
BASE = f"http://127.0.0.1:{PORT}"

A_TEXT = ("alpha bravo charlie delta echo foxtrot golf hotel india "
          "juliet kilo lima ")                      # 60 chars -> 20 chunks
S_TEXT = "sierra " * 20                              # 120 chars -> 40 chunks
C_TEXT = "three done"
U_TEXT = ("uniform victor whiskey xray yankee zulu alpha bravo charlie "
          "delta echo ")                            # 60 chars -> 20 chunks

STEPS = [
    {"role": "assistant", "content": A_TEXT},
    {"role": "assistant", "content": S_TEXT},
    {"role": "assistant", "content": C_TEXT},
    {"role": "assistant", "content": U_TEXT},
]

results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" [{extra}]" if extra else ""))


def _free(port):
    with socket.socket() as s:
        # uvicorn binds with SO_REUSEADDR (config.py:534, 0.41.0); the
        # probe must agree or TIME_WAIT fakes a busy port.
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))


def main():
    _free(PORT)
    _free(FAKE_PORT)
    env = dict(os.environ,
               FAKE_STEPS=json.dumps(STEPS),
               FAKE_STREAM_CHUNK="3",
               FAKE_STREAM_DELAY_S="0.1")
    fake = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", str(FAKE_PORT), "--log-level", "warning"],
        cwd=ROOT, env=env)
    # TROUBADOUR_DB_PATH is the name server/config.py:26 reads; the
    # old TB_DB_PATH was silently ignored and these boots ran on the
    # shared ./data/troubadour.db, so gh #39's boot warm-start walked
    # live users through docker from inside this suite. Per-run paths
    # and elastic per the vault_pixel precedent (lifecycle modes are
    # covered by tests/test_lifecycle*).
    run_db = f"/tmp/tb_stream_{os.getpid()}.db"
    srv_env = dict(env, TROUBADOUR_DB_PATH=run_db,
                   TROUBADOUR_SANDBOX_ROOT=f"/tmp/tb_stream_sb_{os.getpid()}",
                   TROUBADOUR_SANDBOX_MODE="elastic",
                   TROUBADOUR_CRON_ENABLED="false",
                   TROUBADOUR_NIGHTLY_ENABLED="false")
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=srv_env)
    try:
        wait_up(BASE)
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"st{int(time.time())}@x.io",
                         "password": "pass-123"}, timeout=10)
        assert r.status_code == 201, r.text
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-st", "model": "fake", "policy": "standard"},
            timeout=10)
        cid = s.post(f"{BASE}/api/chats", json={"title": "STREAM"},
                     timeout=10).json()["id"]
        cookie = s.cookies.get("tb_session")

        import websockets.sync.client as wsc
        ws = wsc.connect(f"ws://127.0.0.1:{PORT}/ws/chat/{cid}",
                         additional_headers={"Cookie": f"tb_session={cookie}"},
                         open_timeout=10)

        def collect_until_final(marker, timeout=20.0):
            """Frames after our own user_message echo, through the final."""
            deltas, final, seen_own = [], None, False
            deadline = time.time() + timeout
            while time.time() < deadline and final is None:
                try:
                    ev = json.loads(ws.recv(timeout=deadline - time.time()))
                except TimeoutError:
                    break
                if ev["type"] == "user_message":
                    if (ev.get("payload") or {}).get("text") == marker:
                        seen_own = True
                    continue
                if not seen_own:
                    continue
                if ev["type"] == "assistant_delta":
                    deltas.append((ev.get("payload") or {}).get("text") or "")
                elif ev["type"] == "assistant_message":
                    final = ev
            return deltas, final

        ws.send(json.dumps({"type": "user_message", "text": "one"}))
        deltas, final = collect_until_final("one")
        check("deltas stream before the final (>=2)", len(deltas) >= 2,
              f"deltas={len(deltas)}")
        check("short SSE chunks coalesce on the wire",
              len(deltas) < (len(A_TEXT) + 2) // 3, f"deltas={len(deltas)}")
        joined = "".join(deltas)
        check("delta concat equals the final text",
              bool(deltas) and final is not None
              and joined == final["payload"]["text"],
              f"joined={len(joined)} final="
              f"{len(final['payload']['text']) if final else 'none'}")

        time.sleep(0.5)
        evs = s.get(f"{BASE}/api/chats/{cid}/events", timeout=10).json()
        evs = evs if isinstance(evs, list) else evs.get("events", [])
        n_delta = sum(1 for e in evs if e.get("type") == "assistant_delta")
        n_final = sum(1 for e in evs if e.get("type") == "assistant_message")
        check("control: no delta rows stored, one final row",
              n_delta == 0 and n_final == 1, f"delta={n_delta} final={n_final}")

        # Stop mid-stream: the fake needs ~4 s; the abort must be prompt.
        ws.send(json.dumps({"type": "user_message", "text": "two"}))
        t0 = time.time()
        deltas2, stop_seen = [], None
        own = False
        first_delta_at = None
        while time.time() - t0 < 12 and stop_seen is None:
            try:
                ev = json.loads(ws.recv(timeout=2))
            except TimeoutError:
                continue
            if ev["type"] == "user_message":
                own = own or (ev.get("payload") or {}).get("text") == "two"
                continue
            if not own:
                continue
            if ev["type"] == "assistant_delta":
                deltas2.append(ev)
                if first_delta_at is None:
                    first_delta_at = time.time()
                    requests.post(f"{BASE}/api/chats/{cid}/stop",
                                  cookies=s.cookies, timeout=10)
            elif ev["type"] == "assistant_message":
                stop_seen = ev
        check("stop during stream finalizes promptly as Stopped.",
              first_delta_at is not None and stop_seen is not None
              and stop_seen["payload"].get("text") == "Stopped."
              and time.time() - first_delta_at < 1.5,
              f"delta={len(deltas2)} seen={bool(stop_seen)}")

        deltas3, final3 = None, None
        ws.send(json.dumps({"type": "user_message", "text": "three"}))
        deltas3, final3 = collect_until_final("three")
        check("control: engine sane after stop (next turn completes)",
              final3 is not None and final3["payload"].get("text") == C_TEXT)
        ws.close()

        evs = s.get(f"{BASE}/api/chats/{cid}/events", timeout=10).json()
        evs = evs if isinstance(evs, list) else evs.get("events", [])
        n_user = sum(1 for e in evs if e.get("type") == "user_message")
        check("control: three user_messages stored exactly once", n_user == 3,
              f"n={n_user}")

        s.post(f"{BASE}/api/chats", json={"title": "UICHAT"},
                       timeout=10).json()["id"]
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_context(bypass_csp=True, viewport={"width": 1280, "height": 800}).new_page()
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'", cookie)
            pg.goto(BASE, wait_until="networkidle")
            pg.locator(".thread__title:has-text('UICHAT')").first.click()
            time.sleep(1.0)
            pg.fill(".composer__ta", "stream me")
            pg.keyboard.press("Enter")
            time.sleep(0.9)
            stream_n = pg.locator(".bubble--stream").count()
            stream_len = len(pg.locator(".bubble--stream").first
                             .text_content() or "") if stream_n else 0
            check("UI paints a provisional streaming bubble mid-turn",
                  stream_n == 1 and 0 < stream_len < len(U_TEXT),
                  f"n={stream_n} len={stream_len}")
            ok_final = False
            for _ in range(60):
                time.sleep(0.25)
                if pg.locator(".bubble--stream").count() == 0 \
                        and pg.locator(".bubble--agent").count() == 1:
                    txt = pg.locator(".bubble--agent").first.text_content() or ""
                    ok_final = U_TEXT.strip() in txt.replace("\n", " ")
                    break
            check("final renders exactly once; provisional removed", ok_final,
                  f"stream={pg.locator('.bubble--stream').count()} "
                  f"agent={pg.locator('.bubble--agent').count()}")
            pg.reload(wait_until="networkidle")
            time.sleep(1.0)
            pg.locator(".thread__title:has-text('UICHAT')").first.click()
            time.sleep(0.8)
            check("control: reload shows exactly one agent bubble",
                  pg.locator(".bubble--agent").count() == 1
                  and pg.locator(".bubble--stream").count() == 0)
            b.close()
    finally:
        for pr in (srv, fake):
            if pr.poll() is None:
                pr.send_signal(signal.SIGINT)
                try:
                    pr.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    pr.kill()

    print(f"TOTAL {sum(results)}/{len(results)}")
    return 0 if all(results) and results else 1


if __name__ == "__main__":
    sys.exit(main())
