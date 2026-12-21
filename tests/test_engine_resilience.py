"""A chat can always be unstuck (reliability audit E-1, E-2, E-3).

Four defects in how a conversation is started, gated and recovered,
each pinned at the layer where it lived:

  E-4  engine.gate() returned "deny" for EVERY decision. resolve_approval
       pops the pending slot, so the gate's own later pop found nothing
       and fell through to its default. Allow, Allow-always and Deny all
       reached the agent as a denial: no approved tool ever ran. (The
       e2e suite only asserted that SOME assistant message followed, so
       it passed.) The gate now holds its own slot and reads the answer
       from it.

  E-1  engine.submit_user_message claims the chat as busy BEFORE it
       echoes the user message and spawns the turn thread. If either
       raised (a locked database, thread exhaustion) the claim was never
       released: every later message queued forever behind a turn that
       did not exist. A failed start now releases the claim, tells the
       user, and the next message runs.
  E-2  engine.gate() blocked on a bare Event.wait(). Stop only signals
       the turn's stop Event, which nothing in the gate watched, so a
       turn waiting on an approval ignored Stop and the Stop button did
       nothing. The gate now watches the stop Event: Stop denies the
       pending approval, closes its card, and ends the turn.
  E-3  a restart kills every waiting gate, but the approvals rows stayed
       ``pending`` for ever: the Approvals tab and the page title
       counted work that could never run, and Allow did nothing.
       Store boot now closes them as ``expired``, resolves the card in
       the transcript, and clears the Feed row that pointed at them.

Script-style like the other tests/: PASS/FAIL per check, non-zero exit
on any FAIL. In-process: temp store, stub sandbox, scripted turn.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tber-", dir=os.environ.get("TMPDIR"))
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand")
sys.path.insert(0, ROOT)

import agentcore.loop as loop  # noqa: E402
from server.bus import Hub  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


def until(pred, secs: float = 4.0) -> bool:
    """Poll ``pred`` until true or ``secs`` pass (a deadline, always)."""
    end = time.time() + secs
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


class Box:
    def ensure(self, uid):
        return None


def build(path: str):
    store = Store(path)
    uid = store.create_user("er@t.co", "secret1")
    store.settings_put(uid, {"base_url": "http://x/v1", "model": "m"})
    eng = Engine(store=store, manager=Box(), hub=Hub())
    return store, uid, eng, store.assistant_chat(uid)


def types_of(store, chat):
    return [e["type"] for e in store.events_after(chat, 0)]


# --- E-4: the decision reaches the waiting turn -------------------------------
def answer(decision: str) -> str:
    """Gate in a thread, resolve it as the user would, return what the
    turn was told."""
    store_, uid_, eng_, chat_ = build(TMP + f"/d-{decision}.db")
    got: list[str] = []
    t = threading.Thread(target=lambda: got.append(
        eng_.gate(uid_, chat_, "shell", "write", {"cmd": "x"}, "p")),
        daemon=True)
    t.start()
    until(lambda: any(a["status"] == "pending"
                      for a in store_.approvals_list(uid_)))
    aid_ = store_.approvals_list(uid_)[0]["id"]
    eng_.resolve_approval(uid_, aid_, decision)
    t.join(3)
    return got[0] if got else "(gate never returned)"


for d in ("allow_once", "always", "deny"):
    told = answer(d)
    check(f"E-4 {d} reaches the turn as {d}", told == d, told)


def immediate_answer():
    """J04-E01: Approvals can see the row before approvals_create returns."""
    db, user, engine, cid = build(TMP + "/immediate.db")
    create = db.approvals_create
    attempted = threading.Event()
    answers = []

    class ObservedLock:
        def __init__(self):
            self.lock = getattr(engine, "_approval_publication", threading.Lock())

        def __enter__(self):
            if threading.current_thread() is resolver:
                attempted.set()
            self.lock.acquire()

        def __exit__(self, *exc):
            self.lock.release()

    def resolve():
        try:
            engine.resolve_approval(user, db.approvals_list(user)[0]["id"], "allow_once")
        finally:
            attempted.set()

    resolver = threading.Thread(target=resolve, daemon=True)

    def pause_after_commit(*args):
        aid = create(*args)
        resolver.start()
        # Resume when resolution contends for publication or already finished.
        assert until(attempted.is_set)
        return aid

    engine._approval_publication = ObservedLock()
    db.approvals_create = pause_after_commit
    turn = threading.Thread(target=lambda: answers.append(
        engine.gate(user, cid, "shell", "write", {"cmd": "x"}, "p")), daemon=True)
    turn.start()
    assert until(lambda: resolver.ident is not None)
    turn.join(3)
    resolver.join(3)
    check("E-4 immediate answer reaches the waiting turn", answers == ["allow_once"])
    check("E-4 request precedes resolution", types_of(db, cid) ==
          ["approval_request", "approval_resolved"])


immediate_answer()

# --- E-1: a failed start releases the claim ---------------------------------
def quick_turn(user_id, chat_id, text, *, store, sandbox, cfg, emit, gate,
               depth=0):
    emit("assistant_message", {"text": f"echo: {text}"})


loop.run_turn = quick_turn
store, uid, eng, chat = build(TMP + "/a.db")
real_emit = eng.emit
state = {"fail": 1}


def flaky(chat_id, type, payload):
    if type == "user_message" and state["fail"]:
        state["fail"] -= 1
        raise sqlite3.OperationalError("database is locked")
    return real_emit(chat_id, type, payload)


eng.emit = flaky
raised = None
try:
    eng.submit_user_message(uid, chat, "first")
except Exception as exc:  # noqa: BLE001
    raised = exc
check("E-1 a failed start does not leave the chat busy",
      not eng.is_busy(chat), f"busy={eng.is_busy(chat)} raised={raised!r}")
check("E-1 the failed start does not crash the caller", raised is None,
      repr(raised))
eng.submit_user_message(uid, chat, "second")
check("E-1 the next message runs and completes",
      until(lambda: "assistant_message" in types_of(store, chat)
            and not eng.is_busy(chat)), str(types_of(store, chat)))
check("E-1 nothing is stuck in the queue", eng.queued(uid, chat) == [])

# --- E-2: Stop ends a turn that waits on an approval -------------------------
decisions: list[str] = []


def gated_turn(user_id, chat_id, text, *, store, sandbox, cfg, emit, gate,
               depth=0):
    d = gate("shell", "write", {"cmd": "rm x"}, "shell rm x")
    decisions.append(d)
    emit("assistant_message", {"text": f"decision={d}"})


loop.run_turn = gated_turn
store, uid, eng, chat = build(TMP + "/b.db")
eng.submit_user_message(uid, chat, "do the thing")
pending = until(lambda: any(a["status"] == "pending"
                            for a in store.approvals_list(uid)))
check("E-2 setup: the turn is waiting on an approval", pending)
check("E-2 setup: the chat is busy", eng.is_busy(chat))
check("E-2 Stop reports that a turn was running",
      eng.stop(uid, chat) is True)
freed = until(lambda: not eng.is_busy(chat), 3.0)
check("E-2 Stop frees the chat within 3 s", freed,
      f"busy={eng.is_busy(chat)}")
check("E-2 the gate answered deny", decisions == ["deny"], str(decisions))
row = store.approvals_list(uid)[0]
check("E-2 the approval row is closed, not pending",
      row["status"] == "resolved" and row["decision"] == "deny", str(row))
tys = types_of(store, chat)
check("E-2 the transcript closes the card",
      "approval_resolved" in tys, str(tys))
check("E-2 no second approval is raised and the turn ended",
      len(store.approvals_list(uid)) == 1 and "assistant_message" in tys,
      str(tys))

# --- E-3: a restart expires approvals nobody can answer ----------------------
store, uid, eng, chat = build(TMP + "/c.db")
aid = store.approvals_create(uid, chat, "shell", "write", {"cmd": "x"}, "p")
store.events_append(chat, "approval_request",
                    {"approval_id": aid, "tool": "shell", "class": "write",
                     "args": {"cmd": "x"}, "purpose": "p"})
store.feed_add(uid, "needs_you", "Approval needed: shell", "p",
               chat_id=chat, important=True, ref_id=aid)
done_id = store.approvals_create(uid, chat, "fs.write", "write", {}, "q")
store.approvals_set(done_id, "allow_once")
before = store.feed_unseen(uid)
store2 = Store(TMP + "/c.db")          # the "restart"
rows = {a["id"]: a for a in store2.approvals_list(uid)}
check("E-3 the orphaned approval is no longer pending",
      rows[aid]["status"] == "resolved", str(rows[aid]))
check("E-3 it is marked expired, not denied by a person",
      rows[aid]["decision"] == "expired", str(rows[aid]))
check("E-3 an approval that was decided stays as decided",
      rows[done_id]["decision"] == "allow_once", str(rows[done_id]))
resolved = [e for e in store2.events_after(chat, 0)
            if e["type"] == "approval_resolved"]
check("E-3 the transcript card resolves to expired",
      len(resolved) == 1
      and resolved[0]["payload"].get("decision") == "expired"
      and resolved[0]["payload"].get("approval_id") == aid,
      str(resolved))
check("E-3 the Feed row that pointed at it is cleared",
      before == 1 and store2.feed_unseen(uid) == 0,
      f"{before} -> {store2.feed_unseen(uid)}")
n = len(store2.events_after(chat, 0))
store3 = Store(TMP + "/c.db")          # a second boot heals nothing new
check("E-3 healing is idempotent", len(store3.events_after(chat, 0)) == n,
      f"{n} -> {len(store3.events_after(chat, 0))}")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
