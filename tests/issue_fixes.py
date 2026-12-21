"""Regression tests for gh issues #2, #3, #6 (server-side).

Run against a live server via $TB_BASE (default 127.0.0.1:8123); reads
$TB_DB (default ./data/troubadour.db) read-only for the stored-key check.
Mechanisms pinned:
  #2 a foreign WS connect to /ws/chat/{id} must be refused; control: the
     owner's connect still works.
  #3 re-PUTting the GET display mask must NOT overwrite the stored key.
  #6 an empty-string PUT must clear the field.
"""
from __future__ import annotations

import asyncio
import base64
import subprocess
import os
import sqlite3
import sys
import time

import requests
import websockets

from _tbbase import base  # noqa: E402
BASE = base()
DB = os.environ.get("TB_DB", "data/troubadour.db")
TS = int(time.time())
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


def signup(tag: str) -> requests.Session:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": f"fix{TS}{tag}@x.io", "password": "pass-123"},
               timeout=10)
    assert r.status_code == 201, r.text
    return s


def stored_key(email: str) -> str:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        row = con.execute(
            "SELECT s.api_key FROM settings s JOIN users u "
            "ON s.user_id = u.id WHERE u.email = ?", (email,)).fetchone()
        return row[0] if row else "<none>"
    finally:
        con.close()


def ws_connect(session: requests.Session, chat_id: int) -> str:
    async def run() -> str:
        url = f"{BASE.replace('http', 'ws')}/ws/chat/{chat_id}"
        cookie = session.cookies.get("tb_session", "")
        try:
            async with websockets.connect(
                    url, additional_headers={
                        "Cookie": f"tb_session={cookie}"}) as ws:
                try:
                    await asyncio.wait_for(ws.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                return "accepted"
        except websockets.exceptions.ConnectionClosed as e:
            return f"closed:{e.rcvd.code if e.rcvd else e.code}"
        except Exception as e:  # noqa: BLE001 - classify rejection shape
            return (f"rejected:{type(e).__name__}:"
                    f"{getattr(e, 'status_code', '')}")
    return asyncio.run(run())


def test_ws_ownership() -> None:
    """#2: a foreign user's WS connect to someone's chat must be refused."""
    owner = signup("ownera")
    chat = owner.post(f"{BASE}/api/chats", json={"title": "victim"},
                      timeout=10).json()
    attacker = signup("atk")
    foreign = ws_connect(attacker, chat["id"])
    check("#2 foreign ws refused",
          "reject" in foreign or "closed:44" in foreign,
          f"attacker got {foreign}")
    own = ws_connect(owner, chat["id"])
    check("#2 control owner ws accepted", own == "accepted", own)


def test_mask_roundtrip() -> None:
    """#3: PUTting back the displayed mask must keep the real key."""
    s = signup("mask")
    email = f"fix{TS}mask@x.io"
    r = s.put(f"{BASE}/api/settings",
              json={"base_url": "http://h/v1", "api_key": "sk-REAL-KEY-1234",
                    "model": "m"}, timeout=10)
    assert r.status_code == 200, r.text
    shown = s.get(f"{BASE}/api/settings", timeout=10).json()["api_key"]
    check("#3 GET masks key", shown == "****1234", shown)
    s.put(f"{BASE}/api/settings", json={"api_key": shown}, timeout=10)
    stored = stored_key(email)
    check("#3 mask PUT must not corrupt stored key",
          stored == "sk-REAL-KEY-1234", f"stored={stored!r}")


def test_clear_fields() -> None:
    """#6: empty-string PUTs must clear, not silently keep."""
    s = signup("clr")
    s.put(f"{BASE}/api/settings",
          json={"base_url": "http://x.example/v1", "model": "m",
                "api_key": "sk-abc-5678"}, timeout=10)
    r = s.put(f"{BASE}/api/settings",
              json={"base_url": "", "api_key": "", "model": ""}, timeout=10)
    got = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("#6 empty PUT clears base_url", got.get("base_url") == "",
          f"got base_url={got.get('base_url')!r} status={r.status_code}")
    check("#6 empty PUT clears api_key",
          got.get("api_key") == "" and not got.get("api_key_set"),
          f"got api_key={got.get('api_key')!r} set={got.get('api_key_set')}")
    check("#6 empty PUT clears model", got.get("model") == "",
          f"got model={got.get('model')!r}")

def test_vnc_auth() -> None:
    """#1: x11vnc must advertise VNC auth only (security type 2, no 1)."""
    src = """import socket
with socket.create_connection(('127.0.0.1', 5900), timeout=3) as sock:
    stream = sock.makefile('rb')
    assert stream.read(12).startswith(b'RFB ')
    sock.sendall(b'RFB 003.008\\n')
    count = stream.read(1)[0]
    types = stream.read(count)
    assert len(types) == count
    print(types.hex())
"""
    if "TB_FIXTURE_CONTAINER" in os.environ:
        # Wait for the disposable desktop to listen within the suite timeout.
        # Never repeat a security negotiation that returned an unexpected result.
        wait = """import time, socket
while True:
    try:
        with socket.create_connection(('127.0.0.1', 5900), timeout=3):
            break
    except ConnectionRefusedError:
        time.sleep(0.1)
"""
        types = subprocess.check_output(
            [os.environ["TB_FIXTURE_DOCKER"], "exec", os.environ["TB_FIXTURE_CONTAINER"],
             "python3", "-c", wait + src], text=True).strip()
        check("#1 x11vnc requires VNC auth", types == "02", f"types={types}")
        return
    sys.path.insert(0, os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    from sandboxctl.manager import SandboxManager
    uid = int(os.environ.get("TB_VNC_UID", "20"))
    mgr = SandboxManager()
    try:
        stub = "troubadour-test-stub" in subprocess.run(
            ["docker", "version"], capture_output=True, text=True).stdout
        state = "stub" if stub else mgr.status(uid)
    except Exception as exc:  # noqa: BLE001 - no docker CLI/daemon on this machine
        state = f"unavailable: {exc}"
    if state != "running":
        # Needs a real, running sandbox container to speak RFB to; without
        # one the check cannot be made. Say so plainly instead of failing a
        # product check on an environment gap.
        print(f"SKIP #1 x11vnc requires VNC auth [no running sandbox for uid "
              f"{uid}; set TB_VNC_UID to an account with a live desktop]")
        return
    b64 = base64.b64encode(src.encode()).decode()
    out = mgr.run(uid, f"echo {b64} | base64 -d | python3 -")["out"]
    types = out.split()[-1] if out.split() else ""
    check("#1 x11vnc requires VNC auth",
          "02" in types and "01" not in types, f"types={types}")



if __name__ == "__main__":
    try:
        test_ws_ownership()
        test_mask_roundtrip()
        test_clear_fields()
        test_vnc_auth()
    except Exception as exc:  # noqa: BLE001
        check("harness", False, repr(exc)[:300])
    fails = [r for r in RESULTS if not r[1]]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    sys.exit(1 if fails else 0)
