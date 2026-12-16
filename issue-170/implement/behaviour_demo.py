"""End-to-end behaviour check for #170: does the worker run a package whose
container the host bounded only partially? Uses the stand-in daemon from
tests/test_extension_worker.py (importing it also runs that suite)."""
import json
import os
import sys

sys.path.insert(0, "tests")
sys.path.insert(0, ".")
import test_extension_worker as suite  # noqa: E402  (importing runs the suite)

# The suite removes its scratch directory when it finishes; build it again.
suite.ROOT.mkdir(exist_ok=True)
(suite.ROOT / "bin").mkdir(exist_ok=True)
(suite.ROOT / "bin" / "docker").write_text(suite.FAKE_DAEMON)
(suite.ROOT / "bin" / "docker").chmod(0o755)
os.environ["FAKE_DOCKER_STATE"] = str(suite.ROOT)
os.environ["FAKE_PAYLOAD"] = str(suite.ROOT / "payload.bin")

from server.db import Store  # noqa: E402
from server.extension_broker import Broker  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

print("\n" + "=" * 78)
print("BEHAVIOUR DEMO (the suite output above is the same code under test)")
print("=" * 78)

data, meta = suite.staged()
print(f"\n1. package {meta['id']} {meta['version']} declares {json.dumps(meta['resources'])}")

with suite.daemon(payload=b'"echo-from-the-package"'):
    _, result = suite.run(data, meta)
    print(f"2. host that applies every limit  -> result {result!r}")
    print(f"   daemon calls                  : {suite.verbs()}")
    print(f"   create asked for              : {' '.join(suite.created())}")

for label, record in (
        ("host that left the network on", {"HostConfig.NetworkMode": "bridge"}),
        ("host that ignored the memory limit", {"HostConfig.Memory": 0}),
        ("host that mounted a directory in",
         {"Mounts": [{"Type": "bind", "Source": "/home", "Destination": "/mnt/home"}]}),
        ("host that killed the duration limit", {"Config.Entrypoint": "@drop"})):
    with suite.daemon(tamper=record):
        try:
            suite.run(data, meta)
            print(f"3. {label:34} -> RAN THE PACKAGE (defect)")
        except Exception as exc:  # noqa: BLE001 - the refusal is the point
            print(f"3. {label:34} -> refused: {exc}")
            print(f"   {'':34}   calls {suite.verbs()}; package code never ran")

with tempfile.TemporaryDirectory() as folder:
    store = Store(str(Path(folder) / "state.db"))
    uid = store.create_user("demo@example.test", "fixture")
    store.extension_import(uid, data)
    store.extension_grant(uid, meta["digest"], True, 0)
    broker = Broker(store, lambda: suite.DockerWorker(suite.IMAGE, 4096))
    lease = broker.lease(uid, meta["digest"])
    with suite.daemon(tamper={"HostConfig.PidsLimit": 0}):
        ok, output = broker.dispatch(uid, lease, {"value": "hello"})
    print(f"\n4. model calls the granted tool on an unbounded host -> ok={ok}")
    print(f"   tool result the model sees  : {output}")
    print(f"   grant still in place        : {meta['digest'] in store.extension_grants(uid)}")
    print(f"   account safe mode           : {broker.status(uid)['safe']}")
