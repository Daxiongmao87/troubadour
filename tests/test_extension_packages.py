"""#170. Registry tests with inert package contents and two real accounts."""
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore.extension_sdk import PackageError, package, inspect_package
from server.db import Store

MANIFEST = """id = "demo.echo"
version = "1.0.0"
sdk = 1
entrypoint = "main.py"
scope = "chat"
capabilities = ["tool"]
[resources]
cpu_millis = 500
memory_bytes = 134217728
processes = 4
seconds = 5
network = false
"""


def check(label, ok):
    assert ok, label
    print("PASS", label)


def reject(label, operation):
    try:
        operation()
    except PackageError:
        print("PASS", label)
        return
    raise AssertionError(label)


with tempfile.TemporaryDirectory() as folder:
    path = Path(folder) / "db"
    marker = Path(folder) / "ran"
    source = f"from pathlib import Path\nPath({str(marker)!r}).touch()"
    files = {"main.py": source, "README.md": "Echo", "extension.toml": MANIFEST}
    data = package(files)
    check("stable digest input", package(dict(reversed(list(files.items())))) == data)
    for old, new in [('demo.echo', '../echo'), ('1.0.0', '01.0.0'), ('sdk = 1', 'sdk = true'),
                     ('"tool"', '"secret"'), ('"tool"', '"tool", "tool"'), ('"chat"', '"server"'),
                     ('main.py', 'absent.py'), ('500', '0'), ('false', 'true'), ('false', '0'),
                     ('seconds', 'unknown')]:
        reject(old + " to " + new, lambda: package(dict(files, **{"extension.toml": MANIFEST.replace(old, new)})))
    for name in ('../entry', '/root', 'x/../y', 'x//y', 'a\\b', 'main.py/child', 'MAIN.PY'):
        reject(name, lambda: package({**files, name: ""}))
    reject("duplicate keys", lambda: inspect_package(b'{"a":"a","a":"b"}'))
    reject("invalid UTF-8", lambda: inspect_package(bytes([255])))
    caps = {"cpu_millis": 500, "memory_bytes": 134217728, "processes": 4, "seconds": 5}
    check("resources at operator maxima accepted",
          all(inspect_package(data, caps)["resources"][k] == v for k, v in caps.items()))
    for key, value in (("cpu_millis", 499), ("memory_bytes", 134217727),
                       ("processes", 3), ("seconds", 4)):
        reject(f"{key} above operator maximum",
               lambda key=key, value=value: inspect_package(data, caps | {key: value}))
    reject("invalid operator maxima",
           lambda: inspect_package(data, caps | {"processes": 0}))
    store = Store(path)
    a, b = [store.create_user(n + "@example.test", "test-only") for n in ("alice", "bob")]
    meta = store.extension_import(a, data)
    check("staged only", meta["capabilities"] == ["tool"] and not meta["granted"])
    check("repeat import", store.extension_import(a, data) == meta)
    check("no package code ran", not marker.exists())
    check("account isolation", not store.extension_versions(b) and store.extension_export(b, meta["digest"]) is None)
    other = package(dict(files, **{"main.py": "pass"}))
    reject("immutable version", lambda: store.extension_import(a, other))
    check("independent ownership", store.extension_import(b, other)["digest"] != meta["digest"])
    fresh = Store(path)
    check("byte-exact export after restart", fresh.extension_export(a, meta["digest"]) == data)
    check("inventory after restart", fresh.extension_versions(a) == [meta])
    updated = MANIFEST.replace("1.0.0", "1.0.1")

    def stage(i):
        try:
            return Store(path).extension_import(a, package({**files, "extension.toml": updated, "main.py": str(i)}))
        except PackageError:
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(stage, [1, 2]))
    check("concurrent imports choose one version", sum(bool(x) for x in results) == 1
          and len(store.extension_versions(a)) == 2)
    check("no automatic grants", not any(x["granted"] for x in store.extension_versions(a)))
