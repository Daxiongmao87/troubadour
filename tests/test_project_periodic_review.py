"""Drive a hidden review and its live worker's next inference boundary."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402
from server.project_periodic import PeriodicReviewer  # noqa: E402


def main():
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "state.db")
        store = Store(path)
        config.UPLOAD_ROOT = str(Path(tmp) / "uploads")
        uid = store.create_user("project-review@example.test", "test passphrase")
        store.settings_put(uid, {"base_url": "http://example.test/v1",
                                 "api_key": "test-secret-configured-key", "model": "stub",
                                 "context_window": 16384, "vision": "off"})
        origin = store.assistant_chat(uid)
        row = store.project_add(uid, "periodic", "scoped goal", 1)
        pid, worker = row["id"], row["chat_id"]
        store.project_begin_turn(pid, 1, 1)
        store.events_append(worker, "tool_result",
                            {"output": "x" * 1800 + " evidence marker test-secret-configured-key"})
        for _ in range(3):
            store.project_supervision_finish_round(uid, pid, worker)
        target, = store.project_supervision_due(100)
        original = client.chat
        calls = []
        calls_error = []

        def fake_chat(cfg, messages):
            try:
                assert cfg["_priority"] == "background"
                prompt = json.loads(messages[-1]["content"])
                assert prompt["project"] == pid and prompt["worker_chat"] == worker
                assert prompt["review_through_round"] == 3
                assert "evidence marker" in messages[-1]["content"]
                assert cfg["api_key"] not in messages[-1]["content"]
                assert cfg["_chat_id"] not in (worker, origin)
                assert store.chat_get(uid, cfg["_chat_id"])["internal"]
                assert store.project_get(pid)["status"] == "running"
                calls.append(cfg["_chat_id"])
                # An ordinary review cannot stall the worker. Coalesce into a
                # newer pending review during this one; settling 3 must keep 6.
                for _ in range(3):
                    store.project_supervision_finish_round(uid, pid, worker)
            except AssertionError as exc:
                calls_error.append(exc)
                raise
            return {"content": json.dumps({"verdict": "Observed marker.",
                                          "guidance": "Stay on the scoped task.",
                                          "interval_turns": 2})}

        client.chat = fake_chat
        try:
            engine = Engine(store, None, None)
            reviewer = PeriodicReviewer(engine)
            reviewer.tick(threading.Event())
            reviewer.thread.join(3)
            assert not reviewer.thread.is_alive()
            assert not calls_error, calls_error
            manager, = calls
        finally:
            client.chat = original
        reopened = Store(path, migrate_only=True)
        state = reopened.project_supervision_state(uid, pid)
        assert state["pending_round"] == 6 and state["reviewed_round"] == 3, state
        assert state["reviewed_after_seq"] == target["pending_after_seq"], state
        assert state["interval_turns"] == 2 and state["interval_anchor"] == 6, state
        assert reopened.events_after(origin) == []
        verdict, = reopened.events_after(manager)
        assert verdict["payload"]["reviewed_round"] == 3
        notes = reopened.project_supervision_guidance(uid, pid, worker)
        assert notes == ["[Project manager guidance after round 3] Stay on the scoped task."], notes
        assert not reopened.project_supervision_guidance(uid, pid, worker)
        assert reopened.events_after(worker)[-1]["payload"]["text"] == notes[0]
        assert not reopened.project_supervision_settle(target, manager, "stale", "duplicate", None)
        assert reopened.events_after(manager) == [verdict]
        print("PASS periodic review is private, concurrent, redacted and restart-safe")
    print("TOTAL 1 FAIL 0")


if __name__ == "__main__":
    main()
