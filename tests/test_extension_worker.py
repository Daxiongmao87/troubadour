"""#170. The isolation boundary a worker draws, proved against a stand-in daemon.

The live probe (tests/_extension_docker.py) needs a real daemon and a trusted
image, and the normal runner answers Docker with a stub, so until now nothing
in the automated suite checked what the worker asks a daemon for, nor that it
confirms the answer before a package runs. This suite installs a daemon that
records every argument vector, reports the configuration its own `create`
arguments describe, and lets one recorded control be weakened at a time.

What the suite pins: the package crosses the container boundary over stdin and
nowhere else; the container is created read-only, without network, with every
capability dropped, with privilege escalation blocked, as an unprivileged user,
and with the CPU, memory, swap, process and duration values the package itself
declared; and that recorded configuration is read back before `docker start`. A
control that is missing or weaker than declared is a refusal, the container is
removed, and no package code runs.
"""
import json
import os
import re
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore.extension_sdk import inspect_package, package
from server.db import Store
from server.extension_broker import Broker
from server.extension_runtime import Suspended
from server.extension_worker import DockerWorker, WorkerError

IMAGE = "sha256:" + "a" * 64
CANARY = "package-source-canary-4f2b9c"
SECRET = "host-credential-8d51ae"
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
FAKE_DAEMON = '''#!/usr/bin/env python3
"""Stand-in Docker daemon. Records argv; reports what create was handed."""
import json
import os
import sys

STATE = os.environ["FAKE_DOCKER_STATE"]
argv = sys.argv[1:]
with open(os.path.join(STATE, "calls.log"), "a", encoding="utf-8") as handle:
    handle.write(json.dumps(["docker"] + argv) + "\\n")
rules = json.loads(os.environ.get("FAKE_TAMPER", "{}"))
CARRY = {"--pids-limit": ("pids", int), "--memory": ("memory", int),
         "--memory-swap": ("swap", int), "--cpus": ("cpus", float),
         "--workdir": ("workdir", str), "--entrypoint": ("entrypoint", str)}
# Reach the worker never asks for, recorded the way a daemon records it when a
# client or a wrapper did ask: a namespace mode, a device, a tmpfs, a group.
SHARE = {"--pid=": ("pid", str), "--uts=": ("uts", str), "--userns=": ("userns", str),
         "--ipc=": ("ipc", str), "--cgroup=": ("cgroup", str),
         "--device=": ("devices", list), "--tmpfs=": ("tmpfs", dict),
         "--group-add=": ("groups", list)}


def describe(args):
    """The container a daemon would build from the arguments it received."""
    values = {"readonly": False, "network": None, "capDrop": [], "securityOpt": [],
              "user": None, "log": None, "pids": 0, "memory": 0, "swap": 0,
              "cpus": None, "workdir": "", "entrypoint": None,
              "pid": "", "ipc": "", "uts": "", "userns": "", "cgroup": "",
              "cgroupns": "private", "restart": "no",
              "devices": [], "tmpfs": {}, "groups": []}
    image, cmd, i = "", [], 0
    while i < len(args):
        item = args[i]
        if item.startswith("sha256:"):
            image, cmd = item, args[i + 1:]   # everything after the image is its command
            break
        if item == "--read-only":
            values["readonly"] = True
        elif item.startswith("--network="):
            values["network"] = item.split("=", 1)[1]
        elif item.startswith("--cap-drop="):
            values["capDrop"].append(item.split("=", 1)[1])
        elif item.startswith("--security-opt="):
            values["securityOpt"].append(item.split("=", 1)[1])
        elif item.startswith("--user="):
            values["user"] = item.split("=", 1)[1]
        elif item.startswith("--log-driver="):
            values["log"] = item.split("=", 1)[1]
        elif item.startswith("--workdir="):
            values["workdir"] = item.split("=", 1)[1]
        elif item in CARRY:
            key, cast = CARRY[item]
            i += 1
            values[key] = cast(args[i])
        else:
            for prefix, (key, cast) in SHARE.items():
                if item.startswith(prefix):
                    tail = item[len(prefix):]
                    found = values[key]
                    if cast is list:
                        found.append(tail)
                    elif cast is dict:
                        found[tail] = ""
                    else:
                        values[key] = tail
        i += 1
    return image, cmd, values


def document(image, cmd, values):
    return {"Id": "fake", "Image": image, "Mounts": [],
            "Config": {"Image": image, "WorkingDir": values["workdir"],
                       "User": values["user"], "Cmd": cmd,
                       "Entrypoint": [values["entrypoint"]] if values["entrypoint"] else None},
            "HostConfig": {"ReadonlyRootfs": values["readonly"],
                           "NetworkMode": values["network"] or "default",
                           "PidMode": values["pid"], "IpcMode": values["ipc"] or "private",
                           "UTSMode": values["uts"], "UsernsMode": values["userns"],
                           "CgroupnsMode": values["cgroupns"],
                           "RestartPolicy": {"Name": values["restart"],
                                             "MaximumRetryCount": 0},
                           "Cgroup": values["cgroup"], "AutoRemove": False,
                           "Devices": values["devices"] or None,
                           "DeviceRequests": None, "DeviceCgroupRules": None,
                           "Tmpfs": values["tmpfs"] or None,
                           "GroupAdd": values["groups"] or None,
                           "Privileged": False, "CapDrop": values["capDrop"],
                           "CapAdd": None, "SecurityOpt": values["securityOpt"] or None,
                           "Memory": values["memory"],
                           "MemorySwap": values["swap"], "PidsLimit": values["pids"],
                           "NanoCpus": int(round(values["cpus"] * 1e9)) if values["cpus"] else 0,
                           "CpuQuota": 0, "CpuPeriod": 0, "OomKillDisable": False,
                           "LogConfig": {"Type": values["log"] or "json-file", "Config": None},
                           "Binds": None, "VolumesFrom": None}}


def weaken(doc, every):
    for path, value in every.items():
        parts, node = path.split("."), doc
        for key in parts[:-1]:
            node = node.setdefault(key, {})
        if value == "@drop":
            node.pop(parts[-1], None)
        else:
            node[parts[-1]] = value
    return doc


command = argv[0] if argv else ""
if command == "create":
    if os.environ.get("FAKE_CREATE_EMPTY") == "1":
        sys.exit(0)
    image, cmd, values = describe(argv[1:])
    with open(os.path.join(STATE, "count"), "a+", encoding="utf-8") as handle:
        handle.seek(0)
        number = len(handle.read()) + 1
        handle.seek(0)
        handle.write("x")
    cid = "fakecontainer" + str(number)
    with open(os.path.join(STATE, "live.txt"), "a", encoding="utf-8") as handle:
        handle.write(cid + "\\n")
    suffix = ".raw" if "__raw__" in rules else ".json"
    with open(os.path.join(STATE, cid + suffix), "w", encoding="utf-8") as handle:
        if suffix == ".raw":
            handle.write(rules["__raw__"])
        else:
            json.dump(weaken(document(image, cmd, values), rules), handle)
    print(cid)
elif command == "inspect":
    base = os.path.join(STATE, argv[1])
    if os.path.exists(base + ".raw"):
        sys.stdout.write(open(base + ".raw", encoding="utf-8").read())
    elif os.path.exists(base + ".json"):
        json.dump([json.load(open(base + ".json", encoding="utf-8"))], sys.stdout)
    else:
        sys.exit(1)
elif command == "rm":
    code = int(os.environ.get("FAKE_RM", "0"))
    live = os.path.join(STATE, "live.txt")
    held = [line.strip() for line in open(live, encoding="utf-8")] if os.path.exists(live) else []
    target = argv[-1] if argv else ""
    if code == 0 or os.environ.get("FAKE_RM_LOSES") == "1":
        # The daemon no longer holds the container: deleted as asked, or deleted
        # by someone else while the delete was in flight.
        held = [line for line in held if line != target]
    with open(live, "w", encoding="utf-8") as handle:
        handle.write("".join(line + "\\n" for line in held))
    sys.exit(code)
elif command == "ps":
    if os.environ.get("FAKE_PS") == "1":
        sys.stderr.write("Cannot connect to the Docker daemon\\n")
        sys.exit(1)
    wanted = [item[3:] for item in argv if item.startswith("id=")]   # --filter id=<cid>
    live = os.path.join(STATE, "live.txt")
    for line in open(live, encoding="utf-8").read().split() if os.path.exists(live) else []:
        if not wanted or any(line.startswith(one) for one in wanted):
            print(line)
elif command == "start":
    with open(os.path.join(STATE, "stdin.txt"), "wb") as handle:
        handle.write(sys.stdin.buffer.read())
    with open(os.environ["FAKE_PAYLOAD"], "rb") as handle:
        sys.stdout.buffer.write(handle.read())
    sys.stdout.flush()
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
sys.exit(0)
'''

ROOT = Path(tempfile.mkdtemp(prefix="worker-daemon-"))
(ROOT / "bin").mkdir()
(ROOT / "bin" / "docker").write_text(FAKE_DAEMON)
(ROOT / "bin" / "docker").chmod(0o755)
os.environ["PATH"] = f"{ROOT / 'bin'}:{os.environ['PATH']}"
os.environ["FAKE_DOCKER_STATE"] = str(ROOT)
os.environ["FAKE_PAYLOAD"] = str(ROOT / "payload.bin")


def check(label, ok=True, detail=""):
    assert ok, f"{label} {detail}"
    print("PASS", label)


def rejects(kind, operation, label):
    try:
        operation()
    except kind as exc:
        return exc
    raise AssertionError(f"{label}: expected {kind.__name__}")


def manifest(**changes):
    """The example manifest with the named resource declarations replaced."""
    text = MANIFEST
    for key, value in changes.items():
        text = re.sub(rf"^{key} = .*$", f"{key} = {value}", text, count=1, flags=re.M)
    return text


def staged(source=f"def main(value): return {CANARY!r}", **resources):
    """Return the bytes and metadata of one valid account tool."""
    files = {"extension.toml": manifest(**resources), "main.py": source,
             "README.md": "Worker boundary suite"}
    data = package(files)
    return data, inspect_package(data)


@contextmanager
def daemon(tamper=None, payload=b"null", exit_code=0, rm_code=0, create_empty=False,
           rm_loses=False, ps_fails=False):
    """A fresh call log, an optionally weakened daemon record, and container output.

    ``rm_code`` is what ``docker rm`` answers, ``rm_loses`` says the daemon no
    longer holds the container whatever it answers, and ``ps_fails`` that the
    daemon cannot answer the question of what it holds at all. What the daemon
    holds survives a fresh call log, as it does on a real host: a container the
    daemon would not delete is still there for the next retry.
    """
    (ROOT / "calls.log").write_text("")
    (ROOT / "payload.bin").write_bytes(payload)
    os.environ["FAKE_TAMPER"] = json.dumps(tamper or {})
    os.environ["FAKE_EXIT"] = str(exit_code)
    os.environ["FAKE_RM"] = str(rm_code)
    os.environ["FAKE_CREATE_EMPTY"] = "1" if create_empty else "0"
    os.environ["FAKE_RM_LOSES"] = "1" if rm_loses else "0"
    os.environ["FAKE_PS"] = "1" if ps_fails else "0"
    yield


def calls():
    text = (ROOT / "calls.log").read_text() if (ROOT / "calls.log").exists() else ""
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def verbs():
    return [call[1] for call in calls() if call[0] == "docker" and len(call) > 1]


def created():
    return next(call for call in calls() if call[:2] == ["docker", "create"])


def argument(flag):
    """The value the worker passed for a two-argument docker create flag."""
    create = created()
    return create[create.index(flag) + 1] if flag in create else None


def run(data, meta, worker=None, value="hello", output_bytes=4096, caps=None):
    worker = worker or DockerWorker(IMAGE, output_bytes, caps)
    return worker, worker.run(json.loads(data), meta, value)


# --- what the worker will accept as its own configuration ---------------------------
for reference in ("", "ubuntu:24.04", "python:3", "sha256:" + "a" * 63, "sha256:" + "A" * 64):
    rejects(ValueError, lambda reference=reference: DockerWorker(reference, 1024),
            f"image {reference!r}")
check("only a verified local image ID is accepted, never a re-pointable tag")
for allowance in (0, -1, 1.5, "1024", None):
    rejects(ValueError, lambda allowance=allowance: DockerWorker(IMAGE, allowance),
            f"allowance {allowance!r}")
check("the output allowance must be a positive whole number")
CAPS = {"cpu_millis": 1000, "memory_bytes": 268435456, "processes": 8, "seconds": 10}
for caps in ({}, {"cpu_millis": 1000}, dict(CAPS, cpu_millis=0), dict(CAPS, seconds=-1),
             dict(CAPS, processes=True), dict(CAPS, memory_bytes="1024"),
             dict(CAPS, network=False), []):
    rejects(ValueError, lambda caps=caps: DockerWorker(IMAGE, 1024, caps), f"maxima {caps!r}")
check("all four operator maxima are required and positive")

# --- permission is settled before the daemon is asked -------------------------------
data, meta = staged()
with daemon():
    rejects(WorkerError,
            lambda: run(data, meta, caps=dict(CAPS, cpu_millis=499)),
            "declaration above the operator maximum")
    check("a package above an operator maximum never reaches the daemon", verbs() == [])
with daemon():
    check("a package exactly at the operator maxima is allowed",
          run(data, meta, caps=CAPS)[1] is None and verbs()[:1] == ["create"])

# --- the boundary the worker asks the daemon to draw --------------------------------
with daemon():
    run(data, meta)
    create, joined = created(), " ".join(created())
    for flag in ("--pull=never", "--read-only", "--network=none", "--cap-drop=ALL",
                 "--security-opt=no-new-privileges", "--user=65534:65534",
                 "--log-driver=none", "--workdir=/"):
        check(f"the container is created with {flag}", flag in create, joined)
    check("the interpreter reads stdin in isolated mode and writes no bytecode",
          create[-4:] == ["/usr/bin/python3", "-I", "-B", "-"], joined)
    for unwanted in ("--mount", "-v", "--volume", "--privileged", "--env", "-e",
                     "--env-file", "--network=host", "--network=bridge", "--cap-add",
                     "--pid=host", "--ipc=host", "--uts=host", "--device", "--tmpfs",
                     "--gpus", "--device-cgroup-rule", "--cgroupns", "--restart",
                     "--security-opt=unconfined", "--label", "--dns"):
        check(f"the container is not created with {unwanted}", unwanted not in create, joined)
    check("no host path is handed to the container",
          sorted(part for part in create if part.startswith("/") or part.startswith("--workdir="))
          == sorted(["/usr/bin/timeout", "/usr/bin/python3", "--workdir=/"]), joined)
    check("the CPU share the package declared is the container quota",
          argument("--cpus") == "0.500", argument("--cpus"))
    check("memory and swap are both capped at the declared bytes",
          argument("--memory") == "134217728" and argument("--memory-swap") == "134217728")
    check("the process count is the declared one", argument("--pids-limit") == "4")
    check("the container is killed at the declared duration",
          create[create.index("--signal=KILL") + 1] == "5", " ".join(create))

other, other_meta = staged(cpu_millis=1500, memory_bytes=268435456, processes=8, seconds=9)
with daemon():
    run(other, other_meta)
    check("each package draws its own lines rather than inheriting another's",
          [argument("--cpus"), argument("--memory"), argument("--pids-limit")]
          == ["1.500", "268435456", "8"] and created()[created().index("--signal=KILL") + 1] == "9")

# --- what crosses the container boundary --------------------------------------------
with daemon():
    run(data, meta)
    stdin = (ROOT / "stdin.txt").read_text()
    check("the package source crosses the boundary over stdin and nowhere else",
          CANARY in stdin and not any(CANARY in part for call in calls() for part in call))
    check("the call value reaches the entrypoint as a JSON argument",
          "main(json.loads(" in stdin and "hello" in stdin)
    check("the rest of the package stays behind: only the entrypoint is handed over",
          not any(text in stdin for text in ("demo.echo", "Worker boundary suite", "cpu_millis")))
    check("the value is not passed as a command-line argument",
          not any("hello" in part for call in calls() for part in call), verbs())
os.environ["TROUBADOUR_FAKE_CREDENTIAL"] = SECRET
with daemon():
    run(data, meta)
    check("host credentials stay out of the container",
          not any(SECRET in part for call in calls() for part in call)
          and not any(item in ("--env", "-e", "--env-file")
                      for call in calls() for item in call))
del os.environ["TROUBADOUR_FAKE_CREDENTIAL"]
with daemon():
    run(data, meta)
    check("the recorded configuration is confirmed after create and before start",
          verbs() == ["create", "inspect", "start", "rm"], verbs())

# --- a daemon record weaker than the request is a refusal ----------------------------
WEAKER = {
    "a bind mount": ({"Mounts": [{"Type": "bind", "Source": "/", "Destination": "/host"}]},
                     "host files"),
    "a volume taken from another container": ({"HostConfig.VolumesFrom": ["other"]}, "host files"),
    "a bind recorded on the host config": ({"HostConfig.Binds": ["/:/host"]}, "host files"),
    "a writable root filesystem": ({"HostConfig.ReadonlyRootfs": False}, "writable"),
    "a bridge network": ({"HostConfig.NetworkMode": "bridge"}, "network mode is bridge"),
    "the daemon default network": ({"HostConfig.NetworkMode": "@drop"}, "network mode"),
    "a privileged container": ({"HostConfig.Privileged": True}, "extra privileges"),
    "one added capability": ({"HostConfig.CapAdd": ["SYS_ADMIN"]}, "extra privileges"),
    "capabilities left in place": ({"HostConfig.CapDrop": "@drop"}, "capabilities"),
    "no privilege-escalation block": ({"HostConfig.SecurityOpt": "@drop"}, "escalation"),
    "the privileged user": ({"Config.User": "0:0"}, "65534:65534"),
    "worker output recorded on the host": ({"HostConfig.LogConfig": {"Type": "json-file"}}, "host"),
    "a string boolean rootfs": ({"HostConfig.ReadonlyRootfs": "false"}, "writable"),
    "privilege escalation disabled explicitly": (
        {"HostConfig.SecurityOpt": ["no-new-privileges:false"]}, "escalation"),
    "a malformed privilege option": (
        {"HostConfig.SecurityOpt": ["no-new-privileges:garbage"]}, "escalation"),
    "malformed host config": ({"HostConfig": "not-a-dict"}, "malformed"),
    "malformed config": ({"Config": "not-a-dict"}, "malformed"),
    "malformed log config": ({"HostConfig.LogConfig": "json-file"}, "host"),
    "malformed cap drop": ({"HostConfig.CapDrop": 7}, "capabilities"),
    "malformed security options": ({"HostConfig.SecurityOpt": 7}, "escalation"),
    "a boolean memory limit": ({"HostConfig.Memory": True}, "Memory limit"),
    "a string memory limit": ({"HostConfig.Memory": "134217728"}, "Memory limit"),
    "a boolean swap limit": ({"HostConfig.MemorySwap": True}, "MemorySwap limit"),
    "a boolean process limit": ({"HostConfig.PidsLimit": True}, "process limit"),
    "a string process limit": ({"HostConfig.PidsLimit": "4"}, "process limit"),
    "a disabled oom flag stored as a string": (
        {"HostConfig.OomKillDisable": "false"}, "cannot stop"),
    "a malformed duration wrapper": (
        {"Config.Entrypoint": "/usr/bin/timeout"}, "duration limit"),
    "a malformed duration command": ({"Config.Cmd": "not-a-list"}, "duration limit"),
    "another working directory": ({"Config.WorkingDir": "/tmp"}, "working directory"),
    "no memory limit": ({"HostConfig.Memory": 0}, "Memory limit"),
    "a memory limit smaller than declared": ({"HostConfig.Memory": 67108864}, "Memory limit"),
    "unlimited swap": ({"HostConfig.MemorySwap": -1}, "MemorySwap limit"),
    "a memory limit that cannot kill": ({"HostConfig.OomKillDisable": True}, "cannot stop"),
    "no process limit": ({"HostConfig.PidsLimit": 0}, "process limit"),
    "a process limit larger than declared": ({"HostConfig.PidsLimit": 64}, "process limit"),
    "no CPU quota": ({"HostConfig.NanoCpus": 0}, "CPU limit"),
    "CPU weight instead of a quota": ({"HostConfig.NanoCpus": 0, "HostConfig.CpuShares": 512},
                                      "CPU limit"),
    "a CPU quota larger than declared": ({"HostConfig.NanoCpus": 1500000000}, "CPU limit"),
    "no duration limit": ({"Config.Entrypoint": "@drop"}, "duration limit"),
    "a duration limit longer than declared": (
        {"Config.Cmd": ["--signal=KILL", "600", "/usr/bin/python3", "-I", "-B", "-"]},
        "duration limit"),
    "an interpreter that writes bytecode": (
        {"Config.Cmd": ["--signal=KILL", "5", "/usr/bin/python3", "-B", "-"]}, "no bytecode"),
    "the host process namespace": ({"HostConfig.PidMode": "host"}, "process namespace"),
    "another container's process namespace": (
        {"HostConfig.PidMode": "container:other"}, "process namespace"),
    "no process namespace recorded": ({"HostConfig.PidMode": "@drop"}, "process namespace"),
    "a malformed process namespace": ({"HostConfig.PidMode": 7}, "process namespace"),
    "the host IPC namespace": ({"HostConfig.IpcMode": "host"}, "IPC namespace"),
    "another container's IPC namespace": (
        {"HostConfig.IpcMode": "container:other"}, "IPC namespace"),
    "a shareable IPC namespace": ({"HostConfig.IpcMode": "shareable"}, "IPC namespace"),
    "an absent IPC namespace": ({"HostConfig.IpcMode": "none"}, "IPC namespace"),
    "an IPC namespace recorded as a number": ({"HostConfig.IpcMode": 7}, "IPC namespace"),
    "the host hostname namespace": ({"HostConfig.UTSMode": "host"}, "hostname namespace"),
    "no hostname namespace recorded": ({"HostConfig.UTSMode": "@drop"}, "hostname namespace"),
    "the host user namespace": ({"HostConfig.UsernsMode": "host"}, "user namespace"),
    "a user namespace that already exists": (
        {"HostConfig.UsernsMode": "ns:/proc/1/ns/user"}, "user namespace"),
    "the host cgroup namespace": ({"HostConfig.CgroupnsMode": "host"}, "cgroup namespace"),
    "no cgroup namespace recorded": ({"HostConfig.CgroupnsMode": "@drop"}, "cgroup namespace"),
    "a malformed cgroup namespace": ({"HostConfig.CgroupnsMode": 7}, "cgroup namespace"),
    "a restart policy that restarts": (
        {"HostConfig.RestartPolicy": {"Name": "always", "MaximumRetryCount": 0}}, "restart"),
    "an on-failure restart policy": (
        {"HostConfig.RestartPolicy": {"Name": "on-failure", "MaximumRetryCount": 3}},
        "restart"),
    "a malformed restart policy": ({"HostConfig.RestartPolicy": "always"}, "restart"),
    "no restart policy recorded": ({"HostConfig.RestartPolicy": "@drop"}, "restart"),
    "a host device handed to the package": (
        {"HostConfig.Devices": [{"PathOnHost": "/dev/sda",
                                 "PathInContainer": "/dev/sda",
                                 "CgroupPermissions": "rwm"}]}, "host device"),
    "a device recorded as a path": ({"HostConfig.Devices": "/dev/sda"}, "host device"),
    "a GPU device request": (
        {"HostConfig.DeviceRequests": [{"Driver": "", "Count": -1, "DeviceIDs": None,
                                        "Capabilities": [["gpu"]], "Options": {}}]},
        "device request"),
    "a device request recorded as a string": (
        {"HostConfig.DeviceRequests": "gpu"}, "device request"),
    "a device cgroup rule": (
        {"HostConfig.DeviceCgroupRules": ["a *:* rwm"]}, "device cgroup"),
    "device cgroup rules recorded as a string": (
        {"HostConfig.DeviceCgroupRules": "a *:* rwm"}, "device cgroup"),
    "a writable path handed to the package": ({"HostConfig.Tmpfs": {"/tmp": "rw"}},
                                              "writable path"),
    "a tmpfs recorded as a path": ({"HostConfig.Tmpfs": "/tmp"}, "writable path"),
    "extra groups granted to the package": ({"HostConfig.GroupAdd": ["0", "docker"]},
                                            "extra groups"),
    "another container's cgroup": ({"HostConfig.Cgroup": "container:other"}, "cgroup"),
    "a container that removes itself": ({"HostConfig.AutoRemove": True}, "remove itself"),
    # Controls the worker never asks for. A stock daemon records each of these
    # absent, null, empty or zero, so a recorded value is a client, a wrapper or
    # an API default handing the container something the dispatcher never declared.
    "a mount recorded on the host config": (
        {"HostConfig.Mounts": [{"Type": "bind", "Source": "/etc", "Target": "/etc"}]},
        "files would be handed"),
    "a mount recorded as a path": ({"HostConfig.Mounts": "/etc"}, "files would be handed"),
    "the container id written to a host file": (
        {"HostConfig.ContainerIDFile": "/run/host/id.txt"}, "write to a path on the host"),
    "a named volume driver": ({"HostConfig.VolumeDriver": "friendly-local"}, "volume driver"),
    "a link to another container": ({"HostConfig.Links": ["other:alias"]}, "another container"),
    "a published container port": (
        {"HostConfig.PortBindings": {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"}]}},
        "published on the host"),
    "every exposed port published": ({"HostConfig.PublishAllPorts": True}, "published"),
    "a host name handed to the package": (
        {"HostConfig.ExtraHosts": ["registry:172.17.0.1"]}, "host names"),
    "a name server handed to the package": ({"HostConfig.Dns": ["172.17.0.1"]}, "name servers"),
    "a DNS option handed to the package": ({"HostConfig.DnsOptions": ["ndots:5"]}, "DNS options"),
    "a DNS search domain": ({"HostConfig.DnsSearch": ["internal.example"]}, "search domains"),
    "a kernel parameter set for the package": (
        {"HostConfig.Sysctls": {"net.ipv4.conf.all.forwarding": "1"}}, "kernel parameters"),
    "a sysctl recorded as a string": ({"HostConfig.Sysctls": "net.x=1"}, "kernel parameters"),
    "a process resource limit the worker never set": (
        {"HostConfig.Ulimits": [{"Name": "nofile", "Soft": 1048576, "Hard": 1048576}]},
        "process resource limits"),
    "runtime annotations the worker never declared": (
        {"HostConfig.Annotations": {"securecontainer.aliyun.com/cpu-mode": "exclusive"}},
        "metadata the worker never declared"),
    "an injected init process": ({"HostConfig.Init": True}, "init process"),
    "CPU weight beside the declared quota": ({"HostConfig.CpuShares": 512}, "CPU weight"),
    "a CPU set the worker never asked for": ({"HostConfig.CpusetCpus": "0-1"}, "CPU set"),
    "a memory node set the worker never asked for": (
        {"HostConfig.CpusetMems": "0"}, "memory node set"),
    "real-time CPU scheduling": ({"HostConfig.CpuRealtimePeriod": 1000000,
                                  "HostConfig.CpuRealtimeRuntime": 2000000},
                                 "real-time CPU scheduling"),
    "host memory the account never asked for": (
        {"HostConfig.MemoryReservation": 8589934592}, "reserved"),
    "block IO weight on host devices": ({"HostConfig.BlkioWeight": 10}, "block IO"),
    "a block IO weight device": (
        {"HostConfig.BlkioWeightDevice": [{"Path": "/dev/sda", "Weight": 50}]}, "block IO"),
    "a block IO read throttle on a host device": (
        {"HostConfig.BlkioDeviceReadBps": [{"Path": "/dev/sda", "Rate": 16384}]}, "block IO"),
    "a block IO write throttle on a host device": (
        {"HostConfig.BlkioDeviceWriteBps": [{"Path": "/dev/sda", "Rate": 16384}]}, "block IO"),
    "a block IO read iops throttle": (
        {"HostConfig.BlkioDeviceReadIOps": [{"Path": "/dev/sda", "Rate": 10}]}, "block IO"),
    "a block IO write iops throttle": (
        {"HostConfig.BlkioDeviceWriteIOps": [{"Path": "/dev/sda", "Rate": 10}]}, "block IO"),
    "another image than the verified one": ({"Image": "sha256:" + "b" * 64}, "image"),
    "no inspect record at all": ({"__raw__": "[]"}, "Cannot confirm"),
    "an unreadable inspect reply": ({"__raw__": "not json at all"}, "Cannot confirm"),
    "an empty inspect reply": ({"__raw__": ""}, "Cannot confirm"),
    "a malformed inspect reply": ({"__raw__": "[[]]"}, "Cannot confirm"),
}
for label, (tamper, phrase) in WEAKER.items():
    with daemon(tamper=tamper):
        error = rejects(WorkerError, lambda: run(data, meta), label)
        check(f"{label} is refused before the container starts",
              phrase.lower() in str(error).lower() and "start" not in verbs()
              and verbs()[-2:] == ["inspect", "rm"], f"{error} {verbs()}")

# --- the same control recorded in another form still counts --------------------------
for tamper, label in (
        ({"HostConfig.NanoCpus": 0, "HostConfig.CpuQuota": 50000,
          "HostConfig.CpuPeriod": 100000}, "a CPU quota recorded as quota and period"),
        ({"HostConfig.SecurityOpt": ["no-new-privileges:true"]},
         "privilege escalation blocked in its equality form"),
        ({"HostConfig.CapDrop": ["all", "SYS_ADMIN"]}, "capabilities dropped case-insensitively"),
        ({"HostConfig.MemorySwap": 134217728, "HostConfig.PidsLimit": 4},
         "the declared memory and process bounds recorded again"),
        ({"HostConfig.PidMode": "private", "HostConfig.IpcMode": "",
          "HostConfig.UTSMode": "", "HostConfig.UsernsMode": "",
          "HostConfig.CgroupnsMode": "private"},
         "private namespaces recorded in either spelling"),
        ({"HostConfig.CgroupnsMode": ""},
         "empty cgroup namespace mode uses the daemon default"),
        ({"HostConfig.RestartPolicy": {"Name": "", "MaximumRetryCount": 0}},
         "an empty restart policy name"),
        ({"HostConfig.Devices": [], "HostConfig.Tmpfs": {}, "HostConfig.GroupAdd": [],
          "HostConfig.Cgroup": "", "HostConfig.DeviceRequests": [],
          "HostConfig.DeviceCgroupRules": []},
         "no device, device request, writable path, group or foreign cgroup recorded"),
        # The form a stock daemon records for a control nobody asked for: empty,
        # null or zero. The worker asks for none of them, and their absence is
        # the private container the worker created.
        ({"HostConfig.Mounts": [], "HostConfig.ContainerIDFile": "",
          "HostConfig.VolumeDriver": "", "HostConfig.Links": [],
          "HostConfig.PortBindings": {}, "HostConfig.PublishAllPorts": False,
          "HostConfig.ExtraHosts": [], "HostConfig.Dns": [], "HostConfig.DnsOptions": [],
          "HostConfig.DnsSearch": [], "HostConfig.Sysctls": {}, "HostConfig.Ulimits": [],
          "HostConfig.Annotations": {}, "HostConfig.Init": False, "HostConfig.CpuShares": 0,
          "HostConfig.CpusetCpus": "", "HostConfig.CpusetMems": "",
          "HostConfig.CpuRealtimePeriod": 0, "HostConfig.CpuRealtimeRuntime": 0,
          "HostConfig.MemoryReservation": 0, "HostConfig.BlkioWeight": 0,
          "HostConfig.BlkioDeviceReadBps": [], "HostConfig.BlkioDeviceWriteIOps": None},
         "every control the worker never asked for recorded empty or zero")):
    with daemon(tamper=tamper, payload=b'"echo"'):
        check(label + " is accepted", run(data, meta)[1] == "echo" and verbs()[:1] == ["create"])

# --- the reply is bounded and never read as diagnostics ------------------------------
FIT = json.dumps("a" * 50).encode()  # exactly 52 bytes of JSON
with daemon(payload=FIT):
    check("a reply exactly filling the allowance is returned whole",
          run(data, meta, output_bytes=len(FIT))[1] == "a" * 50)
with daemon(payload=FIT):
    error = rejects(WorkerError, lambda: run(data, meta, output_bytes=len(FIT) - 1),
                    "a reply one byte over the allowance")
    check("a reply over the allowance is refused for its size, not truncated into garbage",
          "allowance" in str(error).lower() and verbs()[-1] == "rm", str(error))
with daemon(payload=b'{"partial": '):
    rejects(WorkerError, lambda: run(data, meta), "unreadable reply")
    check("a half-written reply is not reported as a tool result", verbs()[-1] == "rm")
with daemon(payload=b'"echo"', exit_code=137):
    rejects(WorkerError, lambda: run(data, meta), "failed container")
    check("a failed or timed-out container produces no tool result", verbs()[-1] == "rm")

# --- cancellation --------------------------------------------------------------------
with daemon(payload=b'"echo"'):
    worker = DockerWorker(IMAGE, 4096)
    worker.run(json.loads(data), meta, "hello")
    worker.cancel()
    check("cancellation removes the container", verbs()[-1] == "rm")
    before = verbs()
    rejects(Suspended, lambda: worker.run(json.loads(data), meta, "hello"), "a cancelled worker")
    check("a cancelled worker never starts another container", verbs() == before, verbs())

# --- the worker only reports a result once the container is gone ---------------------
with daemon(rm_code=1, payload=b'"echo"'):
    stalled = DockerWorker(IMAGE, 4096)
    error = rejects(WorkerError, lambda: stalled.run(json.loads(data), meta, "hello"),
                    "a container the daemon will not delete")
    check("an unconfirmed removal is refused instead of returned as a result",
          "removal" in str(error).lower() and stalled._cid is not None, str(error))
    check("the reply of a container that was not deleted is not a tool result, and the"
          " daemon is asked whether it holds the container",
          verbs() == ["create", "inspect", "start", "rm", "ps"], verbs())
with daemon():
    stalled.cancel()
    check("cancellation deletes the container a failed removal left behind",
          stalled._cid is None and verbs() == ["rm"], verbs())

# --- a delete that failed over a container the daemon no longer holds ----------------
with daemon(rm_code=1, rm_loses=True, payload=b'"echo"'):
    vanished = DockerWorker(IMAGE, 4096)
    check("a failed delete over a container the daemon no longer holds is a confirmed removal",
          vanished.run(json.loads(data), meta, "hello") == "echo", verbs())
    check("the worker asked the daemon whether it still holds the container",
          verbs() == ["create", "inspect", "start", "rm", "ps"], verbs())
    check("no removal stays pending for a container the daemon does not hold",
          vanished._cid is None and not vanished.has_pending_removal())
    before = verbs()
    vanished.cancel()
    check("a worker with nothing left to delete cancels without asking the daemon again",
          verbs() == before, verbs())
with daemon(rm_code=1, ps_fails=True, payload=b'"echo"'):
    unknown = DockerWorker(IMAGE, 4096)
    error = rejects(WorkerError, lambda: unknown.run(json.loads(data), meta, "hello"),
                    "a daemon that cannot say what it holds")
    check("a daemon that cannot answer whether the container is gone is no confirmation",
          "removal" in str(error).lower() and unknown._cid is not None
          and verbs()[-2:] == ["rm", "ps"], f"{error} {verbs()}")
with daemon(rm_code=1, ps_fails=True, payload=b'"echo"'):
    unreachable = DockerWorker(IMAGE, 4096)
    unreachable._cid = "fakecontainer-unreachable"
    error = rejects(WorkerError, unreachable._remove, "a daemon unreachable for the removal check")
    check("an unreachable daemon keeps the removal unconfirmed",
          "removal" in str(error).lower() and unreachable._cid == "fakecontainer-unreachable",
          str(error))

# --- a removal error is a worker error, never a raw client error ---------------------
with tempfile.TemporaryDirectory() as nowhere:
    missing = DockerWorker(IMAGE, 4096)
    missing._cid = "fakecontainer-missing-docker"
    saved_path = os.environ.get("PATH", "")
    os.environ["PATH"] = nowhere
    try:
        error = rejects(WorkerError, missing._remove,
                        "a missing docker client during removal")
    finally:
        os.environ["PATH"] = saved_path
    check("a missing docker client during removal is reported as a removal failure",
          "removal" in str(error).lower() and missing._cid == "fakecontainer-missing-docker",
          str(error))

# --- a refusal reaches the caller as a tool failure, not as a package result ---------
with tempfile.TemporaryDirectory() as folder:
    store = Store(str(Path(folder) / "state.db"))
    uid = store.create_user("worker@example.test", "fixture")
    data, meta = staged()
    store.extension_import(uid, data)
    store.extension_grant(uid, meta["digest"], True, 0)
    broker = Broker(store, lambda: DockerWorker(IMAGE, 4096))
    lease = broker.lease(uid, meta["digest"])
    with daemon(tamper={"HostConfig.NetworkMode": "bridge"}):
        ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    check("an unenforced limit is reported as a tool failure naming the boundary",
          not ok and "network mode" in output, output)
    check("a refusal leaves the grant and the account usable",
          meta["digest"] in store.extension_grants(uid) and not broker.status(uid)["safe"])
    with daemon(create_empty=True):
        ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    check("an empty container id is refused as a failed tool call",
          not ok and "container id" in output.lower() and verbs() == ["create"], (output, verbs()))
    check("an empty container id does not leave a worker active",
          broker.status(uid)["active"] == 0 and not broker.status(uid)["safe"],
          broker.status(uid))
    with daemon():
        paused = broker.set_safe(uid, True)
    check("the account can pause after an empty container id",
          paused["active"] == 0 and paused["safe"], paused)
    check("the account can resume after an empty container id",
          not broker.set_safe(uid, False)["safe"])
    lease = broker.lease(uid, meta["digest"])
    with daemon(rm_code=1, payload=b'"echo"'):
        ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    check("an unconfirmed removal is reported as a tool failure naming the removal",
          not ok and "removal" in output, output)
    check("an account keeps its tool after a container could not be deleted",
          meta["digest"] in store.extension_grants(uid) and not broker.status(uid)["safe"])
    check("a container whose removal failed stays registered as active",
          broker.status(uid)["active"] == 1, broker.status(uid))
    with daemon(rm_code=1, payload=b'"echo"'):
        rejects(Suspended, lambda: broker.set_safe(uid, True),
                "a retry that still cannot confirm removal")
    check("a failed retry keeps the worker active and the account safe",
          broker.status(uid)["active"] == 1 and broker.status(uid)["safe"],
          broker.status(uid))
    with daemon(payload=b'"echo"'):
        state = broker.set_safe(uid, True)
    check("suspension retries and confirms the deletion a failed removal left behind",
          state["active"] == 0 and state["safe"] and verbs() == ["rm"],
          (state, verbs()))
    check("the account resumes after the removal is confirmed",
          not broker.set_safe(uid, False)["safe"])
    lease = broker.lease(uid, meta["digest"])
    with daemon(rm_code=1, payload=b'"echo"'):
        ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    check("a failed removal is registered before grant removal",
          not ok and broker.status(uid)["active"] == 1, broker.status(uid))
    generation = broker.status(uid)["generation"]
    with daemon():
        state = broker.grant(uid, meta["digest"], False, generation)
    check("grant removal retries deletion of a retained failed-removal worker",
          state["active"] == 0 and meta["digest"] not in store.extension_grants(uid)
          and verbs() == ["rm"], (state, verbs()))

# --- a container deleted outside the worker does not wedge the account ---------------
with tempfile.TemporaryDirectory() as folder:
    store = Store(str(Path(folder) / "state.db"))
    uid = store.create_user("vanished@example.test", "fixture")
    data, meta = staged()
    store.extension_import(uid, data)
    store.extension_grant(uid, meta["digest"], True, 0)
    broker = Broker(store, lambda: DockerWorker(IMAGE, 4096))
    lease = broker.lease(uid, meta["digest"])
    with daemon(rm_code=1, rm_loses=True, payload=b'"echo"'):
        ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    check("a package whose container was deleted elsewhere still reports its result",
          ok and "echo" in output, output)
    check("no worker stays active for a container the daemon no longer holds",
          broker.status(uid)["active"] == 0, broker.status(uid))
    lease = broker.lease(uid, meta["digest"])
    with daemon(rm_code=1, ps_fails=True, payload=b'"echo"'):
        ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    check("a worker the daemon could not confirm as deleted stays active",
          not ok and "removal" in output and broker.status(uid)["active"] == 1,
          f"{output} {broker.status(uid)}")
    with daemon(rm_code=1, rm_loses=True):
        state = broker.set_safe(uid, True)
    check("suspension confirms the removal once the daemon says the container is gone",
          state["active"] == 0 and state["safe"], state)
    check("the account resumes instead of staying suspended over a container that is not there",
          not broker.set_safe(uid, False)["safe"])

shutil.rmtree(ROOT, ignore_errors=True)
