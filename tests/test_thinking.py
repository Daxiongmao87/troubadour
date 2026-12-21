"""Regression suite for gh #38 (thinking blocks), private server :8161.

Drives real turns against scripted fake endpoints and pins:
- one stored thinking event per LLM call {text, ms, words}, ordered
  above the assistant_message it precedes;
- transient assistant_delta frames: channel:"reasoning" on reasoning
  deltas, NO channel key on content deltas (back-compat rule);
- the non-stream path (message.reasoning_content) stores the same
  thinking event with ms 0 (no timing is observable there);
- reasoning text never reaches the chat title;
- settings: show_reasoning default "collapsed", PUT round-trip,
  invalid value rejected with the stored value unchanged;
- negative control: a fake WITHOUT reasoning stores zero thinking
  events while the reply still lands, so the "thinking stored" checks
  cannot pass vacuously;
- reload: GET events still carries the thinking row (ordering cannot
  pass through a transient-only artifact).

Docker is stubbed on PATH: inspect->running, port->"6080/tcp ->
127.0.0.1:<P>", and a thread answers 200 at <P> so manager.ensure()
(which polls noVNC before each turn) returns fast instead of burning
its 60 s timeout. No real containers, no shared data.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
import websockets

ROOT = Path(__file__).resolve().parent.parent
PORT = os.environ.get("TB_PORT", "8161")
BASE = f"http://127.0.0.1:{PORT}"
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8199"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8198"))
EMAIL = f"think{int(time.time())}@x.io"
PASSWORD = "think-pass-1"

REASON_A = "alpha beta\ngamma delta epsilon"   # 5 words
REPLY_A = "The answer is forty-two."
REASON_B = "solo reasoning chunk"              # 2 words

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class Fake(BaseHTTPRequestHandler):
    """OpenAI-compatible fake; the requested model picks the script."""

    def do_POST(self):
        body = json.loads(self.rfile.read(
            int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
        model = body.get("model", "")
        if model == "fake-stream":
            self._sse([
                ("reasoning_content", "alpha beta\n"),
                ("reasoning_content", "gamma "),
                ("reasoning_content", "delta epsilon"),
                ("content", "The answer "),
                ("content", "is forty-two.")])
        elif model == "fake-json":
            self._send(json.dumps({"choices": [{"message": {
                "role": "assistant",
                "content": REPLY_A,
                "reasoning_content": REASON_B}}]}).encode(),
                "application/json")
        elif model == "fake-plain":  # negative control: no reasoning
            self._sse([("content", "No thinking here.")])
        else:
            self._send(b'{"choices":[{"message":{"content":"?"}}]}',
                       "application/json")

    def _sse(self, chunks) -> None:
        """Genuine SSE: one flushed write per chunk, sleeps ON THE WIRE.
        Pre-fix this built the whole payload first (sleeps during
        construction) and wrote it in one shot, so the client saw every
        delta at one instant and the product's honest delta-window ms
        was 0 — the fake lied about streaming, the product did not."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for field, piece in chunks:
            self.wfile.write(("data: " + json.dumps(
                {"choices": [{"delta": {field: piece}}]}) + "\n\n")
                .encode())
            self.wfile.flush()
            time.sleep(0.03)  # spread the window so ms > 0 is real
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _send(self, payload: bytes, ctype: str):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


class OkHandler(BaseHTTPRequestHandler):
    """noVNC stand-in: 200 on everything so _wait_ports returns fast."""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def drive(s: requests.Session, chat_id: int, text: str) -> list[dict]:
    """WS-drive one user message; return all NEW frames until its end."""
    events: list[dict] = []

    async def run() -> None:
        url = BASE.replace("http", "ws") + f"/ws/chat/{chat_id}"
        cookie = s.cookies.get("tb_session", "")
        async with websockets.connect(
                url, additional_headers={
                    "Cookie": f"tb_session={cookie}"}) as ws:
            replay = 0
            end = time.time() + 3
            while time.time() < end:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, end - time.time()))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                replay = max(replay, json.loads(raw).get("seq") or 0)
            await ws.send(json.dumps({"type": "user_message",
                                      "text": text}))
            end = time.time() + 40
            while time.time() < end:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, end - time.time()))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                ev = json.loads(raw)
                # transient frames (assistant_delta, queued, unqueued)
                # carry no seq; dropping everything seq-less discarded
                # exactly the frames the channel checks exist to pin.
                if ev.get("seq") is not None and ev["seq"] <= replay:
                    continue
                events.append(ev)
                if ev.get("type") == "assistant_message":
                    return

    asyncio.run(run())
    return events


def set_model(s: requests.Session, model: str) -> None:
    r = s.put(f"{BASE}/api/settings", json={
        "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
        "api_key": "sk-fake", "model": model, "policy": "standard"},
        timeout=10)
    assert r.status_code == 200, r.text


def run_checks() -> None:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": EMAIL, "password": PASSWORD}, timeout=10)
    check("register", r.status_code == 201, r.text[:80])
    set_model(s, "fake-stream")

    body = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("show_reasoning default collapsed",
          body.get("show_reasoning") == "collapsed", str(body)[:120])
    r = s.put(f"{BASE}/api/settings",
              json={"show_reasoning": "sideways"}, timeout=10)
    kept = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("show_reasoning invalid rejected unchanged",
          r.status_code == 400
          and kept.get("show_reasoning") == "collapsed",
          f"status={r.status_code} kept={kept.get('show_reasoning')}")

    # --- stream turn with reasoning -----------------------------------
    cid = s.post(f"{BASE}/api/chats", json={},
                 timeout=10).json()["id"]
    evs = drive(s, cid, "what is it?\nsecond line")
    types = [e.get("type") for e in evs]
    think = [e for e in evs if e.get("type") == "thinking"]
    check("stream: exactly one thinking stored", len(think) == 1,
          str(types))
    p = think[0]["payload"] if think else {}
    check("stream: text exact", p.get("text") == REASON_A,
          json.dumps(p)[:180])
    check("stream: words correct", p.get("words") == 5,
          f"words={p.get('words')}")
    check("stream: ms positive int",
          isinstance(p.get("ms"), int) and p.get("ms") > 0,
          f"ms={p.get('ms')}")
    check("stream: thinking ordered above reply",
          "assistant_message" in types
          and types.index("thinking") < types.index("assistant_message"),
          str(types))
    deltas = [e for e in evs if e.get("type") == "assistant_delta"]
    check("stream: reasoning deltas channel-tagged",
          any(d["payload"].get("channel") == "reasoning" for d in deltas),
          str([d["payload"] for d in deltas])[:180])
    check("stream: content deltas carry NO channel",
          any("channel" not in d["payload"] for d in deltas)
          and all(d["payload"].get("channel") in (None, "reasoning")
                  for d in deltas),
          str([d["payload"] for d in deltas])[:180])

    title = [c for c in s.get(f"{BASE}/api/chats", timeout=10).json()
             if c["id"] == cid][0]["title"]
    check("title from user text, never reasoning",
          title == "what is it?" and "alpha" not in title, title)

    stored = s.get(f"{BASE}/api/chats/{cid}/events?after=0",
                   timeout=10).json()
    check("reload: thinking row persisted",
          any(e["type"] == "thinking" for e in stored),
          str([e["type"] for e in stored])[:160])

    # --- non-stream turn with reasoning --------------------------------
    set_model(s, "fake-json")
    cid2 = s.post(f"{BASE}/api/chats", json={"title": "t38b"},
                  timeout=10).json()["id"]
    evs2 = drive(s, cid2, "again?")
    think2 = [e for e in evs2 if e.get("type") == "thinking"]
    p2 = think2[0]["payload"] if think2 else {}
    check("non-stream: thinking stored", len(think2) == 1,
          str([e.get("type") for e in evs2]))
    check("non-stream: text, ms 0, words 3",
          p2.get("text") == REASON_B and p2.get("ms") == 0
          and p2.get("words") == 3, json.dumps(p2)[:160])

    # --- negative control: endpoint without reasoning -------------------
    set_model(s, "fake-plain")
    cid3 = s.post(f"{BASE}/api/chats", json={"title": "t38c"},
                  timeout=10).json()["id"]
    evs3 = drive(s, cid3, "anything")
    types3 = [e.get("type") for e in evs3]
    check("control: reply still lands", "assistant_message" in types3,
          str(types3)[:120])
    check("control: zero thinking without reasoning",
          "thinking" not in types3, str(types3)[:120])


def write_stub(tmp: Path) -> Path:
    """Docker stub on PATH: inspect->running, port->noVNC stand-in, so
    manager.ensure() proceeds without a real container. Shared with
    test_thinking_pixel.py (the stub text has one owner)."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{NOVNC_PORT}" ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb38-"))
    stub = write_stub(tmp)

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), Fake)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    threading.Thread(target=novnc.serve_forever, daemon=True).start()

    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sandboxes"),
               TROUBADOUR_CRON_ENABLED="false",
               SANDBOX_STATUS_TTL_S="0")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT),
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if srv.poll() is not None:
                raise RuntimeError(f"test server exited during startup (rc={srv.returncode})")
            try:
                if requests.get(f"{BASE}/", timeout=1).ok:
                    break
            except (requests.ConnectionError, requests.Timeout):
                pass
            time.sleep(0.25)
        else:
            raise TimeoutError("test server did not become ready in 60 seconds")
        run_checks()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        novnc.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
