"""Write fence for updates (#97).

A write attempted mid-update is refused with an actionable error -- never
applied and then reverted. Covers:

1. Fence lifecycle (``server/updater.py``): active while its job runs and
   its child lives; stale (ignored) when expired, when the job finished,
   or when the child pid died; refusal counting.
2. Enforcement (``server/storage/base.py`` ``_rolls_back``): a Store write
   raises ``WriteFencedError`` while fenced and leaves no row behind;
   boot-time schema/heal writes are exempt so a restarting server can
   still heal and pass its health check.
3. Drain (``scripts/apply_update.py`` ``_drain_writers``): waits for an
   in-flight writer, then proceeds; times out cleanly when one never
   commits.
4. HTTP edge: a fenced mutation answers 503 with Retry-After; the same
   mutation succeeds once the fence is released.
5. End-to-end: a real ``apply_update.py`` run whose Android build
   attempts a real Store write mid-build -- the write is refused, the
   rollback reverts nothing (no pre-rollback archive), and the job state
   records the fence window and the refusal count.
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
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

import requests  # noqa: E402
import websockets

from server import config as _config
from server import updater, write_fence  # noqa: E402
from server.db import Store, WriteFencedError  # noqa: E402
from server.storage.base import _SEEN_EVERY_S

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


def _live_fence_pid() -> subprocess.Popen:
    """A live process whose /proc cmdline contains 'apply_update.py'.

    ``updater._pid_alive`` requires the fenced child's cmdline to name
    the updater, so the stand-in runs sleep under the updater's argv[0].
    """
    sleep = shutil.which("sleep") or "/usr/bin/sleep"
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


def test_fence_lifecycle() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        check(
            "no fence file -> writes may proceed",
            write_fence.write_fence_active() is None,
        )
        store = Store(str(db_path))
        store.create_user("plain@example.com", "password-123456")
        check(
            "no fence -> Store write succeeds",
            store.get_user_by_email("plain@example.com") is not None,
        )

        fence = _set_fence(upd_dir, "job-live", live.pid)
        check(
            "live fence is active",
            write_fence.write_fence_active() is not None
            and write_fence.write_fence_active().get("job_id") == "job-live",
            str(fence.get("job_id")),
        )
        refused_before = write_fence.read_refused_writes()
        try:
            store.create_user("fenced@example.com", "password-123456")
            raised = None
        except WriteFencedError as exc:
            raised = exc
        check(
            "fenced Store write raises WriteFencedError with a retry window",
            raised is not None
            and raised.retry_after_s > 0
            and "refused" in str(raised),
            f"raised={raised!r}",
        )
        check(
            "refused write leaves no row behind",
            store.get_user_by_email("fenced@example.com") is None,
        )
        check(
            "refused write is counted",
            write_fence.read_refused_writes() == refused_before + 1,
            f"count={write_fence.read_refused_writes()}",
        )

        # Reads are not writes: they keep working under the fence.
        check(
            "reads still work while fenced",
            store.get_user_by_email("plain@example.com") is not None,
        )

        # Expired fence: writes proceed again.
        stale = dict(fence)
        stale["fence_until"] = time.time() - 1
        (upd_dir / "write-fence.json").write_text(json.dumps(stale))
        check(
            "expired fence is ignored and removed",
            write_fence.write_fence_active() is None
            and not (upd_dir / "write-fence.json").is_file(),
        )
        store.create_user("after-expiry@example.com", "password-123456")
        check(
            "write proceeds after fence expiry",
            store.get_user_by_email("after-expiry@example.com") is not None,
        )

        # Dead child pid: the fence is stale even inside its TTL.
        _set_fence(upd_dir, "job-dead", 999999)
        check(
            "fence with dead child pid is ignored",
            write_fence.write_fence_active() is None,
        )
        store.create_user("after-dead@example.com", "password-123456")
        check(
            "write proceeds after child death",
            store.get_user_by_email("after-dead@example.com") is not None,
        )

        # Finished job: the fence is stale even with a live child.
        _set_fence(upd_dir, "job-done", live.pid, status="succeeded")
        check(
            "fence for a finished job is ignored",
            write_fence.write_fence_active() is None,
        )

        # Boot exemption: a Store created while a fence is live must still
        # initialise (its schema/heal writes run); a write after init must
        # still refuse. Without the exemption the init itself would raise.
        _set_fence(upd_dir, "job-boot", live.pid)
        try:
            booted = Store(str(db_path))
            boot_ok = True
        except WriteFencedError:
            boot_ok = False
        check("Store boots while fenced (schema/heal writes exempt)", boot_ok)
        try:
            booted.create_user("boot-write@example.com", "password-123456")
            boot_write_refused = False
        except WriteFencedError:
            boot_write_refused = True
        check("write after a fenced boot still refuses", boot_write_refused)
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


def test_drain() -> None:
    mod = _load_apply_update()
    tmp = Path(tempfile.mkdtemp(prefix="tbdrain-"))
    db_path = tmp / "troubadour.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
    conn.commit()
    try:
        # No writer: drain returns at once.
        mod._drain_writers(db_path, timeout_s=5)
        check("drain with no in-flight writer returns immediately", True)

        # A writer holds a write transaction, then commits: drain waits
        # for it and then proceeds (bounded, not stuck). The holder lives
        # on its own thread (a connection cannot be committed from a
        # thread that did not create it), and drain only starts once the
        # holder has actually taken its write lock.
        done = threading.Event()
        started = threading.Event()

        def _hold_and_release():
            h = sqlite3.connect(str(db_path), timeout=5)
            h.execute("BEGIN IMMEDIATE")
            h.execute("INSERT INTO notes (body) VALUES ('held')")
            started.set()
            time.sleep(0.6)
            h.commit()
            h.close()
            done.set()

        threading.Thread(target=_hold_and_release, daemon=True).start()
        assert started.wait(timeout=5), "holder never took its write lock"
        t0 = time.monotonic()
        mod._drain_writers(db_path, timeout_s=10)
        waited = time.monotonic() - t0
        check(
            "drain waits for an in-flight writer, then proceeds",
            done.is_set() and waited >= 0.5,
            f"waited={waited:.2f}s",
        )

        # A writer that never commits: drain fails cleanly, bounded.
        holder2 = sqlite3.connect(str(db_path), timeout=5)
        holder2.execute("BEGIN IMMEDIATE")
        holder2.execute("INSERT INTO notes (body) VALUES ('never')")
        t0 = time.monotonic()
        try:
            mod._drain_writers(db_path, timeout_s=1)
            timed_out = False
        except RuntimeError as exc:
            timed_out = "quiesce" in str(exc)
        elapsed = time.monotonic() - t0
        check(
            "drain times out cleanly on a writer that never commits",
            timed_out and elapsed < 5,
            f"timed_out={timed_out} elapsed={elapsed:.2f}s",
        )
        holder2.rollback()
        holder2.close()
    finally:
        conn.close()
        shutil.rmtree(tmp, ignore_errors=True)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_http_edge() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-http-"))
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
    live = _live_fence_pid()
    try:
        ready = False
        for _ in range(60):
            try:
                if requests.get(f"{base}/healthz", timeout=2).status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.25)
        check("live server boots cleanly", ready)
        if not ready:
            return
        owner_s = requests.Session()
        r_o = owner_s.post(
            f"{base}/api/register",
            json={"email": "owner@example.com", "password": "owner-password-123"},
            timeout=10,
        )
        check("owner registered", r_o.status_code == 201, str(r_o.status_code))

        # Health still answers while fenced: it is a read, not a write.
        old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
        os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
        try:
            _set_fence(upd_dir, "job-http", live.pid)
        finally:
            if old_dir is None:
                os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
            else:
                os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        check(
            "healthz answers while fenced",
            requests.get(f"{base}/healthz", timeout=5).status_code == 200,
        )
        # POST /api/goals: a decorated Store write with no route-level
        # error swallowing, so a fence refusal must reach the app-level
        # 503 handler (a route that catches StoreError/Exception and
        # answers 400 would mask it -- see WriteFencedError's docstring).
        r_f = owner_s.post(
            f"{base}/api/goals", json={"title": "fenced goal"}, timeout=10
        )
        check(
            "fenced mutation answers 503 with Retry-After",
            r_f.status_code == 503
            and r_f.headers.get("Retry-After") is not None
            and int(r_f.headers.get("Retry-After", "0")) > 0
            and "refused" in (r_f.json().get("detail") or ""),
            f"status={r_f.status_code} retry={r_f.headers.get('Retry-After')} "
            f"detail={r_f.json().get('detail')!r}",
        )
        with sqlite3.connect(str(db_path)) as _c:
            _n = _c.execute(
                "SELECT COUNT(*) FROM goals WHERE title = 'fenced goal'"
            ).fetchone()[0]
        check("fenced mutation created no row", _n == 0, f"rows={_n}")

        # Release the fence: the same mutation now succeeds.
        (upd_dir / "write-fence.json").unlink(missing_ok=True)
        r_ok = owner_s.post(
            f"{base}/api/goals", json={"title": "fenced goal"}, timeout=10
        )
        check(
            "mutation succeeds once the fence is released",
            r_ok.status_code == 200 and isinstance(r_ok.json().get("id"), int),
            f"status={r_ok.status_code} body={r_ok.text[:120]}",
        )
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


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "Test")
    env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Test")
    env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    res = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env
    )
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr or res.stdout}")
    return res


def test_end_to_end() -> None:
    """A real child run: a Store write mid-build is refused, nothing is
    reverted, and the job state records the fence window + count."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-e2e-"))
    try:
        bare = tmp / "remote.git"
        work = tmp / "checkout"
        upd_dir = tmp / "updates"
        android_dir = tmp / "android"
        android_dir.mkdir()
        (android_dir / "release.jks").write_bytes(
            b"FAKE-SIGNING-KEY-BYTES-MUST-NOT-CHANGE-97"
        )
        (android_dir / "build.json").write_text(
            json.dumps({"version": "1.0.0", "version_code": 100})
        )
        _git(tmp, "init", "--bare", str(bare))
        _git(tmp, "clone", str(bare), str(work))
        (work / "pyproject.toml").write_text(
            '[project]\nname = "troubadour"\nversion = "1.0.0"\n'
        )
        (work / "server").mkdir()
        (work / "server" / "__init__.py").write_text("")
        (work / "server" / "db.py").write_text(
            "import sqlite3\nclass Store:\n    def __init__(self, path):\n"
            "        self._conn = sqlite3.connect(path)\n"
            "        self._conn.execute('CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT)')\n"
            "        self._conn.commit()\n"
        )
        (work / "scripts").mkdir()
        marker = tmp / "fence_refused.txt"
        write_helper = tmp / "fence_write.py"
        write_helper.write_text(
            "import os, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "os.environ['TROUBADOUR_UPDATE_DIR'] = os.environ['TROUBADOUR_UPDATE_DIR']\n"
            "from server.db import Store, WriteFencedError\n"
            "from pathlib import Path\n"
            "try:\n"
            "    s = Store(os.environ['TROUBADOUR_DB_PATH'])\n"
            "    s.create_user('mid-update@example.com', 'password-123456')\n"
            "    Path(os.environ['FENCE_MARKER']).write_text('APPLIED')\n"
            "except WriteFencedError:\n"
            "    Path(os.environ['FENCE_MARKER']).write_text('refused')\n"
        )
        build_fail = tmp / "fail_android_build"
        rebuild_sh = work / "scripts" / "build_android.sh"
        rebuild_sh.write_text(
            "#!/usr/bin/env bash\n"
            # The helper imports the REAL repo's server package, so it runs
            # under the test's interpreter (the system python3 may not have
            # the repo's dependencies).
            f"{sys.executable} {write_helper}\n"
            f"if [ -f {build_fail} ]; then echo 'disk full writing build record' >&2; exit 1; fi\n"
            f"echo rebuilt > {android_dir}/troubadour.apk\n"
            f"echo rebuilt > {android_dir}/build.json\n"
        )
        rebuild_sh.chmod(0o755)
        (work / "web").mkdir()
        (work / "web" / "app.js").write_text("// v1.0.0\n")
        _git(work, "add", ".")
        _git(work, "commit", "-m", "v1.0.0")
        _git(work, "tag", "v1.0.0")
        _git(work, "push", "origin", "HEAD", "--tags")
        rev_v100 = _git(work, "rev-parse", "HEAD").stdout.strip()

        db_path = tmp / "troubadour.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO notes (body) VALUES ('precious user data')")
        conn.commit()
        conn.close()
        # Pre-create the real schema once, so the helper's Store init
        # mid-build is a pure no-op (CREATE TABLE IF NOT EXISTS on existing
        # tables, backfills matching zero rows) and cannot move
        # data_version on its own -- otherwise the rollback would archive
        # the DB for the helper's own DDL, not for a lost write.
        Store(str(db_path))

        (work / "pyproject.toml").write_text(
            '[project]\nname = "troubadour"\nversion = "1.1.0"\n'
        )
        (work / "web" / "app.js").write_text("// v1.1.0\n")
        _git(work, "add", ".")
        _git(work, "commit", "-m", "v1.1.0")
        _git(work, "tag", "v1.1.0")
        _git(work, "push", "origin", "--tags")
        _git(work, "checkout", "--detach", rev_v100)

        base_env = dict(os.environ)
        base_env.update(
            {
                "TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS": "false",
                "TROUBADOUR_UPDATE_DIR": str(upd_dir),
                "TROUBADOUR_DB_PATH": str(db_path),
                "TROUBADOUR_ANDROID_DIR": str(android_dir),
                "TROUBADOUR_UPDATE_HEALTH_URL": "http://127.0.0.1:1/healthz",
                "TROUBADOUR_UPDATE_HEALTH_TIMEOUT_S": "3",
                "TROUBADOUR_UPDATE_SKIP_DEPS": "1",
                "TROUBADOUR_UPDATE_SKIP_HEALTH": "1",
                "TROUBADOUR_UPDATE_ALLOW_NO_RESTART": "1",
                "TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE": "1",
                "FENCE_MARKER": str(marker),
            }
        )
        # The build fails AFTER the mid-build write attempt, so the update
        # rolls back: the refused write must leave no trace anywhere.
        build_fail.touch()
        r = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "apply_update.py"),
                "--repo",
                str(work),
                "--tag",
                "v1.1.0",
                "--job-id",
                "job-fence-e2e",
            ],
            env=base_env,
            capture_output=True,
            text=True,
            timeout=90,
        )
        st = json.loads((upd_dir / "state.json").read_text())
        fence_rec = st.get("write_fence") or {}
        live_after = sqlite3.connect(str(db_path))
        try:
            users_after = (
                [
                    x[0]
                    for x in live_after.execute(
                        "SELECT email FROM users ORDER BY email"
                    )
                ]
                if live_after.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
                ).fetchone()
                else []
            )
        finally:
            live_after.close()
        check(
            "mid-update Store write is refused, not applied",
            marker.is_file() and marker.read_text() == "refused",
            f"marker={marker.read_text() if marker.is_file() else 'missing'}",
        )
        check(
            "refused write leaves no user row in the live DB",
            "mid-update@example.com" not in users_after,
            f"users={users_after}",
        )
        check(
            "failed update rolls back (build failure after the fence)",
            r.returncode == 1 and st.get("status") == "rolled_back",
            f"rc={r.returncode} status={st.get('status')}",
        )
        check(
            "no pre-rollback archive: nothing was applied, so nothing was lost",
            not st.get("pre_rollback_backup"),
            f"pre_rollback_backup={st.get('pre_rollback_backup')}",
        )
        check(
            "job state records the fence window and refusal count",
            bool(fence_rec.get("fenced_at"))
            and bool(fence_rec.get("released_at"))
            and fence_rec.get("max_minutes") == write_fence.WRITE_FENCE_MAX_MINUTES
            and (fence_rec.get("writes_refused") or 0) >= 1,
            f"write_fence={fence_rec}",
        )
        check(
            "fence file is gone after rollback",
            not (upd_dir / "write-fence.json").is_file(),
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_no_leaked_transaction_on_early_return() -> None:
    """The fence's BEGIN IMMEDIATE must not leak a write transaction.

    Some decorated methods return without writing or committing (the
    ``internal_channel`` early return when the channel exists). On the
    old code no transaction was ever opened on those paths, so nothing
    was held; an unconditional BEGIN would leave the connection
    holding the write lock indefinitely, and every other connection's
    write would die 'database is locked' (test_feed_react failed this
    way: a leaked transaction stalled another process's writes for
    the full busy timeout).
    """
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-noleak-"))
    db_path = tmp / "troubadour.db"
    try:
        store = Store(str(db_path))
        uid = store.create_user("noleak@example.com", "password-123456")
        cid = store.internal_channel(uid)
        check("internal_channel creates the channel", isinstance(cid, int))
        check("creating channel leaves no open transaction",
              not store._conn.in_transaction)
        cid2 = store.internal_channel(uid)
        check("internal_channel returns the same channel", cid2 == cid)
        check("early return leaves no open transaction",
              not store._conn.in_transaction)
        other = sqlite3.connect(str(db_path), timeout=2)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
            blocked = False
        except sqlite3.OperationalError:
            blocked = True
        finally:
            other.close()
        check("another connection can still take the write lock", not blocked)
        # Same for feed_add's batch early return (no writes, no commit).
        item = store.feed_add(uid, "post", "first", "b")
        store._conn.execute(
            "INSERT INTO feed_notice_items(item_id, user_id, watch_id) "
            "VALUES (?, ?, 7)", (item["id"], uid))
        store._conn.commit()
        got = store.feed_add(uid, "post", "dup", "b", batch_notice=True,
                             watch_id=7)
        check("batch early return refuses the duplicate", got is None)
        check("batch early return leaves no open transaction",
              not store._conn.in_transaction)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_fence_admission_race() -> None:
    """#110 review finding 1: a write admitted just before the fence is
    set, then parked on the store lock while the updater drains, must
    refuse -- not commit after the snapshot.

    Before the fix the worker passed the fence check (no fence yet),
    waited on ``self._lock`` inside ``set_user_role``, the drain's
    ``BEGIN IMMEDIATE`` succeeded (no write transaction open), and the
    worker then committed after the snapshot -- an acknowledged write
    a rollback would revert. The fix holds the write transaction from
    before the drain can succeed and re-checks the fence once it is
    held, so the drain still succeeds (nothing is open) and the
    resumed write refuses.
    """
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-race-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("race@example.com", "password-123456")
        check("race user starts as owner",
              store.get_user(uid)["role"] == "owner")
        # Park the worker on the store lock before any fence exists:
        # it is admitted but cannot reach its SQL yet.
        store._lock.acquire()
        result: dict = {}

        def _worker():
            try:
                store.set_user_role(uid, "member")
                result["raised"] = None
            except BaseException as exc:  # noqa: BLE001 - captured to assert
                result["raised"] = exc

        t = threading.Thread(target=_worker, daemon=True)
        try:
            t.start()
            time.sleep(0.3)
            _set_fence(upd_dir, "job-race", live.pid)
            mod = _load_apply_update()
            drained = True
            try:
                mod._drain_writers(db_path, timeout_s=5)
            except RuntimeError:
                drained = False
            check("drain succeeds while an admitted write waits on the lock",
                  drained)
        finally:
            store._lock.release()
        t.join(timeout=10)
        check("admitted write is refused once it resumes",
              isinstance(result.get("raised"), WriteFencedError),
              f"raised={result.get('raised')!r}")
        check("refused write did not change the role",
              store.get_user(uid)["role"] == "owner",
              f"role={store.get_user(uid)['role']}")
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


def test_session_user_fenced() -> None:
    """#110 review finding 3: session_user must still authenticate while
    fenced -- the incidental last_seen touch (and the expired-session
    reap) are skipped, not allowed to fail the read-only request."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-auth-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user("auth@example.com", "password-123456")
        token = store.new_session(uid)
        stale_token = store.new_session(uid)
        now = int(time.time())
        old_seen = now - _SEEN_EVERY_S - 60
        store._conn.execute(
            "UPDATE users SET last_seen = ? WHERE id = ?", (old_seen, uid))
        store._conn.execute(
            "UPDATE sessions SET created_at = ? WHERE token_hash = ?",
            (now - _config.SESSION_TTL_S - 60,
             store._token_hash(stale_token)))
        store._conn.commit()

        _set_fence(upd_dir, "job-auth", live.pid)
        try:
            user = store.session_user(token)
            authed = user is not None and user["id"] == uid
        except WriteFencedError as exc:
            authed = False
            user = None
            check("session_user authenticates while fenced", False,
                  f"raised WriteFencedError: {exc}")
        if user is not None:
            check("session_user authenticates while fenced", authed,
                  f"user={user!r}")
        row = store._conn.execute(
            "SELECT last_seen FROM users WHERE id = ?", (uid,)).fetchone()
        check("fenced touch leaves last_seen untouched",
              int(row[0]) == old_seen, f"last_seen={row[0]}")
        try:
            expired = store.session_user(stale_token)
            expired_ok = expired is None
        except WriteFencedError as exc:
            expired_ok = False
            check("expired session returns None while fenced, not an error",
                  False, f"raised WriteFencedError: {exc}")
        if expired_ok:
            check("expired session returns None while fenced, not an error",
                  True)
        write_fence.release_write_fence()
        # The touch was deferred, not dropped: once the fence lifts the
        # next request refreshes the stamp.
        user = store.session_user(token)
        row = store._conn.execute(
            "SELECT last_seen FROM users WHERE id = ?", (uid,)).fetchone()
        check("touch retries after the fence lifts",
              user is not None and int(row[0]) > old_seen,
              f"last_seen={row[0]}")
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
    live = _live_fence_pid()
    try:
        ready = False
        for _ in range(60):
            try:
                resp = requests.get(f"{base}/healthz", timeout=2)
            except requests.RequestException:
                resp = None
            if resp is not None and resp.status_code == 200:
                ready = True
                break
            time.sleep(0.25)
        check("live server boots cleanly", ready)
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


def main() -> int:
    test_fence_lifecycle()
    test_no_leaked_transaction_on_early_return()
    test_fence_admission_race()
    test_session_user_fenced()
    test_drain()
    test_http_edge()
    test_ws_fence_refusal()
    test_end_to_end()
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
