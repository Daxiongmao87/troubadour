"""Write fence for updates (#97).

While an update runs, no acknowledged write may land after the database
snapshot and be reverted by a rollback. The fence is a durable file in
the update dir (next to ``state.json``), so it survives the service
restart the update performs. The detached updater
(``scripts/apply_update.py``) sets it after dependencies install and
before the backup, drains in-flight writers, and releases it after the
health check passes (success) or after rollback completes (failure).
The store enforces it: every ``_rolls_back`` write method refuses with
``WriteFencedError`` while the fence is active -- never applied, never
spooled. The HTTP edge answers 503 with ``Retry-After``.

A fence is active only while its job is still running and the updater
child that set it is still alive. A SIGKILLed child leaves a fence that
goes stale as soon as its pid is gone, and the TTL bounds it even if
the pid were reused.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import time
import uuid
from pathlib import Path

log = logging.getLogger("troubadour.write_fence")

#: Fence files already warned about as unreadable, keyed by
#: (mtime_ns, size): one warning per distinct file, not one per write
#: (the fence check runs on every Store write).
_WARNED_CORRUPT: set[tuple[int, int]] = set()

#: Bound on the write fence (#97): dependencies (300 s) + migrations (120 s)
#: + Android build (600 s) + restart (60 s) + health (30 s) + margin.
#: The Settings UI states this same bound before the owner clicks Update,
#: and the enforcer reads it from here, so the screen and the fence can
#: never disagree (same pattern as ``require_signed_tags()``).
WRITE_FENCE_MAX_MINUTES = 20

#: Job statuses during which a write fence may be active. A fence whose
#: job has finished (succeeded / rolled_back / failed / interrupted) is
#: stale: the child released it, or died before it could.
_WRITE_FENCE_JOB_STATUSES = ("starting", "running", "rolling_back")


def _update_dir() -> Path:
    from . import updater

    return updater.update_dir()


def _state_path() -> Path:
    from . import updater

    return updater.state_path()


def pid_alive(pid: int | None) -> bool:
    """True when ``pid`` is a live ``apply_update.py`` process.

    Linux-only in the strong sense: the ``/proc/<pid>/cmdline`` check
    that tells a live updater apart from a recycled pid does not exist
    on macOS/BSD, where ``/proc`` is absent and the function falls back
    to the bare ``os.kill(pid, 0)`` liveness check -- a recycled pid
    belonging to an unrelated process would then keep the fence active
    until its TTL expiry. Troubadour deploys on Linux (see the
    Dockerfile); a porter to another OS must teach this function the
    local equivalent before relying on the fence.
    """
    if not pid or pid <= 0:
        return False
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        pass
    except OSError:
        return False
    proc_cmd = Path(f"/proc/{int(pid)}/cmdline")
    if proc_cmd.is_file():
        try:
            raw = proc_cmd.read_bytes().decode("utf-8", errors="ignore")
            if raw and "apply_update.py" not in raw:
                return False
        except OSError:
            pass
    return True


def write_fence_path() -> Path:
    """Durable write-fence file, next to state.json."""
    return _update_dir() / "write-fence.json"


def _refused_counter_path() -> Path:
    return _update_dir() / "write-fence-refused.json"


def _read_state_raw() -> dict:
    """state.json as it stands, with no reconciliation.

    ``updater.read_state()`` may rewrite an interrupted job; the fence
    check runs on every Store write and must never mutate job state as
    a side effect.
    """
    p = _state_path()
    if not p.is_file():
        return {}
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return st if isinstance(st, dict) else {}


def write_fence_max_minutes() -> int:
    """Bound on the write fence in minutes (one constant, #97)."""
    return WRITE_FENCE_MAX_MINUTES


def set_write_fence(job_id: str, *, pid: int | None = None) -> dict:
    """Set the write fence for ``job_id`` (#97).

    Called by the detached updater after dependencies install and before
    the database backup, so writes committed before the snapshot are kept
    and everything after it is refused until the fence is released.
    ``pid`` is the caller's own pid unless a test passes a live stand-in.
    """
    fence = {
        "job_id": job_id,
        "fenced_at": time.time(),
        "fence_until": time.time() + WRITE_FENCE_MAX_MINUTES * 60,
        "reason": "database writes paused while the server updates",
        "pid": int(pid) if pid is not None else os.getpid(),
    }
    p = write_fence_path()
    tmp = p.parent / f".{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(fence, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return fence


def release_write_fence() -> dict | None:
    """Remove the write fence, returning the fence that was set (if any)."""
    p = write_fence_path()
    if not p.is_file():
        return None
    try:
        fence = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        fence = None
    try:
        p.unlink()
    except OSError:
        pass
    # #110 review (round 3): a release that cannot remove the file is
    # not a release -- say so loudly, so the operator knows the fence
    # may still be enforced until it expires. Callers must not record a
    # release that did not happen (see _release_fence).
    if p.is_file():
        log.warning(
            "write fence file could not be removed: %s -- the fence may "
            "still be enforced until it expires", p)
    return fence if isinstance(fence, dict) else None


def _corrupt_fence_active(p: Path) -> dict | None:
    """An existing-but-unreadable fence file, treated as active (#97).

    Fail-closed: an OSError or a torn/corrupt JSON means the fence's own
    expiry cannot be read, so the fence is assumed live until the file's
    mtime plus the fence TTL -- the file cannot be older than its last
    write, and the updater writes it (atomically, via ``os.replace``)
    when the fence is set. A corrupt fence for a finished job, or one
    older than the TTL, is stale and removed like any other. Warns once
    per distinct file: the fence check runs on every Store write.
    """
    try:
        st = p.stat()
        mtime, key = st.st_mtime, (st.st_mtime_ns, st.st_size)
    except OSError:
        mtime, key = time.time(), None
    until = mtime + WRITE_FENCE_MAX_MINUTES * 60
    now = time.time()
    stale = until <= now
    if not stale:
        status = _read_state_raw().get("status")
        if status is not None and status not in _WRITE_FENCE_JOB_STATUSES:
            stale = True
    if stale:
        try:
            p.unlink()
        except OSError:
            pass
        return None
    if key is not None and key not in _WARNED_CORRUPT:
        _WARNED_CORRUPT.add(key)
        log.warning(
            "write fence file %s is unreadable; treating the fence as "
            "active until %.0f", p, until)
    return {
        "job_id": "unknown",
        "fenced_at": mtime,
        "fence_until": until,
        "reason": "unreadable write-fence file treated as active",
        "pid": None,
        "corrupt": True,
    }


def write_fence_active() -> dict | None:
    """The active write fence (#97), or None when writes may proceed.

    Active means: the fence file exists and parses, its TTL has not
    expired, its job is still in a live status, and the updater child
    that set it is still alive. An expired fence, a fence for a finished
    job, or one whose child died is stale and ignored -- the TTL bounds
    it even if the pid were reused. Expired/stale fences are removed
    opportunistically so a later update starts clean.

    An existing fence file that cannot be read or parsed is treated as
    ACTIVE (see :func:`_corrupt_fence_active`): failing open would
    silently re-admit writes exactly when something has already gone
    wrong. No caching: a cached "no fence" could admit a write after
    the snapshot was taken (the drain is the only synchronization), so
    every check reads the file. The pid check runs before the state
    read: a dead updater child makes the fence stale without a second
    file read.
    """
    p = write_fence_path()
    if not p.is_file():
        return None
    try:
        fence = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _corrupt_fence_active(p)
    if not isinstance(fence, dict):
        return _corrupt_fence_active(p)
    now = time.time()
    try:
        until = float(fence.get("fence_until") or 0)
    except (TypeError, ValueError):
        return _corrupt_fence_active(p)
    if not pid_alive(fence.get("pid")):
        try:
            p.unlink()
        except OSError:
            pass
        return None
    stale = (
        until <= now
        or not fence.get("job_id")
        or _read_state_raw().get("status") not in _WRITE_FENCE_JOB_STATUSES
    )
    if stale:
        try:
            p.unlink()
        except OSError:
            pass
        return None
    return fence


def note_refused_write() -> int:
    """Count one write refused by the fence (#97), flock'd read-modify-write.

    The updater reads the count when it releases the fence so the job
    state can say how many writes were refused (and that none were
    applied or spooled). Best-effort: a failure to count must never
    turn a refused write into an applied one.
    """
    p = _refused_counter_path()
    try:
        fd = os.open(str(p), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return 0
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            raw = os.read(fd, 4096)
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            data = {}
        count = int(data.get("count") or 0) + 1
        payload = json.dumps({"count": count, "last_refused_at": time.time()})
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, payload.encode("utf-8"))
        return count
    except OSError:
        return 0
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def read_refused_writes() -> int:
    """How many writes the current fence refused (0 when none / no file)."""
    p = _refused_counter_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    try:
        return int(data.get("count") or 0)
    except (TypeError, ValueError):
        return 0


def clear_refused_writes() -> None:
    """Drop the refusal count (a new fence starts at zero)."""
    try:
        _refused_counter_path().unlink(missing_ok=True)
    except OSError:
        pass
