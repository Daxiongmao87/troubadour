"""Regression suite for gh #55 (blank completions), private server.

A completion with reasoning but no text silently ended the agent turn
with an empty assistant_message (live DB: 10 empty rows, 6 real; the
screenshot bubble was seq 756 under a 29-word thinking row). Pinned
here with scripted fake endpoints, no network:

- blank JSON then a real answer: exactly one non-empty
  assistant_message and exactly two upstream calls (one retry);
- always blank: an error event naming finish_reason, ZERO empty
  assistant_message rows, and the retry is capped (never a third
  call);
- blank STREAM (reasoning deltas only, final chunk
  finish_reason="length", usage frame, no content): error text names
  length - pins finish_reason capture on the stream path too; the
  usage frame must not crash the collector;
- pseudo tool call rendered as plain text (gh #21): never rendered as
  an answer, and never the end of the turn. Once: a kept engine row
  names it, the resend differs from the first request (it carries the
  model's own text and the corrective note), and the agent answers.
  Always: exactly two upstream calls, then a terminal error row that
  names it, so the turn never ends on a bare status row. The model's
  text is stored, and the next turn's request still carries the note;
- control: a normal reply lands as one assistant_message with no
  status and no error, so the new branches cannot pass vacuously by
  swallowing every completion.

Docker is stubbed on PATH (inspect->running, port->noVNC stand-in) so
manager.ensure() proceeds without a container; pattern shared with
test_thinking.py.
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
PORT = os.environ.get("TB_PORT", "8177")
BASE = f"http://127.0.0.1:{PORT}"
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8179"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8178"))
EMAIL = f"blank55{int(time.time())}@x.io"
PASSWORD = "blank-pass-1"

RECOVERED = "Recovered answer."
PSEUDO = ("<tool_call>\n<function=shell>\n"
          "<parameter=cmd>ls</parameter>\n</tool_call>")

HITS: dict[str, int] = {}
#: request bodies per model, in order, so resend checks read the upstream
BODIES: dict[str, list[dict]] = {}
LOCK = threading.Lock()
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


def blank_json() -> bytes:
    return json.dumps({"choices": [{
        "message": {"role": "assistant", "content": None},
        "finish_reason": "content_filter"}]}).encode()


class Fake(BaseHTTPRequestHandler):
    """OpenAI-compatible fake; the requested model picks the script.

    HITS counts POSTs per model so retry-cap checks measure the
    upstream, not the event log."""

    def do_POST(self):
        body = json.loads(self.rfile.read(
            int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
        model = body.get("model", "")
        with LOCK:
            HITS[model] = HITS.get(model, 0) + 1
            n = HITS[model]
            BODIES.setdefault(model, []).append(body)
        if model == "blank-once":
            if n == 1:
                self._send(blank_json(), "application/json")
            else:
                self._send(json.dumps({"choices": [{
                    "message": {"role": "assistant",
                                "content": RECOVERED},
                    "finish_reason": "stop"}]}).encode(),
                    "application/json")
        elif model == "always-blank":
            self._send(blank_json(), "application/json")
        elif model == "blank-stream":
            self._sse()
        elif model == "fake-pseudo":
            self._send(json.dumps({"choices": [{
                "message": {"role": "assistant", "content": PSEUDO},
                "finish_reason": "stop"}]}).encode(),
                "application/json")
        elif model == "pseudo-once":
            content = PSEUDO if n == 1 else RECOVERED
            self._send(json.dumps({"choices": [{
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop"}]}).encode(),
                "application/json")
        elif model == "fake-plain":
            self._send(json.dumps({"choices": [{
                "message": {"role": "assistant",
                            "content": "All good."},
                    "finish_reason": "stop"}]}).encode(),
                    "application/json")
        else:
            self._send(b'{"choices":[{"message":{"content":"?"}}]}',
                       "application/json")

    def _sse(self) -> None:
        """Reasoning-only stream, then a finish chunk carrying
        finish_reason and a usage frame with empty choices - the
        shape real reasoning endpoints emit (#55 stream path)."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        frames = [
            {"choices": [{"delta": {"reasoning_content":
                                    "mulling it over"}}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}]},
            {"choices": [], "usage": {"prompt_tokens": 10,
                                      "completion_tokens": 0}},
        ]
        for f in frames:
            self.wfile.write(
                ("data: " + json.dumps(f) + "\n\n").encode())
            self.wfile.flush()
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


def drive(s: requests.Session, chat_id: int, text: str,
          end_types: set[str]) -> list[dict]:
    """WS-drive one user message; return frames until one of
    end_types (or timeout - missing endings fail their checks)."""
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
                if ev.get("seq") is not None and ev["seq"] <= replay:
                    continue
                events.append(ev)
                if ev.get("type") in end_types:
                    return

    asyncio.run(run())
    return events


def set_model(s: requests.Session, model: str) -> None:
    r = s.put(f"{BASE}/api/settings", json={
        "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
        "api_key": "sk-fake", "model": model, "policy": "standard"},
        timeout=10)
    assert r.status_code == 200, r.text


def turn(s: requests.Session, model: str,
         end_types: set[str]) -> list[dict]:
    return turn_in(s, model, end_types)[1]


def turn_in(s: requests.Session, model: str,
            end_types: set[str]) -> tuple[int, list[dict]]:
    set_model(s, model)
    cid = s.post(f"{BASE}/api/chats", json={}, timeout=10).json()["id"]
    return cid, drive(s, cid, "go", end_types)


def stored(s: requests.Session, cid: int) -> list[dict]:
    r = s.get(f"{BASE}/api/chats/{cid}/events", timeout=10)
    return r.json() if r.status_code == 200 else []


def wire(body: dict) -> str:
    """Everything the endpoint was sent, as one searchable string."""
    return json.dumps(body.get("messages") or [])


def run_checks() -> None:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": EMAIL, "password": PASSWORD}, timeout=10)
    check("register", r.status_code == 201, r.text[:80])

    # control first: a normal reply must be untouched by the fix
    evs = turn(s, "fake-plain", {"assistant_message"})
    msgs = [e for e in evs if e.get("type") == "assistant_message"]
    check("control_plain_one_message",
          len(msgs) == 1 and msgs[0]["payload"]["text"] == "All good.",
          str([e.get("type") for e in evs])[:120])
    check("control_plain_no_error_status",
          not [e for e in evs if e.get("type") in ("error", "status")],
          str([e.get("type") for e in evs])[:120])

    # blank JSON then real answer -> one retry, one non-empty message
    evs = turn(s, "blank-once", {"assistant_message", "error"})
    msgs = [e for e in evs if e.get("type") == "assistant_message"]
    check("once_one_message", len(msgs) == 1, str(len(msgs)))
    text = msgs[0]["payload"].get("text") if msgs else None
    check("once_message_not_empty", text == RECOVERED, repr(text)[:80])
    check("once_two_upstream_calls", HITS.get("blank-once") == 2,
          f"hits={HITS.get('blank-once')}")

    # always blank -> named error, capped at 2 calls, no empty bubble
    evs = turn(s, "always-blank", {"error", "assistant_message"})
    errs = [e for e in evs if e.get("type") == "error"]
    msgs = [e for e in evs if e.get("type") == "assistant_message"]
    check("always_named_error",
          len(errs) == 1 and "no content" in
          errs[0]["payload"].get("text", "").lower(),
          errs[0]["payload"].get("text", "")[:80] if errs else "none")
    check("always_error_names_finish_reason",
          bool(errs) and "content_filter" in
          errs[0]["payload"].get("text", ""),
          errs[0]["payload"].get("text", "")[:120] if errs else "none")
    check("always_no_empty_assistant_message", not msgs,
          str(msgs)[:120])
    check("always_retry_capped", HITS.get("always-blank") == 2,
          f"hits={HITS.get('always-blank')}")

    # blank stream -> finish_reason from the final chunk lands in the
    # error; the usage frame must not crash the collector
    evs = turn(s, "blank-stream", {"error", "assistant_message"})
    errs = [e for e in evs if e.get("type") == "error"]
    msgs = [e for e in evs if e.get("type") == "assistant_message"]
    check("stream_error_names_length",
          bool(errs) and "length" in errs[0]["payload"].get(
              "text", ""),
          errs[0]["payload"].get("text", "")[:120] if errs else "none")
    check("stream_no_empty_assistant_message", not msgs,
          str(msgs)[:120])
    check("stream_two_upstream_calls",
          HITS.get("blank-stream") == 2,
          f"hits={HITS.get('blank-stream')}")

    # gh #21: pseudo tool call once -> corrected resend, then the answer
    cid, evs = turn_in(s, "pseudo-once", {"assistant_message", "error"})
    types = [e.get("type") for e in evs]
    msgs = [e for e in evs if e.get("type") == "assistant_message"]
    check("pseudo_once_agent_answers",
          len(msgs) == 1 and msgs[0]["payload"].get("text") == RECOVERED,
          str(types)[:120])
    check("pseudo_once_not_an_error",
          not [e for e in evs if e.get("type") == "error"],
          str(types)[:120])
    check("pseudo_once_two_upstream_calls", HITS.get("pseudo-once") == 2,
          f"hits={HITS.get('pseudo-once')}")
    sent = BODIES.get("pseudo-once") or []
    first = wire(sent[0]) if sent else ""
    second = wire(sent[1]) if len(sent) > 1 else ""
    check("pseudo_once_resend_differs",
          len(sent) == 2 and first != second
          and "plain text" in second and "<tool_call>" in second,
          f"first={len(first)} second={len(second)}")
    rows = stored(s, cid)
    notes = [r for r in rows if r.get("type") == "user_message"
             and r["payload"].get("source") == "engine"
             and "plain text" in r["payload"].get("row", "")]
    check("pseudo_once_named_kept_row",
          len(notes) == 1 and notes[0]["payload"].get("keep") is True,
          str([r.get("type") for r in rows])[:120])
    check("pseudo_once_model_text_stored",
          bool(notes) and "<tool_call>" in
          notes[0]["payload"].get("model_text", ""),
          str(notes[0]["payload"].get("model_text", ""))[:80]
          if notes else "none")
    # the next turn's request still says the earlier call never ran
    set_model(s, "fake-plain")
    before = HITS.get("fake-plain", 0)
    drive(s, cid, "and now?", {"assistant_message", "error"})
    later = (BODIES.get("fake-plain") or [])[before:]
    check("pseudo_note_reaches_next_turn",
          len(later) == 1 and "plain text" in wire(later[0]),
          f"calls={len(later)}")

    # gh #21: pseudo tool call every time -> capped, terminal error row
    cid, evs = turn_in(s, "fake-pseudo", {"assistant_message", "error"})
    types = [e.get("type") for e in evs]
    errs = [e for e in evs if e.get("type") == "error"]
    check("pseudo_not_rendered_as_answer",
          not [e for e in evs if e.get("type") == "assistant_message"],
          str(types)[:120])
    check("pseudo_always_named_error",
          len(errs) == 1 and "tool call as plain text" in
          errs[0]["payload"].get("text", ""),
          errs[0]["payload"].get("text", "")[:120] if errs else "none")
    check("pseudo_always_retry_capped", HITS.get("fake-pseudo") == 2,
          f"hits={HITS.get('fake-pseudo')}")
    rows = stored(s, cid)
    tail = rows[-1].get("type") if rows else None
    check("pseudo_always_ends_on_terminal_row", tail == "error",
          str([r.get("type") for r in rows])[:120])
    check("pseudo_always_model_text_stored",
          bool(rows) and "<tool_call>" in
          rows[-1]["payload"].get("model_text", ""),
          str(rows[-1]["payload"])[:120] if rows else "none")


def write_stub(tmp: Path) -> Path:
    """Docker stub on PATH: inspect->running, port->noVNC stand-in so
    manager.ensure() proceeds without a real container (pattern owned
    by test_thinking.py)."""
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
    tmp = Path(tempfile.mkdtemp(prefix="tb55-"))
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
               # The nightly pass also calls the configured endpoint. Count only this chat.
               TROUBADOUR_NIGHTLY_ENABLED="false",
               SANDBOX_STATUS_TTL_S="0")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"],
                           env=env, cwd=str(ROOT),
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
            srv.wait()
        fake.shutdown()
        novnc.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
