"""Round 3 probe: does head 8b7c17f accept the reach the 23:51Z review names?

Imports the merged worker suite (which prints its 127 checks) only to reuse its
stand-in daemon, then asks the real DockerWorker._confirm() about four HostConfig
fields that the review says are not in the refusal set. Nothing here changes the
repository; it records what the code does today so the finding can be routed.
"""
import importlib.util
import io
import json
import os
import sys
import contextlib
from pathlib import Path

repo = Path("/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170")
spec = importlib.util.spec_from_file_location("tw", repo / "tests/test_extension_worker.py")
tw = importlib.util.module_from_spec(spec)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    spec.loader.exec_module(tw)          # runs the suite once, silently
print(f"suite imported quietly: {buf.getvalue().count('PASS')} PASS lines")

from server.extension_worker import DockerWorker, WorkerError

# The suite removes its stand-in daemon directory when it finishes; put it back so
# the probe talks to the same daemon the suite uses.
tw.ROOT.mkdir(parents=True, exist_ok=True)
(tw.ROOT / "bin").mkdir(exist_ok=True)
(tw.ROOT / "bin" / "docker").write_text(tw.FAKE_DAEMON)
(tw.ROOT / "bin" / "docker").chmod(0o755)
os.environ["PATH"] = f"{tw.ROOT / 'bin'}:{os.environ['PATH']}"
os.environ["FAKE_DOCKER_STATE"] = str(tw.ROOT)
os.environ["FAKE_PAYLOAD"] = str(tw.ROOT / "payload.bin")
(tw.ROOT / "calls.log").write_text("")

data, meta = tw.staged()
CASES = [
    ("HostConfig.Devices (already refused)", {"HostConfig.Devices": [{"PathOnHost": "/dev/sda"}]}),
    ("HostConfig.DeviceRequests --gpus all", {"HostConfig.DeviceRequests": [{"Count": -1, "Capabilities": [["gpu"]]}]}),
    ("HostConfig.DeviceCgroupRules a *:* rwm", {"HostConfig.DeviceCgroupRules": ["a *:* rwm"]}),
    ("HostConfig.CgroupnsMode host", {"HostConfig.CgroupnsMode": "host"}),
    ("HostConfig.RestartPolicy always", {"HostConfig.RestartPolicy": {"Name": "always"}}),
    ("HostConfig.PidMode host (already refused)", {"HostConfig.PidMode": "host"}),
]
print()
print("field (weakened in the daemon record)            -> result of a normal run()")
for label, tamper in CASES:
    with tw.daemon(tamper=tamper):
        try:
            tw.run(data, meta, caps=tw.CAPS)
            verdict = "ACCEPTED - the package would have run"
        except WorkerError as exc:
            verdict = f"refused: {exc}"
    print(f"  {label:<46s} -> {verdict}")

print()
print("_remove() when the docker client itself cannot be exec'd (finding 5):")
worker = DockerWorker(tw.IMAGE, 4096)
worker._cid = "leftbehind"
real = DockerWorker.__module__
import server.extension_worker as mod
real_run = mod.subprocess.run
def exploding_run(*args, **kwargs):
    raise FileNotFoundError(2, "No such file or directory: 'docker'")
mod.subprocess.run = exploding_run
try:
    worker._remove()
    print("  no exception at all")
except Exception as exc:
    print(f"  raises {type(exc).__name__}: {exc}")
    print(f"  is a WorkerError (what Broker.dispatch catches): {isinstance(exc, WorkerError)}")
finally:
    mod.subprocess.run = real_run
