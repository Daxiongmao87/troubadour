"""Weaken each new boundary in server/extension_worker.py and expect the suite red."""
import subprocess, sys
from pathlib import Path

ROOT = Path("/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170")
TARGET = ROOT / "server" / "extension_worker.py"
ORIG = TARGET.read_text()

MUTATIONS = {
    "ignore the namespace modes": (
        '            if not isinstance(shared, str) or shared not in _OWN_NAMESPACES:\n'
        '                refuse(f"the {what} namespace is {shared!r} instead of the container\'s own")\n',
        '            if shared == "host":\n'
        '                refuse(f"the {what} namespace is {shared!r} instead of the container\'s own")\n'),
    "accept a missing namespace record": (
        '            if not isinstance(shared, str) or shared not in _OWN_NAMESPACES:\n',
        '            if isinstance(shared, str) and shared not in _OWN_NAMESPACES:\n'),
    "accept a device list of any shape": (
        '            if extra is not None and (not isinstance(extra, (list, tuple, dict)) or extra):\n',
        '            if isinstance(extra, (list, tuple, dict)) and extra:\n'),
    "ignore devices, tmpfs and groups": (
        '        for field, what in _REACH:\n',
        '        for field, what in ():\n'),
    "ignore a foreign cgroup": (
        '        if cgroup is not None and cgroup != "":\n'
        '            refuse("the container would run in a cgroup the worker did not create")\n',
        ''),
    "ignore a self-removing container": (
        '        if host.get("AutoRemove"):\n', '        if False:\n'),
    "report a raw daemon error when removal fails": (
        '            if done.returncode != 0:\n'
        '                raise WorkerError("Worker container removal is not confirmed")\n',
        '            if done.returncode != 0:\n'
        '                done.check_returncode()\n'),
    "forget a container the daemon would not delete": (
        '            if done.returncode != 0:\n'
        '                raise WorkerError("Worker container removal is not confirmed")\n',
        '            self._cid = None\n'
        '            if done.returncode != 0:\n'
        '                raise WorkerError("Worker container removal is not confirmed")\n'),
    "treat a failed removal as a confirmed one": (
        '            if done.returncode != 0:\n'
        '                raise WorkerError("Worker container removal is not confirmed")\n',
        '            self._cid = None\n'),
}

report = []
for label, (old, new) in MUTATIONS.items():
    assert ORIG.count(old) == 1, f"anchor missing: {label}"
    TARGET.write_text(ORIG.replace(old, new))
    try:
        run = subprocess.run([sys.executable, str(ROOT / "tests" / "test_extension_worker.py")],
                             capture_output=True, text=True, cwd=ROOT, timeout=600)
        caught = run.returncode != 0
        first = next((line for line in run.stderr.splitlines() if line.startswith("AssertionError")),
                     run.stderr.strip().splitlines()[-1] if run.stderr.strip() else "")
    finally:
        TARGET.write_text(ORIG)
    report.append((label, caught, first[:150]))
    print(("CAUGHT  " if caught else "MISSED  ") + label + " :: " + first[:150])

missed = [label for label, caught, _ in report if not caught]
print(f"\n{len(report) - len(missed)}/{len(report)} mutations caught")
sys.exit(1 if missed else 0)
