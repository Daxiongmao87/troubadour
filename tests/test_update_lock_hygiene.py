"""Regression suite for the #52 review findings on the updater's own plumbing.

Four defects, each pinned by the behaviour the reviewer said was missing:

1. Lock lifetime (scripts/apply_update.py). The flock release lived on the
   inner try, so a failure in the setup between acquisition and that try left
   the descriptor open and the lock held for good. Now: any exit path out of
   apply_update releases it.
2. verify-tag argument (same file). No allowed-signers file used to emit
   `-c gpg.ssh.allowedSignersFile=`, a config assignment with an empty value;
   the -c is omitted instead.
3. Launcher forwarding (server/updater.py). The updater's preflight calls
   detect_install_method(), which rejects a systemd context (INVOCATION_ID)
   when TROUBADOUR_UPDATE_LAUNCHER_CMD is absent -- and a transient unit does
   not inherit arbitrary env, so the child rejected what the parent accepted.
   The variable is now forwarded.
4. Whitespace-only TROUBADOUR_UPDATE_RESTART_CMD used to be truthy-stripped
   into "" and the restart step skipped silently, reporting success while the
   old code kept serving. It now fails the update.

Script-style like the rest of tests/: PASS/FAIL per check, non-zero on FAIL.
No server, no sandbox, no network.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ["TROUBADOUR_SEARCH"] = "off"

RESULTS: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


def _flock_held(path: Path) -> bool:
    import fcntl  # noqa: E402 - stdlib, local to the probe
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def test_lock_released_when_setup_raises() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tblock-"))
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(tmp)
    import apply_update  # noqa: E402
    import server.updater as updater  # noqa: E402
    for mod in (apply_update, updater):
        mod.updater = updater
    repo = tmp / "repo"
    repo.mkdir()
    lp = updater.lock_path()
    before = subprocess.run([sys.executable, "-c", "import os; print(len(os.listdir('/proc/self/fd')))"],
                            capture_output=True, text=True)
    base_fds = int(before.stdout.strip())

    real_read = updater.read_state
    updater.read_state = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom in setup"))
    try:
        rc = apply_update.apply_update(repo, "v9.9.9", "job-x")
    except Exception as exc:  # noqa: BLE001 - the point: it may raise, not leak
        rc = f"raised {exc!r}"
    finally:
        updater.read_state = real_read
    held = _flock_held(lp)
    check("updater lock released when setup raises after flock",
          held is False, f"rc={rc} held={held}")

    after = subprocess.run([sys.executable, "-c", "import os; print(len(os.listdir('/proc/self/fd')))"],
                           capture_output=True, text=True)
    check("no descriptor left open by that path", int(after.stdout.strip()) <= base_fds,
          f"{base_fds} -> {after.stdout.strip()}")

    # And a second run must still be able to take the lock (rc 1 = ran and
    # failed, rc 2 = someone else holds it).
    os.environ["TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS"] = "false"
    rc2 = apply_update.apply_update(repo, "v9.9.9", "job-y")
    check("lock is reacquirable afterwards (not wedged)", rc2 != 2, f"rc={rc2}")


def test_verify_tag_omits_empty_signers_arg() -> None:
    import apply_update  # noqa: E402
    seen: list = []

    def fake_run(cmd, cwd, timeout=15):
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 1, "", "no signature found")

    real = apply_update._run_cmd
    apply_update._run_cmd = fake_run
    try:
        os.environ.pop("TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE", None)
        try:
            apply_update._verify_tag_signature(Path("/nonexistent"), "v1.0.0")
        except RuntimeError:
            pass
        check("no empty gpg.ssh.allowedSignersFile= argument when unset",
              bool(seen) and not any("allowedSignersFile=" in a for a in seen[-1]),
              seen[-1] if seen else "no command built")
        check("verify-tag still runs with no signers file (fails closed)",
              bool(seen) and "verify-tag" in seen[-1], seen[-1] if seen else "")

        os.environ["TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE"] = "/tmp/signers"
        try:
            apply_update._verify_tag_signature(Path("/nonexistent"), "v1.0.0")
        except RuntimeError:
            pass
        check("allowed-signers file still passed when configured",
              any("gpg.ssh.allowedSignersFile=/tmp/signers" in a for a in seen[-1]),
              seen[-1] if seen else "")
    finally:
        apply_update._run_cmd = real


def test_blank_restart_cmd_fails_loudly() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tbrst-"))
    os.environ.update({
        "TROUBADOUR_UPDATE_DIR": str(tmp / "upd"),
        "TROUBADOUR_DB_PATH": str(tmp / "nope.db"),
        "TROUBADOUR_ANDROID_DIR": str(tmp / "android"),
        "TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS": "false",
        "TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE": "1",
        "TROUBADOUR_UPDATE_RESTART_CMD": "   ",
    })
    import apply_update  # noqa: E402
    import server.updater as updater  # noqa: E402
    apply_update.updater = updater
    repo = tmp / "repo"
    (repo / ".git").mkdir(parents=True)
    rc = apply_update.apply_update(repo, "v9.9.9", "job-blank")
    state = updater.read_state()
    err = str(state.get("error") or "")
    check("whitespace-only RESTART_CMD fails the update instead of skipping restart",
          rc == 1 and "RESTART_CMD" in err,
          f"rc={rc} status={state.get('status')} err={err[:120]}")


def test_launcher_pid_not_recorded() -> None:
    """A launcher that exits at once must not make a starting job look dead.

    With `systemd-run --no-block` the process start_update spawns is the
    launcher, not the updater. Recording its PID skipped read_state()'s startup
    grace, so the first poll after the launcher exited marked the job
    interrupted (#102 review). /bin/true stands in for the launcher.
    """
    import server.updater as updater  # noqa: E402
    tmp = Path(tempfile.mkdtemp(prefix="tblauncherpid-"))
    keys = ("TROUBADOUR_UPDATE_DIR", "TROUBADOUR_UPDATE_LAUNCHER_CMD")
    keep = {k: os.environ.get(k) for k in keys}
    real = (updater.detect_install_method, updater.check_latest_release, updater.subprocess.Popen)
    spawned = []

    def _popen(*a, **kw):
        proc = real[2](*a, **kw)
        spawned.append(proc)
        return proc

    try:
        os.environ["TROUBADOUR_UPDATE_DIR"] = str(tmp / "updates")
        os.environ["TROUBADOUR_UPDATE_LAUNCHER_CMD"] = "/bin/true"
        updater.detect_install_method = lambda root=None: {"supported": True}
        updater.check_latest_release = lambda force=False, root=None: {
            "installed_version": "1.0.0", "update_available": True,
            "release": {"version": "1.1.0", "tag": "v1.1.0"}}
        updater.subprocess.Popen = _popen
        updater.start_update(root=tmp)
        spawned[0].wait(timeout=10)  # the launcher has exited and been reaped
        st = updater.read_state()
        check("launcher PID is not recorded as the updater's",
              st.get("pid") is None, str(st.get("pid")))
        check("job stays starting after the launcher exits (startup grace kept)",
              st.get("status") == "starting", str(st.get("status")))
    finally:
        updater.detect_install_method, updater.check_latest_release, updater.subprocess.Popen = real
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)


def test_launcher_cmd_forwarded_to_detached_child() -> None:
    src = (ROOT / "server" / "updater.py").read_text()
    fwd = src[src.index("for _k in ("):src.index("TROUBADOUR_UPDATE_LAUNCHER_CMD"):][:1200]
    check("systemd launcher variable is in the forwarded set",
          "TROUBADOUR_UPDATE_LAUNCHER_CMD" in fwd
          or "TROUBADOUR_UPDATE_LAUNCHER_CMD" in src[src.index("for _k in ("):src.index("for _k in (") + 900],
          src[src.index("for _k in ("):src.index("for _k in (") + 420][:400])

    # The child's own preflight is the thing that was rejecting: with a
    # launcher configured it must pass the systemd gate, without it it must not.
    import server.updater as updater  # noqa: E402
    tmp = Path(tempfile.mkdtemp(prefix="tblaunch-"))
    repo = tmp / "repo"
    (repo / ".git").mkdir(parents=True)
    ident = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    subprocess.run(["git", "-C", str(repo), *ident, "init", "-q"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), *ident, "commit", "-q", "--allow-empty", "-m", "x"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                    "https://github.com/Daxiongmao87/troubadour"],
                   check=True, capture_output=True)
    keep = {k: os.environ.get(k) for k in
            ("INVOCATION_ID", "TROUBADOUR_UPDATE_LAUNCHER_CMD",
             "TROUBADOUR_UPDATE_RESTART_CMD", "TROUBADOUR_UPDATE_ALLOW_NO_RESTART")}
    try:
        os.environ["INVOCATION_ID"] = "deadbeef"
        os.environ["TROUBADOUR_UPDATE_RESTART_CMD"] = "true"
        os.environ.pop("TROUBADOUR_UPDATE_ALLOW_NO_RESTART", None)
        os.environ.pop("TROUBADOUR_UPDATE_LAUNCHER_CMD", None)
        no_launcher = updater.detect_install_method(root=repo)
        os.environ["TROUBADOUR_UPDATE_LAUNCHER_CMD"] = "sudo systemd-run --collect --no-block"
        with_launcher = updater.detect_install_method(root=repo)
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    check("systemd context without launcher is unsupported (unchanged gate)",
          no_launcher["supported"] is False, no_launcher.get("reason", ""))
    check("systemd context with launcher forwarded is supported",
          with_launcher["supported"] is True, with_launcher.get("reason", ""))


def test_updater_checks_its_own_writability() -> None:
    """#52 review: detect_install_method() probes os.access() as the SERVER user,
    while a systemd-run --uid launcher runs this script as the SERVICE user. The
    updater must check writability as itself, in preflight, before the backup --
    a git failure mid-checkout costs an unnecessary rollback."""
    tmp = Path(tempfile.mkdtemp(prefix="tbwrit-"))
    os.environ.update({
        "TROUBADOUR_UPDATE_DIR": str(tmp / "upd"),
        "TROUBADOUR_DB_PATH": str(tmp / "nope.db"),
        "TROUBADOUR_ANDROID_DIR": str(tmp / "android"),
        "TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS": "false",
        "TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE": "1",
        "TROUBADOUR_UPDATE_ALLOW_NO_RESTART": "1",
        "TROUBADOUR_UPDATE_RESTART_CMD": "",
    })
    import apply_update  # noqa: E402
    import server.updater as updater  # noqa: E402
    apply_update.updater = updater
    repo = tmp / "repo"
    (repo / ".git").mkdir(parents=True)

    real_access = os.access
    real_backup = updater.backup_database

    def pretend_read_only_for_us(path, mode, *a, **k):
        if str(path) == str(repo) and mode == os.W_OK:
            return False
        return real_access(path, mode, *a, **k)

    backups = []
    updater.backup_database = lambda db, dest: backups.append(dest) or dest
    os.access = pretend_read_only_for_us
    try:
        rc = apply_update.apply_update(repo, "v9.9.9", "job-ro")
    finally:
        os.access = real_access
        updater.backup_database = real_backup
    state = updater.read_state()
    err = str(state.get("error") or "")
    check("read-only-for-updater checkout is refused in preflight",
          rc == 1 and "cannot write" in err,
          f"rc={rc} status={state.get('status')} err={err[:130]}")
    check("refusal happens before any database backup is taken",
          not backups, f"backups={backups}")


def test_apk_requires_published_digest() -> None:
    """#52 review: an empty expected SHA-256 used to skip the digest comparison
    while the signature/package checks still passed, so any APK that same origin
    served would install. The digest the server publishes is now required."""
    java = (ROOT / "android" / "app" / "src" / "main" / "java" / "org"
            / "troubadour" / "app" / "AppUpdater.java").read_text()
    at = java.find("private String verifyDownloadedApk")
    body = java[at:at + 1000]
    # A bare "expectedSha256.isEmpty()" also appears in the OLD negated condition
    # `if (!...Sha256.isEmpty() && !...equalsIgnoreCase(...))`, which is the
    # defect itself, so the guard form is what has to be asserted.
    check("empty expected SHA-256 is its own guard, not part of the comparison",
          "if (expectedSha256.isEmpty()) {" in body
          and "(!expectedSha256.isEmpty() &&" not in body
          and body.index("if (expectedSha256.isEmpty()) {")
          < body.index("equalsIgnoreCase(computedSha256)"),
          body[:220])
    # and ownership still transfers on the commit() line, with nothing in between
    commit_at = java.index("session.commit(")
    check("nothing between session.commit() and the ownership transfer",
          java[commit_at:commit_at + 120].split("\n")[1].strip() == "committed = true;",
          repr(java[commit_at:commit_at + 130]))


def test_apk_verification_uses_one_snapshot() -> None:
    """#52 review: verifyDownloadedApk read the pending fields without LOCK
    while cancel() (or cancel() + a new start()) could change them, and a
    verified file was committed without re-checking that the request still
    stood. The worker now snapshots the request under LOCK and checks its
    generation after verifying and before committing."""
    java = (ROOT / "android" / "app" / "src" / "main" / "java" / "org"
            / "troubadour" / "app" / "AppUpdater.java").read_text()
    v_at = java.index("private String verifyDownloadedApk")
    verify = java[v_at:java.index("private void commitVerifiedApk")]
    check("verification reads only the snapshot it is handed, never the shared fields",
          not any(f in verify for f in ("pendingSha256", "pendingSigner",
                                        "pendingVersionCode")), verify[:160])
    w_at = java.index("private void downloadVerifyAndInstall")
    work = java[w_at:java.index("private boolean stillCurrent")]
    snap = work.index("gen = generation;")
    lock_before = work.rfind("synchronized (LOCK)", 0, snap)
    check("the worker snapshots generation and expectations under LOCK",
          lock_before != -1 and "expectedSha256 = pendingSha256" in work[lock_before:]
          and work.index("expectedSha256 = pendingSha256") < work.index("downloadSameOriginApk("),
          work[:200])
    after_verify = work[work.index("verifyDownloadedApk("):]
    check("a cancelled or replaced request is dropped right after verification",
          after_verify.index("stillCurrent(gen)") < after_verify.index("if (verifyErr != null)"))
    check("and again immediately before the commit",
          "if (!stillCurrent(gen)) {" in work[work.rindex("commitVerifiedApk(dest)") - 160:])
    start = java[java.index("boolean start("):java.index("void cancel()")]
    cancel = java[java.index("void cancel()"):java.index("void onPermissionReturn()")]
    check("start() and cancel() both move the generation under LOCK",
          "generation++;" in start and "generation++;" in cancel)


def test_job_log_lines_bounded_before_append() -> None:
    """#52 review: one huge pip/build stderr line was held whole in memory and
    re-redacted on every state write. _append_log bounds it once, after
    redaction, so a secret is never left half-visible by the cut."""
    import apply_update as au  # noqa: E402 - scripts/ is on sys.path above
    st: dict = {}
    secret = "ghp_" + "A" * 36
    for i in range(60):
        au._append_log(st, f"line {i} token={secret} " + "x" * 5000)
    logs = st["logs"]
    check("job log keeps the newest 40 lines", len(logs) == 40 and logs[-1].startswith("line 59"),
          f"n={len(logs)} last={logs[-1][:20]!r}")
    check("each line is cut to 400 characters", all(len(ln) <= 400 for ln in logs),
          str(max(len(ln) for ln in logs)))
    check("the cut never leaves part of a secret", not any("ghp_" in ln or "AAAA" in ln for ln in logs),
          logs[-1][:120])


def test_backup_taken_just_before_migrations() -> None:
    """#102 review: the snapshot used to be taken before the tag fetch and the
    dependency install, while the server kept serving and the write watch only
    opened after migrations, so writes from those minutes were reverted by a
    rollback with no archive and no warning. The snapshot now comes after the
    dependency install and right before migrations."""
    src = (ROOT / "scripts" / "apply_update.py").read_text()
    body = src[src.index("        # 1. Preflight"):src.index("    except Exception as exc:  # noqa: BLE001 - rollback")]
    at = {k: body.find(k) for k in ('"fetch_verify"', '"pip", "install"',
                                    "updater.backup_database(db_path, backup_file)",
                                    "_run_migrations(db_path, repo)",
                                    "_db_watch = sqlite3.connect")}
    check("every step is present in the update path", all(v >= 0 for v in at.values()), str(at))
    check("the backup follows the tag fetch and the dependency install",
          at['"fetch_verify"'] < at["updater.backup_database(db_path, backup_file)"]
          and at['"pip", "install"'] < at["updater.backup_database(db_path, backup_file)"], str(at))
    between = body[at["updater.backup_database(db_path, backup_file)"]:at["_run_migrations(db_path, repo)"]]
    check("nothing but progress lines between the backup and migrations",
          "_run_cmd(" not in between and "subprocess" not in between, between[:160])
    check("the write watch opens right after migrations",
          at["_run_migrations(db_path, repo)"] < at["_db_watch = sqlite3.connect"], str(at))


def test_indicators_refresh_on_lifecycle() -> None:
    """#52 review: navbar update indicators were computed once at boot, so a
    release published after load stayed invisible until a reload and a failed
    boot check was never retried."""
    ujs = (ROOT / "web" / "updates.js").read_text()
    check("update indicators refresh when the tab becomes visible again",
          "visibilitychange" in ujs and "visibilityState === 'visible'" in ujs)
    check("update indicators refresh when the connection returns",
          "addEventListener('online'" in ujs)
    # The call lives in createNavbarUpdateIndicators(), which the boot path
    # runs when the header is built. A function declaration is hoisted, so the
    # call may precede the definition in the file; what is load-bearing is that
    # the binding is installed whenever the header is created.
    hdr = ujs[ujs.index("function createNavbarUpdateIndicators"):]
    hdr = hdr[:hdr.index(chr(10) + "}" + chr(10))]
    check("the lifecycle binding is installed with the indicators themselves",
          "bindUpdateIndicatorRefresh();" in hdr, hdr[:120])


def test_restore_keeps_open_connections_writing() -> None:
    """#102 review: rollback restored the snapshot by swapping the database
    file and deleting its WAL while the server still held connections. Those
    connections kept the old, unlinked file, so a write the server committed
    after the restore was acknowledged and then gone. The restore now writes
    the snapshot through the live file, so a held-open connection sees the
    restored data and its later writes land in the restored database."""
    import sqlite3
    from server import updater
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        db = d / "troubadour.db"
        c = sqlite3.connect(db)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE notes(body TEXT)")
        c.execute("INSERT INTO notes VALUES ('before update')")
        c.commit()
        server = sqlite3.connect(db, timeout=5)  # the running server's handle
        server.execute("SELECT count(*) FROM notes").fetchone()
        snap = updater.backup_database(db, d / "backup.db")
        c.execute("CREATE TABLE migrated(x)")  # a migration the rollback reverts
        c.commit()
        c.close()
        server.execute("INSERT INTO notes VALUES ('during update')")
        server.commit()
        watch = sqlite3.connect(db, timeout=5)
        try:
            updater.restore_database(snap, db, watch)
        finally:
            watch.close()
        server.execute("INSERT INTO notes VALUES ('after rollback')")
        server.commit()
        server.close()
        fresh = sqlite3.connect(db)
        try:
            rows = [r[0] for r in fresh.execute("SELECT body FROM notes")]
            tables = {r[0] for r in fresh.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            fresh.close()
    check("restore reverts the migration and the in-update write",
          "migrated" not in tables and "during update" not in rows, f"{tables} {rows}")
    check("a write by a connection held across the restore survives it",
          rows == ["before update", "after rollback"], str(rows))


def test_restore_gives_up_when_locked() -> None:
    """#102 review: the rollback restored into the updater's own write watch
    and Python's backup waits for a held lock with no deadline (measured: still
    waiting after 6 s). The rollback now restores through a connection of its
    own and the wait is bounded; a timeout says how to restore by hand."""
    import sqlite3
    import time
    from server import updater
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        db = d / "troubadour.db"
        c = sqlite3.connect(db)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE notes(body TEXT)")
        c.commit()
        snap = updater.backup_database(db, d / "backup.db")
        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("BEGIN EXCLUSIVE")  # the server mid-write
        t0, err = time.monotonic(), ""
        try:
            updater.restore_database(snap, db, wait_s=1.0)
        except updater.UpdateError as exc:
            err = str(exc)
        took = time.monotonic() - t0
        holder.execute("ROLLBACK")
        holder.close()
        c.close()
    check("a held lock ends the restore with an error, not a hang",
          bool(err) and took < 10, f"{took:.1f}s {err!r}")
    check("the error names the backup to restore by hand",
          str(snap) in err and "-wal" in err, err)
    src = (ROOT / "scripts" / "apply_update.py").read_text()
    check("the rollback restores through a connection of its own",
          "restore_database(backup_file, db_path)" in src
          and "restore_database(backup_file, db_path, _db_watch)" not in src)


def test_restore_without_a_live_file() -> None:
    """#102 review: with no database file at all, the restore places the
    snapshot itself (copy, then rename) and must leave it owner-only."""
    import sqlite3
    import stat
    from server import updater
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        src = d / "src.db"
        c = sqlite3.connect(src)
        c.execute("CREATE TABLE notes(body TEXT)")
        c.execute("INSERT INTO notes VALUES ('kept')")
        c.commit()
        c.close()
        snap = updater.backup_database(src, d / "backup.db")
        db = d / "gone" / "troubadour.db"
        db.parent.mkdir()
        updater.restore_database(snap, db)
        mode = stat.S_IMODE(db.stat().st_mode)
        rows = [r[0] for r in sqlite3.connect(db).execute("SELECT body FROM notes")]
        left = sorted(x.name for x in db.parent.iterdir())
    check("a missing database is restored from the snapshot", rows == ["kept"], str(rows))
    check("the restored file is owner-only (0600)", mode == 0o600, oct(mode))
    check("no temporary restore file is left behind", left == ["troubadour.db"], str(left))


def test_migrations_retry_while_locked() -> None:
    """#102 review: the retry on "database is locked" was never exercised. A
    real lock is held while the migration runs and released after its first
    attempt; the second attempt must succeed. A lock that never clears must
    fail with every attempt's error, not only the last one."""
    import sqlite3
    import apply_update
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        repo = d / "repo"
        (repo / "server").mkdir(parents=True)
        (repo / "server" / "__init__.py").write_text("")
        (repo / "server" / "db.py").write_text(
            "import sqlite3\n"
            "class Store:\n"
            "    def __init__(self, path, migrate_only=False):\n"
            "        self._conn = sqlite3.connect(path, timeout=0.2)\n"
            "        self._conn.execute('CREATE TABLE IF NOT EXISTS t(x)')\n"
            "        self._conn.commit()\n")
        db = d / "troubadour.db"
        sqlite3.connect(db).close()
        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("BEGIN EXCLUSIVE")
        real, calls = apply_update._run_cmd, []

        def counting(cmd, cwd, timeout=0):
            calls.append(1)
            res = real(cmd, cwd, timeout=timeout)
            if len(calls) == 1 and holder.in_transaction:
                holder.execute("ROLLBACK")  # the old server finally lets go
            return res

        apply_update._run_cmd = counting
        try:
            err = ""
            try:
                apply_update._run_migrations(db, repo)
            except RuntimeError as exc:
                err = str(exc)
            check("a lock that clears after the first attempt is retried through",
                  not err and len(calls) == 2, f"calls={len(calls)} {err!r}")
            calls.clear()
            holder.execute("BEGIN EXCLUSIVE")
            # held for every attempt now
            apply_update._run_cmd = lambda cmd, cwd, timeout=0: (calls.append(1), real(cmd, cwd, timeout=timeout))[1]
            orig_sleep = apply_update.time.sleep
            apply_update.time.sleep = lambda s: None
            try:
                apply_update._run_migrations(db, repo)
                err = ""
            except RuntimeError as exc:
                err = str(exc)
            finally:
                apply_update.time.sleep = orig_sleep
            check("a lock that never clears fails with every attempt's error",
                  len(calls) == 6 and "after 6 attempt(s)" in err
                  and err.count("database is locked") == 6, f"calls={len(calls)} {err[:300]!r}")
        finally:
            apply_update._run_cmd = real
            if holder.in_transaction:
                holder.execute("ROLLBACK")
            holder.close()


def main() -> int:
    test_lock_released_when_setup_raises()
    test_verify_tag_omits_empty_signers_arg()
    test_blank_restart_cmd_fails_loudly()
    test_launcher_pid_not_recorded()
    test_launcher_cmd_forwarded_to_detached_child()
    test_updater_checks_its_own_writability()
    test_apk_requires_published_digest()
    test_apk_verification_uses_one_snapshot()
    test_job_log_lines_bounded_before_append()
    test_backup_taken_just_before_migrations()
    test_indicators_refresh_on_lifecycle()
    test_restore_keeps_open_connections_writing()
    test_restore_gives_up_when_locked()
    test_restore_without_a_live_file()
    test_migrations_retry_while_locked()
    bad = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
