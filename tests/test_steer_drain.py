"""Engine.steer_drain guard rules (gh #240): what may join a running turn.

Expected values, written before running (queue = FIFO list of items):
1. leading plain user items are taken in order and echoed once each with qid;
2. an item with attachments stops the drain and stays queued, with everything
   behind it (FIFO is never broken);
3. an engine-sourced item at the head is not taken;
4. a paused agent drains nothing;
5. another user's item is not taken;
6. the loop never lets a subagent (depth>0) drain the parent's queue.
Script-style PASS/FAIL, in-process temp store.
"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbsd-", dir=os.environ.get("TMPDIR"))
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db", TROUBADOUR_SANDBOX_ROOT=TMP + "/sand")
sys.path.insert(0, ROOT)

from server.bus import Hub  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


class Box:
    def ensure(self, uid):
        return None


store = Store(TMP + "/d.db")
uid = store.create_user("sd@t.co", "secret1")
other = store.create_user("sd2@t.co", "secret1")
eng = Engine(store=store, manager=Box(), hub=Hub())
chat = store.assistant_chat(uid)


def item(qid, text, **kw):
    d = {"qid": qid, "user_id": uid, "text": text, "source": "user", "label": None,
         "attachments": [], "note": None}
    d.update(kw)
    return d


def echoes():
    return [(e["payload"].get("text"), e["payload"].get("qid"))
            for e in store.events_after(chat, 0) if e["type"] == "user_message"]


eng._queue[chat] = [item(1, "one"), item(2, "two")]
got = eng.steer_drain(uid, chat)
check("leading plain user items drain in order", got == ["one", "two"], got)
check("each is echoed once with its qid", echoes() == [("one", 1), ("two", 2)], echoes())
check("queue is empty afterwards", not eng._queue.get(chat), eng._queue.get(chat))

eng._queue[chat] = [item(3, "plain"), item(4, "with file", attachments=[9]), item(5, "after")]
got = eng.steer_drain(uid, chat)
check("an attachment item stops the drain", got == ["plain"], got)
check("attachment item and the one behind it stay queued in order",
      [i["text"] for i in eng._queue[chat]] == ["with file", "after"], eng._queue[chat])

eng._queue[chat] = [item(6, "engine says", source="engine"), item(7, "user")]
check("an engine-sourced head item is not taken", eng.steer_drain(uid, chat) == [])
check("and nothing behind it jumps ahead", len(eng._queue[chat]) == 2)

eng._queue[chat] = [item(8, "someone else", user_id=other)]
check("another user's item is not taken", eng.steer_drain(uid, chat) == [])

eng._queue[chat] = [item(9, "while paused")]
orig = store.paused
store.paused = lambda u: True
check("a paused agent drains nothing", eng.steer_drain(uid, chat) == [])
store.paused = orig
check("paused item is still queued", len(eng._queue[chat]) == 1)

src = open(os.path.join(ROOT, "agentcore", "loop.py")).read()
check("loop drains only for depth 0 (subagents never touch the parent queue)",
      "steer is not None and not depth" in src)

bad = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(bad)}")
sys.exit(1 if bad else 0)
