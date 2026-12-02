"""Regression suite for gh #40: the idle reaper must track agent
quiescence, not user lifecycle calls.

Shipped contract (sandboxctl/manager.py, verified this session):
  1. run() and exec_detached() touch the last-active clock: agent TOOL
     work is activity; user lifecycle calls are not what the timer
     measures.
  2. The reaper never stops while takeover is set or the injected
     is_agent_active(uid) predicate answers True. The issue's "nothing
     queued / no approvals pending" conditions are implied by the
     running-turn guard: engine._release re-claims _busy under the same
     lock that pops the queue, and an approval only pends while its
     turn runs (engine.user_busy covers both).
  3. A cron due inside the idle window keeps the container up
     (cron_due_within(uid, horizon) kwarg; churn guard).
  4. The clock persists to <root>/activity.json and reloads on restart;
     a running container with no record adopts age=now: full grace,
     never a leak, never an instant reap.

Retargeted from this file's first draft, which pinned a `quiet=` kwarg
and sqlite `sandbox_activity` persistence. Both encoded a wrong
expectation: the shipped seam is `is_agent_active=` plus the file
clock, and issue #40 permits "sqlite table or file" — the file is
contract-correct. The pins' contract (block while active; persist
across restart) is unchanged; only the seam they drive moved.

Standalone script like tests/test_lifecycle.py: main() + RESULTS +
check(name, ok, detail) printing PASS/FAIL and "TOTAL n FAIL m"; exit
nonzero on failure. No real containers: a docker PATH stub logs every
argv and answers inspect/port/ps from state. Drive SandboxManager
directly; _reap_once() called for determinism. No new dependencies.

Pins:
A. run() refreshes the clock: a backdated clock + run() makes a reaper
   pass NOT stop (age refreshed); backdated again -> stops.
B. is_agent_active True blocks the stop; the default (idle) reaps.
C. takeover active blocks the stop; release re-enables it.
D. the clock survives restart via activity.json; a record-less running
   survivor adopts age=now (no instant reap).
E. a no-store manager still reaps from the in-memory clock.
F. a cron due inside the idle window blocks the sweep; the horizon
   passed is idle_s; crons_due(now+idle_s) sees a cron due inside the
   window and crons_due(now) does not.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sandboxctl.manager import SandboxManager, _ACTIVITY_FILE

RESULTS: list[tuple[str, bool, str]] = []
_TMPDIRS: list[Path] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def guarded(name: str, fn) -> None:
    """One broken mechanism FAILs its check; the suite keeps running."""
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001 - the red run IS the report
        ok, detail = False, repr(exc)
    check(name, ok, detail)


def install(tmp: Path, running: list[str]) -> tuple[Path, Path]:
    """Docker stub: logs argv to $STUB_LOG; inspect/port->the running
    container, ps->the running names. Everything else is a no-op."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "docker"
    log = tmp / "docker.log"
    running_joined = " ".join(running)
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$*" >> "$STUB_LOG"\n'
        'case "$1" in\n'
        "  inspect) for n in $STUB_RUNNING; do "
        '[ "$n" = "${@: -1}" ] && { echo running; exit 0; }; done; exit 1 ;;\n'
        "  port) for n in $STUB_RUNNING; do "
        '[ "$n" = "${@: -1}" ] && { echo "6080/tcp -> 127.0.0.1:6080"; exit 0; }; done ;;\n'
        "  ps) for n in $STUB_RUNNING; do echo \"$n\"; done ;;\n"
        "esac\nexit 0\n"
    )
    stub.chmod(stub.stat().st_mode | 0o111)
    os.environ["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
    os.environ["STUB_LOG"] = str(log)
    os.environ["STUB_RUNNING"] = running_joined
    return stub, log


def log_has_stop(log: Path, uid: int) -> bool:
    try:
        lines = log.read_text().splitlines()
    except OSError:
        return False
    return any(ln.startswith("stop troubadour-%d" % uid) for ln in lines)


def pin_a() -> tuple[bool, str]:
    """A: run() touches the last-active clock."""
    tmp = Path(tempfile.mkdtemp(prefix="tbq40-"))
    _TMPDIRS.append(tmp)
    root = tmp / "sandboxes"
    root.mkdir(parents=True)
    _, log = install(tmp, ["troubadour-7"])
    m = SandboxManager(root=str(root), idle_s=2)
    m._reaper_stop.set()
    uid = 7
    m._last_active[uid] = 0.0  # stale + idle
    m.run(uid, "true")          # tool activity must refresh the clock
    m._reap_once()              # age now ~0 -> must NOT stop
    not_stopped = not log_has_stop(log, uid)
    m._last_active[uid] = 0.0   # stale again
    m._reap_once()              # -> must stop
    stopped = log_has_stop(log, uid)
    return (not_stopped and stopped), (
        f"not_stopped_after_run={not_stopped} "
        f"stopped_after_reage={stopped}"
    )


def pin_b() -> tuple[bool, str]:
    """B: is_agent_active True blocks the stop; the default reaps."""
    # An active agent must block the reap.
    r1 = Path(tempfile.mkdtemp(prefix="tbq40-b1"))
    _TMPDIRS.append(r1)
    (r1 / "sandboxes").mkdir(parents=True)
    _, log1 = install(r1, ["troubadour-7"])
    m1 = SandboxManager(root=str(r1), idle_s=2,
                        is_agent_active=lambda uid: True)
    m1._reaper_stop.set()
    m1._last_active[7] = 0.0
    m1._reap_once()
    blocks = not log_has_stop(log1, 7)
    # The default predicate (agent idle) must allow the reap (control).
    r2 = Path(tempfile.mkdtemp(prefix="tbq40-b2"))
    _TMPDIRS.append(r2)
    (r2 / "sandboxes").mkdir(parents=True)
    _, log2 = install(r2, ["troubadour-7"])
    m2 = SandboxManager(root=str(r2), idle_s=2)
    m2._reaper_stop.set()
    m2._last_active[7] = 0.0
    m2._reap_once()
    allows = log_has_stop(log2, 7)
    return (blocks and allows), (
        f"active_blocked={blocks} idle_allows={allows}"
    )


def pin_c() -> tuple[bool, str]:
    """C: takeover active blocks the stop; release re-enables it."""
    tmp = Path(tempfile.mkdtemp(prefix="tbq40-c"))
    _TMPDIRS.append(tmp)
    root = tmp / "sandboxes"
    root.mkdir(parents=True)
    _, log = install(tmp, ["troubadour-7"])
    m = SandboxManager(root=str(root), idle_s=2)
    m._reaper_stop.set()
    uid = 7
    m.set_takeover(uid, True)
    m._last_active[uid] = 0.0
    m._reap_once()  # takeover active -> skip
    takeover_blocks = not log_has_stop(log, uid)
    m.set_takeover(uid, False)
    m._last_active[uid] = 0.0
    m._reap_once()  # released -> stop
    takeover_releases = log_has_stop(log, uid)
    return (takeover_blocks and takeover_releases), (
        f"blocked={takeover_blocks} released={takeover_releases}"
    )


def pin_d() -> tuple[bool, str]:
    """D: the clock persists across restart via <root>/activity.json."""
    tmp = Path(tempfile.mkdtemp(prefix="tbq40-d"))
    _TMPDIRS.append(tmp)
    root = tmp / "sandboxes"
    root.mkdir(parents=True)
    _, log = install(tmp, ["troubadour-7"])
    m1 = SandboxManager(root=str(root), idle_s=1)
    m1._reaper_stop.set()
    m1._last_active[7] = 0.0
    m1._persist_clock(force=True)
    wrote = (root / _ACTIVITY_FILE).is_file()
    # A stale persisted record must still reap after the restart.
    (root / _ACTIVITY_FILE).write_text('{"7": 100.0}')
    m2 = SandboxManager(root=str(root), idle_s=1)
    m2._reaper_stop.set()
    m2._reap_once()
    reaped = log_has_stop(log, 7)
    # Control: a running container with NO record adopts age=now —
    # full grace first, never an instant reap, never an orphan.
    tmp2 = Path(tempfile.mkdtemp(prefix="tbq40-d2"))
    _TMPDIRS.append(tmp2)
    root2 = tmp2 / "sandboxes"
    root2.mkdir(parents=True)
    _, log2 = install(tmp2, ["troubadour-7"])
    m3 = SandboxManager(root=str(root2), idle_s=2)
    m3._reaper_stop.set()
    m3._reap_once()
    adopted = not log_has_stop(log2, 7)
    ok = wrote and reaped and adopted
    return ok, f"wrote={wrote} reap={reaped} adopt={adopted}"


def pin_e() -> tuple[bool, str]:
    """E: a no-store manager still reaps from the in-memory clock."""
    tmp = Path(tempfile.mkdtemp(prefix="tbq40-e"))
    _TMPDIRS.append(tmp)
    root = tmp / "sandboxes"
    root.mkdir(parents=True)
    _, log = install(tmp, ["troubadour-7"])
    m = SandboxManager(root=str(root), idle_s=2)  # no store kwarg
    m._reaper_stop.set()
    m._last_active[7] = 0.0
    m._reap_once()
    return log_has_stop(log, 7), "in-memory reaping"


def pin_f() -> tuple[bool, str]:
    """F: a cron due inside the idle window keeps the container up."""
    tmp = Path(tempfile.mkdtemp(prefix="tbq40-f1"))
    _TMPDIRS.append(tmp)
    root = tmp / "sandboxes"
    root.mkdir(parents=True)
    _, log1 = install(tmp, ["troubadour-7"])
    seen: list = []

    def due(uid: int, horizon: float) -> bool:
        seen.append(horizon)
        return True

    m1 = SandboxManager(root=str(root), idle_s=3, cron_due_within=due)
    m1._reaper_stop.set()
    m1._last_active[7] = 0.0
    m1._reap_once()
    blocks = not log_has_stop(log1, 7)
    horizon_ok = bool(seen) and all(h == 3 for h in seen)
    # Control: nothing due inside the window -> the reap proceeds.
    tmp2 = Path(tempfile.mkdtemp(prefix="tbq40-f2"))
    _TMPDIRS.append(tmp2)
    root2 = tmp2 / "sandboxes"
    root2.mkdir(parents=True)
    _, log2 = install(tmp2, ["troubadour-7"])
    m2 = SandboxManager(root=str(root2), idle_s=2,
                        cron_due_within=lambda uid, horizon: False)
    m2._reaper_stop.set()
    m2._last_active[7] = 0.0
    m2._reap_once()
    allows = log_has_stop(log2, 7)
    # Server-side horizon semantics the deps closure relies on (probed
    # this session): crons_due(now+120) sees a 60 s cron, crons_due(now)
    # does not.
    import server.db

    tmpdb = Path(tempfile.mkdtemp(prefix="tbq40-fdb"))
    _TMPDIRS.append(tmpdb)
    st = server.db.Store(str(tmpdb / "d.db"))
    uid = st.create_user("f40@x.io", "pw-pass-1")
    st.cron_add(uid, "p", 60)
    now = time.time()
    horizon_sem = (not st.crons_due(now)) and bool(st.crons_due(now + 120))
    return (blocks and horizon_ok and allows and horizon_sem), (
        f"blocks={blocks} horizon={seen} allows={allows} "
        f"store={horizon_sem}"
    )


def main() -> int:
    try:
        guarded("A run() refreshes the idle clock (reaper skips, then reaps)",
                pin_a)
        guarded("B agent-active blocks the reap; idle agent reaps", pin_b)
        guarded("C takeover active blocks; release re-enables the reap",
                pin_c)
        guarded("D clock persists across restart via activity.json", pin_d)
        guarded("E no-store manager reaps from the in-memory clock", pin_e)
        guarded("F cron due inside idle window blocks; horizon", pin_f)
    finally:
        for d in _TMPDIRS:
            shutil.rmtree(d, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
