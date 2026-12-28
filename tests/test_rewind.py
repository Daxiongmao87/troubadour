"""#258: rewinding a chat for Edit & resend / Regenerate.

Expected values, written before running:

A. agentcore.rewind.drop_rewound
  1. one rewind {from_seq: 2} at seq 6 withdraws seq 3-5, keeps 1, 2, 6+;
  2. two disjoint rewinds withdraw both ranges; overlapping ranges
     withdraw their union; a rewind inside an earlier withdrawn range
     is itself withdrawn;
  3. no rewind: the list comes back unchanged (same rows, same order).
B. fold._replay (the model view every turn is built from)
  4. after a rewind the withdrawn user/assistant text is absent and a
     system message carrying REWIND_NOTE sits where the rewind is;
  5. a summary written inside a withdrawn range does not window the
     replay (the older summary, or none, does);
  6. the compaction read honours the same skip (fold.py uses
     drop_rewound there too) -- checked by source, not by a fold run.
C. Engine.rewind (real Engine, real Store, run_turn replaced by a probe
   that records the replay the model would receive and answers)
  7. mode=edit: one rewind row {from_seq: to_seq-1}, then the new
     user_message; the model view has the new text, not the old text
     nor the old reply, and the note;
  8. mode=regen: rewind {from_seq: to_seq}, NO second user_message row
     for the kept text; the model view ends with exactly one copy of
     the kept user message (then the note), without the old reply;
  9. refusals, nothing written: another user's chat (LookupError), a seq
     that is an assistant row (LookupError), busy chat (409), queued
     message (409), paused agent (409), target at or before the newest
     summary's covers_to (409), empty edit (400), foreign attachment
     (400), bad mode (400).
D. agentcore/tools.py chat.read / chat.recall / chat.read_at
  10. withdrawn rows are not returned; kept rows and the cursor still are;
      a withdrawn chat.read_at handle reads like a missing one; chat.recall
      passes a page made only of withdrawn rows in one call; chat.read
      pages that hit the size cap show each kept row once (10f/10g, #280).
E. server/acceptance.py turn_events
  11. after a regen it holds the new turn's rows, not the withdrawn turn's.
  (9j/9k: a non-string text or non-list attachments answers 400.
   9l/9m: an attachment id must be an integer, on a rewind and a send.)
Script-style PASS/FAIL, exit non-zero on any FAIL.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbrw-", dir=os.environ.get("TMPDIR"))
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db", TROUBADOUR_SANDBOX_ROOT=TMP + "/sand")
sys.path.insert(0, ROOT)

import agentcore.loop as loop  # noqa: E402
from agentcore import fold, tools  # noqa: E402
from agentcore.rewind import REWIND_NOTE, drop_rewound  # noqa: E402
from server.bus import Hub  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402
from server.engine_rewind import RewindRefused  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def until(pred, secs=5.0):
    end = time.time() + secs
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


def ev(seq, type="user_message", **payload):
    return {"id": seq, "chat_id": 1, "seq": seq, "type": type, "payload": payload}


# --- A ------------------------------------------------------------------------
rows = [ev(i) for i in range(1, 6)] + [ev(6, "rewind", from_seq=2), ev(7), ev(8)]
check("1 one rewind withdraws (from_seq, rewind.seq)",
      [e["seq"] for e in drop_rewound(rows)] == [1, 2, 6, 7, 8])
rows = ([ev(i) for i in range(1, 4)] + [ev(4, "rewind", from_seq=1)]
        + [ev(i) for i in range(5, 8)] + [ev(8, "rewind", from_seq=5), ev(9)])
check("2a disjoint rewinds withdraw both ranges",
      [e["seq"] for e in drop_rewound(rows)] == [1, 4, 5, 8, 9])
rows = ([ev(i) for i in range(1, 5)] + [ev(5, "rewind", from_seq=3), ev(6)]
        + [ev(7, "rewind", from_seq=1), ev(8)])
check("2b a rewind inside a later rewind's range is withdrawn; union holds",
      [e["seq"] for e in drop_rewound(rows)] == [1, 7, 8])
plain = [ev(i) for i in range(1, 5)]
check("3 no rewind: unchanged", drop_rewound(plain) == plain)


# --- B and C setup -------------------------------------------------------------
class Box:
    def ensure(self, uid):
        return None


store = Store(TMP + "/d.db")
uid = store.create_user("rw@t.co", "secret1")
other = store.create_user("rw2@t.co", "secret1")
for u in (uid, other):
    store.settings_put(u, {"base_url": "http://x/v1", "model": "m"})
eng = Engine(store=store, manager=Box(), hub=Hub())
seen: list[list] = []


def probe(user_id, chat_id, text, *, store, emit, **kw):
    """Stand-in for run_turn: what the model would get, then a reply."""
    msgs, _ride, _summary = fold._replay(store, chat_id)
    seen.append(msgs)
    emit("assistant_message", {"text": f"answer to {text}"})


loop.run_turn = probe


def chat_with(n=2, user=uid):
    cid = store.chat_create(user, "rewind test")
    cid = cid["id"] if isinstance(cid, dict) else cid
    for i in range(1, n + 1):
        store.events_append(cid, "user_message", {"text": f"question {i}"})
        store.events_append(cid, "assistant_message", {"text": f"reply {i}"})
    return cid


def seq_of(cid, type, text):
    return next(e["seq"] for e in store.events_after(cid, 0)
                if e["type"] == type and e["payload"].get("text") == text)


def contents(msgs):
    return [str(m.get("content")) for m in msgs]


# --- B --------------------------------------------------------------------------
cid = chat_with(3)
s2 = seq_of(cid, "user_message", "question 2")
store.events_append(cid, "rewind", {"from_seq": s2 - 1, "to_seq": s2, "mode": "edit"})
msgs, _r, _s = fold._replay(store, cid)
c = contents(msgs)
check("4 replay drops withdrawn turns and carries the note where the rewind is",
      "question 1" in c and "reply 1" in c and not any("question 2" in x or "reply 2" in x
                                                       or "question 3" in x for x in c)
      and c[-1] == REWIND_NOTE, c)

cid = chat_with(2)
s2 = seq_of(cid, "user_message", "question 2")
store.events_append(cid, "summary", {"text": "SUMMARY INSIDE", "covers_to": s2})
store.events_append(cid, "rewind", {"from_seq": s2 - 1, "to_seq": s2, "mode": "edit"})
msgs, _r, summary = fold._replay(store, cid)
check("5 a summary inside a withdrawn range does not window the replay",
      summary is None and "question 1" in contents(msgs), (summary, contents(msgs)))
src = open(os.path.join(ROOT, "agentcore", "fold.py")).read()
check("6 the compaction read uses drop_rewound too",
      "drop_rewound(store.events_after(chat_id, covers))" in src)

# --- C: edit --------------------------------------------------------------------
cid = chat_with(2)
s2 = seq_of(cid, "user_message", "question 2")
seen.clear()
out = eng.rewind(uid, cid, s2, "edit", text="question 2, fixed")
until(lambda: not eng.is_busy(cid))
rows_ = store.events_after(cid, 0)
types = [(e["type"], e["payload"].get("text")) for e in rows_ if e["seq"] > s2 + 1]
rw = [e for e in rows_ if e["type"] == "rewind"]
c = contents(seen[0]) if seen else []
check("7a edit stores one rewind {from_seq: to_seq-1} and the new user message",
      len(rw) == 1 and rw[0]["payload"]["from_seq"] == s2 - 1 and out["mode"] == "edit"
      and ("user_message", "question 2, fixed") in types, types)
check("7b edit: the model view has the new text, not the old text or reply, plus the note",
      "question 2, fixed" in c and "question 2" not in c and "reply 2" not in c
      and REWIND_NOTE in c and "question 1" in c, c)
check("7c edit: nothing was deleted (old rows still stored)",
      any(e["payload"].get("text") == "reply 2" for e in rows_))

# --- C: regen -------------------------------------------------------------------
cid = chat_with(2)
s2 = seq_of(cid, "user_message", "question 2")
seen.clear()
eng.rewind(uid, cid, s2, "regen")
until(lambda: not eng.is_busy(cid))
rows_ = store.events_after(cid, 0)
users = [e for e in rows_ if e["type"] == "user_message" and e["payload"].get("text") == "question 2"]
rw = [e for e in rows_ if e["type"] == "rewind"]
c = contents(seen[0]) if seen else []
check("8a regen stores rewind {from_seq: to_seq} and no second user_message row",
      len(rw) == 1 and rw[0]["payload"]["from_seq"] == s2 and len(users) == 1, (rw, len(users)))
check("8b regen: one copy of the kept message, then the note, no old reply",
      c.count("question 2") == 1 and c[-2:] == ["question 2", REWIND_NOTE] and "reply 2" not in c, c)
check("8c regen: the new answer is stored after the rewind",
      rows_[-1]["type"] == "assistant_message" and rows_[-1]["seq"] > rw[0]["seq"], rows_[-1])


# --- C: refusals ----------------------------------------------------------------
def refused(fn, want):
    cid_ = fn.__defaults__[0] if fn.__defaults__ else None
    before = len(store.events_after(cid_, 0)) if cid_ else None
    try:
        fn()
    except LookupError:
        got = "lookup"
    except RewindRefused as exc:
        got = exc.status
    else:
        got = "accepted"
    after = len(store.events_after(cid_, 0)) if cid_ else None
    return got == want and before == after, (got, before, after)


cid = chat_with(2)
s2 = seq_of(cid, "user_message", "question 2")
a2 = seq_of(cid, "assistant_message", "reply 2")
ok, d = refused(lambda c=cid: eng.rewind(other, c, s2, "regen"), "lookup")
check("9a another user's chat is refused, nothing written", ok, d)
ok, d = refused(lambda c=cid: eng.rewind(uid, c, a2, "regen"), "lookup")
check("9b an assistant row is not a rewind target", ok, d)
ok, d = refused(lambda c=cid: eng.rewind(uid, c, s2, "sideways"), 400)
check("9c a bad mode is refused", ok, d)
ok, d = refused(lambda c=cid: eng.rewind(uid, c, s2, "edit", text="   "), 400)
check("9d an empty edit is refused", ok, d)
foreign = store.attachment_add(other, store.assistant_chat(other), "x.txt", "text/plain", 1, "x.txt")
ok, d = refused(lambda c=cid: eng.rewind(uid, c, s2, "edit", text="hi", attachments=[foreign["id"]]), 400)
check("9e another user's attachment is refused", ok, d)
with eng._lock:
    eng._busy.add(cid)
ok, d = refused(lambda c=cid: eng.rewind(uid, c, s2, "regen"), 409)
with eng._lock:
    eng._busy.discard(cid)
check("9f a busy chat is refused with 409 (the turn is not stopped)", ok, d)
with eng._lock:
    eng._queue[cid] = [{"qid": 1, "user_id": uid, "text": "later"}]
ok, d = refused(lambda c=cid: eng.rewind(uid, c, s2, "regen"), 409)
with eng._lock:
    eng._queue.pop(cid, None)
check("9g a chat with queued messages is refused with 409", ok, d)
store.events_append(cid, "summary", {"text": "S", "covers_to": s2})
ok, d = refused(lambda c=cid: eng.rewind(uid, c, s2, "regen"), 409)
check("9h a message already summarised cannot be rewound", ok, d)
cid = chat_with(1)
s1 = seq_of(cid, "user_message", "question 1")
store.settings_put(uid, {"paused": True})
ok, d = refused(lambda c=cid: eng.rewind(uid, c, s1, "regen"), 409)
check("9i a paused agent is refused", ok and store.paused(uid), d)
store.settings_put(uid, {"paused": False})
cid = chat_with(1)
s1 = seq_of(cid, "user_message", "question 1")
ok, d = refused(lambda c=cid: eng.rewind(uid, c, s1, "edit", text=5), 400)
check("9j a non-string edit text is refused with 400, nothing written", ok and cid not in eng._busy, d)
ok, d = refused(lambda c=cid: eng.rewind(uid, c, s1, "edit", text="x", attachments=7), 400)
check("9k a non-list attachments value is refused with 400", ok and cid not in eng._busy, d)
# gh #660: the id check a normal send shares with a rewind
mine = store.attachment_add(uid, cid, "m.txt", "text/plain", 1, "m.txt")["id"]
got = {repr(a): eng.own_attachments(uid, [a]) for a in (mine, True, mine + 0.9, str(mine), 10 ** 30)}
check("9l own_attachments takes an integer id and no look-alike of it",
      [bool(v) for v in got.values()] == [True, False, False, False, False]
      and all(v is None for v in list(got.values())[1:]), got)
n = len(store.events_after(cid, 0))
eng.submit_user_message(uid, cid, "hi", attachments=[True])
tail = store.events_after(cid, 0)[n:]
check("9m a normal send with attachment id true stores the error and no message",
      [(e["type"], e["payload"].get("text")) for e in tail] == [("error", "attachment not found")]
      and cid not in eng._busy, tail)

# --- D --------------------------------------------------------------------------
cid = chat_with(3)
s2 = seq_of(cid, "user_message", "question 2")
store.events_append(cid, "rewind", {"from_seq": s2 - 1, "to_seq": s2, "mode": "edit"})
ok, txt = tools._chat_read(store, uid, {"chat_id": cid})
check("10a chat.read omits withdrawn rows and keeps the rest",
      ok and "question 1" in txt and "question 2" not in txt and "reply 3" not in txt
      and "next_after=" in txt, txt)
ok, txt = tools._chat_recall(store, uid, {"chat_id": cid, "query": "reply"})
check("10b chat.recall omits withdrawn rows", ok and "reply 1" in txt
      and "reply 2" not in txt and "reply 3" not in txt, txt)
r2 = seq_of(cid, "assistant_message", "reply 2")
ok, txt = tools._chat_read_at(store, uid, {"refs": [f"{cid}:{r2}"]})
ok1, txt1 = tools._chat_read_at(store, uid, {"refs": [f"{cid}:{s2 - 1}"]})
check("10c chat.read_at answers a withdrawn handle like a missing one; a kept one reads",
      "reply 2" not in str(txt) and "reply 1" in str(txt1), f"{txt!r} | {txt1!r}")

# 10d: a page made only of withdrawn rows is passed over in one call
import re  # noqa: E402
cid = store.chat_create(uid, "long regen")["id"]
q = store.events_append(cid, "user_message", {"text": "item question"})["seq"]
for i in range(tools._RECALL_ROWS + 50):
    store.events_append(cid, "assistant_message", {"text": f"item old {i}"})
store.events_append(cid, "rewind", {"from_seq": q, "to_seq": q, "mode": "regen"})
store.events_append(cid, "assistant_message", {"text": "item fresh"})
after, calls, found, pages = 0, 0, False, []
while calls < 5 and not found:
    ok, txt = tools._chat_recall(store, uid, {"chat_id": cid, "query": "item", "after": after})
    calls += 1
    pages.append(txt)
    found = "item fresh" in txt
    after = int(re.search(r"next_after=(\d+)", txt).group(1))
check("10d chat.recall reaches the answer after a 250-row withdrawn stretch in a few calls",
      found and calls <= 3, f"calls={calls} found={found}")
check("10e no withdrawn row was returned on any page", not any("item old" in t for t in pages), pages[-1][-200:])

# 10f/10g (#280): chat.read pages that hit the size cap resume after the
# last row they showed. The cursor was rows[len(lines) - 1], an index by
# shown-line count into all fetched rows, so every skipped row (withdrawn,
# tool_call, status) moved it back and the next page repeated lines.
cid = store.chat_create(uid, "capped read")["id"]
q = store.events_append(cid, "user_message", {"text": "read question"})["seq"]
for i in range(30):
    store.events_append(cid, "assistant_message", {"text": f"read old {i}"})
store.events_append(cid, "rewind", {"from_seq": q, "to_seq": q, "mode": "regen"})
for i in range(120):
    store.events_append(cid, "assistant_message", {"text": f"keep {i:03d} " + "x" * 260})
    store.events_append(cid, "status", {"state": "idle"})
after, shown, capped_pages = 0, [], 0
for _ in range(20):
    ok, txt = tools._chat_read(store, uid, {"chat_id": cid, "after": after})
    body = txt.splitlines()
    shown += [ln.split()[2] for ln in body if ln.startswith("assistant: keep ")]
    shown += ["old"] * sum(ln.startswith("assistant: read old") for ln in body)
    capped_pages += len(body) > 40
    nxt = int(re.search(r"next_after=(\d+)", txt).group(1))
    if "more=false" in txt or nxt == after:
        break
    after = nxt
want = [f"{i:03d}" for i in range(120)]
check("10f chat.read across capped pages shows each kept row exactly once, in order",
      shown == want and capped_pages >= 2,
      f"pages_capped={capped_pages} shown={len(shown)} unique={len(set(shown))} "
      f"first_repeat={next((x for i, x in enumerate(shown) if x in shown[:i]), None)}")
check("10g no withdrawn row was shown on any chat.read page", "old" not in shown, shown[:5])

# 11: acceptance.turn_events after a regen holds the new turn only
from server import acceptance  # noqa: E402
cid = store.chat_create(uid, "acceptance regen")["id"]
q = store.events_append(cid, "user_message", {"text": "do it"})["seq"]
store.events_append(cid, "tool_call", {"call_id": "old", "name": "shell", "arguments": "{}"})
store.events_append(cid, "rewind", {"from_seq": q, "to_seq": q, "mode": "regen"})
store.events_append(cid, "tool_call", {"call_id": "new", "name": "shell", "arguments": "{}"})
ids = [e["payload"].get("call_id") for e in acceptance.turn_events(store, cid) if e["type"] == "tool_call"]
check("11 acceptance.turn_events after a regen counts the new turn's calls, not the withdrawn one's",
      ids == ["new"], ids)

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
sys.exit(1 if fails else 0)
