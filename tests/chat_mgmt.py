"""Regression: chat rename (PATCH /api/chats/{id}) + auto-title on first
user_message. Script-style like e2e.py: run against a live server on
$TB_BASE (default http://127.0.0.1:8123). Throwaway accounts; PASS/FAIL
lines; exit non-zero on any FAIL.

Mechanisms pinned:
- chat_rename: UPDATE chats SET title — 200 owner, 404 other user, 4xx bad title.
- chat_set_title_if_default: first user_message titles a "New chat" chat,
  once only (engine.submit_user_message -> store).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import requests
import websockets

BASE = os.environ.get("TB_BASE", "http://127.0.0.1:8123")
RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:120]}")


def signup(tag: str) -> requests.Session:
    s = requests.Session()
    email = f"mgmt{tag}@x.io"
    pw = "mgmt-pass-123"
    r = s.post(f"{BASE}/api/register", json={"email": email, "password": pw},
               timeout=10)
    if r.status_code not in (200, 201):
        raise SystemExit(f"register failed {r.status_code} {r.text[:100]}")
    return s


def create_chat(s: requests.Session) -> int:
    r = s.post(f"{BASE}/api/chats", json={"title": "New chat"}, timeout=10)
    return r.json()["id"]


def send_user_message(s: requests.Session, chat_id: int, text: str,
                      wait: float = 2.0) -> None:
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
    time.sleep(0.4)


def title_of(s: requests.Session, chat_id: int) -> str:
    chats = s.get(f"{BASE}/api/chats", timeout=10).json()
    return next(c["title"] for c in chats if c["id"] == chat_id)


tag = int(time.time())
a = signup(f"{tag}a")
b = signup(f"{tag}b")

ca = create_chat(a)
r = a.patch(f"{BASE}/api/chats/{ca}", json={"title": "Renamed"}, timeout=10)
check("rename 200+body", r.status_code == 200 and r.json().get("title") == "Renamed",
      f"{r.status_code} {r.text[:80]}")
check("rename persists", title_of(a, ca) == "Renamed")
r = a.patch(f"{BASE}/api/chats/{ca}", json={"title": "   "}, timeout=10)
check("blank title 400", r.status_code == 400, str(r.status_code))
r = a.patch(f"{BASE}/api/chats/{ca}", json={"title": "x" * 81}, timeout=10)
check("81-char title 400", r.status_code == 400, str(r.status_code))
r = b.patch(f"{BASE}/api/chats/{ca}", json={"title": "steal"}, timeout=10)
check("cross-user 404", r.status_code == 404, str(r.status_code))

cb = create_chat(a)
send_user_message(a, cb, "  ship markdown  support\nsecond line ignored  ")
t = title_of(a, cb)
check("auto-title from first msg", t == "ship markdown support", repr(t))
send_user_message(a, cb, "second message")
check("no retitle after first", title_of(a, cb) == t, repr(title_of(a, cb)))
send_user_message(a, ca, "later message")
check("renamed keeps title", title_of(a, ca) == "Renamed")

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
sys.exit(1 if fails else 0)
