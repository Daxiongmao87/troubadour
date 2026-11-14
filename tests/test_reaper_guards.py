"""Regression: gh #40 - the idle reaper must not kill active VMs.

Defect: SandboxManager._reaper_loop stopped containers on age alone.
The age clock only moved on user lifecycle calls (ensure/start/
_create); an agent's own tool work (run/exec_detached -> docker exec)
never reset it, neither takeover nor in-flight agent work could block
the stop, and the whole clock died with the process - a restart
re-dated every container. Busy desktops were reaped mid-work.

Pins (with a PATH docker stub per the no-real-containers rule, and
_reap_once called directly for determinism):
- NEGATIVE CONTROL first: an unguarded idle running container IS
  stopped - without it every "not stopped" check passes vacuously;
- takeover on -> not stopped; takeover off (same age) -> stopped;
- injected is_agent_active -> not stopped;
- run() resets the clock (agent tool activity counts as activity);
- the clock persists to <root>/activity.json and a reloaded manager
  reaps by the STORED age (never orphan-kept);
- running containers with no record adopt age = now (grace, then the
  normal rule);
- GET /api/sandbox exposes last_active so the client can show the
  clock.

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. Manager checks need no server; the API check starts one
private server with the docker stub on PATH.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sandboxctl.manager import SandboxManager

RESULTS: list[tuple[str, bool, str]] = []
ROOT = Path(tempfile.mkdtemp(prefix="tb40-"))
BIN = ROOT / "bin"
BIN.mkdir()
STUB_LOG = ROOT / "docker.log"

STUB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$1" in
  ps) for n in $STUB_RUNNING; do echo "$n"; done ;;
  inspect)
    for n in $STUB_RUNNING; do
      if [ "$n" = "${@: -1}" ]; then echo running; exit 0; fi
    done
    exit 1 ;;
  *) exit 0 ;;
esac
"""


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:200]}")


def guarded(name: str, fn) -> None:
    """One broken mechanism FAILs its check; the suite keeps running."""
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001 - the red run IS the report
        ok, detail = False, repr(exc)
    check(name, ok, detail)


def setup_stub_env() -> None:
    stub = BIN / "docker"
    stub.write_text(STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP)
    os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"
    os.environ["STUB_LOG"] = str(STUB_LOG)


def set_running(names: list[str]) -> None:
    os.environ["STUB_RUNNING"] = " ".join(names)


def stops() -> list[str]:
    if not STUB_LOG.exists():
        return []
    return [ln.strip() for ln in STUB_LOG.read_text().splitlines()
            if ln.startswith("stop ")]


def was_stopped(uid: int) -> bool:
    return f"stop troubadour-{uid}" in stops()


def mk_mgr(root: Path, **kw) -> SandboxManager:
    root.mkdir(parents=True, exist_ok=True)
    return SandboxManager(image="x", root=str(root), idle_s=2,
                          disk_floor_gb=0, **kw)


def age(m: SandboxManager, uid: int, s: float = 100.0) -> None:
    m._last_active[uid] = time.time() - s


def t_control() -> tuple[bool, str]:
    set_running(["troubadour-9"])
    m = mk_mgr(ROOT / "a")
    m.touch(9)
    age(m, 9)
    m._reap_once()
    return was_stopped(9), "no stop line in stub log"


def t_takeover() -> tuple[bool, str]:
    STUB_LOG.unlink(missing_ok=True)
    set_running(["troubadour-8"])
    m = mk_mgr(ROOT / "b")
    m.set_takeover(8, True)
    m.touch(8)
    age(m, 8)
    m._reap_once()
    on_stopped = was_stopped(8)
    m.set_takeover(8, False)
    m._reap_once()
    ok = (not on_stopped) and was_stopped(8)
    return ok, f"stopped_while_taken_over={on_stopped}"


def t_agent_active() -> tuple[bool, str]:
    STUB_LOG.unlink(missing_ok=True)
    set_running(["troubadour-7"])
    active = {7: True}
    m = mk_mgr(ROOT / "c", is_agent_active=lambda uid: active.get(uid, False))
    m.touch(7)
    age(m, 7)
    m._reap_once()
    held = not was_stopped(7)
    active[7] = False
    m._reap_once()
    ok = held and was_stopped(7)
    return ok, f"held_while_active={held}"


def t_run_touch() -> tuple[bool, str]:
    STUB_LOG.unlink(missing_ok=True)
    set_running(["troubadour-6"])
    m = mk_mgr(ROOT / "d")
    m.touch(6)
    age(m, 6)
    m.run(6, "echo hi")
    age_s = time.time() - m._last_active[6]
    m._reap_once()
    ok = age_s < 2 and not was_stopped(6)
    return ok, f"age_after_run={age_s:.2f}s stopped={was_stopped(6)}"


def t_persist() -> tuple[bool, str]:
    # reuses root d from t_run_touch (uid 6 clocked now)
    m = mk_mgr(ROOT / "d")
    m.touch(6)
    m._reap_once()  # must flush the throttled write
    fp = ROOT / "d" / "activity.json"
    data = json.loads(fp.read_text()) if fp.exists() else {}
    ok = str(6) in data and abs(time.time() - data[str(6)]) < 30
    return ok, str(data)[:160]


def t_forget() -> tuple[bool, str]:
    m = mk_mgr(ROOT / "d")
    m.stop(6)  # stop() -> forget: entry must leave the persisted clock
    fp = ROOT / "d" / "activity.json"
    data = json.loads(fp.read_text()) if fp.exists() else {}
    return fp.exists() and str(6) not in data, str(data)[:160]


def t_reload_age() -> tuple[bool, str]:
    STUB_LOG.unlink(missing_ok=True)
    set_running(["troubadour-77"])
    root = ROOT / "f"
    root.mkdir(parents=True, exist_ok=True)
    fp = root / "activity.json"
    # paired control: a FRESH persisted clock survives one pass, so
    # the stale-clock check below cannot pass by reaping everything.
    fp.write_text(json.dumps({"77": time.time()}))
    m0 = mk_mgr(root)
    m0._reap_once()
    fresh_survives = not was_stopped(77)
    STUB_LOG.unlink(missing_ok=True)
    fp.write_text(json.dumps({"77": time.time() - 100}))
    m2 = mk_mgr(root)
    m2._reap_once()
    ok = fresh_survives and was_stopped(77)
    return ok, f"fresh_clock_survived={fresh_survives}"


def t_adopt() -> tuple[bool, str]:
    STUB_LOG.unlink(missing_ok=True)
    set_running(["troubadour-42"])
    m = mk_mgr(ROOT / "g")
    m._reap_once()
    graced = not was_stopped(42)
    rec = m.last_active(42)
    age(m, 42)
    m._reap_once()
    ok = graced and rec is not None and was_stopped(42)
    return ok, f"graced={graced} adopted_record={rec}"


def t_api() -> tuple[bool, str]:
    import requests
    root = ROOT / "srv"
    root.mkdir(parents=True, exist_ok=True)
    set_running(["troubadour-1"])
    env = dict(os.environ,
               TROUBADOUR_PORT="8146",
               TROUBADOUR_DB_PATH=str(root / "t.db"),
               TROUBADOUR_SANDBOX_ROOT=str(root),
               TROUBADOUR_CRON_INTERVAL="0")
    here = str(Path(__file__).resolve().parent.parent)
    srv = subprocess.Popen(
        [sys.executable, "-m", "server.main"], cwd=here, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = "http://127.0.0.1:8146"
        for _ in range(60):
            try:
                if requests.get(f"{base}/", timeout=1).status_code < 500:
                    break
            except requests.ConnectionError:
                time.sleep(0.5)
        ts = int(time.time())
        s = requests.Session()
        r = s.post(f"{base}/api/register",
                   json={"email": f"reap{ts}@x.io", "password": "pw-reap-1"},
                   timeout=10)
        if r.status_code != 201:
            return False, f"register {r.status_code} {r.text[:80]}"
        g = s.get(f"{base}/api/sandbox", timeout=10).json()
        ok = (isinstance(g.get("last_active"), (int, float))
              and g.get("status") == "running")
        return ok, str(g)[:160]
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()


def main() -> int:
    setup_stub_env()
    guarded("control: idle unguarded container is reaped", t_control)
    guarded("takeover blocks the reap, hand-back re-enables it", t_takeover)
    guarded("is_agent_active blocks the reap, idle agent reaps",
            t_agent_active)
    guarded("run() resets the idle clock", t_run_touch)
    guarded("clock persisted to activity.json", t_persist)
    guarded("stop forgets the clock entry", t_forget)
    guarded("reloaded manager reaps by stored age", t_reload_age)
    guarded("unknown running container gets age=now, then reaps per rule",
            t_adopt)
    guarded("GET /api/sandbox exposes last_active", t_api)

    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{'FAIL ' + str(bad) if bad else 'ALL PASS'} "
          f"({len(RESULTS)} checks)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
