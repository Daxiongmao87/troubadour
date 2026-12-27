#!/usr/bin/env python3
"""Detached out-of-process durable server updater for Troubadour (#43).

Runs outside the restarting application process (launched via
``start_new_session=True`` from ``server/updater.py``), holding an exclusive
``fcntl.flock`` concurrency lock so two updates can never race.

Stages:
  1. preflight       - verify git repo, target tag syntax, writable paths
  2. fetch_verify    - fetch verified release tag from canonical remote
  3. checkout        - switch checkout to verified release tag
  4. dependencies    - update Python dependencies (optional/configurable)
  5. fence           - set the write fence and drain in-flight writers (#97),
                       so no acknowledged write can land after the snapshot
                       and be reverted by a rollback
  6. backup          - consistent SQLite backup (sqlite3.Connection.backup), taken
                       just before migrations so writes the server commits while
                       the tag downloads and dependencies install are kept
  7. migrations      - verify SQLite schema migrations apply cleanly
  8. android_rebuild - rebuild signed APK if present and web/android changed (preserving signing key)
  9. restart         - run configured restart command (shell=False)
  10. health_check   - verify /healthz returns {"ok": true, "store": "ok"}

On any failure after checkout, rolls back the git checkout, restores the
consistent SQLite backup once migrations have touched the database, preserves config/credentials/user data/Android
signing keys, restarts the previous version if needed, and records durable
status in ``<update_dir>/state.json``.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import updater, write_fence  # noqa: E402


_LOG_LINE_MAX = 400
_LOG_KEEP = 40


def _append_log(state: dict, line: object) -> None:
    """Append one bounded, redacted line to the job log (#52 review).

    write_state() already trims each line when it serialises, but the
    in-memory list held every line whole until then, so one huge pip or build
    stderr was carried (and redacted again) on every later write. Redact first,
    then cut, so a secret is never left half-visible by the cut."""
    logs = state.setdefault("logs", [])
    logs.append(updater.redact_secrets(str(line))[:_LOG_LINE_MAX])
    del logs[:-_LOG_KEEP]


def _run_cmd(cmd: list[str], cwd: Path, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
    )


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _wait_health(url: str, timeout_s: float) -> bool:
    deadline = time.time() + max(1.0, timeout_s)
    while time.time() < deadline:
        try:
            r = requests.get(url, timeout=3)
            if r.status_code == 200:
                body = r.json()
                if body.get("ok") is True and body.get("store") == "ok":
                    return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.4)
    return False



#: Explicit opt-out only. Review finding on #52: the self-update path installs
#: ``requirements.txt`` and runs migrations from the checked-out target
#: revision, so target-controlled code executes with the service account's
#: privileges. Verification that is off by default does not defend that step,
#: so the policy defaults to requiring a signed release tag; an operator who
#: knowingly wants unsigned tags must say so in the environment.
_UNSAFE_OFF = ("0", "false", "no", "off")


def _require_signed_tags() -> bool:
    """Release policy (#43): reject unsigned/invalid/untrusted release tags.

    Signed annotated Git tags are REQUIRED unless the operator explicitly
    disables the requirement (distinct from release-*artifact* signing).
    Fail-closed: an unset variable means REQUIRED, because the update path
    executes target-revision code (``pip install``, migrations, optional APK
    rebuild) as the service user, and a compromised repository account could
    otherwise push a malicious tag that is checked out and run unchecked.
    Production key provisioning + rotation + revocation live in
    troubadour-ops, not committed. ``TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE``
    is an allowed-signers file (git ``gpg.ssh.allowedSignersFile`` format) and
    is required for a signed tag to be TRUSTED: without it ``git verify-tag``
    rejects a well-signed tag from an unknown key, which is the correct
    fail-closed answer.

    Consequence stated in the docs and the rejection message: an installation
    whose releases are not yet signed must set
    ``TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS=false`` to keep self-updating.
    """
    # Delegates to the server so the Settings warning and the enforcement can
    # never disagree (#52 review); falls back to the identical local rule when
    # the server package is not importable (standalone script use).
    try:
        return updater.require_signed_tags()
    except AttributeError:
        pass
    return os.environ.get("TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS", "true").strip().lower() \
        not in _UNSAFE_OFF


def _allowed_signers_file() -> str | None:
    v = os.environ.get("TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE", "").strip()
    return v or None


def _verify_tag_signature(repo: Path, tag: str) -> None:
    """Verify the release tag is signed and signed by a trusted signer.

    Uses git ``verify-tag``. Rejects unsigned tags, invalid signatures and
    untrusted signers. Release tag signing key is separate from Android APK
    signing and release-artifact signing. Private key never read here; only
    trusted PUBLIC signer material is used.
    """
    allowed = _allowed_signers_file()
    # git tag -s signing format; SSH signing avoids GPG keyring management.
    # With no allowed-signers file the -c is omitted entirely (#52 review): an
    # empty gpg.ssh.allowedSignersFile= value is a config assignment git
    # tolerates inconsistently across versions. No file also means no trusted
    # signer, so verify-tag still fails closed.
    cmd = ["git", "-C", str(repo), "-c", "gpg.format=ssh"]
    if allowed:
        cmd += ["-c", f"gpg.ssh.allowedSignersFile={allowed}"]
    cmd += ["verify-tag", tag]
    r = _run_cmd(cmd, repo, timeout=15)
    if r.returncode != 0:
        # Distinguish 'not signed' vs 'bad signature' vs 'untrusted signer'
        # for a clearer rejection; never proceed on failure.
        out = ((r.stderr or "") + (r.stdout or "")).strip()[:200]
        raise RuntimeError(
            f"Release tag {tag!r} failed signature verification "
            f"(unsigned / invalid signature / untrusted signer): {out}. "
            "Sign release tags and point TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE "
            "at the trusted public signer list; only "
            "TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS=false opts out.")


def _run_migrations(db_path: Path, repo: Path) -> None:
    """Validate schema creation/migrations against the target checkout without
    expiring live approvals or interrupting active turns (#43)."""
    code = (
        "import inspect, sys; sys.path.insert(0, sys.argv[1]); "
        "from server.db import Store; "
        "params = inspect.signature(Store.__init__).parameters; "
        "s = Store(sys.argv[2], migrate_only=True) if 'migrate_only' in params else Store(sys.argv[2]); "
        "s._conn.execute('SELECT 1').fetchone()"
    )
    cmd = [sys.executable, "-B", "-c", code, str(repo), str(db_path)]
    res = _run_cmd(cmd, repo, timeout=120)
    # SQLite WAL + a still-shutting-down old process can transiently lock the
    # DB; retry briefly with backoff before treating it as a failed migration.
    # A rerun is safe after a partial run: the schema code checks each column
    # (PRAGMA table_info) before ALTER and creates with IF NOT EXISTS. Every
    # attempt's error is kept, so a later one cannot hide the first (#102 review).
    errors: list[str] = []
    for attempt in range(5):
        if res.returncode == 0:
            break
        out = ((res.stderr or "") + (res.stdout or "")).strip()
        errors.append(f"attempt {attempt + 1}: {(out.splitlines() or ['no output'])[-1][-160:]}")
        if "database is locked" not in out.lower() and "database table is locked" not in out.lower():
            break
        time.sleep(0.4 * (attempt + 1))
        res = _run_cmd(cmd, repo, timeout=120)
    else:
        if res.returncode != 0:
            out = ((res.stderr or "") + (res.stdout or "")).strip()
            errors.append(f"attempt 6: {(out.splitlines() or ['no output'])[-1][-160:]}")
    if res.returncode != 0:
        raise RuntimeError(f"database migration failed after {len(errors)} "
                           f"attempt(s): {'; '.join(errors)}")


def _drain_writers(db_path: Path, timeout_s: float = 60.0) -> None:
    """Wait for in-flight writers to finish, then prove none remain (#97).

    Called AFTER the fence is set. A write that passed the fence check
    just before the fence appeared cannot commit after the snapshot
    anyway: :func:`server.storage.base._fenced_call` re-checks the fence
    once it holds its write transaction (``BEGIN IMMEDIATE``), so such a
    write refuses -- and a write already holding its transaction makes
    this drain's ``BEGIN IMMEDIATE`` wait until it commits, so the
    snapshot includes it. Either the write commits before the snapshot,
    or it refuses -- never commits after it (see
    ``test_fence_admission_race``). Bounded: a writer that never
    commits fails the update instead of stalling it forever.
    """
    conn = sqlite3.connect(str(db_path), timeout=timeout_s)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.rollback()
    except sqlite3.OperationalError as exc:
        raise RuntimeError(
            f"could not quiesce database writers within {timeout_s:.0f}s: {exc}"
        ) from exc
    finally:
        conn.close()


def _release_fence(state: dict) -> str | None:
    """Release the write fence and record what it covered (#97).

    No-op when no fence was set (a failure before step 5). The record
    says what was fenced, for how long, and how many writes were
    refused -- and that refused writes were never applied, so there is
    nothing spooled to recover. Returns a warning string when the
    release did not happen, so the caller can surface it: the rollback
    handler records it in ``rollback_warnings``; on the success path
    the warning is already in the job log, where the persisted release
    record carries it.
    """
    fence, released = write_fence.release_write_fence()
    if fence is None:
        return None
    # #110 review (round 3): a release that cannot remove the file is not
    # a release -- the fence may still be enforced, so do not record a
    # release that did not happen. release_write_fence logs the failure;
    # the job log carries it where the operator looks. Round 4: the
    # expire-in-place fallback usually saves this; this branch is only
    # for a filesystem that refuses both the unlink and the overwrite.
    if not released:
        warning = (
            "WARNING: write fence file could not be removed or expired; "
            "the fence may still be enforced until it expires.")
        _append_log(state, warning)
        return warning
    state["write_fence"] = {
        "fenced_at": fence.get("fenced_at"),
        "released_at": time.time(),
        "max_minutes": write_fence.WRITE_FENCE_MAX_MINUTES,
        "writes_refused": write_fence.read_refused_writes(),
    }
    # #110 review: clear the counter here, after reading it, so the next
    # job never inherits a stale count even if it releases without
    # re-entering step 5 (a retry wrapper or partial resume).
    write_fence.clear_refused_writes()
    return None


def _finish_success(state: dict, tag: str) -> None:
    """Persist the success record BEFORE releasing the fence (#97).

    Codex P1, round 3 on #110: the old order released the fence first and
    then wrote the success state, so a transient ``write_state`` failure
    after the release entered the rollback handler with writes already
    re-opened -- and the rollback's snapshot restore would revert writes
    acknowledged in that window. With the fence still up, a failure here
    rolls back while writes are refused, so nothing acknowledged can be
    reverted; the handler releases the fence at its end. The fence must
    therefore come down only after the success record is durable.

    The ``try/finally`` this replaces released the fence even when the
    success bookkeeping raised; that backstop is now the rollback
    handler's own release, which runs on every failure path.
    """
    state["status"] = "succeeded"
    state["phase"] = "completed"
    state["progress"] = 100
    state["finished_at"] = time.time()
    state["error"] = None
    state["message"] = f"Updated cleanly to {tag}."
    _append_log(state, f"Update succeeded ({tag})")
    updater.write_state(state)
    _release_fence(state)
    # #110 review, round 4 (Codex P2): _release_fence records the fence
    # window and refusal count in the in-memory state only -- persist
    # the release record, so /api/system/updates can show how long
    # writes were paused and how many were refused. A failure here is
    # bookkeeping only: the update already succeeded and the fence is
    # down, so it must never raise into the rollback handler.
    try:
        updater.write_state(state)
    except Exception as exc:  # noqa: BLE001 - bookkeeping only
        _append_log(state,
                    f"could not persist write-fence release record: {exc}")


def _expired_fence_restore_decision(state: dict, job_id: str,
                                    db_path: Path,
                                    backup_file: Path | None) -> tuple[str, str | None]:
    """What the rollback reports when the fence expired first (#97).

    Review-o-tron, round 3 on #110: an expired fence is exactly a case
    the fence cannot cover, and the issue's acceptance criteria keep the
    disclosure path as the backstop -- but the old code disclosed the
    problem without preserving the data. The live database (with the
    post-expiry writes) is archived first with the same consistent
    backup the normal path uses, so the operator has both the snapshot
    and the current state to reconcile; the restore is then skipped and
    the archive is disclosed as a warning, not just an error.

    Returns ``(error, warning)`` for the handler to record; sets
    ``state["pre_rollback_backup"]`` when the archive succeeded.
    """
    live = updater.update_dir() / "backups" / job_id / "pre-rollback-live.db"
    archived = False
    try:
        updater.backup_database(db_path, live)
        archived = True
    except Exception as arc_exc:  # noqa: BLE001 - the manual steps still apply
        _append_log(state, f"live DB archive failed: {arc_exc}")
    if archived:
        state["pre_rollback_backup"] = str(live)
        warning = (
            "The write fence expired before rollback; writes acknowledged "
            "after expiry are in the live database, which was preserved at "
            f"{live} for manual recovery; the snapshot was NOT restored.")
        _append_log(state, f"Data-loss warning: {warning}")
    else:
        warning = None
    error = (
        "DB not restored: the write fence expired before rollback, so "
        "writes acknowledged after expiry may be in the live database and "
        "restoring the snapshot would revert them. The code was rolled back "
        "but the database was not; stop the server, copy "
        f"{db_path} somewhere safe, then copy {backup_file} over it (and "
        "delete its -wal and -shm files) before starting it again.")
    if archived:
        error += f" The live database was preserved at {live}."
    return error, warning


#: Seconds of fence lifetime reserved for the rollback itself (#97):
#: after a failed health check the snapshot restore + service restart
#: must still complete while the fence holds, or the restore would
#: revert writes acknowledged after expiry.
_FENCE_ROLLBACK_RESERVE_S = 120.0

#: How recently a fence may have expired and still count as
#: "barely missed" for the health timeout cap (#110 review, round 8):
#: a fence that expired seconds ago leaves a narrow window where
#: writes resume briefly and a health failure then rolls the code
#: back without restoring the DB -- disclosed by the expired-fence
#: archive, but confusing for what was essentially a successful
#: update. A fence inside this grace gets the cap below instead of
#: the full configured timeout, so the health verdict lands soon
#: after the fence's expiry instead of leaving writes unprotected
#: for an operator-configured long timeout.
_FENCE_RECENTLY_EXPIRED_S = 30.0


def _fence_bounded_health_timeout(health_timeout: float,
                                  fence: dict | None) -> float:
    """Cap the health wait so the update cannot outlive its fence (#97).

    The health wait is the one stage with no bound of its own
    (``TROUBADOUR_UPDATE_HEALTH_TIMEOUT_S`` is unrestricted): with a
    timeout past the fence's expiry, writes acknowledged after expiry
    would be reverted by the rollback's snapshot restore (Codex P1 on
    #110). The cap leaves the rollback reserve above, so a health
    failure still rolls back while fenced.

    When the fence has ALREADY expired, the cap no longer applies
    (#110 review, round 4): there is no rollback reserve left to
    protect -- a rollback from here already takes the expired-fence
    path and skips the restore -- so the full configured timeout is
    returned. The old 0.0 return was floored to 1 s by _wait_health,
    which failed a healthy-but-slow server (one that needs more than a
    second to come up after the restart) into exactly that worst
    rollback: code reverted, database left migrated.

    One exception (#110 review, round 8): a fence that expired very
    recently -- within ``_FENCE_RECENTLY_EXPIRED_S`` -- is capped at
    the grace window itself. Treating it as literally still-active
    would hand the formula a negative remaining lifetime and re
    introduce the 1 s stub round 4 removed; capping at the grace
    instead bounds the unprotected-write window to seconds after the
    fence's expiry without ever shortening the wait below the grace
    (a configured timeout shorter than the grace is untouched, and a
    long-expired fence still gets the full timeout, as round 4
    pinned).

    A second exception (#110 review, round 11): a fence whose
    ``fence_until`` cannot be read at all -- missing, empty, zero, or
    non-numeric, a torn fence dict -- is fail-closed at the same
    grace instead of falling through to the full configured timeout.
    The rest of this PR treats a corrupt fence as active until
    mtime+TTL (``write_fence._corrupt_fence_active``) precisely
    because its expiry is unknowable; handing a torn ``fence_until``
    the uncapped timeout would run the health wait for the full
    operator-configured timeout past the (unknowable) expiry, and a
    subsequent rollback would take the expired-fence path -- the
    unprotected-write window this function exists to bound. A fence
    with a *parseable* long-expired timestamp still gets the full
    timeout (round 4): that expiry is known, so there is no reserve
    left to protect. Only an unreadable expiry is capped.
    """
    if not fence:
        return health_timeout
    try:
        raw = fence.get("fence_until")
        if not raw:
            raise ValueError("fence_until is missing or zero")
        until = float(raw)
    except (TypeError, ValueError):
        return min(health_timeout, _FENCE_RECENTLY_EXPIRED_S)
    now = time.time()
    remaining = until - now - _FENCE_ROLLBACK_RESERVE_S
    if remaining <= 0:
        if until - now > -_FENCE_RECENTLY_EXPIRED_S:
            return min(health_timeout, _FENCE_RECENTLY_EXPIRED_S)
        return health_timeout
    return min(health_timeout, remaining)


def apply_update(repo: Path, tag: str, job_id: str) -> int:
    """Hold the updater lock for exactly one update attempt (#52 review).

    Acquisition and release live here, in one try/finally, so that no exit path
    can leave the descriptor open and the lock held. Previously the release was
    attached to the inner try, so a failure in the setup between ``flock`` and
    that try -- read_state, the state dict, path resolution -- returned or
    raised without unlocking. 2 means another updater holds the lock.
    """
    lp = updater.lock_path()
    fd = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return 2
    try:
        return _apply_update_locked(repo, tag, job_id)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _apply_update_locked(repo: Path, tag: str, job_id: str) -> int:
    """One update attempt, called by apply_update with the lock held."""
    repo = repo.resolve()
    state = updater.read_state()
    if state.get("job_id") != job_id:
        state = {
            "job_id": job_id,
            "from_version": updater.installed_version(repo),
            "target_tag": tag,
            "target_version": tag.lstrip("v"),
            "started_at": time.time(),
            "logs": [],
        }
    state["pid"] = os.getpid()
    state["status"] = "running"

    def step(phase: str, progress: int, msg: str, *, log_line: str | None = None):
        state["phase"] = phase
        state["progress"] = progress
        state["message"] = msg
        if log_line:
            _append_log(state, log_line)
        updater.write_state(state)

    db_path = Path(os.environ.get("TROUBADOUR_DB_PATH", str(repo / "data" / "troubadour.db"))).resolve()
    android_dir = Path(os.environ.get("TROUBADOUR_ANDROID_DIR", str(repo / "data" / "android"))).resolve()
    # Same default as the parent (server.updater.start_update), from the
    # configured port, so a standalone run does not poll 8123 (#102 review).
    health_url = os.environ.get(
        "TROUBADOUR_UPDATE_HEALTH_URL", f"http://127.0.0.1:{updater.config.PORT}/healthz").strip()
    health_timeout = float(os.environ.get("TROUBADOUR_UPDATE_HEALTH_TIMEOUT_S", "30"))
    restart_cmd_raw = os.environ.get("TROUBADOUR_UPDATE_RESTART_CMD", "")
    restart_cmd = restart_cmd_raw.strip()
    skip_deps = os.environ.get("TROUBADOUR_UPDATE_SKIP_DEPS", "").lower() in ("1", "true", "yes")
    skip_health = os.environ.get("TROUBADOUR_UPDATE_SKIP_HEALTH", "").lower() in ("1", "true", "yes")

    prev_rev = ""
    _db_watch = None
    backup_file: Path | None = None
    fence: dict | None = None  # #97: the fence set at step 5, if any --
    # its fence_until bounds the health wait and the rollback restore.
    checked_out = False
    deps_updated = False
    db_mutated = False
    restarted = False
    keystore_path = android_dir / "release.jks"
    keystore_before = _file_sha256(keystore_path)
    # Published Android artifacts, snapshotted before a rebuild can replace
    # them (#52 review): build_android.sh publishes troubadour.apk + build.json
    # into the persistent android dir, so a later restart/health failure that
    # rolls the server back would otherwise leave /api/android advertising --
    # and /android/troubadour.apk serving -- the rejected release.
    apk_published = android_dir / "troubadour.apk"
    build_json = android_dir / "build.json"
    apk_backup: Path | None = None
    json_backup: Path | None = None
    apk_existed_before = apk_published.is_file()
    # Set BEFORE the build runs, not after it succeeds (#52 review):
    # scripts/build_android.sh replaces troubadour.apk and only then writes
    # build.json, so a build that dies between those two writes leaves the
    # rejected APK published. Rollback must restore the snapshot whenever the
    # build was invoked at all - copying identical bytes back is harmless.
    android_artifacts_may_have_changed = False

    try:
        # 1. Preflight
        step("preflight", 10, "Running preflight checks…",
             log_line=f"Preflight on {repo} for verified tag {tag}")
        if updater.parse_semver(tag) is None:
            raise RuntimeError(f"Refusing non-SemVer tag {tag!r}")
        # A value that is set but only whitespace is a configuration error, not
        # "no restart needed": truthiness on the stripped value used to skip the
        # restart step silently and report success while the old code kept
        # serving (#52 review). Checked in preflight, before anything is
        # mutated, so the reason is recorded instead of surfacing as "interrupted".
        # Writability, checked as the user that will actually do the work
        # (#52 review): detect_install_method() runs os.access() as the *server*
        # user, but a systemd-run --uid launcher runs this process as the service
        # user. If that one cannot write the checkout, fail here -- before the
        # backup and long before any mutation -- instead of failing mid-checkout
        # with a git error and an unnecessary rollback.
        if not os.access(str(repo), os.W_OK):
            raise RuntimeError(
                f"The updater process (uid {os.getuid()}) cannot write {repo}; "
                "the installation directory is read-only for the update execution "
                "context, so this installation needs a manual update.")
        if restart_cmd_raw and not restart_cmd:
            raise RuntimeError(
                "TROUBADOUR_UPDATE_RESTART_CMD is set but blank/whitespace-only; "
                "set it to an executable plus literal arguments, or unset it.")
        if updater.health_url_problem(health_url):
            raise RuntimeError(updater.health_url_problem(health_url))
        compat = updater.detect_install_method(repo)
        if not compat["supported"]:
            raise RuntimeError(compat["reason"])
        rev = _run_cmd(["git", "-C", str(repo), "rev-parse", "HEAD"], repo, timeout=15)
        if rev.returncode != 0 or not rev.stdout.strip():
            raise RuntimeError("Could not determine current git revision.")
        prev_rev = rev.stdout.strip()
        state["prev_rev"] = prev_rev

        # 2. Fetch & verify release tag from canonical remote
        step("fetch_verify", 30, f"Fetching release {tag}…",
             log_line=f"Fetching tag {tag} from origin")
        ft = _run_cmd(
            ["git", "-C", str(repo), "fetch", "--tags", "--force", "origin", f"refs/tags/{tag}:refs/tags/{tag}"],
            repo, timeout=120,
        )
        if ft.returncode != 0:
            raise RuntimeError(f"git fetch failed for {tag}: {(ft.stderr or ft.stdout).strip()[:200]}")
        verify = _run_cmd(["git", "-C", str(repo), "rev-parse", f"refs/tags/{tag}^{{commit}}"], repo, timeout=15)
        if verify.returncode != 0 or not verify.stdout.strip():
            raise RuntimeError(f"Verified commit for tag {tag} not found.")
        target_rev = verify.stdout.strip()
        state["target_rev"] = target_rev

        # 3b. Verify release tag signature against trusted signer (reject
        # unsigned/invalid/untrusted) BEFORE checking out + executing it.
        if _require_signed_tags() or _allowed_signers_file():
            _verify_tag_signature(repo, tag)

        # 3. Checkout verified tag
        step("checkout", 45, f"Checking out {tag}…",
             log_line=f"Checking out verified commit {target_rev[:12]}")
        co = _run_cmd(["git", "-C", str(repo), "checkout", "--no-overwrite-ignore", "--detach", target_rev], repo, timeout=60)
        if co.returncode != 0:
            raise RuntimeError(f"git checkout failed: {(co.stderr or co.stdout).strip()[:200]}")
        checked_out = True

        # 4. Update pinned dependencies
        if not skip_deps and (repo / "requirements.txt").is_file():
            step("dependencies", 58, "Updating Python dependencies…",
                 log_line="Installing pinned requirements.txt")
            deps_updated = True
            dep = _run_cmd(
                [sys.executable, "-m", "pip", "install", "-q", "-r", str(repo / "requirements.txt")],
                repo, timeout=300,
            )
            if dep.returncode != 0:
                raise RuntimeError(f"dependency update failed: {(dep.stderr or dep.stdout).strip()[:200]}")

        # 5. Write fence + drain, then the consistent SQLite backup (#97):
        # the fence is set AFTER dependency install and BEFORE the snapshot,
        # so writes committed before the snapshot are kept and everything
        # after it is refused until the fence is released (after the health
        # check on success, after rollback completes on failure). The drain
        # proves no in-flight writer remains before the snapshot is taken.
        # The loss window is snapshot -> migrations -> Android build (up to
        # 10 min) -> restart -> health; the fence covers exactly that.
        # #110 review, round 5: the fence's BEGIN-based admission assumes
        # no cross-process writer holds the write lock before this point.
        # The migration subprocess runs only after the fence is set (step
        # 7), and nothing else in the update holds the lock earlier -- a
        # future pre-fence migration hook or external tool that opens a
        # write transaction here would make decorated early-return calls
        # die 'database is locked' where they previously succeeded as
        # reads (see docs/architecture.md, write-fence section).
        if db_path.is_file():
            step("fence", 66, "Pausing database writes for the update…",
                 log_line="Setting write fence and draining in-flight writers")
            write_fence.clear_refused_writes()
            fence = write_fence.set_write_fence(job_id)
            _drain_writers(db_path)
            step("fence", 67, "Database writes paused.",
                 log_line=f"Write fence set for up to "
                          f"{write_fence.WRITE_FENCE_MAX_MINUTES} minutes")

        # 6. Consistent SQLite backup, taken as late as possible (#102 review):
        # the server keeps serving while the tag is fetched and dependencies
        # install, and anything it commits after the snapshot is reverted by a
        # rollback. Nothing before this point touches the database, so a
        # failure up to here needs no restore. The window left between the
        # snapshot and the post-migration write watch below is the migration
        # step itself.
        if db_path.is_file():
            step("backup", 68, "Creating consistent database backup…",
                 log_line=f"Backing up database (prev_rev={prev_rev[:12]})")
            backup_file = updater.update_dir() / "backups" / job_id / "troubadour.db"
            updater.backup_database(db_path, backup_file)
            state["backup_path"] = str(backup_file)
            step("backup", 72, "Database backup verified.",
                 log_line=f"Consistent backup saved to {backup_file}")

        # 7. Database migrations
        if db_path.is_file():
            step("migrations", 78, "Running database migrations…",
                 log_line="Verifying SQLite migrations")
            db_mutated = True
            _run_migrations(db_path, repo)
            # Reference point for the rollback data-loss check (#52 review).
            # Taken AFTER migrations on purpose: the migrations' own writes are
            # part of what a rollback is supposed to revert, and reading before
            # them would report every migration as lost user data. Known blind
            # spot, stated rather than hidden: a user write that lands inside
            # the migration step itself is indistinguishable from a migration
            # write and is not attributed. The long exposure the reviewer
            # described - the up-to-ten-minute Android build and the restart -
            # is covered, because both happen after this point; the tag fetch
            # and dependency install happen before the snapshot is taken.
            # The server keeps serving through the update (dependency install,
            # migrations, up to a ten-minute APK build), so anything it commits
            # after this point is not in the snapshot and rollback would
            # silently revert it (#52 review). SQLite's data_version only moves
            # for a connection that stays open across the window - measured, see
            # updater.db_data_version - so hold one read connection from here
            # until the rollback decision and compare it against itself.
            try:
                _db_watch = sqlite3.connect(str(db_path), timeout=5.0)
                state["db_version_after_migrations"] = updater.db_data_version(_db_watch)
            except sqlite3.Error as _dv_exc:
                _append_log(state, 
                    f"post-migration write watch unavailable: {_dv_exc}")

        # 8. Conditional Android APK rebuild (preserving signing key!)
        if (android_dir / "build.json").is_file() and keystore_path.is_file():
            diff = _run_cmd(
                ["git", "-C", str(repo), "diff", "--name-only", prev_rev, target_rev, "--", "web", "android"],
                repo, timeout=30,
            )
            if diff.returncode == 0 and diff.stdout.strip():
                build_script = repo / "scripts" / "build_android.sh"
                if build_script.is_file() and os.environ.get("TROUBADOUR_UPDATE_SKIP_ANDROID", "").lower() not in ("1", "true"):
                    step("android_rebuild", 85, "Rebuilding instance Android APK…",
                         log_line="Rebuilding signed Android APK (preserving signing key)")
                    abackup = updater.update_dir() / "backups" / job_id / "android"
                    abackup.mkdir(parents=True, exist_ok=True)
                    for src, dest in ((apk_published, abackup / "troubadour.apk"),
                                      (build_json, abackup / "build.json")):
                        if src.is_file():
                            shutil.copy2(src, dest)
                    apk_backup = abackup / "troubadour.apk"
                    json_backup = abackup / "build.json"
                    android_artifacts_may_have_changed = True
                    ab = _run_cmd([str(build_script)], repo, timeout=600)
                    if ab.returncode != 0:
                        raise RuntimeError(f"Android APK rebuild failed: {(ab.stderr or ab.stdout).strip()[:200]}")

        # Verify signing key untouched
        if keystore_before is not None and _file_sha256(keystore_path) != keystore_before:
            raise RuntimeError("Android signing key checksum changed unexpectedly.")

        # 9. Service restart (executable + literal args, shell=False by design)
        if restart_cmd:
            step("restart", 92, "Restarting Troubadour service…",
                 log_line="Restarting application service")
            rc = _run_cmd(shlex.split(restart_cmd), repo, timeout=60)
            if rc.returncode != 0:
                raise RuntimeError(f"service restart failed: {(rc.stderr or rc.stdout).strip()[:200]}")
            restarted = True

        # 10. Health verification
        if not skip_health and health_url:
            step("health_check", 96, "Verifying server health…",
                 log_line=f"Checking health endpoint {health_url}")
            # #97 (Codex P1 on #110): the health wait must end before
            # the fence expires, or acknowledged writes could be
            # reverted by the rollback's snapshot restore.
            if not _wait_health(
                    health_url,
                    _fence_bounded_health_timeout(health_timeout, fence)):
                raise RuntimeError("Updated server failed health check within timeout.")

        # Health passed: the new server is serving. _finish_success
        # persists the success record before the fence comes down (#97,
        # Codex P1 round 3 on #110): a failure to persist must roll back
        # while writes are still refused, never after they re-open.
        _finish_success(state, tag)
        if _db_watch is not None:
            # Release the read snapshot: holding it would keep the WAL from
            # being fully checkpointed by the restarted service.
            try:
                _db_watch.close()
            except Exception:  # noqa: BLE001
                pass
            _db_watch = None
        return 0

    except Exception as exc:  # noqa: BLE001 - rollback on any failure
        err_msg = updater.redact_secrets(str(exc))
        state["status"] = "rolling_back"
        state["phase"] = "rollback"
        state["error"] = err_msg
        state["message"] = f"Update failed ({err_msg}); rolling back…"
        _append_log(state, f"Failure: {err_msg}; starting rollback")
        updater.write_state(state)

        rollback_errors: list[str] = []
        rollback_warnings: list[str] = []
        if checked_out and prev_rev:
            try:
                rb_git = _run_cmd(["git", "-C", str(repo), "checkout", "--no-overwrite-ignore", "--detach", prev_rev], repo, timeout=60)
                if rb_git.returncode != 0:
                    rollback_errors.append(f"git rollback failed: {rb_git.stderr.strip()[:120]}")
                else:
                    _append_log(state, f"Restored checkout to {prev_rev[:12]}")
                    if deps_updated and not skip_deps and (repo / "requirements.txt").is_file():
                        try:
                            rb_dep = _run_cmd(
                                [sys.executable, "-m", "pip", "install", "-q", "-r", str(repo / "requirements.txt")],
                                repo, timeout=300,
                            )
                            if rb_dep.returncode != 0:
                                rollback_errors.append("failed to restore previous Python dependencies")
                            else:
                                _append_log(state, "Restored previous pinned Python dependencies")
                        except Exception as rb_dep_exc:  # noqa: BLE001
                            rollback_errors.append(f"dependency rollback failed: {rb_dep_exc}")
            except Exception as rb_git_exc:  # noqa: BLE001
                rollback_errors.append(f"git rollback error: {rb_git_exc}")
        # #97 (Codex P1 on #110): the fence expired before rollback, so
        # writes acknowledged after expiry may be in the live database
        # and restoring the snapshot would revert them.
        fence_expired = False
        if fence is not None:
            try:
                fence_expired = time.time() > float(fence.get("fence_until") or 0)
            except (TypeError, ValueError):
                fence_expired = False
        if fence_expired and db_mutated and backup_file is not None and backup_file.is_file():
            # #97 (Codex P1 on #110): the fence expired before rollback, so
            # writes acknowledged after expiry may be in the live database
            # and restoring the snapshot would revert them. The database is
            # left live for manual recovery -- and archived first, so the
            # operator has the live state to reconcile against the snapshot
            # (review-o-tron round 3 on #110).
            error, warning = _expired_fence_restore_decision(
                state, job_id, db_path, backup_file)
            rollback_errors.append(error)
            if warning is not None:
                rollback_warnings.append(warning)
            _append_log(state, "DB restore skipped: write fence expired before rollback")
        elif db_mutated and backup_file is not None and backup_file.is_file() and db_path.parent.exists():
            # The server is still running here and keeps its connections open,
            # so the snapshot is restored INTO the live file through SQLite's
            # backup API (#102 review): swapping the file underneath it let the
            # server acknowledge writes into an unlinked copy that vanished.
            # Before that, anything the server committed after migrations is
            # reverted by the restore, so archive the live database first and
            # say so (#52 review). When the write watch is unavailable the
            # answer is unknown, and unknown is archived too. The archive is
            # re-taken if a write lands while it is being copied; the
            # remaining gap is the moment between the last check and the
            # restore taking the write lock.
            v_at = state.get("db_version_after_migrations")

            def _version_now():
                # Unknown (None) counts as "may have changed", so it is archived.
                try:
                    return updater.db_data_version(_db_watch) if _db_watch else None
                except Exception as ver_exc:  # noqa: BLE001
                    _append_log(state, f"post-backup write check unavailable: {ver_exc}")
                    return None

            v_now = _version_now()
            archive_failed = None
            if v_at is None or v_now is None or v_now != v_at:
                live = updater.update_dir() / "backups" / job_id / "pre-rollback-live.db"
                try:
                    for _attempt in range(3):
                        updater.backup_database(db_path, live)
                        v_after = _version_now()
                        if v_after is None or v_after == v_now:
                            break
                        v_now = v_after
                except Exception as arc_exc:  # noqa: BLE001
                    archive_failed = arc_exc
                if archive_failed is None:
                    state["pre_rollback_backup"] = str(live)
                    if v_at is not None and v_now is not None:
                        warn = (
                            "Database writes landed after the update's migrations while "
                            "the update was still running; they are reverted by this "
                            f"rollback and preserved at {live} for manual recovery.")
                    else:
                        warn = (
                            "Could not tell whether the server wrote to the database "
                            "during the update; anything it wrote is reverted by this "
                            f"rollback and the live database was preserved at {live}.")
                    rollback_warnings.append(warn)
                    _append_log(state, f"Data-loss warning: {warn}")
            if archive_failed is not None:
                # Without a copy of the live database the restore could delete
                # writes the server already acknowledged, so it is not done
                # (#102 review). The job fails with the steps to finish by hand.
                rollback_errors.append(
                    f"DB not restored: could not first save the live database ({archive_failed}), "
                    "and restoring without that copy could delete data written during the "
                    f"update. The code was rolled back but the database was not; free space, "
                    f"stop the server, copy {db_path} somewhere safe, then copy {backup_file} "
                    "over it (and delete its -wal and -shm files) before starting it again.")
            else:
                try:
                    # A connection of its own, not the write watch (#102 review); it
                    # gives up after 30 s with the manual-restore steps.
                    updater.restore_database(backup_file, db_path)
                    _append_log(state, "Restored consistent database backup")
                except Exception as rb_exc:  # noqa: BLE001
                    rollback_errors.append(f"DB restore failed: {rb_exc}")
        if android_artifacts_may_have_changed:
            try:
                android_dir.mkdir(parents=True, exist_ok=True)
                if json_backup is not None and json_backup.is_file():
                    shutil.copy2(json_backup, build_json)
                if apk_backup is not None and apk_backup.is_file():
                    shutil.copy2(apk_backup, apk_published)
                elif not apk_existed_before and apk_published.is_file():
                    # Nothing was published before this update; un-publish the
                    # rejected build instead of leaving it downloadable.
                    apk_published.unlink()
                _append_log(state, 
                    "Restored previously published Android APK and build record")
            except Exception as rb_apk_exc:  # noqa: BLE001
                rollback_errors.append(f"Android artifact restore failed: {rb_apk_exc}")
        # The database is restored, so the fence comes down before the
        # service restart (#97, #110 review): the restarted old server
        # boots with its own boot exemption, and a request arriving
        # between the restart and the release would otherwise get a 503
        # for a fence that no longer protects anything. Never before the
        # DB restore -- a write landing between release and restore
        # would be reverted by it. Writes refused during the update were
        # never applied, and the record in state says how many there were.
        # A release that did not happen (unlink AND expire-in-place both
        # failed) is disclosed in rollback_warnings, so the operator
        # knows to remove the file by hand (#110 review, round 4).
        release_warning = _release_fence(state)
        if release_warning is not None:
            rollback_warnings.append(release_warning)
        if (restarted or db_mutated) and restart_cmd:
            try:
                rb_rc = _run_cmd(shlex.split(restart_cmd), repo, timeout=60)
                if rb_rc.returncode != 0:
                    rollback_errors.append("service restart after rollback failed")
                elif not skip_health and health_url and not _wait_health(health_url, health_timeout):
                    rollback_errors.append("rolled-back service did not pass health check")
            except Exception as rb_srv_exc:  # noqa: BLE001
                rollback_errors.append(f"rollback service restart error: {rb_srv_exc}")

        state["finished_at"] = time.time()
        if rollback_errors:
            state["status"] = "failed"
            state["phase"] = "rollback_failed"
            state["error"] = f"{err_msg} | Rollback issues: {'; '.join(rollback_errors)}"
            state["message"] = "Update failed and rollback reported errors; inspect backup and logs."
        else:
            state["status"] = "rolled_back"
            state["phase"] = "rolled_back"
            if rollback_warnings:
                state["rollback_warnings"] = rollback_warnings
                state["error"] = "; ".join(rollback_warnings)[:500]
                state["message"] = (
                    f"Update failed and was rolled back to v{state.get('from_version')}, "
                    "but data written during the update was reverted - see the "
                    "warning and the pre-rollback backup.")
            else:
                state["message"] = (
                    f"Update failed and was cleanly rolled back to v{state.get('from_version')}. "
                    "Your configuration, data, and signing keys were preserved."
                )
        if _db_watch is not None:
            try:
                _db_watch.close()
            except Exception:  # noqa: BLE001 - nothing left to do about it
                pass
            _db_watch = None
        updater.write_state(state)
        return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Troubadour out-of-process updater")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--job-id", required=True)
    ap.add_argument("--update-dir", default="")
    ap.add_argument("--db-path", default="")
    ap.add_argument("--android-dir", default="")
    ap.add_argument("--health-url", default="")
    ap.add_argument("--restart-cmd", default="")
    ap.add_argument("--require-signed-tags", default=None)
    ap.add_argument("--allowed-signers-file", default=None)
    ap.add_argument("--update-repo", default="")
    ns = ap.parse_args(argv)
    if ns.update_dir:
        os.environ["TROUBADOUR_UPDATE_DIR"] = ns.update_dir
    if ns.db_path:
        os.environ["TROUBADOUR_DB_PATH"] = ns.db_path
    if ns.android_dir:
        os.environ["TROUBADOUR_ANDROID_DIR"] = ns.android_dir
    if ns.health_url:
        os.environ["TROUBADOUR_UPDATE_HEALTH_URL"] = ns.health_url
    if ns.restart_cmd:
        os.environ["TROUBADOUR_UPDATE_RESTART_CMD"] = ns.restart_cmd
    if ns.require_signed_tags is not None:
        os.environ["TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS"] = ns.require_signed_tags
    if ns.allowed_signers_file:
        os.environ["TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE"] = ns.allowed_signers_file
    if ns.update_repo:
        os.environ["TROUBADOUR_UPDATE_REPO"] = ns.update_repo
    return apply_update(Path(ns.repo), ns.tag, ns.job_id)


if __name__ == "__main__":
    sys.exit(main())
