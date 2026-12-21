"""Write fence: the #110 review-triage tests (#97).

The review-o-tron / CodeQL / Codex findings on PR #110, each pinned by
a test:

* an unreadable fence file fails closed (write_fence.py:163);
* a fenced boot still heals an interrupted turn (db.py:74);
* a fresh interpreter's first write is refused -- no circular-import
  fail-open (storage/base.py:304);
* _release_fence clears the refused-writes counter (apply_update.py:240);
* the health wait is capped to the fence's remaining lifetime
  (write_fence.py:173, Codex P1);
* a queued message is refused at admission, not parked behind the
  fence (engine.py:198, Codex P2);
* a fenced chat message gets a transient write_fenced frame on the
  socket (the fb216aa Codex finding the queue test extends).

The core fence tests live in tests/test_write_fence.py.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

import requests  # noqa: E402
import websockets

from server import updater, write_fence  # noqa: E402
from server.db import Store, WriteFencedError  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

_APPLY_UPDATE = None


def _load_apply_update():
    global _APPLY_UPDATE
    if _APPLY_UPDATE is None:
        spec = importlib.util.spec_from_file_location(
            "apply_update_under_test", ROOT / "scripts" / "apply_update.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _APPLY_UPDATE = mod
    return _APPLY_UPDATE


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(
        f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:160]}]" if detail else "")
    )


class _UnsupportedPlatform(Exception):
    """The platform cannot provide the live-fence pid stand-in.

    Raised by :func:`_live_fence_pid` when /proc is unavailable or no
    usable ``sleep`` executable can be resolved (macOS, CI runners
    without /proc). The file mains translate it into a SKIP check
    instead of a confusing FAIL (#110 review, round 7).
    """


def _run(fn) -> None:
    """Run one test, recording an unsupported-platform skip instead of
    failing when the live-fence pid stand-in is unavailable."""
    try:
        fn()
    except _UnsupportedPlatform as exc:
        check(f"SKIP {fn.__name__}: {exc}", True)


def _live_fence_pid() -> subprocess.Popen:
    """A live process whose /proc cmdline contains 'apply_update.py'.

    ``updater._pid_alive`` requires the fenced child's cmdline to name
    the updater, so the stand-in runs sleep under the updater's argv[0].

    Round 7: raises :class:`_UnsupportedPlatform` instead of failing
    when the platform has no /proc (macOS, CI runners without it) or
    no usable ``sleep`` -- the stand-in exists only to satisfy the
    /proc/<pid>/cmdline check, so without /proc there is nothing to
    stand in for. Callers create the pid before starting anything
    that needs cleanup, so the skip leaves nothing behind.
    """
    if not Path("/proc").is_dir():
        raise _UnsupportedPlatform(
            "no /proc: the live-fence pid stand-in needs "
            "/proc/<pid>/cmdline (unsupported platform)")
    sleep = shutil.which("sleep") or "/usr/bin/sleep"
    if not Path(sleep).is_file():
        raise _UnsupportedPlatform(
            f"no usable 'sleep' executable ({sleep!r} not found): the "
            "live-fence pid stand-in needs it (unsupported platform)")
    return subprocess.Popen(["apply_update.py", "300"], executable=sleep)


def _set_fence(upd_dir: Path, job_id: str, pid: int, status: str = "running") -> dict:
    """Write a running job state + fence file, the way the child does."""
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    updater.write_state(
        {
            "job_id": job_id,
            "status": status,
            "phase": "migrations",
            "progress": 78,
            "started_at": time.time(),
            "pid": pid,
        }
    )
    return write_fence.set_write_fence(job_id, pid=pid)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _ws_frames(base: str, cookie: str, chat_id: int, text: str,
               qid: int, wait_s: float = 10.0) -> list[dict]:
    """Open a chat socket, send one user_message, collect frames until
    ``wait_s`` elapses. Returns every frame received."""
    frames: list[dict] = []

    async def _run() -> None:
        url = f"{base.replace('http', 'ws')}/ws/chat/{chat_id}"
        async with websockets.connect(
                url, additional_headers={"Cookie": f"tb_session={cookie}"}) as ws:
            await ws.send(json.dumps(
                {"type": "user_message", "text": text, "qid": qid}))
            end = time.time() + wait_s
            while time.time() < end:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.05, end - time.time()))
                except TimeoutError:
                    break
                try:
                    frames.append(json.loads(raw))
                except ValueError:
                    pass

    asyncio.run(_run())
    return frames


def test_ws_fence_refusal() -> None:
    """#110 review finding 2: a chat message sent during the fence gets
    a non-persisted write_fenced frame on the socket -- no DB write --
    and the chat works again once the fence lifts."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-ws-"))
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
    # Round 7: create the live-fence pid before starting the server,
    # so an unsupported-platform skip from _live_fence_pid raises
    # before anything needs cleaning up.
    live = _live_fence_pid()
    srv = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "server.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        from scripts.release_smoke import STARTUP_POLL_S, STARTUP_WINDOW_S
        started = time.monotonic()
        ready = False
        while srv.poll() is None and time.monotonic() - started < STARTUP_WINDOW_S:
            try:
                resp = requests.get(f"{base}/healthz", timeout=2)
            except requests.RequestException:
                resp = None
            if resp is not None and resp.status_code == 200:
                ready = True
                break
            time.sleep(STARTUP_POLL_S)
        check("live server boots cleanly", ready,
              f"elapsed={time.monotonic() - started:.2f}s rc={srv.poll()}")
        if not ready:
            return
        owner_s = requests.Session()
        r_o = owner_s.post(
            f"{base}/api/register",
            json={"email": "owner@example.com", "password": "owner-password-123"},
            timeout=10,
        )
        check("owner registered", r_o.status_code == 201, str(r_o.status_code))
        r_c = owner_s.post(
            f"{base}/api/chats", json={"title": "New chat"}, timeout=10
        )
        check("chat created", r_c.status_code in (200, 201)
              and isinstance(r_c.json().get("id"), int),
              f"status={r_c.status_code} body={r_c.text[:120]}")
        if not isinstance(r_c.json().get("id"), int):
            return
        chat_id = r_c.json()["id"]
        cookie = owner_s.cookies.get("tb_session", "")

        def _event_count() -> int:
            with sqlite3.connect(str(db_path)) as _c:
                return _c.execute("SELECT COUNT(*) FROM events").fetchone()[0]

        events_before = _event_count()
        old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
        os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
        try:
            _set_fence(upd_dir, "job-ws", live.pid)
        finally:
            if old_dir is None:
                os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
            else:
                os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        frames = _ws_frames(base, cookie, chat_id,
                            "hello during the fence", qid=424242)
        refused = [f for f in frames if f.get("type") == "write_fenced"]
        check("fenced chat message gets a write_fenced frame",
              len(refused) == 1,
              f"types={[f.get('type') for f in frames]}")
        if refused:
            f = refused[0]
            p = f.get("payload") or {}
            check("refusal frame is transient (never stored)",
                  f.get("id") is None and f.get("seq") is None,
                  f"id={f.get('id')} seq={f.get('seq')}")
            check("refusal explains the pause and the retry",
                  "paused" in (p.get("text") or "")
                  and "Retry" in (p.get("text") or "")
                  and int(p.get("retry_after_s") or 0) > 0,
                  f"payload={p}")
            check("refusal carries the send's qid",
                  p.get("qid") == 424242, f"payload={p}")
            check("turn refusal is not marked queued, so the client "
                  "clears the dead turn's busy flag and stream",
                  p.get("queued") is not True, f"payload={p}")
        check("no user_message echo was stored or published",
              not [f for f in frames if f.get("type") == "user_message"],
              f"types={[f.get('type') for f in frames]}")
        check("refusal wrote no event row",
              _event_count() == events_before,
              f"before={events_before} after={_event_count()}")

        # Release the fence: the same chat accepts a message again.
        (upd_dir / "write-fence.json").unlink(missing_ok=True)
        frames2 = _ws_frames(base, cookie, chat_id,
                             "hello after the fence", qid=424243)
        echoed = [f for f in frames2 if f.get("type") == "user_message"
                  and (f.get("payload") or {}).get("text") == "hello after the fence"]
        check("message echoes normally once the fence is released",
              len(echoed) == 1,
              f"types={[f.get('type') for f in frames2]}")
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


def test_corrupt_fence() -> None:
    """#110 review finding (write_fence.py:163): an existing fence file
    that cannot be read or parsed is treated as ACTIVE (fail-closed),
    not absent -- except when the job is finished or the file is older
    than the TTL, when it is stale like any other fence."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-corrupt-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        store.create_user("plain@example.com", "password-123456")
        _set_fence(upd_dir, "job-corrupt", live.pid)
        (upd_dir / "write-fence.json").write_bytes(b"\x00\xff not json {{{")
        check(
            "unreadable fence file is treated as active",
            write_fence.write_fence_active() is not None,
        )
        try:
            store.create_user("corrupt@example.com", "password-123456")
            raised = None
        except WriteFencedError as exc:
            raised = exc
        check(
            "write refused while the fence file is unreadable",
            raised is not None and raised.retry_after_s > 0,
            f"raised={raised!r}",
        )
        check(
            "refused write leaves no row behind",
            store.get_user_by_email("corrupt@example.com") is None,
        )

        # Corrupt fence for a finished job: stale, removed.
        _set_fence(upd_dir, "job-done", live.pid, status="succeeded")
        (upd_dir / "write-fence.json").write_bytes(b"garbage")
        check(
            "corrupt fence for a finished job is ignored and removed",
            write_fence.write_fence_active() is None
            and not (upd_dir / "write-fence.json").is_file(),
        )

        # Corrupt fence older than the TTL: stale, removed.
        _set_fence(upd_dir, "job-old", live.pid)
        (upd_dir / "write-fence.json").write_bytes(b"garbage")
        old = time.time() - (write_fence.WRITE_FENCE_MAX_MINUTES + 1) * 60
        os.utime(upd_dir / "write-fence.json", (old, old))
        check(
            "corrupt fence older than the TTL is ignored and removed",
            write_fence.write_fence_active() is None
            and not (upd_dir / "write-fence.json").is_file(),
        )

        # A fence whose expiry cannot be parsed is active too.
        _set_fence(upd_dir, "job-baduntil", live.pid)
        (upd_dir / "write-fence.json").write_text(json.dumps(
            {"job_id": "job-baduntil", "fence_until": "soon",
             "pid": live.pid}))
        check(
            "fence with an unreadable expiry is treated as active",
            write_fence.write_fence_active() is not None,
        )
        write_fence.release_write_fence()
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


def test_fenced_boot_heals() -> None:
    """#110 review finding (db.py:74): the boot-time exemption covers
    the heals, not just the DDL -- a Store created while fenced still
    heals an interrupted turn, because every heal runs synchronously
    inside _create_schema on the same Store."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-heal-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("heal@example.com", "password-123456")
        cid = store.chat_create(uid, "Heal chat")["id"]
        store.events_append(cid, "user_message", {"text": "cut off"})
        _set_fence(upd_dir, "job-heal", live.pid)
        try:
            booted = Store(str(db_path))
            boot_ok = True
        except WriteFencedError:
            boot_ok = False
            booted = None
        check("fenced boot still runs (heal writes exempt)", boot_ok)
        if booted is not None:
            newest = booted._conn.execute(
                "SELECT type FROM events WHERE chat_id = ? "
                "ORDER BY seq DESC LIMIT 1", (cid,)).fetchone()
            check("fenced boot healed the interrupted turn",
                  newest is not None and newest[0] == "interrupted",
                  f"newest={newest[0] if newest else None}")
        write_fence.release_write_fence()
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


def test_fresh_interpreter_first_write() -> None:
    """#110 review finding (storage/base.py:304): the claimed
    circular-import fail-open does not exist -- a fresh interpreter
    whose first import is ``server.db`` still refuses its first write
    while fenced. ``server/__init__.py`` is docstring-only and imports
    nothing, so the lazy ``from server import write_fence`` cannot
    re-enter a partially initialised ``server.db``."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-fresh-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        helper = tmp / "fresh_first_write.py"
        helper.write_text(
            "import os, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from server.db import Store, WriteFencedError\n"
            "s = Store(os.environ['TROUBADOUR_DB_PATH'])\n"
            "try:\n"
            "    s.create_user('a@b.com', 'pw-123456')\n"
            "    print('APPLIED')\n"
            "except WriteFencedError:\n"
            "    print('refused')\n"
        )
        _set_fence(upd_dir, "job-fresh", live.pid)
        env = dict(os.environ)
        env["TROUBADOUR_DB_PATH"] = str(db_path)
        r = subprocess.run(
            [sys.executable, str(helper)], check=False, env=env,
            capture_output=True, text=True, timeout=60,
        )
        check(
            "fresh interpreter refuses its first write while fenced",
            r.returncode == 0 and r.stdout.strip() == "refused",
            f"rc={r.returncode} out={r.stdout.strip()!r} "
            f"err={r.stderr.strip()[-200:]}",
        )
        write_fence.release_write_fence()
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


def test_release_fence_clears_counter() -> None:
    """#110 review finding (apply_update.py:240): _release_fence
    clears the refused-writes counter after reading it, so the next
    job never inherits a stale count."""
    mod = _load_apply_update()
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-release-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        _set_fence(upd_dir, "job-release", live.pid)
        write_fence.note_refused_write()
        check("refusal counted before release",
              write_fence.read_refused_writes() == 1,
              f"count={write_fence.read_refused_writes()}")
        state: dict = {}
        mod._release_fence(state)
        check("release records the refusal count",
              (state.get("write_fence") or {}).get("writes_refused") == 1,
              f"state={state.get('write_fence')}")
        check("release clears the counter file",
              write_fence.read_refused_writes() == 0,
              f"count={write_fence.read_refused_writes()}")
        check("fence file is gone after release",
              not (upd_dir / "write-fence.json").is_file())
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


def test_fence_bounded_health_timeout() -> None:
    """#110 review finding (write_fence.py:173, Codex P1): the health
    wait is capped to the fence's remaining lifetime, less a reserve
    for the rollback, so the update cannot outlive its fence."""
    mod = _load_apply_update()
    check("no fence -> timeout unchanged",
          mod._fence_bounded_health_timeout(30.0, None) == 30.0)
    fence = {"job_id": "j", "fence_until": time.time() + 600}
    capped = mod._fence_bounded_health_timeout(3600.0, fence)
    check("health wait capped to the fence's remaining lifetime",
          400 < capped <= 600 - mod._FENCE_ROLLBACK_RESERVE_S,
          f"capped={capped}")
    check("short timeout is not raised by the cap",
          mod._fence_bounded_health_timeout(30.0, fence) == 30.0)
    expired = {"job_id": "j", "fence_until": time.time() - 10}
    check("expired fence -> full timeout, not a 1 s stub "
          "(#110 review, round 4: the fence is already gone, so there "
          "is no rollback reserve left to protect and the old 0.0 "
          "return failed healthy-but-slow servers into the worst "
          "rollback)",
          mod._fence_bounded_health_timeout(30.0, expired) == 30.0)


class _RecordingHub:
    """A Hub that keeps published frames, for the queue test."""

    def __init__(self):
        self.frames: list[dict] = []

    def publish(self, chat_id, row):
        self.frames.append(row)

    def count(self, chat_id):
        return 0

    def subscribe(self, chat_id):
        raise NotImplementedError

    def unsubscribe(self, chat_id, q):
        pass


def test_queued_message_refused_while_fenced() -> None:
    """#110 review finding (engine.py:198, Codex P2): a message that
    arrives while the fence is active and its chat already has a
    running turn is refused at once -- never queued, where a service
    restart would lose it silently or the fence lifting would run it."""
    from server.engine import Engine

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-queue-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("queue@example.com", "password-123456")
        cid = store.chat_create(uid, "Queue chat")["id"]
        hub = _RecordingHub()
        eng = Engine(store, object(), hub)
        eng._busy.add(cid)  # a turn is running; the message would queue
        _set_fence(upd_dir, "job-queue", live.pid)
        eng.submit_user_message(uid, cid, "hello during the fence", qid=777)
        check("fenced message is not queued",
              not eng._queue.get(cid), f"queue={eng._queue.get(cid)}")
        refused = [f for f in hub.frames if f.get("type") == "write_fenced"]
        check("fenced message gets a write_fenced frame at once",
              len(refused) == 1,
              f"types={[f.get('type') for f in hub.frames]}")
        if refused:
            p = refused[0].get("payload") or {}
            check("refusal carries the send's qid",
                  p.get("qid") == 777, f"payload={p}")
            check("refusal is marked queued, so the client keeps the "
                  "running turn's busy flag and stream",
                  p.get("queued") is True, f"payload={p}")
            check("refusal is transient (never stored)",
                  refused[0].get("id") is None
                  and refused[0].get("seq") is None)
        check("fenced queue refusal is NOT counted (#110 review, "
              "round 8): engine-level admission refuses before any "
              "Store write is attempted, so only refusals that reach "
              "the Store seam count -- see test_idle_message_refused_"
              "before_busy_claim (r3) for the same rule on the idle path",
              write_fence.read_refused_writes() == 0,
              f"count={write_fence.read_refused_writes()}")

        # Fence lifts: the same shape of message queues normally.
        write_fence.release_write_fence()
        hub.frames.clear()
        eng.submit_user_message(uid, cid, "hello after the fence", qid=778)
        check("message queues once the fence is released",
              len(eng._queue.get(cid) or []) == 1,
              f"queue={eng._queue.get(cid)}")
        check("queued frame is emitted",
              any(f.get("type") == "queued" for f in hub.frames),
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


def test_locked_begin_refused_while_fenced() -> None:
    """#110 review (storage/base.py:245): a ``BEGIN IMMEDIATE`` that dies
    'database is locked' -- another connection holding the write lock
    past the busy timeout -- is refused cleanly while the fence is up,
    and re-raised when no fence is up.

    The fence appears between the first check and the BEGIN (the
    interleaving the handler exists for), simulated by a wrapper that
    sets the fence after the first check passes.
    """
    import server.storage.base as _base

    tmp = Path(tempfile.mkdtemp(prefix="tbfence-locked-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        store.create_user("plain@example.com", "password-123456")
        # Fail fast: this thread's busy timeout is 30 s by default.
        store._conn.execute("PRAGMA busy_timeout = 200")
        holder = sqlite3.connect(str(db_path), timeout=30)
        holder.execute("BEGIN IMMEDIATE")
        orig_refuse = _base._refuse_if_fenced
        calls = {"n": 0}

        def _refuse_once(fence_mod, conn=None):
            result = orig_refuse(fence_mod, conn)
            if calls["n"] == 0:
                calls["n"] += 1
                _set_fence(upd_dir, "job-locked", live.pid)
            return result

        try:
            _base._refuse_if_fenced = _refuse_once
            try:
                store.create_user("locked@example.com", "password-123456")
                raised = None
            except WriteFencedError as exc:
                raised = exc
            check(
                "locked BEGIN refused while fenced, not a 500",
                raised is not None and raised.retry_after_s > 0,
                f"raised={raised!r}",
            )
            check(
                "refused write leaves no row behind",
                store.get_user_by_email("locked@example.com") is None,
            )
        finally:
            _base._refuse_if_fenced = orig_refuse
        # No fence up: the same lock must surface as a database error.
        write_fence.release_write_fence()
        try:
            store.create_user("locked2@example.com", "password-123456")
            raised2 = None
        except sqlite3.OperationalError as exc:
            raised2 = exc
        check(
            "locked BEGIN re-raised when no fence is up",
            raised2 is not None and "database is locked" in str(raised2),
            f"raised={raised2!r}",
        )
        holder.rollback()
        holder.close()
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


def main() -> int:
    _run(test_ws_fence_refusal)
    _run(test_corrupt_fence)
    _run(test_fenced_boot_heals)
    _run(test_fresh_interpreter_first_write)
    _run(test_release_fence_clears_counter)
    _run(test_fence_bounded_health_timeout)
    _run(test_queued_message_refused_while_fenced)
    _run(test_locked_begin_refused_while_fenced)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
