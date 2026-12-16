"""Ask a real Docker daemon for less isolation than the worker asked for.

Each row takes the worker's own create arguments, changes one thing the worker did
not choose, creates a real container with it, reads the daemon's record back and
asks the worker whether the package may run. The first row changes nothing: that is
the container the worker really starts, and it is the only one that may run.
Run against any daemon with `docker pull ubuntu:24.04` present:

    python3 /tmp/real_daemon_probe.py
"""
import json
import subprocess
import sys

sys.path.insert(0, ".")
from server.extension_worker import DockerWorker, WorkerError

image = subprocess.check_output(
    ["docker", "inspect", "--format", "{{.Id}}", "ubuntu:24.04"], text=True).strip()
limits = {"cpu_millis": 500, "memory_bytes": 134217728, "processes": 4, "seconds": 5}
worker = DockerWorker(image, 4096)
base = worker._command(limits)
TWO_VALUE = ("--network", "--memory", "--memory-swap", "--cpus", "--pids-limit", "--workdir",
             "--user", "--tmpfs", "--device", "--group-add", "--volumes-from", "--log-driver",
             "--read-only")


def argv_with(drop=(), **added):
    """The worker's argv with a setting dropped (either --flag or --flag=value form)."""
    argv, skip = [], 0
    for part in base:
        if skip:
            skip -= 1
            continue
        name = part.split("=", 1)[0]
        if name in drop:
            skip = 1 if part == name and name in TWO_VALUE else 0
            continue
        argv.append(part)
    if added:
        split = argv.index(image)
        extra = [flag for pair in added.items()
                 for flag in ([pair[0]] if pair[1] is True else [pair[0], pair[1]])]
        argv = argv[:split] + extra + argv[split:]
    return argv


CASES = [
    ("nothing changed: the worker's own argv", {}),
    ("--pid=host", {"--pid": "host"}),
    ("--ipc=host", {"--ipc": "host"}),
    ("--uts=host", {"--uts": "host"}),
    ("--userns=host", {"--userns": "host"}),
    ("--tmpfs /tmp", {"--tmpfs": "/tmp"}),
    ("--device /dev/null", {"--device": "/dev/null"}),
    ("--group-add 0", {"--group-add": "0"}),
    ("--rm (removes itself)", {"--rm": True}),
    ("--privileged", {"--privileged": True}),
    ("--cap-add SYS_ADMIN", {"--cap-add": "CAP_SYS_ADMIN"}),
    ("--security-opt seccomp=unconfined", {"--security-opt": "seccomp=unconfined"}),
    ("--volumes-from another container", {"--volumes-from": "tb-helper"}),
    ("--mount of a host file", {"--mount": "type=bind,source=/etc/passwd,target=/h/p"}),
    ("the host network instead of none", {"drop": ("--network",), "--network": "host"}),
    ("no network setting at all", {"drop": ("--network",)}),
    ("no --read-only", {"drop": ("--read-only",)}),
    ("no --memory-swap", {"drop": ("--memory-swap",)}),
    ("no --cpus", {"drop": ("--cpus",)}),
    ("no --pids-limit", {"drop": ("--pids-limit",)}),
    ("host-side logging instead of none",
     {"drop": ("--log-driver",), "--log-driver": "json-file"}),
    ("a bigger CPU quota", {"drop": ("--cpus",), "--cpus": "4.000"}),
    ("a bigger process limit", {"drop": ("--pids-limit",), "--pids-limit": "64"}),
    ("the root user", {"drop": ("--user",), "--user": "0:0"}),
    ("another working directory", {"drop": ("--workdir",), "--workdir": "/tmp"}),
]

print("docker daemon:", subprocess.check_output(
    ["docker", "version", "--format", "{{.Server.Version}}"], text=True).strip())
print("the worker's own create arguments with one change the worker did not choose\n")
subprocess.run(["docker", "rm", "-f", "tb-helper"], capture_output=True)
helper = subprocess.check_output(
    ["docker", "create", "--name", "tb-helper", image, "/bin/true"], text=True).strip()

created, would_run = [helper], []
FIELDS = ("PidMode", "IpcMode", "UTSMode", "UsernsMode", "Tmpfs", "Devices", "GroupAdd",
          "AutoRemove", "NetworkMode", "Privileged", "CapAdd", "SecurityOpt", "Binds",
          "VolumesFrom", "ReadonlyRootfs", "Memory", "MemorySwap", "PidsLimit", "NanoCpus")
try:
    for label, change in CASES:
        drop = change.pop("drop", ())
        argv = argv_with(drop=drop, **change)
        try:
            out = subprocess.check_output(argv, text=True, stderr=subprocess.STDOUT)
            cid = out.split()[-1]          # the daemon may warn before the id
        except subprocess.CalledProcessError as exc:
            print(f"  the daemon refused to build it   {label:<36} "
                  f"{exc.output.strip()[:56]}")
            continue
        created.append(cid)
        info = json.loads(subprocess.check_output(["docker", "inspect", cid], text=True))[0]
        host = info["HostConfig"]
        record = {k: host.get(k) for k in FIELDS if host.get(k) not in (None, "", [], {}, False)}
        try:
            worker._confirm(info, limits)
            verdict = "ACCEPTED"
            if label != "nothing changed: the worker's own argv":
                would_run.append(label)
        except WorkerError as exc:
            verdict = str(exc).replace("Worker configuration is not enforced: ", "")
        print(f"  {label:<38} {verdict}")
        print(f"      record: {json.dumps(record, default=str)[:160]}")
finally:
    for cid in created:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
print(f"\nrows where a package would have run: {would_run or 'none'}")
