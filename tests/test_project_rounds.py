"""Project supervision counts completed calls to the model, not worker wakes."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402


class Hub:
    def publish(self, *args):
        pass


class Sandbox:
    def ensure(self, uid):
        pass

    def get_takeover(self, uid):
        return False


def main():
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "state.db")
        config.UPLOAD_ROOT = str(Path(tmp) / "uploads")
        store = Store(path)
        uid = store.create_user("worker@example.test", "test passphrase")
        store.settings_put(uid, {"base_url": "http://example.test/v1",
                                 "api_key": "test", "model": "stub",
                                 "context_window": 16384, "vision": "off"})
        row = store.project_add(uid, "test rounds", "test project", 1, 10, 100000)
        pid = row["id"]
        engine = Engine(store, Sandbox(), Hub())
        requests = []
        original = client.chat

        def fake_chat(cfg, messages, schemas, **kw):
            requests.append(messages)
            n = len(requests)
            if n <= 6 and n != 3 and n != 6:
                return {"tool_calls": [
                    {"id": f"call-{n}-{i}", "name": "chat.list", "arguments": f'{{"limit":{n*2+i}}}'}
                    for i in (1, 2)]}
            return {"content": "[project: continue]"}

        client.chat = fake_chat
        try:
            engine._project_tick(row)
            end = time.monotonic() + 5
            while pid in engine._project_live and time.monotonic() < end:
                time.sleep(.01)
            assert len(requests) == 3, len(requests)
            got = store.project_supervision_state(uid, pid)
            assert got["worker_rounds"] == 3, got
            assert got["pending_round"] == 3, got
            assert got["pending_after_seq"] > 0, got
            engine._project_tick(store.project_get(pid))
            end = time.monotonic() + 5
            while pid in engine._project_live and time.monotonic() < end:
                time.sleep(.01)
            assert len(requests) == 6, len(requests)
            reopened = Store(path, migrate_only=True)
            got2 = reopened.project_supervision_state(uid, pid)
            assert got2["worker_rounds"] == 6, got2
            assert got2["pending_round"] == 6, got2
            assert got2["pending_after_seq"] > got["pending_after_seq"], got2
            other = reopened.create_user("other@example.test", "test passphrase")
            assert reopened.project_supervision_state(other, pid) is None
            print("PASS completed rounds coalesce a durable, account-scoped review cursor")
        finally:
            client.chat = original
    print("TOTAL 1 FAIL 0")


if __name__ == "__main__":
    main()
