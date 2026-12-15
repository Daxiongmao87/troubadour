"""Control-plane checks. The Docker probe is separate from the normal suite."""

import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore.extension_sdk import PackageError, package
from server.db import Store
from server.extension_runtime import Runtime, Suspended, Denied
from server import config

MANIFEST = """id = "example.echo"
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


def install(store, uid, source="def main(value): return value", manifest=MANIFEST):
    return store.extension_import(
        uid,
        package({"extension.toml": manifest, "main.py": source, "README.md": "Test"}),
    )["digest"]


def rejects(error, fn, label):
    try:
        fn()
    except error:
        print("PASS", label)
        return
    raise AssertionError(label)


class Worker:
    def __init__(self):
        self.entered = threading.Event()
        self.interrupted = threading.Event()

    def run(self, files, meta, value):
        self.entered.set()
        self.interrupted.wait()
        return "late"

    def cancel(self):
        self.interrupted.set()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "state.db")
        store = Store(path)
        a, b = (
            store.create_user(name + "@example.test", "fixture")
            for name in ("alice", "bob")
        )
        digest = install(store, a)
        other = install(store, b)
        updated = install(store, a, manifest=MANIFEST.replace("1.0.0", "1.0.1"))
        worker = Worker()
        runtime = Runtime(store, lambda: worker, lambda lease, cap: cap == "tool")
        lease = runtime.lease(a, digest)
        rejects(
            Denied,
            lambda: runtime.invoke(b, other, lease, {}),
            "cannot reuse on another account",
        )
        rejects(
            Denied,
            lambda: runtime.invoke(a, updated, lease, {}),
            "cannot reuse on another version",
        )
        with patch.object(config, "EXTENSIONS_DISABLED", True):
            rejects(
                Suspended,
                lambda: runtime.invoke(a, digest, lease, {}),
                "administrator override",
            )
            rejects(
                Suspended,
                lambda: runtime.set_safe(a, False),
                "user cannot clear admin override",
            )
        refuses = Runtime(store, Worker, lambda lease, capability: False)
        rejects(
            Denied,
            lambda: refuses.invoke(a, digest, lease, {}),
            "missing explicit grant",
        )

        def approve_late(lease, capability):
            runtime.set_safe(a, True)
            runtime.set_safe(a, False)
            return True

        waiting = Runtime(store, Worker, approve_late)
        rejects(
            Suspended,
            lambda: waiting.invoke(a, digest, lease, {}),
            "suspended during approval",
        )
        lease = runtime.lease(a, digest)
        chat = store.assistant_chat(a)
        store.events_append(chat, "user_message", {"text": "unchanged"})
        store.events_append(chat, "assistant_message", {"text": "recorded reply"})
        before = store.events_after(chat)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(runtime.invoke, a, digest, lease, {})
            assert worker.entered.wait(10)
            runtime.set_safe(a, True)
            assert worker.interrupted.is_set()
            rejects(
                Suspended, future.result, "late result discarded after cancellation"
            )
        restarted = Runtime(Store(path), Worker, lambda lease, cap: False)
        rejects(
            Suspended, lambda: restarted.lease(a, digest), "suspension survives restart"
        )
        rejects(PackageError, lambda: install(store, a), "imports blocked in safe mode")
        assert restarted.lease(b, other)
        print("PASS other account remains active")
        assert store.events_after(chat) == before and store.extension_export(a, digest)
        print("PASS history and package intact")
        restarted.set_safe(a, False)
        rejects(
            Suspended,
            lambda: restarted.invoke(a, digest, lease, {}),
            "stale approval after resume",
        )
        assert restarted.lease(a, digest) != lease
        print("PASS explicit resume issues fresh lease")
