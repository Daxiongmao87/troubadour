"""Project supervision counts completed calls to the model, not worker wakes."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, tools  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402
from server.project_periodic import PeriodicReviewer  # noqa: E402


# Bound synchronization on loaded runners without slowing a ready worker.
WAIT_SECONDS = 30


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
        row = store.project_add(uid, "test rounds", "test project", 1)
        pid = row["id"]
        engine = Engine(store, Sandbox(), Hub())
        requests = []
        original = client.chat
        original_execute = tools.execute
        third_tool_started = threading.Event()
        release_third_tool = threading.Event()
        fourth_request = threading.Event()
        release_fourth_request = threading.Event()
        review_prompts = []

        def execute(uid, name, args, store, sandbox, cfg, chat_id):
            if args.get("limit") == 7:
                third_tool_started.set()
                release_third_tool.wait(WAIT_SECONDS)
                return True, "third-round-tool-marker"
            return original_execute(uid, name, args, store, sandbox, cfg, chat_id)

        def fake_chat(cfg, messages, schemas=None, **kw):
            if schemas is None:
                review_prompts.append(messages[-1]["content"])
                return {"content": '{"verdict":"Checked worker evidence."}'}
            requests.append(messages)
            n = len(requests)
            if n == 4:
                fourth_request.set()
                release_fourth_request.wait(WAIT_SECONDS)
            if n <= 6 and n != 4 and n != 6:
                return {"tool_calls": [
                    {"id": f"call-{n}-{i}", "name": "chat.list", "arguments": f'{{"limit":{n*2+i}}}'}
                    for i in (1, 2)]}
            return {"content": "[project: continue]"}

        client.chat = fake_chat
        tools.execute = execute
        try:
            engine._project_tick(row)
            assert third_tool_started.wait(WAIT_SECONDS), "worker did not reach third tool round"
            reviewer = PeriodicReviewer(engine)
            reviewer.tick(threading.Event())
            assert not reviewer.threads, "review started before threshold tool output persisted"
            release_third_tool.set()
            assert fourth_request.wait(WAIT_SECONDS), "worker did not advance to the next request"
            reviewer.tick(threading.Event())
            assert reviewer.threads, "review was not ready at the next inference"
            for thread in list(reviewer.threads.values()): thread.join(WAIT_SECONDS)
            assert len(review_prompts) == 1 and "third-round-tool-marker" in review_prompts[0]
            release_fourth_request.set()
            end = time.monotonic() + WAIT_SECONDS
            while pid in engine._project_live and time.monotonic() < end:
                time.sleep(.01)
            assert len(requests) == 4, len(requests)
            got = store.project_supervision_state(uid, pid)
            assert got["worker_rounds"] == 4, got
            assert got["pending_round"] is None and got["reviewed_round"] == 3, got
            assert got["reviewed_after_seq"] > 0, got
            engine._project_tick(store.project_get(pid))
            end = time.monotonic() + WAIT_SECONDS
            while pid in engine._project_live and time.monotonic() < end:
                time.sleep(.01)
            assert len(requests) == 6, len(requests)
            reopened = Store(path, migrate_only=True)
            got2 = reopened.project_supervision_state(uid, pid)
            assert got2["worker_rounds"] == 6, got2
            assert got2["pending_round"] == 6, got2
            assert got2["pending_after_seq"] > got["reviewed_after_seq"], got2
            other = reopened.create_user("other@example.test", "test passphrase")
            assert reopened.project_supervision_state(other, pid) is None
            print("PASS completed rounds coalesce a durable, account-scoped review cursor")
        finally:
            release_third_tool.set()
            release_fourth_request.set()
            tools.execute = original_execute
            client.chat = original
    print("TOTAL 1 FAIL 0")


if __name__ == "__main__":
    main()
