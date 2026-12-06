"""Write fence: the #110 review-triage tests, round 9 (#97).

Round 9 (chatgpt-codex-connector 2026-12-06T07:38:24Z on #110, P2,
server/storage/base.py:411): complete the approval handoff before
refusing ancillary writes. ``Engine.resolve_approval()`` committed the
decision with ``approvals_set()`` and only then cleared the Feed row
with ``feed_mark_seen_ref()`` -- two separate fenced transactions. A
fence landing between them raised ``WriteFencedError`` after the
decision was durable, so the waiting slot was never signaled: the turn
stayed blocked in ``gate()`` while a retry failed with "approval
already resolved". Reproduced here with the real Store: a fence file
set by a live updater child, tripped the moment the approvals UPDATE
executes.

The fix (server/storage/approvals.py, server/storage/feed.py,
server/engine.py): one composed Store write,
``approvals_resolve()``, settles the decision row, the standing grant,
and the Feed seen-mark in a single fenced transaction -- the same
``_commit=False`` composition pattern ``project_add`` uses since round
8 -- and ``resolve_approval()`` calls it instead of the two separate
writes. Either the whole handoff commits (the drain waits on the open
transaction, so the snapshot includes it) and the slot is signaled, or
the whole write is refused before anything commits and the approval
stays pending, so a retry after the fence lifts still works. The
decision write itself is still refused while fenced; no write the
fence exists to block slips through.

Shares the harness helpers of tests/test_write_fence_review110.py.
The core fence tests live in tests/test_write_fence.py.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

from server import write_fence  # noqa: E402
from server.bus import Hub  # noqa: E402
from server.db import Store, WriteFencedError  # noqa: E402
from server.engine import Engine  # noqa: E402
import test_write_fence_review110 as _r110  # noqa: E402

_live_fence_pid = _r110._live_fence_pid
_UnsupportedPlatform = _r110._UnsupportedPlatform
_set_fence = _r110._set_fence

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:160]}]" if detail else ""))


def _run(fn) -> None:
    """Run one test, recording an unsupported-platform skip instead of
    failing when the live-fence pid stand-in is unavailable
    (#110 review, round 7; the guard lives in _r110)."""
    try:
        fn()
    except _UnsupportedPlatform as exc:
        check(f"SKIP {fn.__name__}: {exc}", True)


class _FenceTripConnection:
    """A thread-local connection stand-in that sets a real fence file
    the moment the approvals UPDATE executes -- the exact interleave
    round 9 describes: fence active after the decision write, before
    the ancillary Feed write. Installed as ``store._local.conn``; the
    Store's ``_conn`` property returns it, so every decorated call
    runs through it. The trip fires once."""

    def __init__(self, conn, trip):
        self._real_conn = conn
        self._trip = trip
        self._tripped = False

    def execute(self, sql, parameters=()):
        cur = self._real_conn.execute(sql, parameters)
        if (not self._tripped and isinstance(sql, str)
                and "UPDATE approvals SET status" in sql):
            self._tripped = True
            self._trip()
        return cur

    def executemany(self, sql, seq):
        cur = self._real_conn.executemany(sql, seq)
        if (not self._tripped and isinstance(sql, str)
                and "UPDATE approvals SET status" in sql):
            self._tripped = True
            self._trip()
        return cur

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_real_conn"), name)


def _make_engine(tmp: str):
    """A real Store + Engine on a temp DB, as in test_project_approvals."""
    os.environ.update(TROUBADOUR_DB_PATH=tmp + "/d.db",
                      TROUBADOUR_SANDBOX_ROOT=tmp + "/sand")
    store = Store(tmp + "/d.db")
    uid = store.create_user("r9@t.co", "secret1")
    eng = Engine(store=store, manager=None, hub=Hub())
    return store, eng, uid


def _pending_approval(store, eng, uid):
    """An ordinary-chat approval with a waiting slot and its needs_you
    Feed row, as gate() would leave them."""
    chat_id = store.assistant_chat(uid)
    aid = store.approvals_create(uid, chat_id, "fs.write", "write", {},
                                 "write a file")
    store.feed_add(uid, "needs_you", "Approval needed: fs.write",
                   "write a file", chat_id=chat_id, important=True,
                   ref_id=aid)
    slot = {"event": threading.Event(), "decision": None}
    eng._pending[aid] = slot
    return aid, slot


def _feed_seen(store, uid, aid):
    row = store._conn.execute(
        "SELECT seen_at FROM feed_items WHERE user_id = ? "
        "AND kind = 'needs_you' AND ref_id = ?",
        (uid, aid)).fetchone()
    return row is not None and row["seen_at"] is not None


def test_fence_between_decision_and_feed_does_not_strand_slot() -> None:
    """#110 review, round 9 (Codex P2): a fence landing after the
    decision write but before the Feed seen-mark must not strand the
    waiting slot. Pre-fix this FAILS: resolve_approval raises
    WriteFencedError with the row resolved and the slot unsignaled, and
    a retry fails "approval already resolved". Post-fix the decision,
    the grant and the Feed mark commit in one transaction, so the slot
    is signaled and the Feed row is seen."""
    tmp = tempfile.mkdtemp(prefix="tb-r9-", dir=os.environ.get("TMPDIR"))
    upd_dir = Path(tempfile.mkdtemp(prefix="tb-r9-upd-",
                                    dir=os.environ.get("TMPDIR")))
    live = _live_fence_pid()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    store = eng = None
    try:
        store, eng, uid = _make_engine(tmp)
        aid, slot = _pending_approval(store, eng, uid)
        real_conn = store._conn
        store._local.conn = _FenceTripConnection(
            real_conn,
            lambda: _set_fence(upd_dir, "job-r9", live.pid))
        err = None
        try:
            eng.resolve_approval(uid, aid, "allow_once")
        except Exception as exc:  # noqa: BLE001 - the refusal is the point
            err = exc
        finally:
            store._local.conn = real_conn
        row = store.approvals_get(aid)
        check("fence mid-handoff does not raise out of resolve_approval",
              err is None, repr(err))
        check("...the decision is stored",
              row["decision"] == "allow_once", str(row))
        check("...the waiting slot is signaled with the decision",
              slot["event"].is_set() and slot["decision"] == "allow_once",
              f"set={slot['event'].is_set()} decision={slot['decision']!r}")
        check("...the Feed row is marked seen",
              _feed_seen(store, uid, aid))
        check("...and a retry is not needed (no stranded resolved row)",
              row["status"] == "resolved")
    finally:
        live.kill()
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(upd_dir, ignore_errors=True)


def test_fence_up_before_resolve_refuses_and_retry_succeeds() -> None:
    """#110 review, round 9: a fence already active when resolve_approval
    runs must refuse the whole decision -- the row stays pending, the
    slot stays unsignaled -- and a retry after the fence lifts must
    succeed and signal the slot. The decision write is still refused
    while fenced; nothing the fence exists to block slips through."""
    tmp = tempfile.mkdtemp(prefix="tb-r9-", dir=os.environ.get("TMPDIR"))
    upd_dir = Path(tempfile.mkdtemp(prefix="tb-r9-upd-",
                                    dir=os.environ.get("TMPDIR")))
    live = _live_fence_pid()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    try:
        store, eng, uid = _make_engine(tmp)
        aid, slot = _pending_approval(store, eng, uid)
        _set_fence(upd_dir, "job-r9-prefenced", live.pid)
        err = None
        try:
            eng.resolve_approval(uid, aid, "deny")
        except Exception as exc:  # noqa: BLE001 - the refusal is the point
            err = exc
        check("a fenced resolve_approval raises WriteFencedError",
              isinstance(err, WriteFencedError), repr(err))
        check("...and the approval stays pending",
              store.approvals_get(aid)["status"] == "pending",
              str(store.approvals_get(aid)))
        check("...and the waiting slot is not signaled",
              not slot["event"].is_set())
        write_fence.release_write_fence()
        err = None
        try:
            eng.resolve_approval(uid, aid, "deny")
        except Exception as exc:  # noqa: BLE001 - the retry must succeed
            err = exc
        check("a retry after the fence lifts succeeds",
              err is None, repr(err))
        check("...stores the decision",
              store.approvals_get(aid)["decision"] == "deny",
              str(store.approvals_get(aid)))
        check("...signals the waiting slot",
              slot["event"].is_set() and slot["decision"] == "deny",
              f"set={slot['event'].is_set()} decision={slot['decision']!r}")
        check("...and marks the Feed row seen",
              _feed_seen(store, uid, aid))
    finally:
        live.kill()
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(upd_dir, ignore_errors=True)


def test_resolve_marks_feed_row_seen() -> None:
    """#110 review, round 9: the unfenced happy path still stores the
    decision, marks the needs_you Feed row seen, and signals the
    waiting slot -- the composition must not drop the ancillary write
    it now owns."""
    tmp = tempfile.mkdtemp(prefix="tb-r9-", dir=os.environ.get("TMPDIR"))
    try:
        store, eng, uid = _make_engine(tmp)
        aid, slot = _pending_approval(store, eng, uid)
        eng.resolve_approval(uid, aid, "allow_once")
        row = store.approvals_get(aid)
        check("resolve stores the decision",
              row["status"] == "resolved"
              and row["decision"] == "allow_once", str(row))
        check("...marks the Feed row seen", _feed_seen(store, uid, aid))
        check("...signals the waiting slot with the decision",
              slot["event"].is_set() and slot["decision"] == "allow_once",
              f"set={slot['event'].is_set()} decision={slot['decision']!r}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    _run(test_fence_between_decision_and_feed_does_not_strand_slot)
    _run(test_fence_up_before_resolve_refuses_and_retry_succeeds)
    _run(test_resolve_marks_feed_row_seen)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
