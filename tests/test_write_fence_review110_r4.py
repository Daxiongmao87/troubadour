"""Write fence: the #110 review-triage tests, round 4 (#97).

Round 4 (Codex 03:32Z, review-o-tron 03:34Z on #110):

* the release record is persisted on the success path, and a failure
  to persist it is bookkeeping only (Codex P2);
* an unreadable job state keeps the fence -- only an explicitly
  finished status makes it stale (Codex P1);
* a decorated early-return call under cross-process write contention
  dies 'database is locked' when no fence is up: pinned, not fixed
  (E3 -- the migration subprocess holds the lock only while fenced,
  when writes are refused before they reach the BEGIN);
* a queued message is refused when it dequeues under a fence, and a
  turn start re-checks the fence before the echo row;
* a connection that cannot be acquired fails closed, and an already
  open transaction blocks the drain, so the snapshot cannot be taken
  under it (High);
* the explicit BEGIN is safe under Python's default isolation level;
* an expired fence no longer truncates the health wait to 1 s;
* a release that cannot unlink expires the fence file in place, and
  a release that cannot do either is disclosed in rollback_warnings;
* the corrupt-fence warning set is capped; the success-path ordering
  holds end to end; real _rolls_back methods pin the total_changes
  contract; the non-Linux pid check warns once instead of silently
  trusting a recycled pid.

Shares the harness helpers of tests/test_write_fence_review110.py.
Round 5 moved test_warned_corrupt_capped, test_pid_alive_warns_without_proc
and test_fenced_call_real_method_shapes to
tests/test_write_fence_review110_r5.py (the file-size limit: this file
had reached 1001 lines by tests/test_file_sizes.py's count).
The core fence tests live in tests/test_write_fence.py.
"""

from __future__ import annotations

import ast
import http.server
import json
import logging
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

from server import updater, write_fence  # noqa: E402
from server.db import Store, StoreError, WriteFencedError  # noqa: E402
import test_write_fence_review110 as _r110  # noqa: E402

_live_fence_pid = _r110._live_fence_pid
_UnsupportedPlatform = _r110._UnsupportedPlatform
_set_fence = _r110._set_fence
_RecordingHub = _r110._RecordingHub
_load_apply_update = _r110._load_apply_update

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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_health_server():
    """A health endpoint that answers ok/store ok, for the e2e test."""
    port = _free_port()

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path == "/healthz"
            body = json.dumps({"ok": True, "store": "ok"}).encode() if ok else b""
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}/healthz"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "test@example.com"})
    res = subprocess.run(["git", "-C", str(cwd), *args],
                         capture_output=True, text=True, env=env)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr or res.stdout}")
    return res


def test_release_record_persisted_after_success() -> None:
    """#110 review, round 4 (Codex P2): the release record (fence window
    + refusal count) is persisted on the success path -- _release_fence
    only adds it to the in-memory state, and the old code returned
    without writing it. A failure to persist it is bookkeeping only:
    the update already succeeded and the fence is down, so it must
    never raise into the rollback handler."""
    mod = _load_apply_update()

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-success-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    real_write_state = updater.write_state
    try:
        write_fence.set_write_fence("job-r4-success", pid=os.getpid())
        for _ in range(2):
            write_fence.note_refused_write()
        state: dict = {"job_id": "job-r4-success", "logs": []}
        mod._finish_success(state, "v1.1.0")
        on_disk = updater.read_state()
        rec = on_disk.get("write_fence") or {}
        check("release record is persisted on the success path",
              bool(rec.get("fenced_at")) and bool(rec.get("released_at"))
              and rec.get("max_minutes") == write_fence.WRITE_FENCE_MAX_MINUTES
              and rec.get("writes_refused") == 2, f"write_fence={rec}")
        check("fence file is gone after a successful finish",
              not write_fence.write_fence_path().is_file())

        # The second, bookkeeping write fails: the finish must still
        # return normally -- the fence is down and the update
        # succeeded, so there is nothing to roll back.
        calls = {"n": 0}

        def flaky_write(s):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("transient state write failure")
            return real_write_state(s)

        updater.write_state = flaky_write
        write_fence.set_write_fence("job-r4-success-2", pid=os.getpid())
        state2: dict = {"job_id": "job-r4-success-2", "logs": []}
        try:
            mod._finish_success(state2, "v1.1.0"); raised = None
        except RuntimeError as exc:
            raised = exc
        check("a failed release-record write does not fail the finish",
              raised is None, f"raised={raised!r}")
        check("fence is down even when the record write fails",
              not write_fence.write_fence_path().is_file())
        check("success state is on disk even when the record write fails",
              updater.read_state().get("status") == "succeeded")
    finally:
        updater.write_state = real_write_state
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_unreadable_state_keeps_fence() -> None:
    """#110 review, round 4 (Codex P1): if state.json becomes unreadable
    or contains invalid JSON during an update, the fence is retained --
    the old code read the state as {}, saw no live status, and deleted
    a healthy unexpired fence with a live updater pid, so a later Store
    write could be reverted by the snapshot restore. Only an explicitly
    finished status makes a fence stale."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-state-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("state@example.com", "password-123456")
        _set_fence(upd_dir, "job-r4-state", live.pid)
        (upd_dir / "state.json").write_text("{not json")
        check("fence is retained when state.json is invalid JSON",
              write_fence.write_fence_active() is not None
              and write_fence.write_fence_path().is_file())
        try:
            store.set_user_role(uid, "member"); raised = None
        except WriteFencedError as exc:
            raised = exc
        check("the Codex repro: a Store write is still refused",
              raised is not None, f"raised={raised!r}")
        check("refused write did not change the role",
              store.get_user(uid)["role"] == "owner")
        check("fence file survives the refused write",
              write_fence.write_fence_path().is_file())

        # An explicitly finished job still makes the fence stale.
        updater.write_state({"job_id": "job-r4-state", "status": "succeeded",
                             "phase": "completed", "progress": 100, "pid": live.pid})
        check("fence for a finished job is still stale",
              write_fence.write_fence_active() is None)

        # A missing state.json is unknown, not finished either.
        _set_fence(upd_dir, "job-r4-state-2", live.pid)
        (upd_dir / "state.json").unlink()
        check("fence is retained when state.json is missing",
              write_fence.write_fence_active() is not None
              and write_fence.write_fence_path().is_file())
    finally:
        live.terminate()
        try:
            live.wait(timeout=5)
        except subprocess.TimeoutExpired:
            live.kill()
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_decorated_early_return_under_contention() -> None:
    """#110 review, round 4 (E3), mitigated round 8: the unconditional
    BEGIN IMMEDIATE converts a previously lock-free decorated early
    return into a RESERVED holder, so under cross-process write
    contention it used to die 'database is locked' where it
    previously succeeded as a read. Round 8 raises the busy timeout
    for the BEGIN (see _FENCED_BEGIN_BUSY_TIMEOUT_MS), so the call
    now waits out a slow holder instead of failing -- pinned here by
    a holder that releases after ~3 s. The failure past the raised
    bound is pinned by test_begin_waits_past_raised_busy_bound."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-contention-"))
    db_path = tmp / "troubadour.db"
    try:
        store = Store(str(db_path))
        uid = store.create_user("contend@example.com", "password-123456")
        cid = store.internal_channel(uid)
        store._conn.execute(
            "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        store._conn.commit()
        # The connection's own busy timeout is 200 ms here; the
        # _fenced_call BEGIN runs with the raised bound instead, so
        # the call below must wait out the holder, not fail at 200 ms.
        store._conn.execute("PRAGMA busy_timeout = 200")
        ready = tmp / "holder-ready"
        code = ("import sqlite3, sys, time\n"
                "c = sqlite3.connect(sys.argv[1], timeout=30)\n"
                "c.execute('BEGIN IMMEDIATE')\n"
                "c.execute(\"INSERT INTO notes (body) VALUES ('held')\")\n"
                "open(sys.argv[2], 'w').write('held')\n"
                "time.sleep(3)\n")
        holder = subprocess.Popen([sys.executable, "-c", code, str(db_path), str(ready)])
        try:
            deadline = time.time() + 10
            while not ready.is_file() and time.time() < deadline:
                time.sleep(0.05)
            assert ready.is_file(), "holder never took its write lock"
            t0 = time.monotonic()
            got = store.internal_channel(uid)
            waited = time.monotonic() - t0
            check("decorated early return waits out a slow holder "
                  "instead of dying 'database is locked'",
                  got == cid and waited >= 2.0,
                  f"got={got} waited={waited:.1f}s")
        finally:
            holder.terminate()
            try:
                holder.wait(timeout=5)
            except subprocess.TimeoutExpired:
                holder.kill()
        check("the same call succeeds once the lock is released",
              store.internal_channel(uid) == cid)
        check("the connection's own busy timeout is restored after "
              "the raised-bound BEGIN",
              store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 200)
        check("no transaction is left open by the contention wait",
              not store._conn.in_transaction)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_queued_message_refused_at_dequeue() -> None:
    """#110 review, round 4, revised round 8 (engine.py): a message admitted just before
    the fence is set is refused when it dequeues -- the queue drain
    re-checks the fence before the turn starts. The refusal is marked
    queued (the _start_turn_guarded backstop emits it unmarked), so
    the client retires only that message's optimistic row. Round 8:
    this now runs a REAL turn end-to-end instead of calling
    eng._release() directly -- a short turn starts, the message
    queues behind it, the fence is set mid-turn, and the turn
    completes naturally through _run_turn -> _fail_turn_before_loop
    -> _release -> dequeue -> re-check. The turn has no model
    configured, so it fails fast through _fail_turn_before_loop; the
    test gates that step on an event so the fence lands mid-turn
    deterministically. The dequeue refusal itself is engine-level and
    counts zero (round 8); the one counted refusal is the turn's own
    fenced error-report append, which does reach the Store seam."""
    from server.engine import Engine

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-dequeue-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("dequeue@example.com", "password-123456")
        cid = store.chat_create(uid, "Dequeue chat")["id"]
        hub = _RecordingHub()
        eng = Engine(store, object(), hub)
        # Gate the turn's failure report: _run_turn with no model
        # configured calls _fail_turn_before_loop, which releases the
        # claim -- hold it there until the fence is set, so the turn
        # is genuinely still running when the message queues and the
        # fence lands mid-turn.
        entered = threading.Event()
        proceed = threading.Event()
        orig_fail = eng._fail_turn_before_loop

        def _gated_fail(chat_id, text, **kwargs):
            entered.set()
            proceed.wait(timeout=15)
            return orig_fail(chat_id, text, **kwargs)

        eng._fail_turn_before_loop = _gated_fail
        # Spy on _release entries to separate the counts: the first
        # entry follows the turn's fenced error-report append (a
        # Store-seam refusal, counted); the recursive entry drains
        # the queued message (engine-level, not counted).
        release_counts: list[int] = []
        orig_release = eng._release

        def _spy_release(chat_id):
            release_counts.append(write_fence.read_refused_writes())
            return orig_release(chat_id)

        eng._release = _spy_release
        eng.submit_user_message(uid, cid, "first turn", qid=780)
        check("the first turn starts and blocks in its failure report",
              entered.wait(timeout=10))
        eng.submit_user_message(uid, cid, "queued before the fence", qid=781)
        check("message queues behind the running turn",
              len(eng._queue.get(cid) or []) == 1)
        _set_fence(upd_dir, "job-dequeue", live.pid)
        hub.frames.clear()
        write_fence.clear_refused_writes()
        proceed.set()  # the turn completes naturally from here
        deadline = time.time() + 15
        refused = []
        while time.time() < deadline:
            refused = [f for f in hub.frames
                       if f.get("type") == "write_fenced"
                       and (f.get("payload") or {}).get("queued") is True]
            if refused and cid not in eng._busy:
                break
            time.sleep(0.05)
        check("queued message is refused at dequeue, not run",
              len(refused) == 1,
              f"types={[f.get('type') for f in hub.frames]}")
        p = (refused[0].get("payload") or {}) if refused else {}
        check("dequeue refusal carries the send's qid",
              p.get("qid") == 781, f"payload={p}")
        check("dequeue refusal is marked queued, so the client "
              "retires only that row",
              p.get("queued") is True, f"payload={p}")
        check("no turn starts for the refused message",
              not any(f.get("type") == "user_message"
                      and (f.get("payload") or {}).get("text")
                      == "queued before the fence"
                      for f in hub.frames))
        check("chat is not left busy by the refused dequeue",
              cid not in eng._busy, f"busy={eng._busy}")
        check("queue is drained by the refused dequeue",
              not eng._queue.get(cid))
        check("the turn's fenced error report counted one Store-seam "
              "refusal before the release",
              len(release_counts) >= 1 and release_counts[0] == 1,
              f"release_counts={release_counts}")
        check("the dequeue refusal adds no count",
              write_fence.read_refused_writes() == 1
              and len(release_counts) >= 2 and release_counts[1] == 1,
              f"count={write_fence.read_refused_writes()} "
              f"release_counts={release_counts}")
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


def test_fenced_call_fails_closed_without_connection() -> None:
    """#110 review, round 4 (storage/base.py, High): when the store
    connection cannot be acquired, the write must not run unfenced --
    the old `except Exception: conn = None` path skipped the BEGIN and
    the post-transaction re-check entirely. The fence is set while the
    connection is being acquired, so only the fail-closed handler in
    `_fenced_call` can save the write. feed_add with an invalid kind
    is the probe: its body raises StoreError before touching the DB,
    so the old code would surface that StoreError -- proof fn() ran
    unfenced."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-noconn-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    # Swallow the ERROR log this path emits: it is the point of the
    # test, not noise for the suite output.
    records: list = []
    handler = logging.Handler()
    handler.emit = lambda r: records.append(r)
    logger = logging.getLogger("troubadour.storage.base")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.ERROR)
    real_conn = Store._conn
    try:
        store = Store(str(db_path))
        uid = store.create_user("noconn@example.com", "password-123456")

        def _broken(self):
            # #110 review, round 5: the fence is set while the
            # connection is being acquired -- after any pre-check,
            # before any BEGIN -- so only the fail-closed handler in
            # _fenced_call can save the write.
            _set_fence(upd_dir, "job-noconn", live.pid)
            raise RuntimeError("too many open files")

        Store._conn = property(_broken)
        try:
            store.feed_add(uid, "bogus-kind", "t", "b"); raised = None
        except WriteFencedError as exc:
            raised = exc
        except StoreError as exc:
            raised = exc
        check("unacquirable connection + fence set mid-call -> "
              "WriteFencedError, not the body's StoreError",
              isinstance(raised, WriteFencedError), f"raised={raised!r}")
        check("the connection failure is logged at ERROR",
              any("could not acquire" in r.getMessage() for r in records),
              f"records={[r.getMessage() for r in records]}")
    finally:
        Store._conn = real_conn
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        live.terminate()
        try:
            live.wait(timeout=5)
        except subprocess.TimeoutExpired:
            live.kill()
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        # tmp is removed after part 2 below, which reuses this store.

    # No fence at all: the same broken connection must surface the
    # original failure, not run fn() unfenced (which would raise the
    # body's StoreError instead). Same store, fence released above.
    try:
        Store._conn = property(
            lambda self: (_ for _ in ()).throw(
                RuntimeError("too many open files")))
        try:
            store.feed_add(uid, "bogus-kind", "t", "b"); raised2 = None
        except RuntimeError as exc:
            raised2 = exc
        except StoreError as exc:
            raised2 = exc
        check("unacquirable connection + no fence -> original error",
              isinstance(raised2, RuntimeError)
              and "too many open files" in str(raised2),
              f"raised={raised2!r}")
    finally:
        Store._conn = real_conn
        shutil.rmtree(tmp, ignore_errors=True)


def test_open_transaction_blocks_drain() -> None:
    """#110 review, round 4 (storage/base.py, High): an already-open
    transaction is the case _fenced_call does not re-check -- a nested
    decorated call, or a transaction a decorated method left open for
    its caller. It is closed by the drain: an open write transaction
    holds the RESERVED lock, so the drain cannot succeed while it is
    open and the snapshot cannot be taken under it. Pinned here with a
    real decorated method (_acceptance_insert leaves its INSERT
    uncommitted)."""
    mod = _load_apply_update()
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-drain-"))
    db_path = tmp / "troubadour.db"
    try:
        store = Store(str(db_path))
        uid = store.create_user("drain@example.com", "password-123456")
        row = store.project_add(uid, "Drain", "spec", time.time())
        store._acceptance_insert(row["id"], uid, time.time())
        check("acceptance insert leaves its transaction open",
              store._conn.in_transaction)
        t0 = time.monotonic()
        try:
            mod._drain_writers(db_path, timeout_s=1); drained = True
        except RuntimeError as exc:
            drained = "quiesce" not in str(exc)
        check("drain times out on a decorated method's open transaction",
              not drained, f"elapsed={time.monotonic() - t0:.2f}s")
        store._conn.rollback()
        check("open transaction is rolled back by the caller",
              not store._conn.in_transaction)
        mod._drain_writers(db_path, timeout_s=5)
        check("drain proceeds once the transaction settles", True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_begin_immediate_isolation_level() -> None:
    """#110 review, round 4 (storage/base.py): Python's sqlite3 defaults
    to isolation_level="" (implicit transactions), so verify the
    explicit BEGIN IMMEDIATE in _fenced_call cannot collide with it --
    and that no decorated method body issues its own BEGIN. The BEGIN
    runs before fn() does any DML, while no transaction is open: a
    SELECT never opens one, and DML sets in_transaction, so the guard
    catches every already-open transaction."""
    c = sqlite3.connect(":memory:")
    check("the store connection keeps Python's default isolation level",
          c.isolation_level == "")
    c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    c.commit()
    c.execute("SELECT 1")
    check("a SELECT never opens a transaction", not c.in_transaction)
    c.execute("BEGIN IMMEDIATE")
    c.execute("INSERT INTO t (v) VALUES ('x')")
    check("BEGIN IMMEDIATE then DML works under the default level",
          c.in_transaction)
    try:
        c.execute("BEGIN IMMEDIATE")
        second = None
    except sqlite3.OperationalError as exc:
        second = exc
    check("a second BEGIN raises -- which is why _fenced_call guards "
          "on in_transaction",
          second is not None
          and "cannot start a transaction within a transaction" in str(second),
          f"second={second!r}")
    c.rollback()
    c.execute("INSERT INTO t (v) VALUES ('y')")
    check("bare DML opens an implicit transaction, so the guard "
          "catches it too", c.in_transaction)
    c.rollback()
    c.close()

    # Static scan: every @_rolls_back method body in server/ must not
    # issue its own BEGIN -- the only exception is _migrate_feed_posts,
    # which runs fence-exempt from _create_schema during Store.__init__.
    offenders = []
    for path in (ROOT / "server").rglob("*.py"):
        text = path.read_text()
        for node in ast.walk(ast.parse(text)):
            if (isinstance(node, ast.FunctionDef)
                    and "_rolls_back" in [ast.unparse(d) for d in node.decorator_list]
                    and "BEGIN" in (ast.get_source_segment(text, node) or "")):
                offenders.append(f"{path.name}:{node.name}")
    check("no decorated method body issues its own BEGIN except "
          "_migrate_feed_posts",
          offenders == ["schema.py:_migrate_feed_posts"],
          f"offenders={offenders}")
    schema = (ROOT / "server" / "storage" / "schema.py").read_text()
    tree = ast.parse(schema)
    create_schema = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_create_schema")
    called_from_create_schema = any(
        isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
        and sub.func.attr == "_migrate_feed_posts"
        for sub in ast.walk(create_schema))
    check("_migrate_feed_posts is only called from _create_schema",
          called_from_create_schema)
    import inspect
    init_src = inspect.getsource(Store.__init__)
    check("Store.__init__ sets the fence exemption around _create_schema",
          "self._fence_exempt_local.active = True" in init_src
          and init_src.index("self._fence_exempt_local.active = True")
          < init_src.index("self._create_schema("),
          "db.py must set _fence_exempt_local.active before _create_schema")
    check("Store.__init__ clears the exemption after _create_schema",
          "self._fence_exempt_local.active = False" in init_src
          and init_src.index("self._create_schema(")
          < init_src.index("self._fence_exempt_local.active = False"),
          "db.py must clear _fence_exempt_local.active after _create_schema")


def test_start_turn_rechecks_fence() -> None:
    """#110 review, round 4 (engine.py): _start_turn re-checks the fence
    immediately before the echo-row emit -- the fence may have been set
    between the submit-time check and the turn start. The echo-row
    write would refuse anyway, so the test stubs events_append to a
    no-op: only the re-check itself can refuse."""
    from server.engine import Engine

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-start-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("start@example.com", "password-123456")
        cid = store.chat_create(uid, "Start chat")["id"]
        hub = _RecordingHub()
        eng = Engine(store, object(), hub)
        real_append = store.events_append
        appended = []

        def _stub_append(chat_id, type, payload):
            appended.append((chat_id, type))
            return {"id": 99, "chat_id": chat_id, "seq": 1, "type": type,
                    "payload": payload, "created_at": time.time()}

        store.events_append = _stub_append
        try:
            _set_fence(upd_dir, "job-start", live.pid)
            eng._busy.add(cid)
            eng._stops[cid] = threading.Event()
            chat = store.chat_get(uid, cid)
            eng._start_turn_guarded(uid, cid, "hello during the fence", chat, qid=782)
            check("turn start refuses before the echo row when fenced",
                  not appended, f"appended={appended}")
            refused = [f for f in hub.frames
                       if f.get("type") == "write_fenced"]
            check("fenced turn start gets a write_fenced frame",
                  len(refused) == 1,
                  f"types={[f.get('type') for f in hub.frames]}")
            p = (refused[0].get("payload") or {}) if refused else {}
            check("turn-start refusal carries the send's qid",
                  p.get("qid") == 782, f"payload={p}")
            check("no user_message frame is emitted for the refused turn",
                  not any(f.get("type") == "user_message"
                          for f in hub.frames))
            check("busy claim is released by the refused turn start",
                  cid not in eng._busy, f"busy={eng._busy}")
        finally:
            store.events_append = real_append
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


def test_release_fence_both_failures_disclosed() -> None:
    """#110 review, round 4 (apply_update.py): when the unlink fails AND
    the expire-in-place overwrite fails too, the release genuinely did
    not happen -- _release_fence must not record it, and must return
    the warning so the rollback handler can put it in
    rollback_warnings. (The fallback-success case is pinned by the
    updated round-3 unlink test.)"""
    mod = _load_apply_update()

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-bothfail-"))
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
    real_replace = os.replace
    live = _live_fence_pid()
    try:
        _set_fence(upd_dir, "job-bothfail", live.pid)
        Path.unlink = lambda self, missing_ok=False: (_ for _ in ()).throw(
            OSError("read-only filesystem"))
        os.replace = lambda *a, **k: (_ for _ in ()).throw(
            OSError("read-only filesystem"))
        fence, released = write_fence.release_write_fence()
        check("release reports failure when unlink and overwrite fail",
              released is False, f"released={released}")
        check("failed release still logs loudly",
              any("could not be removed" in r.getMessage()
                  for r in records),
              f"records={[r.getMessage() for r in records]}")
        state: dict = {"job_id": "job-bothfail", "logs": []}
        warning = mod._release_fence(state)
        check("failed release returns a warning for the caller",
              warning is not None and "could not be removed" in warning,
              f"warning={warning!r}")
        check("failed release records nothing in the job state",
              "write_fence" not in state)
        check("failed release is in the job log",
              any("could not be removed" in ln for ln in state["logs"]),
              f"logs={state['logs']}")
        check("fence file is still live after both failures",
              write_fence.write_fence_active() is not None)
    finally:
        Path.unlink = real_unlink
        os.replace = real_replace
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        live.terminate()
        try:
            live.wait(timeout=5)
        except subprocess.TimeoutExpired:
            live.kill()
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_expired_fence_health_timeout_full() -> None:
    """#110 review, round 4 (apply_update.py): when the fence has already
    expired, the health wait gets the FULL configured timeout -- the old
    0.0 return was floored to 1 s by _wait_health, which failed a
    healthy-but-slow server into the worst rollback: code reverted,
    database left migrated. The fence is already gone, so there is no
    rollback reserve left to protect."""
    mod = _load_apply_update()
    check("no fence -> timeout unchanged",
          mod._fence_bounded_health_timeout(30.0, None) == 30.0)
    fence = {"job_id": "j", "fence_until": time.time() + 600}
    capped = mod._fence_bounded_health_timeout(3600.0, fence)
    check("live fence -> capped to remaining lifetime less the reserve",
          400 < capped <= 600 - mod._FENCE_ROLLBACK_RESERVE_S,
          f"capped={capped}")
    expired = {"job_id": "j", "fence_until": time.time() - 10}
    check("expired fence -> full timeout, not a 1 s stub",
          mod._fence_bounded_health_timeout(30.0, expired) == 30.0)


def test_success_write_failure_rolls_back_fenced() -> None:
    """#110 review, round 4 (apply_update.py): the full apply_update flow
    with a write_state failure at the success boundary -- after health
    passes. The fence file must still be present when the rollback
    handler runs, the DB restore must happen while writes are refused,
    and the fence must be released only after the restore completes.
    Runs in-process against a fake repo (bare remote + clone, minimal
    server package, tags v1.0.0/v1.1.0) and a real health server. The
    fence pid is this process, whose cmdline does not name
    apply_update.py, so pid_alive is stubbed to trust this pid only;
    the pid leg is pinned by test_fence_lifecycle.
    """
    mod = _load_apply_update()

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-e2e-"))
    srv = None
    old_env: dict[str, str | None] = {}
    real_write_state = updater.write_state
    real_restore = updater.restore_database
    real_release = mod._release_fence
    real_pid_alive = write_fence.pid_alive
    try:
        bare = tmp / "remote.git"
        work = tmp / "checkout"
        upd_dir = tmp / "updates"
        android_dir = tmp / "android"
        android_dir.mkdir()
        _git(tmp, "init", "--bare", str(bare))
        _git(tmp, "clone", str(bare), str(work))
        (work / "server").mkdir()
        (work / "server" / "__init__.py").write_text("")
        (work / "server" / "db.py").write_text(
            "import sqlite3\nclass Store:\n    def __init__(self, path):\n        self._conn = sqlite3.connect(path)\n"
            "        self._conn.execute('CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT)')\n        self._conn.commit()\n")
        (work / "web").mkdir()
        for ver, push in (("1.0.0", ("HEAD", "--tags")), ("1.1.0", ("--tags",))):
            (work / "pyproject.toml").write_text(
                f'[project]\nname = "troubadour"\nversion = "{ver}"\n')
            (work / "web" / "app.js").write_text(f"// v{ver}\n")
            _git(work, "add", ".")
            _git(work, "commit", "-m", f"v{ver}")
            _git(work, "tag", f"v{ver}")
            _git(work, "push", "origin", *push)
            if ver == "1.0.0":
                rev_v100 = _git(work, "rev-parse", "HEAD").stdout.strip()
        _git(work, "checkout", "--detach", rev_v100)

        db_path = tmp / "troubadour.db"
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
            conn.execute("INSERT INTO notes (body) VALUES ('precious user data')")

        srv, health_url = _start_health_server()
        store = Store(str(db_path))
        store.create_user("e2e@example.com", "password-123456")
        for key, val in {
            "TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS": "false",
            "TROUBADOUR_UPDATE_DIR": str(upd_dir),
            "TROUBADOUR_DB_PATH": str(db_path),
            "TROUBADOUR_ANDROID_DIR": str(android_dir),
            "TROUBADOUR_UPDATE_HEALTH_URL": health_url,
            "TROUBADOUR_UPDATE_HEALTH_TIMEOUT_S": "5",
            "TROUBADOUR_UPDATE_SKIP_DEPS": "1",
            "TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE": "1",
            "TROUBADOUR_UPDATE_ALLOW_NO_RESTART": "1",
        }.items():
            old_env[key] = os.environ.get(key)
            os.environ[key] = val
        write_fence.pid_alive = lambda pid: True if pid == os.getpid() else real_pid_alive(pid)

        events: list = []

        def spy_write(s):
            if s.get("status") == "succeeded":
                raise RuntimeError("transient state write failure")
            return real_write_state(s)

        def spy_restore(src, dst):
            try:
                store.create_user("probe@example.com", "password-123456")
                probe_refused = False
            except WriteFencedError:
                probe_refused = True
            events.append(("restore", write_fence.write_fence_path().is_file(),
                           write_fence.write_fence_active() is not None,
                           probe_refused))
            return real_restore(src, dst)

        def spy_release(s):
            events.append(("release",))
            return real_release(s)

        updater.write_state = spy_write
        updater.restore_database = spy_restore
        mod._release_fence = spy_release
        rc = mod.apply_update(work, "v1.1.0", "job-r4-e2e")
        st = updater.read_state()
        check("success-boundary write failure rolls the update back",
              rc == 1 and st.get("status") == "rolled_back",
              f"rc={rc} status={st.get('status')}")
        kinds = [e[0] for e in events]
        check("DB restore happens before the fence release",
              kinds == ["restore", "release"], f"events={kinds}")
        if events and events[0][0] == "restore":
            _, fence_file, fence_active, probe_refused = events[0]
            check("fence file is still present when the restore runs",
                  fence_file is True, f"event={events[0]}")
            check("writes are refused while the restore runs",
                  fence_active is True and probe_refused is True, f"event={events[0]}")
        check("fence file is gone after rollback",
              not (upd_dir / "write-fence.json").is_file())
        check("no pre-rollback archive: nothing was applied, so nothing was lost",
              not st.get("pre_rollback_backup"),
              f"pre_rollback_backup={st.get('pre_rollback_backup')}")
        live_after = sqlite3.connect(str(db_path))
        rows = [r[0] for r in live_after.execute("SELECT body FROM notes")]
        live_after.close()
        check("live DB still holds the pre-update row",
              rows == ["precious user data"], f"rows={rows}")
    finally:
        updater.write_state = real_write_state
        updater.restore_database = real_restore
        mod._release_fence = real_release
        write_fence.pid_alive = real_pid_alive
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        write_fence.release_write_fence()
        for key, val in old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    _run(test_release_record_persisted_after_success)
    _run(test_unreadable_state_keeps_fence)
    _run(test_decorated_early_return_under_contention)
    _run(test_queued_message_refused_at_dequeue)
    _run(test_fenced_call_fails_closed_without_connection)
    _run(test_open_transaction_blocks_drain)
    _run(test_begin_immediate_isolation_level)
    _run(test_start_turn_rechecks_fence)
    _run(test_release_fence_both_failures_disclosed)
    _run(test_expired_fence_health_timeout_full)
    _run(test_success_write_failure_rolls_back_fenced)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
