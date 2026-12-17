"""Explicit live Docker probe. Pass a trusted local image SHA-256 ID.

Beyond the limits themselves, the first run is also the proof that the worker's
read-back confirmation accepts a real daemon's record of a container it created,
that the kernel applied what the daemon recorded, and that the container's own
namespaces are its own: its PID 1 is the worker's entrypoint and its hostname is
not this host's. A control the worker would refuse on a host that dropped it
cannot pass this probe.
"""

import json
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_extension_runtime import MANIFEST, Runtime, Store, Suspended, install, rejects
from agentcore.extension_sdk import inspect_package, package
from server.extension_worker import DockerWorker, WorkerError

FILES = {"extension.toml": MANIFEST, "main.py": "def main(value): return value",
         "README.md": "Live probe"}
DATA = package(FILES)
META = inspect_package(DATA)

workers = []


def factory():
    w = DockerWorker(sys.argv[1], 1024)
    workers.append(w)
    return w


# What the container must not share with this host: the hostname inside it
# says plainly whose UTS namespace it is in, and PID 1 says whose PID namespace.
HOST_NAME = subprocess.check_output(["uname", "-n"], text=True).strip()

with tempfile.TemporaryDirectory() as tmp:
    store = Store(Path(tmp) / "db")
    uid = store.create_user("test@example.test", "fixture")
    rt = Runtime(store, factory, lambda lease, cap: cap == "tool")

    def load(n, source):
        d = install(store, uid, source, MANIFEST.replace("1.0.0", "1.0." + str(n)))
        return lambda: rt.invoke(uid, d, rt.lease(uid, d), {"n": 42})

    capped = DockerWorker(
        sys.argv[1], 1024,
        {"cpu_millis": 1, **{key: META["resources"][key]
                             for key in ("memory_bytes", "processes", "seconds")}})
    rejects(WorkerError, lambda: capped.run(json.loads(DATA), META, "hello"),
            "declaration above the operator maximum, before any container")
    assert capped._cid is None, "a container was created above an operator maximum"
    assert load(
        1,
        """def main(value):
    import os
    from pathlib import Path
    assert os.getuid()==65534 and os.listdir('/sys/class/net')==['lo']
    assert not os.path.exists('/var/run/docker.sock')
    assert os.statvfs('/').f_flag & os.ST_RDONLY
    assert Path('/proc/1/cmdline').read_bytes().startswith(b'/usr/bin/timeout')
    assert os.uname().nodename != %r
    assert Path('/sys/fs/cgroup/cpu.max').read_text().split()==['50000','100000']
    assert int(Path('/sys/fs/cgroup/memory.max').read_text())==134217728
    assert int(Path('/sys/fs/cgroup/pids.max').read_text())==4
    return value""" % HOST_NAME,
    )() == {"n": 42}
    print("PASS real worker restrictions, private namespaces and JSON response")
    rejects(
        WorkerError, load(2, 'def main(value): return "a"*2000'), "output allowance"
    )
    rejects(
        WorkerError,
        load(3, 'def main(value): raise RuntimeError("private")'),
        "failed program",
    )
    rejects(
        WorkerError, load(4, "import time\ndef main(value): time.sleep(30)"), "timeout"
    )
    fn = load(5, 'import subprocess\ndef main(value): subprocess.run(["sleep","30"])')
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(fn)
        while not future.done():
            w = workers[-1]
            if w._cid:
                result = subprocess.run(
                    ["docker", "top", w._cid], capture_output=True, text=True
                )
                if "sleep 30" in result.stdout:
                    cid = w._cid
                    break
            time.sleep(0.1)
        else:
            raise AssertionError("no running child")
        rt.set_safe(uid, True)
        rejects(Suspended, future.result, "in-flight worker cancelled")
        assert (
            cid
            not in subprocess.check_output(
                ["docker", "ps", "-aq", "--no-trunc", "--filter", "id=" + cid], text=True
            ).splitlines()
        )
        print("PASS container removed with child")
