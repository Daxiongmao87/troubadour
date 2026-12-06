"""Write fence: the #110 review-triage tests, round 5 (#97).

Round 5 (review-o-tron 03:45Z / 04:52Z, chatgpt-codex-connector 04:54Z
on #110):

* a nested decorated call joins an already-open transaction and must
  not re-check the fence -- the outer call already synchronized, and
  a nested refusal broke composed registration (create_user committed
  the user, then _insert_chat refused: 503 on an existing account);
  create_user now mints its anchor chat inside its own transaction,
  and create_user_with_invite composes user + chat + invite use into
  a single commit (Codex P2);
* feed_refresh releases its _feed_running claim when the fenced
  settings write refuses, or the account's Feed research stops until
  a restart (Codex P2);
* the node WebSocket's connection-time writes sit inside the
  try/finally, so a fenced node_touch unregisters the socket instead
  of leaving it listed as online (Codex P2);
* set_write_fence clears the remembered corrupt-fence set (a new
  fence starts fresh);
* a corrupt fence is surfaced with its file path, and the Settings
  screen renders a distinct message naming the file to remove;
* the fence pre-check runs inside the store lock (the review's
  pre-check-then-lock window misreads the order), the refusal count
  is one per refused action (the refusal is terminal and the
  write_fenced frame is transient), and the zero-row-UPDATE shape of
  the total_changes comparison is pinned;
* the unconditional BEGIN's lock profile and the step-5 no-writer
  invariant are now in docs/architecture.md and apply_update.py.

Moved here from tests/test_write_fence_review110_r4.py (file-size
limit): test_warned_corrupt_capped, test_pid_alive_warns_without_proc,
test_fenced_call_real_method_shapes.

Shares the harness helpers of tests/test_write_fence_review110.py.
The core fence tests live in tests/test_write_fence.py.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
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
import server.storage.base as _base  # noqa: E402
from server.db import Store, StoreError, WriteFencedError  # noqa: E402
import test_write_fence_review110 as _r110  # noqa: E402

_live_fence_pid = _r110._live_fence_pid
_UnsupportedPlatform = _r110._UnsupportedPlatform
_set_fence = _r110._set_fence
_RecordingHub = _r110._RecordingHub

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


def test_warned_corrupt_capped() -> None:
    """#110 review, round 4 (write_fence.py): the module-level set of
    warned-about corrupt fence files is capped at 100 entries, evicting
    the oldest first -- a stream of distinct corrupt files must not
    grow it without bound."""
    saved = dict(write_fence._WARNED_CORRUPT)
    write_fence._WARNED_CORRUPT.clear()
    try:
        [write_fence._note_corrupt_fence((i, 10)) for i in range(150)]
        check("remembered corrupt fences are capped at 100",
              len(write_fence._WARNED_CORRUPT) == 100,
              f"len={len(write_fence._WARNED_CORRUPT)}")
        check("oldest entries are evicted first",
              (0, 10) not in write_fence._WARNED_CORRUPT
              and (49, 10) not in write_fence._WARNED_CORRUPT
              and (50, 10) in write_fence._WARNED_CORRUPT and (149, 10) in write_fence._WARNED_CORRUPT)
        n0 = len(write_fence._WARNED_CORRUPT)
        check("re-noting a remembered file does not grow the set",
              write_fence._note_corrupt_fence((149, 10)) is False
              and len(write_fence._WARNED_CORRUPT) == n0)
        check("a new file is noted once, then suppressed",
              write_fence._note_corrupt_fence((200, 10)) is True
              and write_fence._note_corrupt_fence((200, 10)) is False)
    finally:
        write_fence._WARNED_CORRUPT.clear()
        write_fence._WARNED_CORRUPT.update(saved)


def test_pid_alive_warns_without_proc() -> None:
    """#110 review, round 4 (write_fence.py): on a platform without /proc
    the pid check falls back to bare os.kill(pid, 0), so a recycled pid
    would keep the fence until its TTL. That weak check now warns once
    per process instead of staying silent. /proc is present here, so
    the absence is faked by stubbing the module's Path."""
    records: list = []
    handler = logging.Handler()
    handler.emit = lambda r: records.append(r)
    logger = logging.getLogger("troubadour.write_fence")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    real_path = write_fence.Path
    old_flag = write_fence._WARNED_NO_PROC

    class _NoProcPath:
        def __init__(self, *args):
            pass

        def is_file(self):
            return False

        def is_dir(self):
            return False

    write_fence.Path = _NoProcPath
    write_fence._WARNED_NO_PROC = False
    try:
        check("pid check still answers True without /proc",
              write_fence.pid_alive(os.getpid()) is True)
        check("missing /proc logs a warning",
              any("weak on this platform" in r.getMessage()
                  for r in records),
              f"records={[r.getMessage() for r in records]}")
        n = len(records)
        write_fence.pid_alive(os.getpid())
        check("the warning fires only once per process",
              len(records) == n, f"records={len(records)}")
    finally:
        write_fence.Path = real_path
        write_fence._WARNED_NO_PROC = old_flag
        logger.removeHandler(handler)
        logger.setLevel(old_level)


def test_fenced_call_real_method_shapes() -> None:
    """#110 review, round 4 (storage/base.py): the total_changes comparison
    that decides whether to roll an open transaction back is pinned here
    on REAL decorated methods, not the synthetic closures of
    test_fenced_call_leave_open_shapes: an early return, a zero-row
    UPDATE, and a write without a commit must each leave
    conn.in_transaction exactly as the contract says."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r4-shapes-"))
    db_path = tmp / "troubadour.db"
    try:
        store = Store(str(db_path))
        uid = store.create_user("shapes@example.com", "password-123456")

        # Early return: the channel already exists, so no DML runs and
        # the transaction _fenced_call opened is rolled back.
        cid = store.internal_channel(uid)
        check("creating the channel leaves no open transaction",
              not store._conn.in_transaction)
        check("internal_channel early return leaves no open transaction",
              store.internal_channel(uid) == cid
              and not store._conn.in_transaction)

        # Zero-row UPDATE: feed_mark_seen on a missing item touches no
        # row, so total_changes is unchanged and the transaction rolls
        # back -- losing nothing.
        check("zero-row UPDATE leaves no open transaction",
              store.feed_mark_seen(uid, 999999) is False
              and not store._conn.in_transaction)

        # Zero-row UPDATE, second shape: the title is not the default,
        # so the guarded UPDATE matches nothing.
        cid3 = store.chat_create(uid, "Custom title")["id"]
        store.chat_set_title_if_default(uid, cid3, "First line")
        check("guarded UPDATE on a non-default title leaves no open "
              "transaction", not store._conn.in_transaction)
        check("the title was not changed by the no-op call",
              store.chat_get(uid, cid3)["title"] == "Custom title")

        # A raise before any DML rolls the transaction back too.
        try:
            store.feed_add(uid, "bogus-kind", "t", "b")
            raised = None
        except StoreError as exc:
            raised = exc
        check("a raise leaves no open transaction",
              raised is not None and not store._conn.in_transaction)

        # Write without commit: _acceptance_insert does a single INSERT
        # and leaves it for the caller, exactly the live shape the
        # docstring audits.
        row = store.project_add(uid, "Shapes", "spec", time.time(), 5, 1000)
        store._acceptance_insert(row["id"], uid, time.time())
        check("single INSERT without commit stays in the open transaction",
              store._conn.in_transaction)
        check("uncommitted acceptance row is visible to the caller",
              store._conn.execute(
                  "SELECT COUNT(*) FROM project_acceptances").fetchone()[0] == 1)
        store._conn.rollback()
        check("rolling the acceptance back leaves no open transaction",
              not store._conn.in_transaction)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_nested_call_does_not_recheck_fence() -> None:
    """#110 review, round 5 (Codex P2, storage/base.py): a nested
    decorated call joins an already-open transaction and must not
    re-check the fence -- the outer call already synchronized, and a
    nested refusal would break the outer method's atomicity
    (create_user commits the user, then _insert_chat refuses). The
    open transaction holds RESERVED, so the drain waits on it; the
    composed write commits before the snapshot or the drain times
    out."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r5-nested-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("nested@example.com", "password-123456")
        cid = store.internal_channel(uid)
        _set_fence(upd_dir, "job-nested", live.pid)
        # No open transaction: the early return refuses while fenced.
        try:
            store.internal_channel(uid)
            raised = None
        except WriteFencedError as exc:
            raised = exc
        check("a top-level decorated call refuses while fenced",
              isinstance(raised, WriteFencedError), f"raised={raised!r}")
        # Joining an open transaction: the same call proceeds -- the
        # transaction holds RESERVED, so the drain waits on it.
        store._conn.execute("BEGIN IMMEDIATE")
        try:
            check("a nested call joins the open transaction under a fence",
                  store.internal_channel(uid) == cid)
        finally:
            store._conn.rollback()
        check("the join left no open transaction",
              not store._conn.in_transaction)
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


def _anchor_chat_count(store, uid: int) -> int:
    return store._conn.execute(
        "SELECT COUNT(*) FROM chats WHERE user_id = ? AND kind = 'assistant'",
        (uid,)).fetchone()[0]


def test_create_user_atomic_when_fence_set_before_insert_chat() -> None:
    """#110 review, round 5 (Codex P2, storage): the Codex repro -- the
    fence is activated immediately before the nested _insert_chat()
    call. Registration must still succeed whole: user, settings and
    anchor chat in one transaction, and for an invite the use consumed
    too. Before the fix the nested call refused after the user row had
    committed, so registration 503'd on an account that already
    existed (retry: "email already registered")."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r5-atomic-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    real_insert_chat = Store._insert_chat
    try:
        store = Store(str(db_path))
        owner = store.create_user("owner@example.com", "password-123456")
        token, _inv = store.invite_create(owner, label="r5", max_uses=1)

        def _fencing_insert_chat(self, user_id, title, kind,
                                 internal=False, _commit=True):
            # The fence goes up between the outer method's admission
            # check and the nested call -- exactly the Codex repro.
            _set_fence(upd_dir, "job-atomic", live.pid)
            return real_insert_chat(self, user_id, title, kind,
                                    internal=internal, _commit=_commit)

        Store._insert_chat = _fencing_insert_chat
        try:
            uid = store.create_user("atomic@example.com", "password-123456")
        finally:
            Store._insert_chat = real_insert_chat
        write_fence.release_write_fence()
        check("registration succeeds when the fence rises mid-call",
              isinstance(uid, int) and store.get_user(uid) is not None)
        check("the anchor chat was created in the same transaction",
              _anchor_chat_count(store, uid) == 1)
        check("no open transaction is left behind",
              not store._conn.in_transaction)

        # And the invite composition: one commit for user + chat + use.
        Store._insert_chat = _fencing_insert_chat
        try:
            uid2 = store.create_user_with_invite(
                "invited@example.com", "password-123456", token)
        finally:
            Store._insert_chat = real_insert_chat
        write_fence.release_write_fence()
        check("invite registration succeeds when the fence rises mid-call",
              isinstance(uid2, int) and store.get_user(uid2) is not None)
        uses = store._conn.execute(
            "SELECT uses, used_by FROM invites").fetchone()
        check("the invite use was consumed by the same commit",
              tuple(uses) == (1, uid2), f"uses={tuple(uses)}")
        check("the invited account has its anchor chat",
              _anchor_chat_count(store, uid2) == 1)
        check("no open transaction is left behind by the invite path",
              not store._conn.in_transaction)
    finally:
        Store._insert_chat = real_insert_chat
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


def test_fenced_call_zero_row_update_with_pending_rows() -> None:
    """#110 review, round 5 (storage/base.py): the total_changes
    comparison rolls back only when NO DML modified any row. A method
    that wrote rows and then runs a guard UPDATE matching nothing still
    has total_changes advanced, so its rows stay in the open
    transaction -- the review's "writes uncommitted rows AND runs a
    guard UPDATE that matches nothing will have its rows rolled back"
    does not hold, because total_changes is cumulative, not net."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r5-zerorow-"))
    db_path = tmp / "troubadour.db"
    try:
        store = Store(str(db_path))
        store._conn.execute(
            "CREATE TABLE probe (id INTEGER PRIMARY KEY, v TEXT)")
        store._conn.commit()

        def _insert_then_zero_row_update(obj):
            obj._conn.execute("INSERT INTO probe (v) VALUES ('x')")
            obj._conn.execute(
                "UPDATE probe SET v = 'y' WHERE v = 'no-such-row'")

        _base._fenced_call(store, _insert_then_zero_row_update, (), {})
        check("INSERT + zero-row UPDATE keeps the transaction open",
              store._conn.in_transaction)
        check("the inserted row is visible to the caller",
              store._conn.execute(
                  "SELECT COUNT(*) FROM probe").fetchone()[0] == 1)
        store._conn.rollback()
        check("rolling back leaves no open transaction",
              not store._conn.in_transaction)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class _LockDepthProbe:
    """Recording stand-in for the store RLock (#110 review, round 7).

    Delegates to the real lock through the public context-manager
    protocol only, tracking re-entrant depth: ``_rolls_back`` takes
    the lock with ``with lock:`` before calling ``_fenced_call``, so
    a fence pre-check that records a depth >= 1 runs under the lock.
    No ``threading`` private API is involved. Any other attribute
    access delegates to the real lock unchanged.
    """

    def __init__(self, real):
        self._real = real
        self.depth = 0

    def __enter__(self):
        self.depth += 1
        return self._real.__enter__()

    def __exit__(self, *exc):
        try:
            return self._real.__exit__(*exc)
        finally:
            self.depth -= 1

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_fenced_call_precheck_runs_under_store_lock() -> None:
    """#110 review, round 5 (storage/base.py): the fence pre-check runs
    inside the store lock -- the _rolls_back decorator takes the lock
    before calling _fenced_call, so a fence set after the pre-check but
    before the lock is acquired cannot happen. The review's window
    (pre-check, then lock, then BEGIN) misreads the order: the
    post-BEGIN re-check is what catches a fence set between the
    pre-check and the BEGIN.

    Round 7: the ownership probe no longer uses ``_is_owned`` (a
    ``threading`` private); a recording stand-in for the lock tracks
    re-entrant depth through the public context-manager protocol, and
    the pre-check records the depth it runs at."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r5-lockorder-"))
    db_path = tmp / "troubadour.db"
    try:
        store = Store(str(db_path))
        uid = store.create_user("lockorder@example.com", "password-123456")
        seen: list = []
        orig_refuse = _base._refuse_if_fenced
        real_lock = store._lock
        probe = _LockDepthProbe(real_lock)
        store._lock = probe

        def _recording_refuse(fence_mod, conn=None):
            # Record the lock depth at each pre-check: >= 1 means the
            # decorator already holds the store lock for this call.
            seen.append(probe.depth)
            return orig_refuse(fence_mod, conn)

        _base._refuse_if_fenced = _recording_refuse
        try:
            store.internal_channel(uid)
        finally:
            _base._refuse_if_fenced = orig_refuse
            store._lock = real_lock
        check("the fence pre-check runs while the store lock is held",
              bool(seen) and all(d >= 1 for d in seen), f"depths={seen}")
        check("the store lock is fully released after the call",
              probe.depth == 0, f"depth={probe.depth}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_feed_refresh_releases_claim_when_fenced() -> None:
    """#110 review, round 5 (Codex P2, nightly.py): feed_refresh claims
    the account in _feed_running before the fenced settings write; a
    refusal there must release the claim, or the account's Feed
    research stops until a restart (work() never starts, so its
    finally never runs)."""
    from server import feed_posts, nightly, research

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r5-feed-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    orig_enabled = research.enabled
    orig_gen = feed_posts.generate
    orig_world = feed_posts.derive_world_topics
    try:
        store = Store(str(db_path))
        uid = store.create_user("feed@example.com", "password-123456")
        store.settings_put(uid, {"base_url": "http://127.0.0.1/v1",
                                 "model": "m"})
        store.settings_set_feed_research_last(uid, 0)

        class _Eng:
            @staticmethod
            def user_busy_human(user_id):
                return False

        research.enabled = lambda: True
        feed_posts.generate = lambda *a, **k: None
        feed_posts.derive_world_topics = lambda *a, **k: []
        _set_fence(upd_dir, "job-feed", live.pid)
        check("a fenced refresh does not start a pass",
              nightly.feed_refresh(store, _Eng(), uid, now=time.time(),
                                   wait=True) is False)
        check("the fenced refresh releases the claim",
              uid not in nightly._feed_running,
              f"running={nightly._feed_running}")
        write_fence.release_write_fence()
        check("the next refresh can start once the fence lifts",
              nightly.feed_refresh(store, _Eng(), uid, now=time.time(),
                                   wait=True) is True)
        check("a completed pass releases the claim too",
              uid not in nightly._feed_running,
              f"running={nightly._feed_running}")
        check("the completed pass advanced the research timestamp",
              float(store.settings_get(uid)["feed_research_last"]) > 0)
    finally:
        research.enabled = orig_enabled
        feed_posts.generate = orig_gen
        feed_posts.derive_world_topics = orig_world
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


def test_ws_node_unregisters_when_touch_fenced() -> None:
    """#110 review, round 5 (Codex P2, node_routes.py): the
    connection-time node_touch runs inside the try/finally now, so a
    fenced touch unregisters the socket instead of leaving it listed
    as online until another connection replaces it or the service
    restarts."""
    from server import node_routes
    from server.node_broker import NodeBroker

    class _FakeWS:
        def __init__(self):
            self.headers = {"authorization": "Bearer device-token"}
            self.sent: list = []
            self.closed = None

        async def accept(self):
            pass

        async def send_json(self, payload):
            self.sent.append(payload)

        async def receive_json(self):
            raise RuntimeError("no frames in this test")

        async def close(self, code=1000, reason=""):
            self.closed = (code, reason)

    class _FakeStore:
        def node_auth_by_token(self, raw_token):
            return ({"id": 7, "user_id": 1, "name": "node-7",
                     "permissions": {}, "paused": False}, "")

        def node_touch(self, *a, **k):
            raise WriteFencedError(
                "Writes are paused while the server updates (job x); "
                "this write was refused, not applied -- retry after "
                "the update completes.", retry_after_s=60)

        def node_audit_add(self, *a, **k):
            return 1

    broker = NodeBroker(None)
    real_broker, real_store = node_routes.node_broker, node_routes.store
    node_routes.node_broker, node_routes.store = broker, _FakeStore()
    ws = _FakeWS()
    try:
        asyncio.run(node_routes.ws_node(ws))
        check("a fenced node_touch unregisters the socket",
              broker.is_online(7) is False)
        check("no welcome frame is sent when the touch is refused",
              not any(f.get("type") == "welcome" for f in ws.sent),
              f"sent={ws.sent}")
    finally:
        node_routes.node_broker, node_routes.store = real_broker, real_store


def test_set_write_fence_clears_warned_corrupt() -> None:
    """#110 review, round 5 (write_fence.py): a new fence starts the
    corrupt-warning set fresh -- keys from a prior update cycle must
    not occupy slots meant for this one's files."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r5-clear-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    saved = dict(write_fence._WARNED_CORRUPT)
    write_fence._WARNED_CORRUPT.clear()
    try:
        for i in range(5):
            write_fence._note_corrupt_fence((i, 10))
        check("five corrupt files are remembered before the new fence",
              len(write_fence._WARNED_CORRUPT) == 5)
        write_fence.set_write_fence("job-clear")
        check("setting a fence clears the remembered corrupt files",
              len(write_fence._WARNED_CORRUPT) == 0)
        check("a corrupt file after the new fence is warned about again",
              write_fence._note_corrupt_fence((99, 10)) is True
              and write_fence._note_corrupt_fence((99, 10)) is False
              and len(write_fence._WARNED_CORRUPT) == 1)
    finally:
        write_fence._WARNED_CORRUPT.clear()
        write_fence._WARNED_CORRUPT.update(saved)
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_corrupt_fence_status_carries_path() -> None:
    """#110 review, round 5 (updater.py, web/updates.js): a corrupt fence
    is surfaced by system_status with corrupt=True and the file path,
    so the Settings screen can name the file to remove instead of
    rendering "writes paused since <mtime>" with no job and no remedy."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r5-corrupt-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    try:
        (upd_dir / "write-fence.json").write_text("{not json",
                                                  encoding="utf-8")
        (upd_dir / "state.json").write_text("{also not json",
                                            encoding="utf-8")
        fence = updater._fence_with_path()
        check("a corrupt fence is reported active",
              fence is not None, f"fence={fence!r}")
        check("the corrupt fence is flagged corrupt",
              bool(fence and fence.get("corrupt")), f"fence={fence!r}")
        check("the corrupt fence carries its file path",
              bool(fence)
              and str(fence.get("path", "")).endswith("write-fence.json"),
              f"fence={fence!r}")
        check("the corrupt fence path is the update dir's file",
              bool(fence)
              and fence.get("path") == str(upd_dir / "write-fence.json"),
              f"fence={fence!r}")
    finally:
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_fence_refusal_counts_only_store_writes() -> None:
    """#110 review, round 5, revised round 8 (engine_events.py): the
    refusal count is one per refused STORE write, not per check. A
    turn start refused at the engine-level re-check counts ZERO -- no
    Store write was attempted -- while a write that actually reaches
    the fenced Store seam counts one. (Round 5 pinned the old
    semantics, one per refused action; round 8 found engine-level
    admission refusals inflated writes_refused in the job state.)"""
    from server.engine import Engine

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r5-count-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("count@example.com", "password-123456")
        cid = store.chat_create(uid, "Count chat")["id"]
        hub = _RecordingHub()
        eng = Engine(store, object(), hub)
        write_fence.clear_refused_writes()
        _set_fence(upd_dir, "job-count", live.pid)
        eng._busy.add(cid)
        eng._stops[cid] = threading.Event()
        chat = store.chat_get(uid, cid)
        eng._start_turn_guarded(uid, cid, "hello during the fence", chat,
                                qid=991)
        check("one refused turn start counts zero refusals (no Store "
              "write was attempted)",
              write_fence.read_refused_writes() == 0,
              f"count={write_fence.read_refused_writes()}")
        check("the refused turn start gets one write_fenced frame",
              len([f for f in hub.frames
                   if f.get("type") == "write_fenced"]) == 1,
              f"types={[f.get('type') for f in hub.frames]}")
        try:
            store.create_user("counted@example.com", "password-123456")
            raised = None
        except WriteFencedError as exc:
            raised = exc
        check("a fenced Store write is refused at the seam",
              raised is not None, f"raised={raised!r}")
        check("the Store-seam refusal counts exactly one",
              write_fence.read_refused_writes() == 1,
              f"count={write_fence.read_refused_writes()}")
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


def main() -> int:
    _run(test_warned_corrupt_capped)
    _run(test_pid_alive_warns_without_proc)
    _run(test_fenced_call_real_method_shapes)
    _run(test_nested_call_does_not_recheck_fence)
    _run(test_create_user_atomic_when_fence_set_before_insert_chat)
    _run(test_fenced_call_zero_row_update_with_pending_rows)
    _run(test_fenced_call_precheck_runs_under_store_lock)
    _run(test_feed_refresh_releases_claim_when_fenced)
    _run(test_ws_node_unregisters_when_touch_fenced)
    _run(test_set_write_fence_clears_warned_corrupt)
    _run(test_corrupt_fence_status_carries_path)
    _run(test_fence_refusal_counts_only_store_writes)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
