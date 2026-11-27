"""Regression: user can stop a running turn (no step limit since 5126373).

Script-style like chat_mgmt.py: run against a live server on $TB_BASE
(default http://127.0.0.1:8123). Serves a fake OpenAI endpoint that loops
goal.add tool_calls forever, so the turn only ends via stop. Throwaway
user; PASS/FAIL lines; exit non-zero on FAIL.

Mechanisms pinned:
- POST /api/chats/{id}/stop sets the engine's stop event; loop.py exits
  at the next iteration emitting assistant_message "Stopped."
- GET /api/chats items carry "busy"; false after stop.
- A new user_message after stop is accepted (busy released).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
import websockets

from _tbbase import base  # noqa: E402
BASE = base()
FAKE_PORT = 8199
RESULTS: list[tuple[str, bool]] = []
_n = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:140]}")


class FakeLLM(BaseHTTPRequestHandler):
    """Always answer with one goal.add tool call — infinite turn."""

    def do_POST(self):  # noqa: N802
        global _n
        _n += 1
        body = {
            "choices": [{"message": {"content": None, "tool_calls": [{
                "id": f"c{_n}", "type": "function",
                "function": {"name": "goal.add",
                             "arguments": json.dumps({"title": f"loop{_n}"})},
            }]}}],
        }
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


def signup(tag: str) -> requests.Session:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": f"stop{tag}@x.io", "password": "stop-pass-123"},
               timeout=10)
    if r.status_code not in (200, 201):
        raise SystemExit(f"register failed {r.status_code} {r.text[:100]}")
    return s


def send_user_message(s: requests.Session, chat_id: int, text: str,
                      wait: float = 1.5) -> None:
    async def run() -> None:
        url = f"{BASE.replace('http', 'ws')}/ws/chat/{chat_id}"
        cookie = s.cookies.get("tb_session", "")
        async with websockets.connect(
                url, additional_headers={"Cookie": f"tb_session={cookie}"}) as ws:
            await ws.send(json.dumps({"type": "user_message", "text": text}))
            end = time.time() + wait
            while time.time() < end:
                try:
                    await asyncio.wait_for(ws.recv(),
                                           timeout=max(0.05, end - time.time()))
                except (asyncio.TimeoutError, TimeoutError):
                    break
    asyncio.run(run())


def events(s: requests.Session, chat_id: int) -> list[dict]:
    return s.get(f"{BASE}/api/chats/{chat_id}/events?after=0",
                 timeout=10).json()


def busy_of(s: requests.Session, chat_id: int):
    chats = s.get(f"{BASE}/api/chats", timeout=10).json()
    return next((c.get("busy") for c in chats if c["id"] == chat_id), None)


srv = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM)
threading.Thread(target=srv.serve_forever, daemon=True).start()

s = signup(str(int(time.time())))
r = s.put(f"{BASE}/api/settings",
          json={"base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
                "api_key": "fake", "model": "fake", "policy": "standard"},
          timeout=10)
check("settings set", r.status_code == 200, str(r.status_code))
chat_id = s.post(f"{BASE}/api/chats", json={"title": "New chat"},
                 timeout=10).json()["id"]

send_user_message(s, chat_id, "loop forever please")

first = None
for _ in range(40):
    evs = events(s, chat_id)
    first = next((e for e in evs if e["type"] == "tool_call"), None)
    if first:
        break
    time.sleep(0.25)
check("turn runs (tool_call events)", first is not None)
check("busy while running", busy_of(s, chat_id) is True, str(busy_of(s, chat_id)))

r = s.post(f"{BASE}/api/chats/{chat_id}/stop", timeout=10)
check("stop 200 stopped:true",
      r.status_code == 200 and r.json().get("stopped") is True,
      f"{r.status_code} {r.text[:80]}")

stopped_ev = None
for _ in range(40):
    evs = events(s, chat_id)
    stopped_ev = next((e for e in reversed(evs)
                       if e["type"] == "assistant_message"
                       and "Stopped" in (e["payload"].get("text") or "")), None)
    if stopped_ev:
        break
    time.sleep(0.25)
check("terminal assistant_message 'Stopped.'", stopped_ev is not None)
# The "Stopped." event is stored before the engine releases its busy claim
# (the claim is dropped in the turn's finally), so on a loaded host the flag
# clears a beat AFTER the event: poll it instead of sampling once.
for _ in range(40):
    if busy_of(s, chat_id) is False:
        break
    time.sleep(0.25)
check("busy cleared after stop", busy_of(s, chat_id) is False,
      str(busy_of(s, chat_id)))

n_before = len(events(s, chat_id))
send_user_message(s, chat_id, "second message after stop", wait=2.5)
evs = events(s, chat_id)
errs = [e for e in evs[n_before:]
        if e["type"] == "error" and "already running" in e["payload"].get("text", "")]
check("new turn accepted after stop", not errs, str(errs[:1]))

s.post(f"{BASE}/api/chats/{chat_id}/stop", timeout=10)  # cleanup leftover turn
fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
sys.exit(1 if fails else 0)
