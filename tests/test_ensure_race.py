"""Regression tests for gh #51: ensure() must serialize per user and
tolerate a create that lost the container-name race.

Defect pinned (journal 2026-11-17 03:36:20, uid 640): ``ensure()`` was an
unlocked check-then-create — the agent-turn path (engine.py:179) and the
browser boot autostart both saw ``missing`` and both issued ``docker run``
for ``troubadour-<uid>``; the loser got exit 125 "container name ... is
already in use", surfaced as an HTTP 500.

Script-style like the other tests/: plain checks, one PASS/FAIL line per
check, exit non-zero on any FAIL. No network, no real docker: one fake
answers every docker CLI call — patching ``sandboxctl.manager.subprocess
.run`` covers both ``self._run`` (manager.py:614) and the direct call
sites in ``_status_uncached`` / ``port_map`` / ``_vncd_ready``.

Pinned contract:
- gh #51 race: with one create in flight, a second concurrent ensure()
  must not create — exactly one ``docker run`` and both callers get a
  SandboxInfo.
- gh #51 adopt: a ``docker run`` failing "already in use" while the
  container is up must be adopted (return info), not raised.
- Guard: the tolerance is conditional — "already in use" with the
  container still absent must still raise.
- gh #20 no-regression: an already-running sandbox is touched, never
  re-created.
- gh #51 adopt port: an adopted sandbox reports the ACTUAL published
  port (read back from docker, never computed), so the client is
  never handed a URL the server cannot reach.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sandboxctl import manager  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """Record and print one check result."""
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:200]}")


def completed(argv, rc: int, out: str = "", err: str = ""):
    return subprocess.CompletedProcess(argv, rc, stdout=out, stderr=err)


def conflict(name: str) -> str:
    """docker's real loser message, mirrored from the #51 journal line."""
    return ('docker: Error response from daemon: Conflict. The container '
            f'name "/{name}" is already in use by container "de168c78". You '
            "have to remove (or rename) that container to be able to reuse "
            "that name.")


class FakeDocker:
    """Scripted docker CLI: inspect/run/port state machine with hooks."""

    def __init__(self):
        self.state: dict[str, str] = {}
        self.started = "2026-01-01T00:00:00.123456789Z"
        self.runs: list[str] = []
        self.run_entered = threading.Event()
        self.release = threading.Event()
        self.on_first_run = None  # hook(name) -> CompletedProcess or None
        self._lock = threading.Lock()

    def run_count(self, name: str) -> int:
        return self.runs.count(name)

    def __call__(self, argv, capture_output=True, text=True, **kw):
        verb = argv[1] if len(argv) > 1 else ""
        name = (argv[argv.index("--name") + 1] if "--name" in argv
                else argv[-1])
        if verb == "inspect":
            if self.state.get(name, "missing") != "running":
                return completed(argv, 1, "", "Error: No such object")
            if "{{.State.StartedAt}}" in argv:
                return completed(argv, 0, self.started + "\n", "")
            return completed(argv, 0, "running\n", "")
        if verb == "run":
            with self._lock:
                first = name not in self.runs
                self.runs.append(name)
            if self.on_first_run and first:
                return self.on_first_run(name)
            if not first:
                return completed(argv, 125, "", conflict(name))
            self.state[name] = "running"
            return completed(argv, 0, "abc123\n", "")
        if verb == "port":
            if self.state.get(name) == "running":
                return completed(argv, 0, "6080/tcp -> 127.0.0.1:41000\n", "")
            return completed(argv, 1, "", "cannot connect")
        if verb == "start":
            self.state[name] = "running"
        return completed(argv, 0, "", "")


def make_manager() -> manager.SandboxManager:
    """Fresh manager on a temp root: reaper off, disk floor off."""
    return manager.SandboxManager(image="fake:latest",
                                  root=tempfile.mkdtemp(),
                                  idle_s=0, disk_floor_gb=0)


def worker(mgr, uid: int, out: dict) -> None:
    try:
        out["info"] = mgr.ensure(uid)
    except Exception as exc:  # noqa: BLE001 - recorded for checks
        out["exc"] = exc


def main() -> None:
    # Never shell out, never probe real endpoints from the fake path.
    manager.SandboxManager._novnc_ready = staticmethod(lambda port: True)
    manager.SandboxManager._vncd_ready = lambda self, uid: True

    # ---- Scenario 1 (gh #51 race): two concurrent ensures, one create.
    fake = FakeDocker()
    manager.subprocess.run = fake

    def block_first_run(name):
        fake.run_entered.set()
        fake.release.wait(5.0)
        fake.state[name] = "running"
        return completed(["docker", "run", name], 0, "abc123\n", "")

    fake.on_first_run = block_first_run
    mgr = make_manager()
    a_out: dict = {}
    b_out: dict = {}
    ta = threading.Thread(target=worker, args=(mgr, 51, a_out))
    ta.start()
    entered = fake.run_entered.wait(5.0)
    check("s1 control: first create observed in flight", entered)
    tb = threading.Thread(target=worker, args=(mgr, 51, b_out))
    tb.start()
    threading.Event().wait(0.3)  # red window: pre-fix B creates meanwhile
    fake.release.set()
    ta.join(5)
    tb.join(5)
    name51 = "troubadour-51"
    check("s1 gh#51: exactly one docker run for one uid",
          fake.run_count(name51) == 1,
          f"runs={fake.run_count(name51)}")
    check("s1 gh#51: first ensure returns info",
          "info" in a_out and "exc" not in a_out, repr(a_out.get("exc", "")))
    check("s1 gh#51: concurrent ensure returns info, no 500 path",
          "info" in b_out and "exc" not in b_out, repr(b_out.get("exc", "")))

    # ---- Scenario 2 (gh #51 adopt): lost the race, container is up.
    fake2 = FakeDocker()
    manager.subprocess.run = fake2

    def external_winner(name):
        # The journal shape: this request's docker run fails with the
        # conflict while the winning creator's container is up and running.
        fake2.state[name] = "running"
        return completed(["docker", "run", name], 125, "", conflict(name))

    fake2.on_first_run = external_winner
    mgr2 = make_manager()
    out2: dict = {}
    worker(mgr2, 52, out2)
    info = out2.get("info")
    check("s2 gh#51: conflict with live container is adopted",
          info is not None and getattr(info, "status", "") == "running",
          repr(out2.get("exc", "")))
    check("s2 gh#51: adopted info carries the real published port",
          info is not None and "41000" in (getattr(info, "vnc_url", "") or ""),
          repr(out2.get("info", "")))

    # ---- Scenario 3 (guard): tolerance must not go blind.
    fake3 = FakeDocker()
    manager.subprocess.run = fake3
    fake3.on_first_run = lambda name: completed(
        ["docker", "run", name], 125, "", conflict(name))
    mgr3 = make_manager()
    out3: dict = {}
    worker(mgr3, 53, out3)
    check("s3 guard: conflict with NO container still raises",
          "exc" in out3 and type(out3["exc"]).__name__ == "SandboxError",
          repr(out3.get("info", "")))

    # ---- Scenario 4 (gh #20 no-regression): running => touch, no create.
    fake4 = FakeDocker()
    manager.subprocess.run = fake4
    fake4.state["troubadour-54"] = "running"
    mgr4 = make_manager()
    i4a = mgr4.ensure(54)
    i4b = mgr4.ensure(54)
    check("s4 gh#20: running sandbox is never re-created",
          fake4.run_count("troubadour-54") == 0)
    check("s4 gh#20: ensure returns live info with the mapped port",
          i4a.status == "running" and "41000" in i4b.vnc_url,
          repr(i4b))

    # ---- Scenario 5: a host reboot starts the container, not ensure(). Its
    # desktop comes up seconds later, so a fresh start waits and an old one does not.
    probes: list[str] = []

    def second_time(port):
        probes.append(port)
        return len(probes) > 1

    manager.SandboxManager._novnc_ready = staticmethod(second_time)
    mgr4.ensure(54)
    check("s5: a container that has been up for long is not probed", not probes)
    fake4.started = time.strftime("%Y-%m-%dT%H:%M:%S.123456789Z", time.gmtime())
    i5 = mgr4.ensure(54)
    check("s5: a container Docker just restarted is ready before its address is given",
          len(probes) == 2 and "41000" in i5.vnc_url, repr(probes))
    fake4.started = ""
    mgr4.ensure(54)
    check("s5: an unreadable start time does not hold the sandbox up", len(probes) == 2)

    fails = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
