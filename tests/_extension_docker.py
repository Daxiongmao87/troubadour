"""Explicit live Docker probe. Pass a trusted local image SHA-256 ID."""

import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_extension_runtime import MANIFEST, Runtime, Store, Suspended, install, rejects
from server.extension_worker import DockerWorker, WorkerError

workers = []


def factory():
    w = DockerWorker(sys.argv[1], 1024)
    workers.append(w)
    return w


with tempfile.TemporaryDirectory() as tmp:
    store = Store(Path(tmp) / "db")
    uid = store.create_user("test@example.test", "fixture")
    rt = Runtime(store, factory, lambda lease, cap: cap == "tool")

    def load(n, source):
        d = install(store, uid, source, MANIFEST.replace("1.0.0", "1.0." + str(n)))
        return lambda: rt.invoke(uid, d, rt.lease(uid, d), {"n": 42})

    assert load(
        1,
        """def main(value):
    import os
    from pathlib import Path
    assert os.getuid()==65534 and os.listdir('/sys/class/net')==['lo']
    assert not os.path.exists('/var/run/docker.sock')
    assert os.statvfs('/').f_flag & os.ST_RDONLY
    assert Path('/sys/fs/cgroup/cpu.max').read_text().split()==['50000','100000']
    assert int(Path('/sys/fs/cgroup/memory.max').read_text())==134217728
    assert int(Path('/sys/fs/cgroup/pids.max').read_text())==4
    return value""",
    )() == {"n": 42}
    print("PASS real worker restrictions and JSON response")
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
