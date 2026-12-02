"""The chat socket tells a client WHY it was refused, and survives junk
(reliability audit W-1, W-2).

Mechanism pinned in server/ws.py:

  W-1  a refusal used to close BEFORE accept, which the ASGI layer turns
       into a bare HTTP 403 -- one status for "signed out", "that chat is
       gone" and "not yours". A client that cannot tell them apart can
       only retry, and web/app.js retried every 2 s for ever: the live
       journal logged ~2,900 rejected upgrades in two hours from a single
       dead tab. The socket now accepts, then closes with an application
       code the client can act on: 4401 = sign in again, 4404 = no such
       chat (foreign and missing share one code: no existence oracle).
  W-2  a frame that was not JSON, not an object, or a bad ``after`` query
       raised inside the handler and tore the connection down. Junk is
       now ignored and the socket keeps serving.

Script-style like the other tests/: PASS/FAIL per check, non-zero exit
on any FAIL. In-process (TestClient + temp DB): no server, no sandbox.
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbws-", dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand",
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false")
sys.path.insert(0, ROOT)

import uvicorn  # noqa: E402
import websockets.exceptions as ws_exc  # noqa: E402
import websockets.sync.client as ws_sync  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server import deps  # noqa: E402
from server.app import app  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


def free_port() -> int:
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


PORT = free_port()
SERVER = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                       log_level="warning"))
threading.Thread(target=SERVER.run, daemon=True).start()
for _ in range(100):
    if SERVER.started:
        break
    time.sleep(0.05)


def refusal(client: TestClient, path: str):
    """What a REAL client observes when the server refuses this socket.

    The in-process TestClient reports a pre-accept close as a close
    code, which hides exactly the bug (a real server answers HTTP 403
    and the client never sees a code), so this goes over a real
    uvicorn socket. Returns ("code", n) for a close code seen after the
    handshake, ("http", n) for a refused handshake, ("open", 0) if the
    socket stayed up.
    """
    token = client.cookies.get("tb_session")
    headers = {"Cookie": f"tb_session={token}"} if token else {}
    try:
        with ws_sync.connect(f"ws://127.0.0.1:{PORT}{path}",
                             additional_headers=headers,
                             open_timeout=5) as conn:
            conn.recv(timeout=2)
            return ("open", 0)
    except ws_exc.ConnectionClosed as exc:
        rcvd = exc.rcvd
        return ("code", rcvd.code if rcvd else 1006)
    except ws_exc.InvalidStatus as exc:
        return ("http", exc.response.status_code)
    except Exception as exc:  # noqa: BLE001
        return ("error", repr(exc))


alice = TestClient(app)
bob = TestClient(app)
anon = TestClient(app)
alice.post("/api/register", json={"email": "wa@t.co", "password": "secret1"})
bob.post("/api/register", json={"email": "wb@t.co", "password": "secret1"})
a_chat = alice.post("/api/chats", json={"title": "mine"}).json()["id"]

# --- W-1 ---------------------------------------------------------------------
check("W-1 signed-out socket closes 4401",
      refusal(anon, f"/ws/chat/{a_chat}") == ("code", 4401),
      str(refusal(anon, f"/ws/chat/{a_chat}")))
check("W-1 a foreign chat closes 4404",
      refusal(bob, f"/ws/chat/{a_chat}") == ("code", 4404),
      str(refusal(bob, f"/ws/chat/{a_chat}")))
check("W-1 a missing chat closes 4404 too (no existence oracle)",
      refusal(bob, "/ws/chat/99999") == ("code", 4404),
      str(refusal(bob, "/ws/chat/99999")))
try:
    with alice.websocket_connect(f"/ws/chat/{a_chat}") as ws:
        check("W-1 control: the owner's socket opens", True)
except Exception as exc:  # noqa: BLE001
    check("W-1 control: the owner's socket opens", False, repr(exc))

# --- W-2 ---------------------------------------------------------------------
deps.store.events_append(a_chat, "assistant_message", {"text": "seed"})
try:
    with alice.websocket_connect(f"/ws/chat/{a_chat}?after=abc") as ws:
        first = ws.receive_json()
    check("W-2 a non-numeric ?after= is treated as 0 and replays",
          first.get("type") == "assistant_message", str(first)[:100])
except Exception as exc:  # noqa: BLE001
    check("W-2 a non-numeric ?after= is treated as 0 and replays", False,
          repr(exc))

try:
    with alice.websocket_connect(f"/ws/chat/{a_chat}?after=1") as ws:
        for junk in ("not json at all", "[1, 2, 3]", "null", '"str"',
                     '{"type": "user_message"}',
                     '{"type": "approval", "approval_id": "x"}',
                     '{"type": "nonsense"}'):
            ws.send_text(junk)
        ws.send_json({"type": "user_message", "text": "still alive?"})
        deadline_events = []
        for _ in range(60):
            if any(e["type"] == "user_message"
                   for e in deps.store.events_after(a_chat, 0)):
                break
            time.sleep(0.05)
        deadline_events = [e for e in deps.store.events_after(a_chat, 0)
                           if e["type"] == "user_message"]
    check("W-2 junk frames do not kill the socket: the next real "
          "message lands",
          len(deadline_events) == 1
          and deadline_events[0]["payload"]["text"] == "still alive?",
          str(deadline_events))
except Exception as exc:  # noqa: BLE001
    check("W-2 junk frames do not kill the socket: the next real "
          "message lands", False, repr(exc))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
