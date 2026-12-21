"""Regression tests for #253: a sandbox that stops mid-turn must recover once,
never leak raw Docker daemon text, and never restart in a loop.

Defect pinned (live DB thread 1420 seq23-24/28-29, #246 finding F6): the
engine calls manager.ensure() only at turn start; if the container is stopped
or removed while a turn is running, ``SandboxManager.run()`` returns the raw
``Error response from daemon: Container ... is not running`` string as the tool
result. ``ensure()`` also trusts its TTL status cache, so a naive retry can
believe the container is still running.

Script-style: plain checks, PASS/FAIL per check, non-zero exit on any FAIL.
No docker daemon: ``sandboxctl.manager.subprocess.run`` is replaced by a
scripted fake whose inspect/start/run/exec answers follow a container state.

Pinned contract:
 1. mid-turn stop with a warm "running" status cache: run() invalidates the
    cache, restarts the container once, retries the SAME command once, and
    returns its real output (never the daemon error).
 2. mid-turn removal ("No such container"): run() recreates once and retries.
 3. persistent failure (start refuses): exactly one restart attempt, a clear
    SandboxError without raw Docker daemon text, and refreshed status.
 4. negative control: an ordinary nonzero command result (nonzero rc, its own
    stderr) is returned unchanged and triggers no restart.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["SANDBOX_STATUS_TTL_S"] = "60"

from sandboxctl import manager  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:200]}")


def completed(argv, rc: int, out: str = "", err: str = ""):
    return subprocess.CompletedProcess(argv, rc, stdout=out, stderr=err)


class FakeDocker:
    """Scripted docker CLI: container state, exec/start/run counters."""

    def __init__(self):
        self.state: dict[str, str] = {}
        self.execs: list[list[str]] = []
        self.starts = 0
        self.runs = 0
        self.start_fails = False
        self.run_fails = False
        self.exec_error: str | None = None

    def count_execs(self, name: str) -> int:
        return sum(1 for a in self.execs if name in a)

    def __call__(self, argv, capture_output=True, text=True, timeout=None,
                 input=None, **kw):
        verb = argv[1] if len(argv) > 1 else ""
        name = ""
        if "inspect" in argv:
            name = argv[-1]
        elif verb == "run":
            name = argv[argv.index("--name") + 1]
        elif verb == "exec":
            name = argv[5] if argv[3] == "--user" else argv[2]
        elif verb in ("start", "stop", "update", "port"):
            name = argv[-1]
        if verb == "inspect":
            state = self.state.get(name, "missing")
            if state == "missing":
                return completed(argv, 1, "", "Error: No such object")
            fmt = argv[argv.index("-f") + 1] if "-f" in argv else ""
            if "StartedAt" in fmt:
                return completed(argv, 0, "2026-01-01T00:00:00.123456789Z\n", "")
            if "HostConfig" in fmt:
                return completed(argv, 1, "", "no host config")
            return completed(argv, 0, ("running\n" if state == "running"
                                        else "exited\n"), "")
        if verb == "run":
            self.runs += 1
            if self.run_fails:
                return completed(argv, 125, "", "Error response from daemon: boom")
            self.state[name] = "running"
            return completed(argv, 0, "abc123\n", "")
        if verb == "start":
            self.starts += 1
            if self.start_fails:
                return completed(argv, 1, "", "Error response from daemon: start refused")
            if self.state.get(name) == "stopped":
                self.state[name] = "running"
                return completed(argv, 0, name + "\n", "")
            return completed(argv, 1, "", "Error response from daemon: no such container")
        if verb == "port":
            if self.state.get(name) == "running":
                return completed(argv, 0, "6080/tcp -> 127.0.0.1:41000\n", "")
            return completed(argv, 1, "", "cannot connect")
        if verb == "ps":
            return completed(argv, 0, "", "")
        if verb == "exec":
            self.execs.append(list(argv))
            if self.exec_error is not None:
                return completed(argv, 1, "", self.exec_error)
            if self.state.get(name) != "running":
                if self.state.get(name) == "missing":
                    return completed(
                        argv, 1, "",
                        f"Error response from daemon: No such container: {name}")
                return completed(
                    argv, 1, "",
                    f"Error response from daemon: Container {name} is not running")
            return completed(argv, 0, "ran:" + argv[-1] + "\n", "")
        return completed(argv, 0, "", "")


def make_manager(fake: FakeDocker) -> manager.SandboxManager:
    manager.subprocess.run = fake
    return manager.SandboxManager(image="fake:latest",
                                  root=tempfile.mkdtemp(),
                                  idle_s=0, disk_floor_gb=0,
                                  ram_reserve_gb=0, memory="")


def main() -> None:
    manager.SandboxManager._novnc_ready = staticmethod(lambda port: True)
    manager.SandboxManager._vncd_ready = lambda self, uid: True

    # ---- Scenario 1: container stops mid-turn while status cache says running.
    fake = FakeDocker()
    mgr = make_manager(fake)
    mgr.ensure(61)  # turn start: creates container and caches status "running"
    name61 = "troubadour-61"
    check("s1 setup: turn-start ensure left a running sandbox",
          fake.state.get(name61) == "running" and mgr.status(61) == "running")
    fake.state[name61] = "stopped"  # reaper / host stop while the turn runs
    res = mgr.run(61, "echo hi")
    check("s1 mid-turn stop: run() restarts once and returns the retried command output",
          res["rc"] == 0 and "ran:echo hi" in res["out"]
          and "not running" not in (res.get("err") or ""),
          repr(res))
    check("s1 mid-turn stop: exactly one start and one retry exec",
          fake.starts == 1 and fake.count_execs(name61) == 2,
          f"starts={fake.starts} execs={fake.count_execs(name61)}")
    check("s1 mid-turn stop: refreshed status is running",
          mgr.status(61) == "running")

    # ---- Scenario 2: container is removed mid-turn ("No such container").
    fake2 = FakeDocker()
    mgr2 = make_manager(fake2)
    mgr2.ensure(62)
    name62 = "troubadour-62"
    fake2.state[name62] = "missing"
    res2 = mgr2.run(62, "echo again")
    check("s2 mid-turn removal: run() recreates once and retries the command",
          res2["rc"] == 0 and "ran:echo again" in res2["out"]
          and "No such container" not in (res2.get("err") or ""),
          repr(res2))
    check("s2 mid-turn removal: exactly one recreate and one retry exec",
          fake2.runs == 2 and fake2.count_execs(name62) == 2,
          f"runs={fake2.runs} execs={fake2.count_execs(name62)}")

    # ---- Scenario 3: persistent failure must not loop and must not leak daemon text.
    fake3 = FakeDocker()
    mgr3 = make_manager(fake3)
    mgr3.ensure(63)
    name63 = "troubadour-63"
    fake3.state[name63] = "stopped"
    fake3.start_fails = True
    raised = None
    try:
        mgr3.run(63, "echo doomed")
    except manager.SandboxError as exc:
        raised = exc
    msg = str(raised) if raised is not None else ""
    check("s3 persistent failure: raises a clear SandboxError, not raw daemon text",
          raised is not None and "sandbox" in msg.lower()
          and "Error response from daemon" not in msg
          and "start refused" not in msg,
          msg)
    check("s3 persistent failure: one restart attempt only (no loop)",
          fake3.starts == 1 and fake3.count_execs(name63) == 1,
          f"starts={fake3.starts} execs={fake3.count_execs(name63)}")
    check("s3 persistent failure: status is refreshed to stopped",
          mgr3.status(63) == "stopped", mgr3.status(63))

    # ---- Scenario 4 (negative control): an ordinary command failure stays untouched.
    fake4 = FakeDocker()
    mgr4 = make_manager(fake4)
    mgr4.ensure(64)
    name64 = "troubadour-64"
    fake4.exec_error = "service is not running"
    res4 = mgr4.run(64, "false")
    check("s4 control: command stderr that merely says 'is not running' is returned as-is, no restart",
          res4["rc"] == 1 and res4["err"] == "service is not running"
          and fake4.starts == 0 and fake4.count_execs(name64) == 1,
          repr(res4))

    fails = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {fails}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
