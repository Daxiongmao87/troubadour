"""Write fence: the #110 review-triage tests, round 8 (#97).

Round 8 (review-o-tron 06:11:29Z / 06:26:34Z on #110): 4 Medium + 8 Low.

* the 503 body (and every ``write_fenced`` frame) no longer embeds the
  updater job id -- it is internal orchestration state; the client
  sees the pause and the retry window only, and the job id stays
  server-side in the log (errors.py / storage/base.py);
* a fenced node WebSocket now gets a transient ``write_fenced`` frame
  and a 1013 close naming the pause and the retry window instead of
  a silent drop (node_routes.py) -- pinned both with fakes and
  against a live server;
* the corrupt-fence path is pinned end-to-end through
  ``system_status()``, not just ``_fence_with_path()`` (updater.py);
  the review's claim that the pid gate deletes corrupt fences first
  did not reproduce -- the corrupt branch returns before the pid
  gate, verified by probe -- so no restructure was needed, only the
  missing end-to-end pin; the parseable-dict hole the review named
  alongside it WAS real -- a fence with pid None was deleted as
  stale (fail-open) and a str pid crashed the check -- so a fence
  with no usable pid now reads as corrupt-active instead
  (write_fence.py);
* a fence that expired very recently (within 30 s) caps the health
  wait at the grace window instead of handing out the full
  configured timeout (apply_update.py) -- a literal still-active
  treatment would reintroduce round 4's 1 s stub, so the cap is the
  grace itself, never shorter;
* ``_fence_refusal`` imports ``write_fence`` once at module level
  instead of lazily on every call (engine_events.py);
* engine-level admission refusals no longer inflate
  ``writes_refused`` -- only refusals that reach the Store seam
  count (storage/base.py ``count=False``);
* the boot-time fence exemption is thread-local, so another thread's
  decorated write cannot bypass the fence while ``__init__`` still
  runs (db.py / storage/base.py);
* a decorated call's BEGIN IMMEDIATE runs with a raised busy timeout
  (120 s) and restores the connection's own timeout after, so a
  read-like early return waits out a slow external holder instead
  of dying 'database is locked' (storage/base.py);
* ``pid_alive`` treats an existing-but-unreadable /proc cmdline as a
  stale pid (with a warning) instead of a live updater child
  (write_fence.py);
* ``project_add`` composes its agent-chat insert and its project
  insert into one transaction -- a nested ``chat_create`` commit used
  to release the write lock, letting the updater snapshot between
  the chat and the project and revert the acknowledged project on
  rollback (storage/projects.py, storage/chats.py; Codex P1);
* a turn that fails mid-loop after the fence activates reports
  transiently instead of raising out of ``_run_turn`` with no frame
  reaching the browser (engine.py, engine_events.py; Codex P2);
* the ``total_changes`` comparison's lock invariant is stated where
  it is read, so a future refactor cannot silently drop it
  (storage/base.py);
* the dequeue test runs a real turn end-to-end now (r4), and the
  node-touch-fenced unregister path is covered by a live-server
  WebSocket integration test (this file).

Shares the harness helpers of tests/test_write_fence_review110.py.
The core fence tests live in tests/test_write_fence.py.
"""

from __future__ import annotations

import asyncio
import inspect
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

import requests  # noqa: E402
import websockets  # noqa: E402
from websockets.exceptions import ConnectionClosed  # noqa: E402

from server import engine_events, updater, write_fence  # noqa: E402
import server.storage.base as _base  # noqa: E402
from server.db import Store, WriteFencedError  # noqa: E402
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


def test_503_detail_omits_job_id() -> None:
    """#110 review, round 8 (storage/base.py, errors.py): the refusal
    message -- which the 503 handler and every write_fenced frame
    render verbatim -- must not embed the updater job id. The job id
    stays server-side, on the log line."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r8-noid-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    records: list = []
    handler = logging.Handler()
    handler.emit = lambda r: records.append(r)
    logger = logging.getLogger("troubadour.storage.base")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        store = Store(str(db_path))
        store.create_user("noid@example.com", "password-123456")
        _set_fence(upd_dir, "job-secret-123", live.pid)
        try:
            store.create_user("noid2@example.com", "password-123456")
            raised = None
        except WriteFencedError as exc:
            raised = exc
        check("fenced write is still refused with a retry window",
              raised is not None and raised.retry_after_s > 0
              and "refused" in str(raised), f"raised={raised!r}")
        check("the client-facing message omits the job id",
              raised is not None and "job-secret-123" not in str(raised)
              and "job " not in str(raised), f"msg={str(raised)!r}")
        check("the job id is kept server-side, on the log line",
              any("job-secret-123" in r.getMessage() for r in records),
              f"records={[r.getMessage() for r in records]}")
    finally:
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


def test_node_ws_fenced_frame_and_close() -> None:
    """#110 review, round 8 (node_routes.py): a fenced node_touch must
    not drop the socket silently. The client gets a transient
    write_fenced frame naming the pause and the retry window, then a
    1013 (try again later) close with a reason saying the same, so it
    backs off instead of retry-looping. Fakes only -- the live-server
    equivalent is test_live_node_ws_fenced below."""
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
                "Writes are paused while the server updates; this write "
                "was refused, not applied -- retry after the update "
                "completes.", retry_after_s=60)

        def node_audit_add(self, *a, **k):
            return 1

    broker = NodeBroker(None)
    real_broker, real_store = node_routes.node_broker, node_routes.store
    node_routes.node_broker, node_routes.store = broker, _FakeStore()
    ws = _FakeWS()
    try:
        asyncio.run(node_routes.ws_node(ws))
        frames = [f for f in ws.sent if f.get("type") == "write_fenced"]
        check("a fenced node_touch sends a write_fenced frame",
              len(frames) == 1, f"sent={ws.sent}")
        check("the frame names the retry window",
              bool(frames) and frames[0].get("retry_after_s") == 60
              and "retry" in (frames[0].get("detail") or "").lower(),
              f"frame={frames[0] if frames else None}")
        check("no welcome frame is sent when the touch is refused",
              not any(f.get("type") == "welcome" for f in ws.sent),
              f"sent={ws.sent}")
        check("the socket closes with 1013 and a retry reason",
              ws.closed is not None and ws.closed[0] == 1013
              and "retry" in ws.closed[1].lower(),
              f"closed={ws.closed}")
        check("a fenced node_touch unregisters the socket",
              broker.is_online(7) is False)
    finally:
        node_routes.node_broker, node_routes.store = real_broker, real_store


def test_corrupt_fence_end_to_end_system_status() -> None:
    """#110 review, round 8 (updater.py): the corrupt-fence path driven
    end-to-end through system_status(), not just _fence_with_path().
    A torn fence file must surface corrupt=True with its path, so the
    Settings remedy can render while writes 503. The release cache is
    seeded so no network check runs."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r8-corrupt-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    old_cache = updater._release_cache
    updater._release_cache = {"checked_at": time.time(), "release": None,
                              "error": None}
    try:
        (upd_dir / "write-fence.json").write_text("{not json",
                                                  encoding="utf-8")
        (upd_dir / "state.json").write_text("{also not json",
                                            encoding="utf-8")
        status = updater.system_status()
        fence = status.get("write_fence")
        check("system_status reports the corrupt fence active",
              fence is not None, f"fence={fence!r}")
        check("the end-to-end fence is flagged corrupt",
              bool(fence and fence.get("corrupt")), f"fence={fence!r}")
        check("the end-to-end corrupt fence carries its file path",
              bool(fence)
              and fence.get("path") == str(upd_dir / "write-fence.json"),
              f"fence={fence!r}")
        check("the corrupt fence file is NOT deleted as stale",
              (upd_dir / "write-fence.json").is_file())
    finally:
        updater._release_cache = old_cache
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_recently_expired_fence_health_timeout() -> None:
    """#110 review, round 8 (apply_update.py): a fence that expired
    very recently (within 30 s) caps the health wait at the grace
    window instead of handing out the full configured timeout -- the
    verdict lands soon after the fence's expiry instead of leaving
    writes unprotected for a long configured timeout. A literal
    still-active treatment would hand the formula a negative
    remaining lifetime and reintroduce round 4's 1 s stub, so the
    cap is the grace itself, never shorter."""
    mod = _load_apply_update()
    check("no fence -> timeout unchanged",
          mod._fence_bounded_health_timeout(30.0, None) == 30.0)
    fence = {"job_id": "j", "fence_until": time.time() + 600}
    capped = mod._fence_bounded_health_timeout(3600.0, fence)
    check("live fence -> capped to remaining lifetime less the reserve",
          400 < capped <= 600 - mod._FENCE_ROLLBACK_RESERVE_S,
          f"capped={capped}")
    recent = {"job_id": "j", "fence_until": time.time() - 10}
    check("recently expired fence + long timeout -> capped at the "
          "30 s grace, not the full timeout",
          mod._fence_bounded_health_timeout(3600.0, recent)
          == mod._FENCE_RECENTLY_EXPIRED_S,
          f"got={mod._fence_bounded_health_timeout(3600.0, recent)}")
    check("recently expired fence + default timeout -> unchanged "
          "(round 4's expired-fence rule stands at the default)",
          mod._fence_bounded_health_timeout(30.0, recent) == 30.0)
    check("recently expired fence + short timeout -> not raised",
          mod._fence_bounded_health_timeout(10.0, recent) == 10.0)
    old = {"job_id": "j", "fence_until": time.time() - 120}
    check("long-expired fence -> full timeout, not the grace cap",
          mod._fence_bounded_health_timeout(3600.0, old) == 3600.0)


def test_fence_refusal_module_level_import() -> None:
    """#110 review, round 8 (engine_events.py): write_fence is imported
    once at module level, not lazily inside _fence_refusal on every
    message submission and turn start -- and the lazy import's silent
    fail-open (except ImportError: return None) is gone with it."""
    check("engine_events imports write_fence at module level",
          engine_events._fence is write_fence)
    src = inspect.getsource(engine_events.EngineEventsMixin._fence_refusal)
    check("_fence_refusal does no lazy import",
          "import write_fence" not in src
          and "ImportError" not in src, f"src={src[:200]!r}")
    check("_fence_refusal checks the fence without counting",
          "count=False" in src, f"src={src[:200]!r}")


def test_fence_refusal_does_not_count() -> None:
    """#110 review, round 8 (engine_events.py, storage/base.py): an
    engine-level admission check refuses with count=False, so the
    refusal count -- writes_refused in the job state -- is not
    inflated by messages refused before any Store write was
    attempted."""
    from server.engine import Engine

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r8-nocount-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("nocount@example.com", "password-123456")
        cid = store.chat_create(uid, "No-count chat")["id"]
        hub = _RecordingHub()
        eng = Engine(store, object(), hub)
        write_fence.clear_refused_writes()
        _set_fence(upd_dir, "job-nocount", live.pid)
        refusal = eng._fence_refusal()
        check("the engine-level check returns the refusal",
              refusal is not None and isinstance(refusal, WriteFencedError))
        check("the engine-level refusal counts zero",
              write_fence.read_refused_writes() == 0,
              f"count={write_fence.read_refused_writes()}")
        eng.submit_user_message(uid, cid, "refused at submit", qid=783)
        check("a fenced submit still gets its write_fenced frame",
              len([f for f in hub.frames
                   if f.get("type") == "write_fenced"]) == 1)
        check("the fenced submit counts zero too",
              write_fence.read_refused_writes() == 0,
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


def test_fence_exempt_is_thread_local() -> None:
    """#110 review, round 8 (db.py, storage/base.py): the boot-time
    fence exemption is thread-local. Only the thread that set it --
    the __init__ thread running _create_schema -- is exempt; another
    thread calling a decorated write at the same moment is refused
    while fenced, and reads the flag as False by default."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r8-local-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("local@example.com", "password-123456")
        check("the exemption reads False on the main thread after init",
              store._fence_exempt_local.active is False)
        seen: dict = {}

        def _other_thread():
            # A thread that never set the flag has no attribute at
            # all -- the production read is getattr(..., "active",
            # False), so the test reads it the same way.
            seen["active"] = getattr(store._fence_exempt_local,
                                     "active", False)
            try:
                store.internal_channel(uid)
                seen["raised"] = None
            except WriteFencedError as exc:
                seen["raised"] = exc

        _set_fence(upd_dir, "job-local", live.pid)
        # Simulate __init__ still running on THIS thread only.
        store._fence_exempt_local.active = True
        try:
            t = threading.Thread(target=_other_thread)
            t.start()
            t.join(timeout=10)
            check("another thread reads the exemption as False",
                  seen.get("active") is False, f"seen={seen}")
            check("another thread's decorated write is refused while "
                  "fenced, not exempt",
                  isinstance(seen.get("raised"), WriteFencedError),
                  f"raised={seen.get('raised')!r}")
            check("the exempt thread's own write still goes through",
                  store.internal_channel(uid) is not None)
        finally:
            store._fence_exempt_local.active = False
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


def test_begin_waits_past_raised_busy_bound() -> None:
    """#110 review, round 8 (storage/base.py): the raised busy timeout
    is what governs the BEGIN -- with the bound monkeypatched down to
    300 ms, a decorated call still fails 'database is locked' when
    the holder outlives it. The default 120 s bound is pinned the
    other way by test_decorated_early_return_under_contention (r4),
    where the same shape waits the holder out."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r8-bound-"))
    db_path = tmp / "troubadour.db"
    try:
        store = Store(str(db_path))
        uid = store.create_user("bound@example.com", "password-123456")
        cid = store.internal_channel(uid)
        store._conn.execute(
            "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        store._conn.commit()
        old_bound = _base._FENCED_BEGIN_BUSY_TIMEOUT_MS
        _base._FENCED_BEGIN_BUSY_TIMEOUT_MS = 300
        ready = tmp / "holder-ready"
        code = ("import sqlite3, sys, time\n"
                "c = sqlite3.connect(sys.argv[1], timeout=30)\n"
                "c.execute('BEGIN IMMEDIATE')\n"
                "c.execute(\"INSERT INTO notes (body) VALUES ('held')\")\n"
                "open(sys.argv[2], 'w').write('held')\n"
                "time.sleep(30)\n")
        holder = subprocess.Popen([sys.executable, "-c", code,
                                   str(db_path), str(ready)])
        try:
            deadline = time.time() + 10
            while not ready.is_file() and time.time() < deadline:
                time.sleep(0.05)
            assert ready.is_file(), "holder never took its write lock"
            try:
                store.internal_channel(uid)
                raised = None
            except Exception as exc:  # noqa: BLE001 - assert on the type
                raised = exc
            check("a holder past the raised bound still fails "
                  "'database is locked'",
                  raised is not None
                  and "database is locked" in str(raised),
                  f"raised={raised!r}")
        finally:
            _base._FENCED_BEGIN_BUSY_TIMEOUT_MS = old_bound
            holder.terminate()
            try:
                holder.wait(timeout=5)
            except subprocess.TimeoutExpired:
                holder.kill()
        check("the same call succeeds once the lock is released",
              store.internal_channel(uid) == cid)
        check("no transaction is left open by the contention failure",
              not store._conn.in_transaction)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_pid_alive_unreadable_cmdline_is_stale() -> None:
    """#110 review, round 8 (write_fence.py): when /proc/<pid>/cmdline
    exists but cannot be read, the pid is treated as stale (with a
    warning), not as a live updater child -- an unreadable cmdline is
    more consistent with a recycled pid than with the updater child
    that just wrote its own fence file. /proc is present here, so the
    unreadable read is faked by stubbing the module's Path."""
    records: list = []
    handler = logging.Handler()
    handler.emit = lambda r: records.append(r)
    logger = logging.getLogger("troubadour.write_fence")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    real_path = write_fence.Path
    pid = os.getpid()

    class _UnreadableCmdlinePath:
        """Every path behaves really except /proc/<pid>/cmdline,
        which exists but raises OSError on read."""

        def __init__(self, *args):
            self._real = real_path(*args)
            self._target = str(self._real) == f"/proc/{pid}/cmdline"

        def is_file(self):
            return True if self._target else self._real.is_file()

        def is_dir(self):
            return self._real.is_dir()

        def read_bytes(self):
            if self._target:
                raise OSError("permission denied (stubbed)")
            return self._real.read_bytes()

    write_fence.Path = _UnreadableCmdlinePath
    try:
        check("an unreadable cmdline reads as a stale pid",
              write_fence.pid_alive(pid) is False)
        check("the stale verdict logs a warning",
              any("cannot be read" in r.getMessage() for r in records),
              f"records={[r.getMessage() for r in records]}")
    finally:
        write_fence.Path = real_path
        logger.removeHandler(handler)
        logger.setLevel(old_level)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_live_node_ws_fenced() -> None:
    """#110 review, round 8 (node_routes.py): the node-touch-fenced
    unregister path against a LIVE server -- the real WebSocket
    handshake, the real device-token auth, and the real broker, the
    way test_http_edge does it for REST. Unfenced the node gets its
    welcome; fenced it gets a write_fenced frame and a 1013 close
    naming the retry window, and the broker lists it offline."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r8-wslive-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    db_path = tmp / "troubadour.db"
    env = dict(os.environ)
    env.update(
        {
            "TROUBADOUR_BIND": "127.0.0.1",
            "TROUBADOUR_PORT": str(port),
            "TROUBADOUR_DB_PATH": str(db_path),
            "TROUBADOUR_SANDBOX_ROOT": str(tmp / "sandboxes"),
            "TROUBADOUR_UPLOAD_ROOT": str(tmp / "uploads"),
            "TROUBADOUR_UPDATE_DIR": str(upd_dir),
            "TROUBADOUR_REGISTRATION": "open",
            "TROUBADOUR_CRON_ENABLED": "false",
        }
    )
    live = _live_fence_pid()
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level",
         "warning"],
        cwd=str(ROOT), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        from scripts.release_smoke import STARTUP_POLL_S, STARTUP_WINDOW_S
        started = time.monotonic()
        ready = False
        while srv.poll() is None and time.monotonic() - started < STARTUP_WINDOW_S:
            try:
                if requests.get(f"{base}/healthz", timeout=2).status_code == 200:
                    ready = True
                    break
            except requests.RequestException:
                pass
            time.sleep(STARTUP_POLL_S)
        check("live server boots cleanly", ready,
              f"elapsed={time.monotonic() - started:.2f}s rc={srv.poll()}")
        if not ready:
            return
        owner_s = requests.Session()
        r_o = owner_s.post(
            f"{base}/api/register",
            json={"email": "owner@example.com",
                  "password": "owner-password-123"},
            timeout=10,
        )
        check("owner registered", r_o.status_code == 201,
              str(r_o.status_code))
        if r_o.status_code != 201:
            return
        r_s = owner_s.post(
            f"{base}/api/nodes/enroll/start",
            json={"device_id": "dev-r8", "name": "R8 Node",
                  "os": "linux", "arch": "x86_64"},
            timeout=10,
        )
        check("node enrollment started", r_s.status_code == 200,
              f"status={r_s.status_code} body={r_s.text[:120]}")
        if r_s.status_code != 200:
            return
        r_a = owner_s.post(
            f"{base}/api/nodes/enroll/approve",
            json={"user_code": r_s.json()["user_code"]}, timeout=10)
        check("node enrollment approved", r_a.status_code == 200,
              f"status={r_a.status_code} body={r_a.text[:120]}")
        r_p = owner_s.post(
            f"{base}/api/nodes/enroll/poll",
            json={"enroll_id": r_s.json()["enroll_id"],
                  "device_id": "dev-r8"},
            timeout=10,
        )
        check("node enrollment poll issues a device token",
              r_p.status_code == 200
              and str(r_p.json().get("device_token", "")).startswith("tbn_"),
              f"status={r_p.status_code} body={r_p.text[:120]}")
        if r_p.status_code != 200:
            return
        token = r_p.json()["device_token"]
        node_id = r_p.json()["node_id"]

        async def _connect():
            return await websockets.connect(
                f"ws://127.0.0.1:{port}/ws/nodes",
                additional_headers={
                    "Authorization": f"Bearer {token}"},
                open_timeout=10, close_timeout=5)

        async def _ws_flow():
            out: dict = {}
            ws = await _connect()
            try:
                first = json.loads(await asyncio.wait_for(ws.recv(), 10))
            finally:
                await ws.close()
            out["welcome"] = first
            # Fence up: the same handshake must end in a write_fenced
            # frame and a 1013 close, not a welcome.
            old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
            os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
            try:
                _set_fence(upd_dir, "job-ws-live", live.pid)
            finally:
                if old_dir is None:
                    os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
                else:
                    os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
            ws = await _connect()
            try:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 10))
                out["fenced_frame"] = frame
                try:
                    await asyncio.wait_for(ws.recv(), 10)
                    out["close"] = None
                except ConnectionClosed as exc:
                    out["close"] = (exc.code, exc.reason)
            finally:
                try:
                    await ws.close()
                except Exception:
                    pass
            # The fenced socket must already be unregistered here --
            # before any later connection -- or the node would read
            # online until another connection replaced it.
            out["mid_nodes"] = owner_s.get(
                f"{base}/api/nodes", timeout=10).json().get("nodes", [])
            # Fence down: the handshake works again.
            (upd_dir / "write-fence.json").unlink(missing_ok=True)
            ws = await _connect()
            try:
                again = json.loads(await asyncio.wait_for(ws.recv(), 10))
            finally:
                await ws.close()
            out["welcome_again"] = again
            return out

        flow = asyncio.run(_ws_flow())
        check("unfenced node WS gets its welcome frame",
              (flow.get("welcome") or {}).get("type") == "welcome",
              f"got={flow.get('welcome')}")
        fenced = flow.get("fenced_frame") or {}
        check("fenced node WS gets a write_fenced frame, not a welcome",
              fenced.get("type") == "write_fenced",
              f"got={fenced}")
        check("the live frame names the retry window",
              isinstance(fenced.get("retry_after_s"), int)
              and fenced["retry_after_s"] > 0
              and "retry" in (fenced.get("detail") or "").lower(),
              f"frame={fenced}")
        close = flow.get("close")
        check("the live socket closes with 1013 and a retry reason",
              close is not None and close[0] == 1013
              and "retry" in (close[1] or "").lower(),
              f"close={close}")
        nodes = flow.get("mid_nodes", [])
        mine = [n for n in nodes if n.get("id") == node_id]
        check("the fenced node is listed offline right after its "
              "close, not left online",
              bool(mine) and mine[0].get("status") == "offline",
              f"nodes={nodes}")
        check("the node connects again once the fence is released",
              (flow.get("welcome_again") or {}).get("type") == "welcome",
              f"got={flow.get('welcome_again')}")
    finally:
        live.terminate()
        try:
            live.wait(timeout=5)
        except subprocess.TimeoutExpired:
            live.kill()
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        shutil.rmtree(tmp, ignore_errors=True)


def test_parseable_fence_without_pid_is_corrupt() -> None:
    """#110 review, round 8 (updater.py:689, write_fence.py): the
    review's mechanism was wrong -- a torn or unreadable file reaches
    _corrupt_fence_active BEFORE the pid gate, so no restructure was
    needed -- but the parseable-dict hole it named alongside is real
    and is fixed here: a fence with pid None used to be deleted as
    stale (fail-open: writes re-admitted while the updater might
    still run), and a str pid crashed write_fence_active with
    TypeError. Both now read as corrupt and active end-to-end
    through system_status(), with the file kept so the Settings
    remedy can name it."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r8-nopid-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    old_cache = updater._release_cache
    updater._release_cache = {"checked_at": time.time(), "release": None,
                              "error": None}
    try:
        (upd_dir / "state.json").write_text("{also not json",
                                            encoding="utf-8")
        for pid in (None, "not-an-int"):
            fence = {"job_id": "job-nopid", "fenced_at": time.time(),
                     "fence_until": time.time() + 600,
                     "reason": "hand-written fence", "pid": pid}
            (upd_dir / "write-fence.json").write_text(
                json.dumps(fence), encoding="utf-8")
            status = updater.system_status()
            got = status.get("write_fence")
            check(f"a parseable fence with pid {pid!r} is reported "
                  "active end-to-end",
                  got is not None, f"fence={got!r}")
            check(f"the pid-{pid!r} fence is flagged corrupt",
                  bool(got and got.get("corrupt")), f"fence={got!r}")
            check(f"the pid-{pid!r} fence carries its file path",
                  bool(got)
                  and got.get("path") == str(upd_dir / "write-fence.json"),
                  f"fence={got!r}")
            check(f"the pid-{pid!r} fence file is NOT deleted as stale",
                  (upd_dir / "write-fence.json").is_file())
    finally:
        updater._release_cache = old_cache
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def test_project_add_nested_commit_fence() -> None:
    """#110 review, round 8 (storage/base.py:393, Codex P1): a
    decorated method that commits through a nested call and then
    writes more breaks the fence -- project_add's nested
    chat_create() committed, releasing the SQLite write lock, before
    the project insert. A fence set and drained in that gap let the
    snapshot land between the chat and the project, so the insert
    committed after the snapshot and a rollback reverted the
    acknowledged project. Fixed by composing chat + project into one
    transaction (_commit=False, as create_user does since round 5):
    the drain now waits on the open transaction, so the snapshot
    cannot land between them.

    The test hooks the connection's first commit during project_add
    and runs the updater's own sequence there -- fence set, drain,
    snapshot -- then checks the snapshot holds the project, i.e.
    what a rollback would restore from still contains the
    acknowledged write."""
    mod = _load_apply_update()
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r8-p1-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("p1@example.com", "password-123456")
        real_conn = store._conn
        snap_path = tmp / "snap.db"
        state: dict = {"hooked": False}

        class _HookConn:
            """The store's connection, running the updater's fence +
            drain + snapshot sequence right after its first commit."""

            def __init__(self, real):
                self._real = real

            def commit(self):
                self._real.commit()
                if not state["hooked"]:
                    state["hooked"] = True
                    _set_fence(upd_dir, "job-p1", live.pid)
                    mod._drain_writers(db_path, timeout_s=5.0)
                    updater.backup_database(db_path, snap_path)

            def execute(self, *a, **k):
                return self._real.execute(*a, **k)

            def rollback(self):
                return self._real.rollback()

            @property
            def total_changes(self):
                return self._real.total_changes

            @property
            def in_transaction(self):
                return self._real.in_transaction

            def __getattr__(self, name):
                return getattr(self._real, name)

        store._local.conn = _HookConn(real_conn)
        proj = store.project_add(uid, "P1 project", "spec", time.time())
        check("project_add returns the project",
              proj is not None and proj.get("title") == "P1 project",
              f"proj={proj!r}")
        check("the updater hook ran on the first commit",
              state["hooked"] is True)
        snap = sqlite3.connect(str(snap_path))
        snap.row_factory = sqlite3.Row
        try:
            rows = snap.execute("SELECT id FROM projects").fetchall()
            chats = snap.execute(
                "SELECT id FROM chats WHERE title = 'P1 project'"
            ).fetchall()
        finally:
            snap.close()
        check("the snapshot taken mid-method holds the project row",
              bool(proj) and any(r["id"] == proj["id"] for r in rows),
              f"projects={[dict(r) for r in rows]}")
        check("the snapshot holds the composed agent chat too",
              len(chats) == 1, f"chats={[dict(r) for r in chats]}")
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


def test_run_turn_mid_turn_fence_reports_transiently() -> None:
    """#110 review, round 8 (engine_events.py:45, Codex P2): if the
    fence activates while an admitted turn is running, its next
    persisted event raises -- and _run_turn's error handler used to
    report that failure with a plain stored ``error`` emit, which
    hits the same fenced append and raises again, so no terminal or
    write_fenced frame reached the browser and the turn looked busy
    forever. The handler now goes through _emit_error_or_fenced, the
    same transient fallback the pre-loop path uses.

    The test runs a real _run_turn whose model call sets the fence
    and then fails, and checks the browser-facing frames."""
    from server.engine import Engine
    import agentcore.loop as _loop

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r8-midturn-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("midturn@example.com", "password-123456")
        cid = store.chat_create(uid, "Mid-turn chat")["id"]
        hub = _RecordingHub()

        class _FakeManager:
            def ensure(self, user_id):
                return None

        eng = Engine(store, _FakeManager(), hub)
        eng._cfg = lambda user_id: {"base_url": "http://127.0.0.1:9",
                                    "model": "test-model",
                                    "vision": "off"}
        real_run_turn = _loop.run_turn

        def _failing_run_turn(*a, **k):
            # The fence lands mid-turn; the model then fails, so the
            # turn's error report hits the fenced append.
            _set_fence(upd_dir, "job-midturn", live.pid)
            raise RuntimeError("model exploded mid-turn")

        _loop.run_turn = _failing_run_turn
        write_fence.clear_refused_writes()
        try:
            eng._run_turn(uid, cid, "hello")
            raised = None
        except Exception as exc:  # noqa: BLE001 - assert it does not raise
            raised = exc
        finally:
            _loop.run_turn = real_run_turn
        fenced = [f for f in hub.frames
                  if f.get("type") == "write_fenced"]
        errors = [f for f in hub.frames if f.get("type") == "error"]
        check("a mid-turn failure under a fresh fence does not raise "
              "out of _run_turn",
              raised is None, f"raised={raised!r}")
        check("the browser gets a transient write_fenced frame",
              len(fenced) == 1, f"frames={hub.frames}")
        check("the frame names the retry window",
              bool(fenced)
              and fenced[0].get("payload", {}).get("retry_after_s", 0) > 0,
              f"frame={fenced[0] if fenced else None}")
        check("no stored error frame is published -- its append was "
              "refused, not stored",
              not errors, f"errors={errors}")
        check("the chat is not left busy by the fenced failure",
              cid not in eng._busy, f"busy={eng._busy}")
        check("the refused error-report append counts once at the "
              "Store seam",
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
    _run(test_503_detail_omits_job_id)
    _run(test_node_ws_fenced_frame_and_close)
    _run(test_corrupt_fence_end_to_end_system_status)
    _run(test_parseable_fence_without_pid_is_corrupt)
    _run(test_project_add_nested_commit_fence)
    _run(test_run_turn_mid_turn_fence_reports_transiently)
    _run(test_recently_expired_fence_health_timeout)
    _run(test_fence_refusal_module_level_import)
    _run(test_fence_refusal_does_not_count)
    _run(test_fence_exempt_is_thread_local)
    _run(test_begin_waits_past_raised_busy_bound)
    _run(test_pid_alive_unreadable_cmdline_is_stale)
    _run(test_live_node_ws_fenced)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
