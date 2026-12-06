"""Write fence: the #110 review-triage tests, round 3 (#97).

Round 3 (review-o-tron / Codex, 02:21-02:23Z on #110), each pinned here:

* an idle chat's message is refused before the chat is claimed busy,
  so engine-sourced turns never enter the turn machinery while fenced
  (engine.py, review-o-tron);
* the success record is persisted before the fence comes down, so a
  transient state-write failure rolls back while writes are still
  refused (apply_update.py, Codex P1);
* a rollback whose fence already expired archives the live database
  before skipping the restore (apply_update.py, review-o-tron);
* a fence release that cannot remove the file says so loudly
  (write_fence.py, review-o-tron);
* an expired session's reap, deferred by the fence, is logged and the
  row is still reaped by the next sign-in (storage/accounts.py);
* a decorated write that leaves its transaction open keeps its rows,
  including an INSERT-then-DELETE -- ``total_changes`` is cumulative
  rows-touched, not net, so the review's net-zero premise does not
  hold (storage/base.py, review-o-tron).

Shares the harness helpers of tests/test_write_fence_review110.py
(the live-fence pid stand-in, the fence setter, the recording hub, the
apply_update loader). The core fence tests live in
tests/test_write_fence.py.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

from server import updater, write_fence  # noqa: E402
from server.db import Store  # noqa: E402
import test_write_fence_review110 as _r110  # noqa: E402

_live_fence_pid = _r110._live_fence_pid
_UnsupportedPlatform = _r110._UnsupportedPlatform
_set_fence = _r110._set_fence
_RecordingHub = _r110._RecordingHub
_load_apply_update = _r110._load_apply_update

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(
        f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:160]}]" if detail else "")
    )


def _run(fn) -> None:
    """Run one test, recording an unsupported-platform skip instead of
    failing when the live-fence pid stand-in is unavailable
    (#110 review, round 7; the guard lives in _r110)."""
    try:
        fn()
    except _UnsupportedPlatform as exc:
        check(f"SKIP {fn.__name__}: {exc}", True)


def test_idle_message_refused_before_busy_claim() -> None:
    """#110 review, round 3 (engine.py, review-o-tron): an idle chat's
    message is refused before the chat is claimed busy -- the old path
    claimed busy, entered the turn machinery, and only then was refused
    by the echo-row write. Engine-sourced turns (cron, heartbeat) get
    the same refusal-before-side-effects guarantee as queued ones."""
    from server.engine import Engine

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-idle-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("idle@example.com", "password-123456")
        cid = store.chat_create(uid, "Idle chat")["id"]
        hub = _RecordingHub()
        eng = Engine(store, object(), hub)
        entered = []
        orig_guarded = eng._start_turn_guarded
        eng._start_turn_guarded = lambda *a, **k: (
            entered.append(1), orig_guarded(*a, **k))
        _set_fence(upd_dir, "job-idle", live.pid)
        n0 = len(entered)
        eng.submit_user_message(uid, cid, "hello during the fence", qid=779)
        check("idle chat is never claimed busy by a fenced submit",
              cid not in eng._busy, f"busy={eng._busy}")
        check("fenced idle submit never enters the turn machinery",
              len(entered) == n0, f"entered={len(entered)}")
        check("nothing is queued by a fenced idle submit",
              not eng._queue.get(cid), f"queue={eng._queue.get(cid)}")
        refused = [f for f in hub.frames if f.get("type") == "write_fenced"]
        check("fenced idle message gets a write_fenced frame at once",
              len(refused) == 1,
              f"types={[f.get('type') for f in hub.frames]}")
        if refused:
            p = refused[0].get("payload") or {}
            check("idle refusal carries the send's qid",
                  p.get("qid") == 779, f"payload={p}")
            check("idle refusal is not marked queued, so the client "
                  "clears busy and the stream",
                  p.get("queued") is not True, f"payload={p}")
        check("fenced idle refusal is NOT counted (#110 review, "
              "round 8): engine-level admission refuses before any "
              "Store write is attempted, so only refusals that reach "
              "the Store seam count",
              write_fence.read_refused_writes() == 0,
              f"count={write_fence.read_refused_writes()}")

        # Engine-sourced turns refuse the same way, before side effects.
        hub.frames.clear()
        write_fence.clear_refused_writes()
        n1 = len(entered)
        eng.submit_user_message(uid, cid, "cron prompt", qid=780,
                                source="engine", label="Scheduled task")
        check("engine-sourced submit is refused before the busy claim",
              cid not in eng._busy and len(entered) == n1,
              f"busy={eng._busy} entered={len(entered)}")
        check("engine-sourced refusal is a transient frame",
              len([f for f in hub.frames
                   if f.get("type") == "write_fenced"]) == 1,
              f"types={[f.get('type') for f in hub.frames]}")
    finally:
        live.terminate()
        try:
            live.wait(timeout=5)
        except subprocess.TimeoutExpired:
            live.kill()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_success_state_persisted_before_fence_release() -> None:
    """#110 review, round 3 (apply_update.py, Codex P1): the success
    record is persisted before the fence comes down. A transient
    write_state failure after the release used to enter the rollback
    handler with writes already re-opened, and the snapshot restore
    would revert writes acknowledged in that window."""
    mod = _load_apply_update()

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-success-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    real_write_state = updater.write_state
    real_release = mod._release_fence
    try:
        calls: list[str] = []

        def spy_write(s):
            calls.append("write_state")
            return real_write_state(s)

        def spy_release(s):
            calls.append("release")
            return real_release(s)

        updater.write_state = spy_write
        mod._release_fence = spy_release
        write_fence.set_write_fence("job-success", pid=os.getpid())
        state: dict = {"job_id": "job-success", "logs": []}
        mod._finish_success(state, "v1.1.0")
        check("success record is written before the fence is released",
              calls == ["write_state", "release", "write_state"],
              f"calls={calls}")
        check("fence file is gone after a successful finish",
              not write_fence.write_fence_path().is_file())
        check("success state is persisted",
              updater.read_state().get("status") == "succeeded",
              f"state={updater.read_state().get('status')}")
        check("release record is persisted with the success state "
              "(#110 review, round 4, Codex P2)",
              bool((updater.read_state().get("write_fence") or {}).get(
                  "fenced_at"))
              and bool((updater.read_state().get("write_fence") or {}).get(
                  "released_at")),
              f"write_fence={updater.read_state().get('write_fence')}")

        # A transient write_state failure must leave the fence up, so a
        # rollback restores while writes are still refused.
        calls.clear()
        write_fence.set_write_fence("job-success-2", pid=os.getpid())

        def boom_write(s):
            calls.append("write_state")
            raise RuntimeError("transient state write failure")

        updater.write_state = boom_write
        state2: dict = {"job_id": "job-success-2", "logs": []}
        try:
            mod._finish_success(state2, "v1.1.0")
            raised = None
        except RuntimeError as exc:
            raised = exc
        check("success finish surfaces the state-write failure",
              raised is not None and "transient" in str(raised),
              f"raised={raised!r}")
        check("fence is still up when the success write fails",
              write_fence.write_fence_path().is_file(),
              f"calls={calls}")
        check("release never runs when the success write fails",
              "release" not in calls, f"calls={calls}")
    finally:
        updater.write_state = real_write_state
        mod._release_fence = real_release
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_expired_fence_rollback_archives_live_db() -> None:
    """#110 review, round 3 (apply_update.py, review-o-tron): a
    rollback whose fence already expired archives the live database
    before skipping the restore -- the operator keeps both the snapshot
    and the current state to reconcile, and the skip is disclosed as a
    warning, not just an error."""
    mod = _load_apply_update()

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-expired-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
    conn.execute("INSERT INTO notes (body) VALUES ('written after expiry')")
    conn.commit()
    conn.close()
    backup_file = tmp / "troubadour.db.bak"
    shutil.copy2(db_path, backup_file)
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    try:
        state: dict = {"job_id": "job-exp", "logs": []}
        error, warning = mod._expired_fence_restore_decision(
            state, "job-exp", db_path, backup_file)
        check("expired-fence skip is disclosed as a warning",
              warning is not None and "preserved" in warning,
              f"warning={warning!r}")
        check("expired-fence skip is recorded as an error too",
              error.startswith("DB not restored"),
              f"error={error[:80]!r}")
        archived = Path(state.get("pre_rollback_backup") or "")
        check("live database is archived for manual recovery",
              archived.is_file(), f"archive={archived}")
        if archived.is_file():
            c = sqlite3.connect(str(archived))
            rows = [r[0] for r in c.execute("SELECT body FROM notes")]
            c.close()
            check("archive holds the post-expiry writes",
                  rows == ["written after expiry"], f"rows={rows}")
        check("error names the archive location",
              str(archived) in error, f"error={error[:200]!r}")

        # An archive that cannot be taken still reports the manual steps.
        # (A missing path is not a failure: sqlite3.connect creates it --
        # use a directory, which cannot be opened as a database.)
        state2: dict = {"job_id": "job-exp-2", "logs": []}
        error2, warning2 = mod._expired_fence_restore_decision(
            state2, "job-exp-2", tmp, backup_file)
        check("failed archive reports the manual steps instead",
              warning2 is None and "stop the server" in error2,
              f"error={error2[:80]!r}")
        check("no archive is recorded when the copy fails",
              not state2.get("pre_rollback_backup"))
    finally:
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_release_fence_logs_when_unlink_fails() -> None:
    """#110 review, round 3 (write_fence.py, review-o-tron): a release
    that cannot remove the fence file says so loudly -- the operator
    must know the fence may still be enforced.

    Round 4: the release now falls back to expiring the file in place,
    so a failed unlink no longer leaves the fence enforced for up to
    20 minutes past the update -- the file survives, but with an
    expired fence_until, and the next fence check treats it as stale.

    Round 7: the unlink failure is injected only for the fence file
    itself -- the patch delegates every other path to the real
    ``Path.unlink``, so the test pins exactly the release branch it
    claims instead of breaking every unlink in the process.
    """
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-unlink-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    records: list = []
    handler = logging.Handler()
    handler.emit = lambda r: records.append(r)
    logger = logging.getLogger("troubadour.write_fence")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    real_unlink = Path.unlink
    live = _live_fence_pid()
    try:
        # A live stand-in pid, so the fence is active for the pid leg
        # and only the expired fence_until can clear it.
        _set_fence(upd_dir, "job-unlink", live.pid)
        fence_path = write_fence.write_fence_path()

        def _fence_only_unlink(self, missing_ok=False):
            # Fail only the fence file's own unlink; every other path
            # delegates to the real implementation, so a future change
            # that routes cleanup through Path.unlink is unaffected.
            if os.fspath(self) == os.fspath(fence_path):
                raise OSError("read-only filesystem")
            return real_unlink(self, missing_ok=missing_ok)

        Path.unlink = _fence_only_unlink
        # Pin the narrowing: a non-fence file still unlinks while the
        # patch is active.
        _other = tmp / "not-the-fence.txt"
        _other.write_text("x")
        _other.unlink()
        check("unlink of a non-fence path still works under the narrow patch",
              not _other.exists())
        fence, released = write_fence.release_write_fence()
        check("failed unlink still logs loudly",
              any("could not be removed" in r.getMessage()
                  for r in records),
              f"records={[r.getMessage() for r in records]}")
        check("failed unlink is saved by the expire-in-place fallback",
              released is True, f"released={released}")
        check("fence file survives the failed unlink, but expired",
              write_fence.write_fence_path().is_file()
              and write_fence.write_fence_active() is None)
    finally:
        Path.unlink = real_unlink
        live.terminate()
        try:
            live.wait(timeout=5)
        except subprocess.TimeoutExpired:
            live.kill()
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_expired_session_reap_deferred_by_fence() -> None:
    """#110 review, round 3 (storage/accounts.py, review-o-tron): an
    expired session's reap, refused by the fence, is logged instead of
    failing the sign-in check -- and the row is still reaped by the
    next sign-in, whose sweep deletes every expired session."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-reap-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    records: list = []
    handler = logging.Handler()
    handler.emit = lambda r: records.append(r)
    logger = logging.getLogger("troubadour.storage.accounts")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        store = Store(str(db_path))
        uid = store.create_user("reap@example.com", "password-123456")
        token = store.new_session(uid)
        import server.config as config
        old = time.time() - config.SESSION_TTL_S - 60
        store._conn.execute(
            "UPDATE sessions SET created_at = ? WHERE user_id = ?",
            (old, uid))
        store._conn.commit()
        _set_fence(upd_dir, "job-reap", live.pid)
        check("expired session reads as signed out while fenced",
              store.session_user(token) is None)
        check("deferred reap is logged",
              any("deferred by write fence" in r.getMessage()
                  for r in records),
              f"records={[r.getMessage() for r in records]}")
        left = store._conn.execute(
            "SELECT COUNT(*) FROM sessions").fetchone()[0]
        check("expired row survives the deferred reap",
              left == 1, f"rows={left}")
        write_fence.release_write_fence()
        check("expired session still reads as signed out unfenced",
              store.session_user(token) is None)
        left = store._conn.execute(
            "SELECT COUNT(*) FROM sessions").fetchone()[0]
        check("expired row is reaped once the fence lifts",
              left == 0, f"rows={left}")
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        live.terminate()
        try:
            live.wait(timeout=5)
        except subprocess.TimeoutExpired:
            live.kill()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_fenced_call_leave_open_shapes() -> None:
    """#110 review, round 3 (storage/base.py, review-o-tron): the
    ``total_changes`` comparison rolls a transaction back only when no
    DML statement modified any row. A method that writes without
    committing keeps its rows in the open transaction for the caller
    (the live ``_acceptance_insert`` shape) -- including an INSERT
    followed by a DELETE of the same row, which ``total_changes``
    counts as 2 rows touched, not net zero."""
    import server.storage.base as _base

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-shapes-"))
    db_path = tmp / "troubadour.db"
    try:
        store = Store(str(db_path))
        store._conn.execute(
            "CREATE TABLE probe (id INTEGER PRIMARY KEY, v TEXT)")
        store._conn.commit()

        def _insert(obj):
            obj._conn.execute("INSERT INTO probe (v) VALUES ('x')")

        _base._fenced_call(store, _insert, (), {})
        check("single INSERT without commit stays in the open transaction",
              store._conn.in_transaction)
        check("uncommitted row is visible to the caller",
              store._conn.execute(
                  "SELECT COUNT(*) FROM probe").fetchone()[0] == 1)
        store._conn.rollback()

        def _insert_delete(obj):
            obj._conn.execute("INSERT INTO probe (v) VALUES ('y')")
            obj._conn.execute("DELETE FROM probe WHERE v = 'y'")

        _base._fenced_call(store, _insert_delete, (), {})
        check("INSERT-then-DELETE leaves the table unchanged",
              store._conn.execute(
                  "SELECT COUNT(*) FROM probe").fetchone()[0] == 0)
        check("INSERT-then-DELETE counts as DML: the transaction stays "
              "open for the caller",
              store._conn.in_transaction)
        store._conn.rollback()

        def _noop(obj):
            return "early"

        _base._fenced_call(store, _noop, (), {})
        check("method returning without writing releases the transaction",
              not store._conn.in_transaction)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    _run(test_idle_message_refused_before_busy_claim)
    _run(test_success_state_persisted_before_fence_release)
    _run(test_expired_fence_rollback_archives_live_db)
    _run(test_release_fence_logs_when_unlink_fails)
    _run(test_expired_session_reap_deferred_by_fence)
    _run(test_fenced_call_leave_open_shapes)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
