"""Observable behaviour of the extension worker boundary, no test harness.

Run it from a checkout:  python3 behaviour_probe.py
It installs a stand-in Docker daemon that can be told to (a) refuse to delete a
container and (b) say whether it still holds one, then asks the real
Broker/DockerWorker what a caller sees.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
sys.path.insert(0, str(REPO))
os.environ["TROUBADOUR_DATA"] = tempfile.mkdtemp()

from agentcore.extension_sdk import inspect_package, package          # noqa: E402
from server.db import Store                                            # noqa: E402
from server.extension_broker import Broker                             # noqa: E402
from server.extension_worker import DockerWorker                       # noqa: E402

ROOT = Path(tempfile.mkdtemp(prefix="behaviour-"))
(ROOT / "bin").mkdir()
IMAGE = "sha256:" + "a" * 64
MANIFEST = """id = "demo.echo"
version = "1.0.0"
sdk = 1
entrypoint = "main.py"
scope = "account"
capabilities = ["tool"]

[resources]
cpu_millis = 500
memory_bytes = 134217728
processes = 4
seconds = 5
network = false
"""
FILES = {"extension.toml": MANIFEST, "main.py": 'def main(value): return "echo"',
         "README.md": "probe"}
DATA = package(FILES)
META = inspect_package(DATA)

DAEMON = '''#!/usr/bin/env python3
import json, os, sys
state = os.environ["FAKE_DOCKER_STATE"]; argv = sys.argv[1:]
def log(*a):
    with open(os.path.join(state, "calls.log"), "a") as h: h.write(" ".join(map(str, a)) + "\\n")
log(*argv)
cmd = argv[0] if argv else ""
def held():
    f = os.path.join(state, "live")
    return open(f).read().split() if os.path.exists(f) else []
def save(items):
    open(os.path.join(state, "live"), "w").write(" ".join(items))
if cmd == "create":
    save(held() + ["cid1"])
    extra = json.loads(os.environ.get("FAKE_RECORD", "{}"))
    doc = {"Id": "cid1", "Image": os.environ["FAKE_IMAGE"], "Mounts": [],
           "Config": {"WorkingDir": "/", "User": "65534:65534",
                      "Cmd": ["--signal=KILL", "5", "/usr/bin/python3", "-I", "-B", "-"],
                      "Entrypoint": ["/usr/bin/timeout"]},
           "HostConfig": {"ReadonlyRootfs": True, "NetworkMode": "none", "CapDrop": ["ALL"],
                          "SecurityOpt": ["no-new-privileges"], "Privileged": False,
                          "PidMode": "", "IpcMode": "private", "UTSMode": "", "UsernsMode": "",
                          "CgroupnsMode": "private", "RestartPolicy": {"Name": "no",
                          "MaximumRetryCount": 0}, "AutoRemove": False, "Memory": 134217728,
                          "MemorySwap": 134217728, "PidsLimit": 4, "NanoCpus": 500000000,
                          "CpuQuota": 0, "CpuPeriod": 0, "OomKillDisable": False,
                          "LogConfig": {"Type": "none"}}}
    doc["HostConfig"].update(extra)
    json.dump(doc, open(os.path.join(state, "cid1.json"), "w"))
    print("cid1")
elif cmd == "inspect":
    json.dump([json.load(open(os.path.join(state, argv[1] + ".json")))], sys.stdout)
elif cmd == "start":
    sys.stdin.buffer.read(); print(json.dumps("echo")); sys.exit(0)
elif cmd == "rm":
    if os.environ.get("FAKE_RM") == "0":
        save([c for c in held() if c != argv[-1]])
    elif os.environ.get("FAKE_LOSES") == "1":
        save([c for c in held() if c != argv[-1]])
    sys.exit(int(os.environ.get("FAKE_RM", "0")))
elif cmd == "ps":
    if os.environ.get("FAKE_PS") == "1":
        sys.stderr.write("Cannot connect to the Docker daemon\\n"); sys.exit(1)
    want = [a[3:] for a in argv if a.startswith("id=")]
    for c in held():
        if not want or any(c.startswith(w) for w in want):
            print(c)
sys.exit(0)
'''
(ROOT / "bin" / "docker").write_text(DAEMON)
(ROOT / "bin" / "docker").chmod(0o755)
os.environ["PATH"] = f"{ROOT / 'bin'}:{os.environ['PATH']}"
os.environ["FAKE_DOCKER_STATE"] = str(ROOT)
os.environ["FAKE_IMAGE"] = IMAGE

store = Store(str(ROOT / "state.db"))
uid = store.create_user("probe@example.test", "fixture")
store.extension_import(uid, DATA)
store.extension_grant(uid, META["digest"], True, 0)

def scenario(label, rm="0", loses="0", ps="0", record=None):
    """One dispatch, then the account's own pause-and-resume, on a fresh runtime."""
    (ROOT / "calls.log").write_text("")
    if (ROOT / "live").exists():
        (ROOT / "live").unlink()
    os.environ["FAKE_RM"], os.environ["FAKE_LOSES"], os.environ["FAKE_PS"] = rm, loses, ps
    os.environ["FAKE_RECORD"] = json.dumps(record or {})
    broker = Broker(store, lambda: DockerWorker(IMAGE, 4096))
    if broker.status(uid)["safe"]:
        broker.set_safe(uid, False)
    lease = broker.lease(uid, META["digest"])
    ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    started = "start" in (ROOT / "calls.log").read_text()
    status = broker.status(uid)
    try:
        paused = "ok" if broker.set_safe(uid, True)["safe"] else "did not pause"
    except Exception as exc:                                    # noqa: BLE001
        paused = f"refused: {exc}"
    try:
        resumed = "ok" if not broker.set_safe(uid, False)["safe"] else "still safe"
    except Exception as exc:                                    # noqa: BLE001
        resumed = f"refused: {exc}"
    verbs = [line.split()[0] for line in (ROOT / "calls.log").read_text().splitlines() if line]
    print(f"--- {label}")
    print(f"    tool call        : {'ok' if ok else 'FAILED'} -> {output[:72]}")
    print(f"    package ran      : {'yes' if started else 'no'}   daemon calls: {verbs}")
    print(f"    active afterwards: {status['active']}")
    print(f"    pause / resume   : {paused} / {resumed}")


print(f"checkout: {REPO}")
print(f"worker module: {sys.modules['server.extension_worker'].__file__}")
scenario("the daemon will not delete a container it still holds", rm="1")
scenario("the delete failed but the daemon no longer holds the container", rm="1", loses="1")
scenario("the delete failed and the daemon cannot say what it holds", rm="1", ps="1")
scenario("the record carries a block IO read throttle on /dev/sda", record={"BlkioDeviceReadBps": [{"Path": "/dev/sda", "Rate": 16384}]})
scenario("the record carries real-time CPU scheduling", record={"CpuRealtimeRuntime": 2000000, "CpuRealtimePeriod": 1000000})
scenario("the record carries a host config bind mount", record={"Mounts": [{"Type": "bind", "Source": "/etc", "Target": "/etc"}]})
scenario("the record carries ulimits the worker never set", record={"Ulimits": [{"Name": "nofile", "Soft": 1048576, "Hard": 1048576}]})
scenario("the record carries every control empty, as a stock daemon does", record={"Ulimits": None, "Mounts": [], "CpuShares": 0, "MemoryReservation": 0, "PortBindings": {}, "Sysctls": None, "Init": False, "BlkioWeight": 0})
