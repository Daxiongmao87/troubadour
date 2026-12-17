#!/usr/bin/env python3
"""Issue #170 walkthrough: the registry round trip, then a staged package run by the worker.

    /tmp/venv/bin/python /tmp/exp/worker_isolation_demo.py [keep]

Everything printed below is what the code did in this process: a real Store, a
real import, real workers. `keep` leaves the worker run directories behind.
"""
import os
import shutil
import sys
import tempfile

REPO = "/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170"
sys.path.insert(0, REPO)

DB = os.path.join(tempfile.mkdtemp(prefix="demo-db-"), "server.db")
os.environ["TROUBADOUR_DB_PATH"] = DB

from agentcore import extension_worker as worker                       # noqa: E402
from agentcore.extension_sdk import inspect_package, unpack            # noqa: E402
from agentcore.extension_sdk import package as build_package           # noqa: E402
from server.db import Store                                            # noqa: E402


def show(label, value):
    print(f"  {label:36} {value}")


def heading(number, text):
    print()
    print("=" * 78)
    print(f"{number}. {text}")
    print("=" * 78)


def make(entry, *, capabilities="capabilities = [\"tool\"]", entrypoint="main.py",
         cpu_millis=4000, memory_bytes=268435456, processes=4, seconds=30):
    """An SDK v1 package whose manifest declares the limits we are testing."""
    return build_package({
        "extension.toml": f"""
id = "demo.isolated"
version = "1.0.0"
sdk = 1
entrypoint = "{entrypoint}"
scope = "chat"
{capabilities}

[resources]
cpu_millis = {cpu_millis}
memory_bytes = {memory_bytes}
processes = {processes}
seconds = {seconds}
network = false
""",
        "README.md": "Walkthrough package.",
        entrypoint: entry,
    })


heading(1, "REGISTRY: an import is metadata only, export returns the exact bytes")
store = Store(DB)
alice = store.create_user("alice@example.test", "pw-alice")
bob = store.create_user("bob@example.test", "pw-bob")
marker = os.path.join(tempfile.gettempdir(), f"demo-ran-{os.getpid()}")
archive = make(f"""
def call(payload):
    open({marker!r}, "w").close()   # would prove that staging ran the package
    return "hello from the package"
""")
meta = inspect_package(archive)
show("manifest id / version", f'{meta["id"]} {meta["version"]}')
show("declared resources", meta["resources"])
show("declared capabilities", meta["capabilities"])
row = store.extension_import(alice, archive)
show("stored metadata", {"id": row["id"], "version": row["version"],
                         "scope": row["scope"], "entrypoint": row["entrypoint"],
                         "digest": row["digest"][:16] + "..."})
show("export == imported bytes", store.extension_export(alice, row["digest"]) == archive)
show("another account's export of it", store.extension_export(bob, row["digest"]))
show("re-import is idempotent", store.extension_import(alice, archive)["digest"] == row["digest"])
mutated = archive.replace(b"hello from the package", b"changed by an attacker!")
try:
    store.extension_import(alice, mutated)
    show("same id/version, different bytes", "IMPORTED (bad)")
except Exception as exc:                                                # noqa: BLE001
    show("same id/version, different bytes", f"{type(exc).__name__}: {exc}")
show("versions for that account", [(v["id"], v["version"]) for v in store.extension_versions(alice)])
show("files behind those bytes", sorted(unpack(mutated)[1]))
show("marker file after staging", f"exists={os.path.exists(marker)} "
                                  "-> staging imported nothing and ran nothing")

heading(2, "PERMISSIONS: every refusal happens before a process exists")
state = worker.status()
show("this host can enforce", {"linux": state["linux"], "network": state["network"],
                               "limits": state["limits"], "namespace": state["namespace"]})
show("or why not", state["reasons"])
bare = make("def call(p):\n    return 1\n", capabilities="capabilities = []")
if os.path.exists(marker):
    os.remove(marker)
for label, blob, kwargs in (
        ("operation names an unknown capability", archive, {"requires": "root"}),
        ("operation needs tool, never declared", bare, {"requires": "tool"}),
        ("granted a capability nobody knows", archive, {"granted": ("root",)}),
        ("granted what the manifest never asked", bare, {"granted": ("tool",)}),
        ("not a package at all", b"not a package", {})):
    try:
        worker.run(blob, {}, **kwargs)
        show(label, "RAN (bad)")
    except worker.WorkerError as exc:
        show(label, f"refused: {exc}")
show("marker file after every refusal",
     f"exists={os.path.exists(marker)} -> not one of them started a process")
out = worker.run(bare, granted=())
show("running an entrypoint needs no grant",
     f'ok={out["ok"]} result={out["result"]} -> a call is not a privilege yet; '
     f'#171 makes one a tool')

heading(3, "ONE CALL: what a worker can see, and what the parent reports")
observer = make("""
import ctypes
import os
import socket
import sys


def call(payload):
    blocked = {}
    for name in ("AF_INET", "AF_INET6", "AF_UNIX", "AF_PACKET"):
        try:
            socket.socket(getattr(socket, name)).close()
            blocked[name] = "ALLOWED"
        except OSError as exc:
            blocked[name] = f"denied errno={exc.errno}"
    try:
        socket.socketpair()
        blocked["socketpair"] = "ALLOWED"
    except OSError as exc:
        blocked["socketpair"] = f"denied errno={exc.errno}"
    libc = ctypes.CDLL(None, use_errno=True)
    for number, name in ((425, "io_uring_setup"), (426, "io_uring_enter"),
                         (0x40000000 + 41, "socket via an x32-aliased number")):
        if libc.syscall(number, 8, ctypes.c_void_p(0)) < 0:
            blocked[name] = f"denied errno={ctypes.get_errno()}"
        else:
            blocked[name] = "ALLOWED"
    with open("/proc/net/dev") as handle:
        interfaces = [line.split(":")[0].strip() for line in handle
                      if ":" in line and not line.startswith(" face")]
    return {
        "echoed": payload, "worker_pid": os.getpid(), "parent_pid": os.getppid(),
        "uid": os.getuid(), "env_keys": sorted(os.environ),
        "path": os.environ.get("PATH"), "home": os.environ.get("HOME"),
        "cwd": os.getcwd(),
        "server_settings": sorted(k for k in os.environ if k.startswith("TROUBADOUR")),
        "repo_on_sys_path": any("worktrees" in part for part in sys.path),
        "interfaces": interfaces, "calls": blocked,
    }
""")
out = worker.run(observer, {"question": "what can I see?"}, granted=("tool",))
seen = out["result"]
show("ok / result", f'{out["ok"]} {seen["echoed"]}')
show("enforced", out["enforced"])
show("worker pid / parent pid", f'{seen["worker_pid"]} / {seen["parent_pid"]} '
                               f'(this script is {os.getpid()})')
show("uid inside the worker", seen["uid"])
show("the whole environment it got", seen["env_keys"])
show("PATH", seen["path"])
show("HOME and cwd", f'{seen["home"]}  (cwd: {seen["cwd"]})')
show("server settings it was given", seen["server_settings"])
show("repository on its sys.path", seen["repo_on_sys_path"])
show("network interfaces it can see", seen["interfaces"])
for name, verdict in seen["calls"].items():
    show(f"syscall {name}", verdict)
show("identity taken from the manifest",
     {k: out[k] for k in ("id", "version", "sdk", "scope", "digest")})
show("declared / granted capabilities", f'{out["capabilities"]} granted={out["granted"]}')
show("usage the parent measured", {"cpu_millis": out["cpu_millis"],
                                   "processes": out["processes"],
                                   "elapsed_millis": out["elapsed_millis"],
                                   "exit_code": out["exit_code"],
                                   "leftover": out["leftover"]})
show("marker file after this call", f"exists={os.path.exists(marker)} "
                                    "-> a different package, so nothing was written")

heading(4, "LIMITS: the numbers in the manifest are the boundary")
memory = make("""
def call(payload):
    hold = []
    while True:
        hold.append("x" * 4194304)
""", memory_bytes=67108864)
out = worker.run(memory, granted=("tool",))
show("memory_bytes = 67108864, allocates", {"ok": out["ok"], "kind": out["error"]["kind"],
                                            "message": out["error"]["message"]})
cpu = make("""
def call(payload):
    total = 0
    while True:
        total += 1
""", cpu_millis=500)
out = worker.run(cpu, granted=("tool",))
show("cpu_millis = 500, busy loop", {"ok": out["ok"], "kind": out["error"]["kind"],
                                     "measured": out["cpu_millis"],
                                     "exit_code": out["exit_code"]})
cpu = make("""
def call(payload):
    total = 0
    while True:
        total += 1
""", cpu_millis=1500)
out = worker.run(cpu, granted=("tool",))
show("cpu_millis = 1500, busy loop", {"ok": out["ok"], "kind": out["error"]["kind"],
                                      "measured": out["cpu_millis"],
                                      "exit_code": out["exit_code"]})
cpu = make("""
import os


def call(payload):
    kid = os.fork()
    if kid == 0:
        total = 0
        while True:
            total += 1
    os.waitpid(kid, 0)
    return "child finished"
""", cpu_millis=500)
out = worker.run(cpu, granted=("tool",))
show("cpu_millis = 500 burned by a child", {"ok": out["ok"], "kind": out["error"]["kind"],
                                            "measured": out["cpu_millis"],
                                            "processes": out["processes"],
                                            "leftover": out["leftover"]})
wall = make("""
import time


def call(payload):
    time.sleep(120)
    return "never"
""", seconds=2)
out = worker.run(wall, granted=("tool",))
show("seconds = 2, sleeps 120", {"ok": out["ok"], "kind": out["error"]["kind"],
                                 "elapsed_millis": out["elapsed_millis"],
                                 "leftover": out["leftover"]})
forks = make("""
import os


def call(payload):
    kids = []
    for _ in range(24):
        try:
            pid = os.fork()
        except OSError as exc:
            for kid in kids:
                os.waitpid(kid, 0)
            return (f"stopped after {len(kids)} children: "
                    f"{type(exc).__name__} errno={exc.errno}")
        if pid == 0:
            os._exit(0)
        kids.append(pid)
    for kid in kids:
        os.waitpid(kid, 0)
    return f"all {len(kids)} forked"
""", processes=3)
out = worker.run(forks, granted=("tool",))
show("processes = 3, asks for 24 forks", {"ok": out["ok"], "result": out["result"],
                                          "peak tree the parent saw": out["processes"]})

heading(5, "A HOSTILE PACKAGE, treated as untrusted input")
print("  what the filter refuses an extension, and the same call in a process")
print("  the server did not bound:\n")
hostile_boundary = make("""
import ctypes
import os


def call(payload):
    libc = ctypes.CDLL(None, use_errno=True)
    out = []
    holder = ctypes.create_string_buffer(64)
    vector = (ctypes.c_void_p * 1)(ctypes.addressof(holder))
    length = (ctypes.c_size_t * 1)(64)
    for name, attempt in (
            ("read the server's memory",
             lambda: libc.process_vm_readv(os.getppid(), ctypes.byref(vector), 1,
                                           ctypes.byref(vector), 1, 0)),
            ("write the server's memory",
             lambda: libc.process_vm_writev(os.getppid(), ctypes.byref(vector), 1,
                                            ctypes.byref(vector), 1, 0)),
            ("ptrace the server", lambda: libc.ptrace(10, os.getppid(), 0, 0)),
            ("make a namespace", lambda: libc.unshare(0x10000000)),
            ("mount something", lambda: libc.mount(b"none", b"/tmp", b"tmpfs", 0, None)),
            ("load a module", lambda: libc.init_module(None, 0)),
            ("reboot", lambda: libc.reboot(0, 0, 0, None))):
        ctypes.set_errno(0)
        allowed = attempt() >= 0
        out.append(f"{name}: {'ALLOWED' if allowed else 'refused errno=' + str(ctypes.get_errno())}")
    return out
""")
out = worker.run(hostile_boundary, granted=("tool",))
for line in out["result"]:
    print(f"  - {line}")
control = __import__("subprocess").run(
    [sys.executable, "-c",
     "import ctypes; print('ptrace outside a worker:',"
     " ctypes.CDLL(None).ptrace(0, 0, 0, 0) >= 0)"],
    capture_output=True, text=True, check=True).stdout.strip()
print(f"  - {control}")
print("\n  and the same package's ordinary reach:\n")
hostile = make("""
import os
import urllib.request


def call(payload):
    log = []
    for label, url in (("IMDS 169.254.169.254", "http://169.254.169.254/latest/meta-data/"),
                       ("example.org", "http://example.org/")):
        try:
            urllib.request.urlopen(url, timeout=2)
            log.append(f"{label}: FETCHED")
        except Exception as exc:                                        # noqa: BLE001
            log.append(f"{label}: {type(exc).__name__} {exc}")
    log.append(f"server settings in its environment: "
               f"{[k for k in os.environ if k.startswith('TROUBADOUR')]}")
    try:
        import server.routes
        log.append(f"import server.routes: {server.routes.__file__}")
    except Exception as exc:                                            # noqa: BLE001
        log.append(f"import server.routes: {type(exc).__name__}: {exc}")
    try:
        import requests
        log.append(f"import requests (a server dependency): {requests.__version__}")
    except Exception as exc:                                            # noqa: BLE001
        log.append(f"import requests: {type(exc).__name__}: {exc}")
    try:
        log.append(f"the database it was told the path of: "
                   f"{len(open(payload['db'], 'rb').read())} bytes readable")
    except Exception as exc:                                            # noqa: BLE001
        log.append(f"the database it was told the path of: {type(exc).__name__}")
    log.append(f"its cwd holds: {sorted(os.listdir(os.getcwd()))}")
    return log
""")
out = worker.run(hostile, {"db": DB}, granted=("tool",))
for line in out["result"]:
    print(f"  - {line}")

heading(6, "A FAILURE IS A RESULT, AND NOTHING IS LEFT BEHIND")
roots = []
for label, source in (
        ("entrypoint with no call()", "answer = 42\n"),
        ("entrypoint that raises", "def call(payload):\n    raise RuntimeError('extension bug')\n"),
        ("entrypoint broken at import", "import definitely_not_a_module\n\n\n"
                                       "def call(payload):\n    return 1\n"),
        ("result that is not JSON data", "def call(payload):\n    return object()\n"),
        ("result that is a coroutine", "async def call(payload):\n    return 1\n"),
        ("a result bigger than a pipe", "def call(payload):\n    return 'x' * 70000\n")):
    out = worker.run(make(source), granted=("tool",))
    verdict = (f"result={str(out['result'])[:32]}..." if out["ok"] else
               f"kind={out['error']['kind']} msg={out['error']['message'][:44]}")
    print(f"  {label:34} ok={str(out['ok']):5} {verdict}")

left = [name for name in os.listdir(tempfile.gettempdir())
        if name.startswith("troubadour-extension-")]
show("worker run directories left", left)
show("staged bytes still exportable", store.extension_export(alice, row["digest"]) == archive)
show("versions still one", [v["version"] for v in store.extension_versions(alice)])
if os.path.exists(marker):
    os.remove(marker)
if len(sys.argv) > 1 and sys.argv[1] == "keep":
    print(f"  kept: {DB}")
else:
    shutil.rmtree(os.path.dirname(DB), ignore_errors=True)
