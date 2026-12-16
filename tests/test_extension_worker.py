"""#170. Isolation boundaries and permission enforcement of the extension worker.

Every check asks the kernel rather than a mock: the extension source is real
Python running in a real worker process, and what is asserted is what that
process could and could not do. Three groups:

1. **Permission enforcement** -- a call whose capability is not declared or not
   granted is refused, and the refusal happens before anything is spawned, so a
   denied package leaves no trace of having run.
2. **Isolation boundaries** -- no sockets, nothing inherited from the server's
   environment, no credentials through ``HOME``, and the declared address
   space, process count, cpu and wall clock as the worker's ceiling, with the
   whole process tree stopped when a limit fires.
3. **The worker protocol** -- a package that dies, returns rubbish, or arrives
   with bytes nobody approved is reported, never mistaken for success.

A host that cannot enforce the limits (no seccomp, no known syscall table) says
so through ``status()``; the checks that need a live worker then report SKIP
with that reason, because an unenforced limit is an environment gap and not a
pass. The permission checks start no worker and always run.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agentcore import extension_worker  # noqa: E402
from agentcore.extension_sdk import (  # noqa: E402
    PackageError,
    inspect_package,
    package,
)
from agentcore.extension_worker import WorkerError  # noqa: E402

MANIFEST = """id = "demo.echo"
version = "1.0.0"
sdk = 1
entrypoint = "main.py"
scope = "chat"
capabilities = ["tool"]

[resources]
cpu_millis = 4000
memory_bytes = 268435456
processes = 4
seconds = 30
network = false
"""
NO_TOOL = MANIFEST.replace('capabilities = ["tool"]', "capabilities = []")
SECRET = "SECRET-IN-SERVER-ENVIRONMENT"

RESULTS: list[tuple[str, bool, str]] = []


def check(label: str, ok, detail: str = "") -> bool:
    ok = bool(ok)
    RESULTS.append((label, ok, "" if ok else str(detail)[:300]))
    print(f"{'PASS' if ok else 'FAIL'} {label}" + ("" if ok else f": {detail}"[:300]))
    return ok


def reject(label: str, operation, error=WorkerError) -> bool:
    try:
        operation()
    except error as exc:
        RESULTS.append((label, True, ""))
        print(f"PASS {label} [{exc}]")
        return True
    except Exception as exc:  # any other failure is not the refusal under test
        return check(label, False, f"{type(exc).__name__}: {exc}")
    return check(label, False, "no refusal")


def manifest(old: str, new: str) -> str:
    """The template manifest with one declaration changed."""
    if old not in MANIFEST:
        raise AssertionError(f"manifest template has no {old!r}")
    return MANIFEST.replace(old, new)


def archive(source: str, text: str = MANIFEST) -> bytes:
    return package({"main.py": source, "README.md": "worker suite",
                    "extension.toml": text})


def run(source: str, payload=None, text: str = MANIFEST, **kwargs) -> dict:
    return extension_worker.run(archive(source, text), payload, **kwargs)


def alive(pid: int) -> bool:
    """Whether a process is still running. A zombie is not: it holds no cpu."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return False
    return fields[0] != "Z"


def until_dead(pid: int, seconds: float = 3.0) -> bool:
    """Wait for /proc to agree that a killed process is gone.

    A pending ``SIGKILL`` needs a scheduler slot before the kernel stops
    showing the process, and under a loaded test harness that slot can take a
    moment; the guarantee is that it stops, not that it vanishes instantly.
    """
    deadline = time.monotonic() + seconds
    while alive(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    return True


# -- 1. permission enforcement: refused before anything is started ---------------

def permissions(scratch: Path) -> None:
    marker = scratch / "ran"
    source = (f"from pathlib import Path\n"
              f"Path({str(marker)!r}).write_text('ran')\n\n\n"
              f"def call(p):\n    return 'ran'\n")
    meta = inspect_package(archive(source))
    no_tool = inspect_package(archive(source, NO_TOOL))

    reject("an undeclared capability is refused",
           lambda: extension_worker.authorize(meta, granted=[], requires="tool"))
    reject("a grant for a capability nobody declared is refused",
           lambda: extension_worker.authorize(no_tool, granted=["tool"]))
    reject("an unknown capability is refused",
           lambda: extension_worker.authorize(meta, granted=["shell"]))
    reject("an unknown requirement is refused",
           lambda: extension_worker.authorize(meta, granted=["tool"], requires="network"))
    check("a declared and granted capability is permitted",
          extension_worker.authorize(meta, granted=["tool"], requires="tool") is None)
    check("a call that needs nothing needs no grant",
          extension_worker.authorize(meta, granted=[], requires=None) is None)

    refusals = [
        ("a call nobody granted runs no worker", MANIFEST, {"requires": "tool"}),
        ("a call with a grant for a capability nobody declared runs no worker",
         NO_TOOL, {"granted": ["tool"]}),
        ("bytes that are not the approved package run no worker", MANIFEST,
         {"granted": ["tool"], "requires": "tool", "expect_digest": "0" * 64}),
    ]
    for label, text, kwargs in refusals:
        marker.unlink(missing_ok=True)
        reject(label, lambda: extension_worker.run(archive(source, text), **kwargs))
        check(f"{label}: the package never executed", not marker.exists())

    host = extension_worker.status()
    real = extension_worker.status
    extension_worker.status = lambda: {"linux": True, "arch": host["arch"],
                                       "network": False, "limits": True,
                                       "namespace": False,
                                       "reasons": ["the suite said so"]}
    try:
        marker.unlink(missing_ok=True)
        reject("a host that cannot enforce limits runs no worker",
               lambda: extension_worker.run(archive(source), granted=["tool"]))
        check("a host that cannot enforce limits leaves no package behind",
              not marker.exists())
    finally:
        extension_worker.status = real


# -- 2. isolation boundaries ----------------------------------------------------

def boundaries(scratch: Path) -> None:
    home_file = Path.home() / "troubadour-worker-suite-home-sentinel"
    home_file.write_text("do not read me")
    os.environ["TROUBADOUR_SUITE_SECRET"] = SECRET
    try:
        seen = run("import os\n"
                   "def call(p):\n"
                   "    return {'env': dict(os.environ), 'pid': os.getpid(),\n"
                   "            'ppid': os.getppid(), 'home': os.path.expanduser('~'),\n"
                   "            'cwd': os.getcwd()}\n", granted=["tool"], requires="tool")
        check("the worker answers", seen["ok"], seen["error"])
        body = seen["result"] or {}
        check("the package runs in a second process",
              body.get("pid") not in (None, os.getpid()), body)
        check("the worker's parent is the server", body.get("ppid") == os.getpid(), body)
        check("no environment is inherited",
              set(body.get("env", {})) - {"LC_CTYPE"} == set(extension_worker.WORKER_ENV),
              body.get("env"))
        check("the worker's PATH is the worker's own",
              body.get("env", {}).get("PATH") == extension_worker.WORKER_PATH, body)
        check("no credential crosses into the worker",
              SECRET not in json.dumps(body), body.get("env"))
        check("HOME is the run directory, not the account's",
              body.get("home") == body.get("cwd")
              and body.get("cwd", "").startswith(tempfile.gettempdir()), body)
        check("the server's own environment is untouched by the worker",
              os.environ.get("TROUBADOUR_SUITE_SECRET") == SECRET)
        check("the run directory is removed afterwards",
              not os.path.isdir(body.get("cwd", "")), body)

        net = run("import ctypes, errno, os, socket\n"
                  "def call(p):\n"
                  "    out = {}\n"
                  "    for family, name in ((socket.AF_INET, 'inet'), (socket.AF_INET6, 'inet6'),\n"
                  "                          (socket.AF_UNIX, 'unix'), (socket.AF_PACKET, 'packet')):\n"
                  "        try:\n"
                  "            socket.socket(family).close()\n"
                  "            out[name] = 'a socket was created'\n"
                  "        except OSError as exc:\n"
                  "            out[name] = errno.errorcode.get(exc.errno, exc.errno)\n"
                  "    try:\n"
                  "        socket.socketpair()\n"
                  "        out['socketpair'] = 'a pair was created'\n"
                  "    except OSError as exc:\n"
                  "        out['socketpair'] = errno.errorcode.get(exc.errno, exc.errno)\n"
                  "    buf = ctypes.create_string_buffer(128)\n"
                  "    libc = ctypes.CDLL('libc.so.6', use_errno=True)\n"
                  "    out['io_uring'] = 'opened' if libc.syscall(425, 1, ctypes.byref(buf)) == 0 else 'EPERM'\n"
                  "    libc.syscall(0x40000000 + 41, 2, 1, 0)\n"
                  "    out['foreign_abi'] = errno.errorcode.get(ctypes.get_errno())\n"
                  "    read_fd, write_fd = os.pipe()\n"
                  "    for name, call in (('bind', lambda: libc.bind(read_fd, None, 0)),\n"
                  "                        ('listen', lambda: libc.listen(read_fd, 1)),\n"
                  "                        ('connect', lambda: libc.connect(read_fd, None, 0)),\n"
                  "                        ('getsockname', lambda: libc.getsockname(read_fd, None, None)),\n"
                  "                        ('setsockopt', lambda: libc.setsockopt(read_fd, 1, 8, None, 0))):\n"
                  "        ctypes.set_errno(0)\n"
                  "        call()\n"
                  "        out[name] = errno.errorcode.get(ctypes.get_errno())\n"
                  "    os.close(read_fd); os.close(write_fd)\n"
                  "    out['interfaces'] = sorted(line.split(':')[0].strip() for line in\n"
                  "                              open('/proc/net/dev', encoding='ascii').read().splitlines()[2:]\n"
                  "                              if ':' in line)\n"
                  "    return out\n")
        sockets = {name: net["result"].get(name) for name in
                   ("inet", "inet6", "unix", "packet", "socketpair")}
        check("the worker has no sockets at all",
              net["ok"] and set(sockets.values()) == {"EPERM"}, sockets or net["error"])
        check("io_uring cannot be used to get a socket back",
              net["result"].get("io_uring") == "EPERM", net["result"])
        check("a socket call smuggled through another ABI's syscall number is denied",
              net["result"].get("foreign_abi") == "EPERM", net["result"])
        driven = {name: net["result"].get(name) for name in
                  ("bind", "listen", "connect", "getsockname", "setsockopt")}
        check("a socket call is denied even on a descriptor that is not a socket",
              set(driven.values()) == {"EPERM"}, driven or net["result"])
        if net["enforced"].get("namespace") == "network":
            check("the worker's own network namespace has no interface but lo",
                  net["result"].get("interfaces") == ["lo"], net["result"])
        else:
            print("SKIP the worker's own network namespace has no interface but lo "
                  "[this host gives no unprivileged user namespace; the seccomp "
                  "denial above is what the network declaration relies on]")

        # The second half of the filter: a worker may not read another process's
        # memory, steer one, or touch the host's privileged machinery. The
        # contrast is the proof. The same ``process_vm_readv`` in the same
        # process is allowed when the target is the worker itself and refused
        # when the target is the server, so what refuses is the filter and not
        # the kernel's ordinary permission check; and a process the worker was
        # started from can still do the ptrace the worker cannot.
        boundary = run("import ctypes, errno, os\n"
                       "libc = ctypes.CDLL(None, use_errno=True)\n"
                       "def call(p):\n"
                       "    out = {}\n"
                       "    def read_memory(pid):\n"
                       "        holder = ctypes.create_string_buffer(64)\n"
                       "        vector = (ctypes.c_void_p * 1)(ctypes.addressof(holder))\n"
                       "        length = (ctypes.c_size_t * 1)(64)\n"
                       "        ctypes.set_errno(0)\n"
                       "        got = libc.process_vm_readv(pid, ctypes.byref(vector), 1,\n"
                       "                                    ctypes.byref(vector), 1, 0)\n"
                       "        return 'allowed' if got == 64 else errno.errorcode.get(ctypes.get_errno())\n"
                       "    out['own memory'] = read_memory(os.getpid())\n"
                       "    out['the server memory'] = read_memory(os.getppid())\n"
                       "    for name, call in (\n"
                       "            ('ptrace a process', lambda: libc.ptrace(10, os.getppid(), 0, 0)),\n"
                       "            ('write another memory', lambda: libc.process_vm_writev(\n"
                       "                os.getppid(), ctypes.byref(ctypes.c_void_p()), 1,\n"
                       "                ctypes.byref(ctypes.c_void_p()), 1, 0)),\n"
                       "            ('a namespace of its own', lambda: libc.unshare(0x10000000)),\n"
                       "            ('join a namespace', lambda: libc.setns(-1, 0)),\n"
                       "            ('mount', lambda: libc.mount(b'none', b'/tmp', b'tmpfs', 0, None)),\n"
                       "            ('reboot', lambda: libc.reboot(0, 0, 0, None))):\n"
                       "        ctypes.set_errno(0)\n"
                       "        out[name] = 'allowed' if call() >= 0 else errno.errorcode.get(ctypes.get_errno())\n"
                       "    return out\n")
        reach = boundary["result"] or {}
        # Every one of them is refused, including reading the worker's own
        # memory that way: the call is denied, not the target. Reading its own
        # memory is unaffected, because an ordinary dereference is no syscall.
        check("a worker cannot read or write another process's memory",
              boundary["ok"] and reach.get("the server memory") == "EPERM"
              and reach.get("write another memory") == "EPERM"
              and reach.get("own memory") == "EPERM", reach or boundary["error"])
        check("a worker cannot steer another process or touch the host's machinery",
              set(reach.values()) == {"EPERM"}, reach)
        control = subprocess.run(
            [sys.executable, "-c",
             "import ctypes; print(ctypes.CDLL(None).ptrace(0, 0, 0, 0) >= 0)"],
            capture_output=True, text=True, check=True).stdout.strip()
        check("and it is the filter that refuses them, not the kernel",
              control == "True", f"the same ptrace outside a worker: {control}")

        # A filter wide enough to be safe is easy to write and easy to overdo:
        # a denied syscall the interpreter itself needs would look like a broken
        # extension. So the ordinary calls an extension makes are checked too.
        ordinary = run("import os, subprocess, threading, time\n"
                       "def call(p):\n"
                       "    subprocess.run(['/bin/true'], check=True)\n"
                       "    return {'uid': os.getuid(), 'euid': os.geteuid(),\n"
                       "            'pid': os.getpid(), 'cwd': os.getcwd(),\n"
                       "            'clock': time.time() > 1e9,\n"
                       "            'stat': os.stat('/').st_mode > 0,\n"
                       "            'listing': os.listdir('.') is not None,\n"
                       "            'thread': threading.current_thread().name,\n"
                       "            'child': subprocess.run(['/bin/echo', 'spawning still works'],\n"
                       "                                    capture_output=True, text=True).stdout.strip()}\n")
        body = ordinary["result"] or {}
        check("the filter denies sockets, not the calls an ordinary extension needs",
              ordinary["ok"] and body.get("uid", -1) >= 0 and body.get("euid", -1) >= 0
              and body.get("pid", 0) > 0 and body.get("clock") and body.get("stat")
              and body.get("thread") and body.get("child") == "spawning still works",
              body or ordinary["error"])

        tight = manifest("memory_bytes = 268435456", "memory_bytes = 134217728")
        inside = run("def call(p):\n"
                     "    keep = bytearray(64 * 1024 * 1024)\n"
                     "    try:\n"
                     "        bytearray(400 * 1024 * 1024)\n"
                     "    except MemoryError:\n"
                     "        return len(keep)\n"
                     "    return 'allocated past the declaration'\n", text=tight)
        check("an extension under its declaration runs and keeps its memory",
              inside["result"] == 64 * 1024 * 1024, f"{inside['result']} {inside['error']}")
        over = run("def call(p):\n    return len(bytearray(400 * 1024 * 1024))\n", text=tight)
        check("an extension past its memory declaration is stopped, not trusted",
              not over["ok"] and (over["error"] or {}).get("kind") == "memory",
              over["error"])
        tiny = manifest("memory_bytes = 268435456", "memory_bytes = 2097152")
        import_marker = scratch / "imported"
        starved = run(f"from pathlib import Path\nPath({str(import_marker)!r}).write_text('x')\n"
                      "def call(p):\n    return 'ran'\n", text=tiny)
        check("a declaration the interpreter cannot survive stops the run",
              not import_marker.exists(), f"{starved['error']}")

        started = time.monotonic()
        busy = run("def call(p):\n    total = 0\n    while True:\n        total += 1\n",
                   text=manifest("cpu_millis = 4000", "cpu_millis = 400"))
        took = time.monotonic() - started
        check("the cpu declaration stops a busy extension",
              (busy["error"] or {}).get("kind") == "cpu-limit" and took < 2.0,
              f"{busy['error']} after {took:.2f}s")
        check("and it is the cpu budget that stopped it, not the wall clock",
              busy["enforced"].get("cpu_accounting") == "parent-tree"
              and busy["cpu_millis"] is not None and busy["cpu_millis"] < 2000,
              f"{busy['cpu_millis']} {busy['enforced']}")

        # RLIMIT_CPU counts whole seconds, so a declaration under one second is
        # rounded up: whichever of the two guards fires first, the reason the
        # caller sees is the cpu budget and never a mystery crash.
        rounded = run("def call(p):\n    total = 0\n    while True:\n        total += 1\n",
                      text=manifest("cpu_millis = 4000", "cpu_millis = 1500"))
        check("a whole-second declaration reports the cpu budget however it was stopped",
              (rounded["error"] or {}).get("kind") == "cpu-limit", rounded["error"])
        for code, kind in ((-signal.SIGXCPU, "cpu-limit"), (-signal.SIGKILL, "crash")):
            stopped = extension_worker._outcome(
                {"stop": None, "exit_code": code, "cpu_millis": 1000.0, "processes": 1,
                 "elapsed_millis": 1000.0, "accounted": True, "leftover": []},
                {}, inspect_package(archive("def call(p):\n    return 1\n")),
                inspect_package(archive("def call(p):\n    return 1\n"))["resources"],
                [], "")
            check(f"a worker killed by {signal.Signals(-code).name} reads as {kind}",
                  stopped["error"]["kind"] == kind, stopped["error"])

        probe = scratch / "sleeping-child.pid"
        started = time.monotonic()
        slow = run("import os, time\n"
                   "def call(p):\n"
                   "    kid = os.fork()\n"
                   "    if kid == 0:\n"
                   "        time.sleep(120)\n"
                   "        os._exit(0)\n"
                   "    with open(p['probe'], 'w', encoding='ascii') as fh:\n"
                   "        fh.write(str(kid))\n"
                   "    time.sleep(120)\n",
                   payload={"probe": str(probe)},
                   text=manifest("seconds = 30", "seconds = 1"))
        check("the wall clock stops a sleeping extension",
              (slow["error"] or {}).get("kind") == "time-limit"
              and time.monotonic() - started < 8, f"{slow['error']}")
        child = int(probe.read_text(encoding="ascii")) if probe.exists() else 0
        check("the whole process tree is stopped, not only the worker",
              child > 0 and until_dead(child), f"child pid {child}")
        check("and the result reports nothing of that tree still running",
              slow["leftover"] == [], slow["leftover"])

        probe = scratch / "busy-child.pid"
        started = time.monotonic()
        tree = run("import os, time\n"
                   "def call(p):\n"
                   "    kid = os.fork()\n"
                   "    if kid == 0:\n"
                   "        total = 0\n"
                   "        while True:\n"
                   "            total += 1\n"
                   "    with open(p['probe'], 'w', encoding='ascii') as fh:\n"
                   "        fh.write(str(kid))\n"
                   "    time.sleep(120)\n",
                   payload={"probe": str(probe)},
                   text=manifest("cpu_millis = 4000", "cpu_millis = 500"))
        check("cpu burned by a child is inside the worker's budget too",
              (tree["error"] or {}).get("kind") == "cpu-limit"
              and time.monotonic() - started < 8, f"{tree['error']}")
        child = int(probe.read_text(encoding="ascii")) if probe.exists() else 0
        check("the busy child is killed with the worker",
              child > 0 and until_dead(child), f"child pid {child}")
        check("and a child that outlived its parent is reported, not hidden",
              tree["leftover"] == [], tree["leftover"])

        forks = run("import os, time\n"
                    "def call(p):\n"
                    "    kids = []\n"
                    "    for _ in range(40):\n"
                    "        try:\n"
                    "            kid = os.fork()\n"
                    "        except OSError as exc:\n"
                    "            return {'children': len(kids), 'errno': exc.errno}\n"
                    "        if kid == 0:\n"
                    "            time.sleep(3)\n"
                    "            os._exit(0)\n"
                    "        kids.append(kid)\n"
                    "    return {'children': len(kids), 'errno': None}\n")
        reached = (forks["result"] or {}).get("children", forks["processes"])
        check("the process declaration bounds the worker's whole tree",
              (forks["error"] or {}).get("kind") == "process-limit"
              or (forks["ok"] and reached + 1 <= 4
                  and (forks["result"] or {}).get("errno") == 11),
              f"declared 4 processes, result {forks['result']} error {forks['error']}")
        check("the worker is told how each limit was enforced",
              forks["enforced"].get("network") == "seccomp"
              and forks["enforced"].get("processes") == 4
              and forks["enforced"].get("wall_clock") == "parent"
              and forks["enforced"].get("memory_bytes") == 268435456, forks["enforced"])

        imported = run("import socket\n"
                       f"from pathlib import Path\n"
                       f"Path({str(scratch / 'import-time')!r}).write_text('ran')\n"
                       "try:\n"
                       "    socket.socket()\n"
                       "    OUTCOME = 'a socket at import time'\n"
                       "except OSError as exc:\n"
                       "    OUTCOME = 'EPERM'\n"
                       "def call(p):\n"
                       "    return OUTCOME\n")
        check("import-time code runs inside the limits",
              imported["result"] == "EPERM" and (scratch / "import-time").exists(),
              f"{imported['result']} {imported['error']}")

        tree = extension_worker._Tree(os.getpid())
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3)"])
        try:
            snapshot = tree.sample()
            check("the parent sees the processes below a worker",
                  child.pid in tree.pids(), tree.pids())
            check("the parent's cpu accounting reads the clock, not a guess",
                  snapshot["cpu_millis"] is not None and snapshot["cpu_millis"] >= 0
                  and snapshot["processes"] >= 2, snapshot)
        finally:
            child.kill()
            child.wait()
    finally:
        home_file.unlink(missing_ok=True)
        os.environ.pop("TROUBADOUR_SUITE_SECRET", None)


# -- 3. the worker protocol -----------------------------------------------------

def protocol(scratch: Path) -> None:
    source = ("import sys\n"
              "def call(p):\n"
              "    print('printed by the extension')\n"
              "    print('and to stderr', file=sys.stderr)\n"
              "    return [1, {'a': None}, p]\n")
    quiet = run(source, payload={"in": [1, 2]}, granted=["tool"], requires="tool")
    check("the payload reaches call() and the result comes back",
          quiet["ok"] and quiet["result"] == [1, {"a": None}, {"in": [1, 2]}],
          f"{quiet['result']} {quiet['error']}")
    check("everything the worker printed is returned",
          "printed by the extension" in quiet["log"]
          and "and to stderr" in quiet["log"], quiet["log"])
    check("the result carries the package identity and digest",
          quiet["id"] == "demo.echo" and quiet["version"] == "1.0.0"
          and quiet["sdk"] == 1 and quiet["scope"] == "chat"
          and quiet["digest"] == inspect_package(archive(source))["digest"], quiet)
    check("the result says what the package declared and what it was given",
          quiet["capabilities"] == ["tool"] and quiet["granted"] == ["tool"], quiet)
    check("a call that finishes normally leaves no process of its tree",
          quiet["leftover"] == [], quiet["leftover"])
    ungranted = run(source, text=NO_TOOL)
    check("a package with no capability still runs a call that needs none",
          ungranted["ok"] and ungranted["granted"] == []
          and ungranted["capabilities"] == [], ungranted)

    one = archive("def call(p):\n    return 1\n")
    digest = inspect_package(one)["digest"]
    check("the approved digest is accepted",
          extension_worker.run(one, expect_digest=digest)["ok"])
    reject("a package whose bytes differ from the approved digest is refused",
           lambda: extension_worker.run(one, expect_digest="f" * 64))
    mutated = one.replace(b"worker suite", b"worker suites", 1)
    check("a mutation of the staged bytes is detectable", mutated != one)
    reject("source edited after it was staged is refused",
           lambda: extension_worker.run(mutated, expect_digest=digest))
    reject("bytes that are not a package are refused",
           lambda: extension_worker.run(b"{}"))
    reject("the SDK itself refuses them",
           lambda: __import__("agentcore.extension_sdk", fromlist=["unpack"]).unpack(b"{}"),
           PackageError)

    died = run("import os\nos._exit(3)\n")
    check("a worker that dies without reporting is a crash, not a success",
          not died["ok"] and died["error"]["kind"] == "crash"
          and died["exit_code"] == 3, died["error"])
    no_entry = run("def not_the_entrypoint(p):\n    return 1\n")
    check("an entrypoint without call() is reported",
          (no_entry["error"] or {}).get("kind") == "entry"
          and "call()" in no_entry["error"]["message"], no_entry["error"])
    raised = run("def call(p):\n    raise ValueError('the extension failed')\n")
    check("an extension's own exception is a result, not a worker failure",
          not raised["ok"] and raised["error"]["kind"] == "extension-error"
          and "the extension failed" in raised["error"]["message"], raised["error"])
    check("the traceback reaches the log", "ValueError" in raised["log"], raised["log"])
    odd = run("import threading\n"
              "def call(p):\n"
              "    return threading.current_thread()\n")
    check("a result that is not JSON data is reported",
          (odd["error"] or {}).get("kind") == "result", odd["error"])
    waiting = run("def call(p):\n"
                  "    async def inner():\n"
                  "        return 1\n"
                  "    return inner()\n")
    check("an awaitable result is reported, not leaked",
          (waiting["error"] or {}).get("kind") == "result", waiting["error"])
    reject("a payload that is not JSON data is refused before the worker starts",
           lambda: extension_worker.run(one, payload={"object": object()}))
    reject("a payload holding a float that is not JSON is refused",
           lambda: extension_worker.run(one, payload={"n": float("nan")}))

    # Only this process's own run directories are checked: another suite running
    # the same worker at the same time has live directories in the same temp root.
    with ThreadPoolExecutor(3) as pool:
        dirs = list(pool.map(lambda _i: run("import os, time\n"
                                            "def call(p):\n"
                                            "    time.sleep(0.2)\n"
                                            "    return os.getcwd()\n")["result"], range(3)))
    check("two workers never share a run directory", len(set(dirs)) == 3, dirs)
    check("every worker's run directory is removed when it finishes",
          all(directory and not os.path.isdir(directory) for directory in dirs), dirs)


def main() -> int:
    host = extension_worker.status()
    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        permissions(scratch)
        if host["network"] and host["limits"]:
            boundaries(scratch)
            protocol(scratch)
        else:
            print("SKIP the live worker checks [this host cannot enforce the limits: "
                  + "; ".join(host["reasons"]) + "]")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"DETAIL {name}: {detail}")
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"{len(RESULTS) - len(failed)} of {len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
