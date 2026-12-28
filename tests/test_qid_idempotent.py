"""Retry re-sends the same client qid; the server must not run it twice (#251).

Expected values, written before running (chat is busy so sends queue):
1. a qid already queued in the chat is a no-op: still one queue item, and the
   queued frame is re-emitted with that qid and text;
2. a qid already stored as a user_message is a no-op: no new user_message,
   an unqueued frame retires the pending row;
3. that holds for any send carrying the qid (no client flag is needed);
4. a different qid, and the same qid in another chat, are processed normally;
5. an engine-sourced message is never de-duplicated by qid;
6. (#263) a re-told queued frame for a message with attachments equals the
   original queued frame, attachments included.
Script-style PASS/FAIL, in-process temp store.
"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbqid-", dir=os.environ.get("TMPDIR"))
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
uid = store.create_user("qi@t.co", "secret1")
hub = Hub()
frames = []
hub.publish = lambda cid, row: frames.append((cid, row["type"], row["payload"]))
eng = Engine(store=store, manager=Box(), hub=hub)
chat = store.assistant_chat(uid)
other = store.chat_create(uid, "side")["id"]


def users(cid):
    return [e["payload"] for e in store.events_after(cid, 0) if e["type"] == "user_message"]


eng._busy.add(chat)
eng.submit_user_message(uid, chat, "hello", qid=111)
check("first send is queued", [i["qid"] for i in eng._queue[chat]] == [111])
frames.clear()
eng.submit_user_message(uid, chat, "hello", qid=111)
check("same queued qid stays one queue item", len(eng._queue[chat]) == 1, eng._queue[chat])
check("and the queued frame is re-emitted",
      frames == [(chat, "queued", {"qid": 111, "text": "hello"})], frames)

# #263: a queued message with an attachment is re-told with it, like the
# original queued frame (engine.py's `if atts:` guard)
aid = store.attachment_add(uid, chat, "a.png", "image/png", 3, "a.png")["id"]
frames.clear()
eng.submit_user_message(uid, chat, "with pic", attachments=[aid], qid=333)
first = [p for c, t, p in frames if t == "queued"]
frames.clear()
eng.submit_user_message(uid, chat, "with pic", attachments=[aid], qid=333)
again = [p for c, t, p in frames if t == "queued"]
check("a re-told queued frame equals the original, attachments included",
      len(first) == 1 and again == first and first[0].get("attachments"), (first, again))
eng._queue[chat] = [i for i in eng._queue[chat] if i["qid"] != 333]  # later checks expect [111]

store.events_append(chat, "user_message", {"text": "stored one", "qid": 222})
frames.clear()
eng.submit_user_message(uid, chat, "stored one", qid=222)
check("retry of a stored qid is not queued", [i["qid"] for i in eng._queue[chat]] == [111])
check("and stores no second user_message", len(users(chat)) == 1, users(chat))
check("and an unqueued frame retires the row",
      frames == [(chat, "unqueued", {"qid": 222})], frames)

eng.submit_user_message(uid, chat, "stored one", qid=222)
check("the stored qid sent again is still a no-op",
      [i["qid"] for i in eng._queue[chat]] == [111] and len(users(chat)) == 1)

eng.submit_user_message(uid, chat, "another", qid=333)
check("a different qid is processed",
      [i["qid"] for i in eng._queue[chat]] == [111, 333])

if other is not None:
    eng._busy.add(other)
    eng.submit_user_message(uid, other, "stored one", qid=222)
    check("the same qid in another chat is processed",
          [i["qid"] for i in eng._queue.get(other, [])] == [222])

eng.submit_user_message(uid, chat, "by engine", source="engine", qid=111)
check("an engine-sourced message is never de-duplicated by qid",
      [i["qid"] for i in eng._queue[chat]].count(111) == 2, eng._queue[chat])

bad = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(bad)}")
sys.exit(1 if bad else 0)
