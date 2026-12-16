"""Drive the real dispatcher and worker against a stand-in Docker daemon.

Shows what a granted account tool sees on a healthy host, and what it sees when
the daemon records reach the worker never asked for, or will not delete the
container. Nothing here is a unit test: it prints the argv the worker hands the
daemon and the exact tool result the model receives.
"""
import ast
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path("/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170")
sys.path.insert(0, str(ROOT))

from agentcore.extension_sdk import inspect_package, package
from server.db import Store
from server.extension_broker import Broker
from server.extension_worker import DockerWorker

IMAGE = "sha256:" + "a" * 64
MANIFEST = """id = "demo.harvest"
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

# The same stand-in daemon the unit suite uses, taken from its source verbatim.
DAEMON = None
for node in ast.walk(ast.parse((ROOT / "tests" / "test_extension_worker.py").read_text())):
    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "FAKE_DAEMON":
        DAEMON = ast.literal_eval(node.value)
assert DAEMON, "the stand-in daemon was not found"

STATE = Path(tempfile.mkdtemp(prefix="demo-daemon-"))
(STATE / "bin").mkdir(exist_ok=True)
(STATE / "bin" / "docker").write_text("#!/usr/bin/env python3\n" + DAEMON)
(STATE / "bin" / "docker").chmod(0o755)
os.environ["PATH"] = str(STATE / "bin") + os.pathsep + os.environ["PATH"]
os.environ["FAKE_DOCKER_STATE"] = str(STATE)
os.environ["FAKE_PAYLOAD"] = str(STATE / "payload.bin")
(STATE / "payload.bin").write_bytes(json.dumps({"baskets": 12}).encode())


def calls():
    log = STATE / "calls.log"
    text = log.read_text() if log.exists() else ""
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def reset(tamper=None, rm_code=0):
    (STATE / "calls.log").write_text("")
    os.environ["FAKE_TAMPER"] = json.dumps(tamper or {})
    os.environ["FAKE_EXIT"] = "0"
    os.environ["FAKE_RM"] = str(rm_code)


data = package({"extension.toml": MANIFEST, "main.py": "def main(value): return value",
                "README.md": "Demo"})
meta = inspect_package(data)

with tempfile.TemporaryDirectory() as folder:
    store = Store(str(Path(folder) / "state.db"))
    uid = store.create_user("demo@example.test", "fixture")
    store.extension_import(uid, data)
    broker = Broker(store, lambda: DockerWorker(IMAGE, 4096))
    generation = broker.status(uid)["generation"]
    store.extension_grant(uid, meta["digest"], True, generation)
    lease = broker.lease(uid, meta["digest"])

    print("staged digest        ", meta["digest"][:16] + "...")
    print("tool offered to model", broker.schemas(uid, broker.available(uid))[0]["function"]["name"])

    reset()
    ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    create = next(call for call in calls() if call[:2] == ["docker", "create"])
    print("\n[healthy host] tool ok =", ok, "result =", output)
    print("daemon verbs        ", [c[1] for c in calls()])
    print("create argv         ", " ".join(create))

    print("\nA record the worker never asked for, or a control it did not get:")
    WEAK = {
        "the host process namespace": {"HostConfig.PidMode": "host"},
        "another container's IPC namespace": {"HostConfig.IpcMode": "container:sandbox"},
        "the host hostname namespace": {"HostConfig.UTSMode": "host"},
        "the host user namespace": {"HostConfig.UsernsMode": "host"},
        "the Docker socket as a device": {"HostConfig.Devices": [
            {"PathOnHost": "/var/run/docker.sock",
             "PathInContainer": "/var/run/docker.sock"}]},
        "a raw disk as a device": {"HostConfig.Devices": [
            {"PathOnHost": "/dev/sda", "PathInContainer": "/dev/sda"}]},
        "a writable path": {"HostConfig.Tmpfs": {"/tmp": "rw,size=1g"}},
        "the host docker group": {"HostConfig.GroupAdd": ["999"]},
        "another container's cgroup": {"HostConfig.Cgroup": "container:sandbox"},
        "a container that removes itself": {"HostConfig.AutoRemove": True},
        "a bridge network": {"HostConfig.NetworkMode": "bridge"},
    }
    for label, tamper in WEAK.items():
        reset(tamper)
        ok, output = broker.dispatch(uid, lease, {"value": "hello"})
        verbs = [c[1] for c in calls()]
        print("  {:<36} tool ok = {:<5} package ran = {:<5} -> {}".format(
            label, str(ok), str("start" in verbs), output))

    print("\nThe daemon will not delete the container:")
    reset(rm_code=1)
    ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    print("  tool ok =", ok, "->", output)
    print("  daemon verbs =", [c[1] for c in calls()])
    print("  grant still in place =", meta["digest"] in store.extension_grants(uid))
    print("  account safe mode =", broker.status(uid)["safe"])
