"""gh #65: an agent-driven name/avatar change must reach EVERY open tab
of that user, not only the socket of the chat where the turn ran.

The mechanism under test lives in server/engine.py: ``identity_updated``
is a transient frame (never stored, never unread, never a Feed row), and
``emit()`` used to hand it to ``hub.publish(chat_id, ...)`` -- per-chat
fan-out, so exactly one surface repainted. The fix mirrors
``broadcast_chat_renamed`` (#41): publish to every chat of that chat's
OWNER that has a live subscriber.

Script-style like the other tests/: PASS/FAIL per check, non-zero exit on
any FAIL. In-process server on a real uvicorn port, because the hub's
loop binding is what makes a cross-thread publish meaningful: no browser,
no sandbox.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbident-", dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand",
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false",
                  TROUBADOUR_HEARTBEAT_ENABLED="false")
sys.path.insert(0, ROOT)

import uvicorn  # noqa: E402
import websockets.sync.client as ws_sync  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server import deps  # noqa: E402
from agentcore import tools  # noqa: E402

# The fan-out module is what this PR adds, so on the pre-fix tree it does not
# exist. Import it softly and let the checks that need it report FAIL: an
# ImportError traceback is not a RED measurement, a FAIL line is.
try:
    from server import fanout
except ImportError:  # pragma: no cover - the pre-fix tree
    fanout = None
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


def register(email: str) -> TestClient:
    client = TestClient(app)
    client.post("/api/register", json={"email": email, "password": "secret1"})
    return client


def open_socket(email: str, chat_id: int):
    """A real websocket on one chat, signed in over HTTP first.

    The hub only queues for a socket that is really connected to the
    served port, so this cannot be faked with the TestClient transport.
    """
    client = TestClient(app)
    client.post("/api/login", json={"email": email, "password": "secret1"})
    token = client.cookies.get("tb_session")
    return ws_sync.connect(
        f"ws://127.0.0.1:{PORT}/ws/chat/{chat_id}",
        additional_headers={"Cookie": f"tb_session={token}"},
        open_timeout=5)


def frames(conn, want: str, timeout: float = 3.0) -> list[dict]:
    """Every frame that arrives, stopping early once ``want`` shows up."""
    out: list[dict] = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            raw = conn.recv(timeout=max(0.05, deadline - time.time()))
        except TimeoutError:
            break
        except Exception:  # noqa: BLE001 - socket closed mid-drain
            break
        try:
            row = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        except Exception:  # noqa: BLE001
            continue
        if isinstance(row, dict):
            out.append(row)
            if row.get("type") == want:
                break
    return out


def typed(rows: list[dict], type_: str) -> list[dict]:
    return [r for r in rows if r.get("type") == type_]


ANNA, BELA = "id-a@t.co", "id-b@t.co"
anna, bela = register(ANNA), register(BELA)
# Two of anna's chats: the turn runs in X, her second tab sits on Y.
x_chat = anna.post("/api/chats", json={"title": "where it happens"}).json()["id"]
y_chat = anna.post("/api/chats", json={"title": "the other tab"}).json()["id"]
uid = deps.store._conn.execute(
    "SELECT id FROM users WHERE email = ?", (ANNA,)).fetchone()["id"]

PAYLOAD = {"agent_name": "Vigil", "agent_avatar": 243}
sock_x = open_socket(ANNA, x_chat)
sock_y = open_socket(ANNA, y_chat)
bela_chat = bela.post("/api/chats", json={"title": "someone else's"}).json()["id"]
sock_bela = open_socket(BELA, bela_chat)
# Drop the replay/snapshot frames each socket answers with on open.
for s in (sock_x, sock_y, sock_bela):
    frames(s, "__warm__", 0.5)

# engine.emit() runs on a turn thread in production; the hub's
# call_soon_threadsafe is only exercised when the emit is NOT on the loop.
err: list = []


def emit_from_worker():
    try:
        deps.engine.emit(x_chat, "identity_updated", dict(PAYLOAD))
    except Exception as exc:  # noqa: BLE001
        err.append(repr(exc))


worker = threading.Thread(target=emit_from_worker)
worker.start()
worker.join(timeout=10)

check("emit() from a turn thread does not raise", not err, str(err))
got_x = typed(frames(sock_x, "identity_updated"), "identity_updated")
got_y = typed(frames(sock_y, "identity_updated"), "identity_updated")
got_bela = typed(frames(sock_bela, "identity_updated", 1.0), "identity_updated")

check("control: the chat where it happened gets the frame",
      len(got_x) == 1, str(got_x)[:120])
check("gh #65 fix A: the user's other open chat gets it too",
      len(got_y) == 1, str(got_y)[:120])
if got_y:
    check("the frame carries the new name and avatar",
          got_y[0].get("payload") == PAYLOAD, str(got_y[0])[:160])
    check("the frame stays transient: no id, no seq",
          got_y[0].get("id") is None and got_y[0].get("seq") is None,
          str(got_y[0])[:160])
else:
    check("the frame carries the new name and avatar", False, "no frame")
    check("the frame stays transient: no id, no seq", False, "no frame")
check("a different user's open chat gets nothing (no cross-tenant leak)",
      not got_bela, str(got_bela)[:120])

# Transient is still right: nothing lands in the log, so a reconnect
# replays no identity row -- which is why fix B (the poller re-reads
# /api/me) is what makes the UI self-healing. That behaviour is asserted in
# the browser, not here: tests/test_identity_propagation_ui.py, client C
# (socket down before the change, header heals on a poll tick, no reload).
rows_x = deps.store.events_after(x_chat, 0)
check("no identity_updated row is stored in the event log",
      not [r for r in rows_x if r["type"] == "identity_updated"],
      str([r["type"] for r in rows_x])[:160])

solo = register("id-c@t.co")
z_chat = solo.post("/api/chats", json={"title": "nobody watching"}).json()["id"]
try:
    deps.engine.emit(z_chat, "identity_updated",
                     {"agent_name": "N", "agent_avatar": None})
    check("broadcasting with zero subscribers is a no-op, not a crash", True)
except Exception as exc:  # noqa: BLE001
    check("broadcasting with zero subscribers is a no-op, not a crash",
          False, repr(exc))

# The audience comes from the stored chat, never from a caller-supplied
# user id: that is what keeps a frame inside one tenant.
try:
    check("store.chat_owner() resolves the chat's user",
          deps.store.chat_owner(x_chat) == uid,
          f"{deps.store.chat_owner(x_chat)!r} vs {uid!r}")
except Exception as exc:  # noqa: BLE001
    check("store.chat_owner() resolves the chat's user", False, repr(exc))
try:
    check("store.chat_owner() on a missing chat returns None",
          deps.store.chat_owner(999999) is None, "")
except Exception as exc:  # noqa: BLE001
    check("store.chat_owner() on a missing chat returns None", False,
          repr(exc))

# --- chat_renamed shares the fan-out, so its audience is guarded too --------
# broadcast_chat_renamed used to carry its own inline loop over
# chats_list(); it now delegates to fanout.publish_user. A regression in that
# shared path (dropping include_internal=True, changing the audience) would
# silently break sidebar title updates (#41) without anything here going red.
deps.store.events_append(x_chat, "assistant_message", {"text": "for a title"})
deps.store.events_append(y_chat, "assistant_message", {"text": "for a title"})
for _s in (sock_x, sock_y, sock_bela):
    frames(_s, "__warm__", 0.4)
deps.engine.broadcast_chat_renamed(uid, x_chat, "Renamed elsewhere")
ren_x = typed(frames(sock_x, "chat_renamed"), "chat_renamed")
ren_y = typed(frames(sock_y, "chat_renamed"), "chat_renamed")
ren_bela = typed(frames(sock_bela, "chat_renamed", 1.0), "chat_renamed")
check("#41 control: the renamed chat gets chat_renamed",
      len(ren_x) == 1 and ren_x[0]["payload"]["title"] == "Renamed elsewhere",
      str(ren_x)[:120])
check("#41 not regressed by the shared fan-out: the user's other open chat"
      " gets chat_renamed too", len(ren_y) == 1, str(ren_y)[:120])
check("chat_renamed stays inside one tenant", not ren_bela, str(ren_bela)[:120])


class _ChatsListBroken:
    """A store whose audience read fails: the frame must still reach the
    chat it was emitted from, which is all it ever reached before #65."""

    def chats_list(self, user_id, include_internal=False):
        raise RuntimeError("database is locked")

    def chat_owner(self, chat_id):
        # Only the chats this test made have an owner, so a garbage id can
        # never resolve to a real user here (#122).
        return uid if chat_id in (x_chat, y_chat) else None


check("the broken-audience fake store resolves only real chat ids (#122)",
      _ChatsListBroken().chat_owner(x_chat) == uid
      and _ChatsListBroken().chat_owner("not-a-chat") is None, "")


class _Hub:
    def __init__(self):
        self.sent = []

    def count(self, chat_id):
        return 1 if chat_id == x_chat else 0

    def publish(self, chat_id, row):
        self.sent.append((chat_id, row.get("type")))


class _TwoSubHub(_Hub):
    """One chat, TWO subscribers: publish_user must count subscribers, not
    chats, because hub.publish() delivers to every socket on that chat."""

    def count(self, chat_id):
        return 2 if chat_id == x_chat else 0


_two = _TwoSubHub()
if fanout is None:
    check("publish_user counts SUBSCRIBERS, not chats", False,
          "server/fanout.py does not exist yet")
else:
    check("publish_user counts SUBSCRIBERS, not chats (the docstring's claim)",
          fanout.publish_user(deps.store, _two, uid,
                              {"chat_id": x_chat,
                               "type": "identity_updated", "payload": {}}) == 2,
          str(_two.sent))
    check("_publish_origin refuses a chat_id that is not an id, rather than"
          " publishing to a garbage key",
          fanout.publish_user(_ChatsListBroken(), _Hub(), uid,
                              {"chat_id": "not-a-chat",
                               "type": "identity_updated"}) == 0, "")

class _ChatGoneStore:
    """user_of returns None (the chat was deleted between the turn and the
    fan-out) while a lister WOULD succeed: pins that a vanished chat still
    delivers to the originating socket instead of being silently dropped."""

    def chats_list(self, user_id, include_internal=False):
        return []          # would find nothing anyway

    def chat_owner(self, chat_id):
        return None        # the audience cannot be resolved


_gone = _Hub()
if fanout is None:
    check("a vanished chat still publishes to the originating socket",
          False, "server/fanout.py does not exist yet")
else:
    try:
        n = fanout.publish_user(_ChatGoneStore(), _gone, None,
                                {"chat_id": x_chat, "type": "identity_updated",
                                 "payload": {}})
        check("a vanished chat still publishes to the originating socket",
              _gone.sent == [(x_chat, "identity_updated")] and n == 1,
              str(_gone.sent))
    except Exception as exc:  # noqa: BLE001
        check("a vanished chat still publishes to the originating socket",
              False, repr(exc))

_broken = _Hub()
if fanout is None:
    check("a failed audience read still publishes to the originating chat",
          False, "server/fanout.py does not exist yet")
    check("an unresolvable audience with no chat to fall back to sends"
          " nothing", False, "server/fanout.py does not exist yet")
else:
    try:
        n = fanout.publish_user(_ChatsListBroken(), _broken, uid,
                            {"chat_id": x_chat, "type": "identity_updated",
                             "payload": {}})
        check("a failed audience read still publishes to the originating chat",
              _broken.sent == [(x_chat, "identity_updated")] and n == 1,
              str(_broken.sent))
    except Exception as exc:  # noqa: BLE001
        check("a failed audience read still publishes to the originating chat",
              False, repr(exc))
    try:
        check("an unresolvable audience with no chat to fall back to sends"
              " nothing",
              fanout.publish_user(_ChatsListBroken(), _Hub(), uid,
                                  {"type": "identity_updated"}) == 0, "")
    except Exception as exc:  # noqa: BLE001
        check("an unresolvable audience with no chat to fall back to sends"
              " nothing", False, repr(exc))

# --- a fenced write must not broadcast an identity the DB never committed ---
# gh #97/#110 put a write fence around updates. identity.set writes through
# settings_put, which IS decorated (server/storage/settings.py:122), so during
# an update the write is refused. The frame must stay silent then: broadcasting
# an uncommitted name would flip every surface to a value the DB rejected and
# heal it back on the next /api/me -- the unexplained flip-flop the reviewer
# named. This pins WHY it is silent: the emit is gated on the tool's own ok,
# and tools.execute turns the fence refusal into ok=False.
class _FencedSettings:
    """identity.set writes the name through set_agent_name, which carries
    @_rolls_back (server/storage/settings.py:382) and is therefore the fence's
    enforcement seam -- during an update it refuses with WriteFencedError."""

    def set_agent_name(self, user_id, name):
        from server.db import WriteFencedError
        raise WriteFencedError("updates in progress")

    def settings_put(self, user_id, fields):
        from server.db import WriteFencedError
        raise WriteFencedError("updates in progress")

    def settings_get(self, user_id):
        raise AssertionError("settings_get must not run: the write refused")

    def chat_owner(self, chat_id):
        return uid

    def chats_list(self, user_id, include_internal=False):
        raise AssertionError("fan-out must not run: nothing changed")


_before = deps.store.settings_get(uid).get("agent_name")
try:
    ok_f, out_f = tools.execute(uid, "identity.set", {"name": "Ghost"},
                                _FencedSettings(), None,
                                dict(deps.store.settings_get(uid)), x_chat)
except Exception as exc:  # noqa: BLE001
    ok_f, out_f = False, repr(exc)
check("a fenced identity.set returns ok=False and never reaches the fan-out",
      ok_f is False and "WriteFenced" in str(out_f), str(out_f)[:120])
check("a refused identity write leaves the stored name untouched",
      deps.store.settings_get(uid).get("agent_name") == _before,
      str(deps.store.settings_get(uid).get("agent_name")))

# --- the log fields are ids, not free text (CodeQL: log injection) ----------
if fanout is None:
    for _n in ("_logsafe keeps an integer id readable",
               "_logsafe cannot forge a second log line",
               "publish_user with no audience sends nothing"):
        check(_n, False, "server/fanout.py does not exist yet")
else:
    try:
        check("_logsafe keeps an integer id readable",
              fanout._logsafe(7) == "7" and fanout._logsafe("42") == "42",
              f"{fanout._logsafe(7)!r} {fanout._logsafe('42')!r}")
        check("_logsafe cannot forge a second log line",
              "\n" not in fanout._logsafe("1\nERROR forged")
              and fanout._logsafe(["x"]) == "<not-an-id>",
              repr(fanout._logsafe("1\nERROR forged")))
        check("publish_user with no audience sends nothing",
              fanout.publish_user(deps.store, deps.hub, None,
                                  {"type": "identity_updated"}) == 0, "")
    except Exception as exc:  # noqa: BLE001
        check("_logsafe keeps an integer id readable", False, repr(exc))
        check("_logsafe cannot forge a second log line", False, repr(exc))
        check("publish_user with no audience sends nothing", False, repr(exc))

for c in (sock_x, sock_y, sock_bela):
    try:
        c.close()
    except Exception:  # noqa: BLE001
        pass

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
