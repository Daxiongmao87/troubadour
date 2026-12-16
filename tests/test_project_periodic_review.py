"""Drive a hidden review and its live worker's next inference boundary."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, fold  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402
from server.project_periodic import PeriodicReviewer, _review_messages  # noqa: E402


def main():
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "state.db")
        store = Store(path)
        config.UPLOAD_ROOT = str(Path(tmp) / "uploads")
        uid = store.create_user("project-review@example.test", "test passphrase")
        store.settings_put(uid, {"base_url": "http://example.test/v1",
                                 "api_key": "test-secret-configured-key", "subagent_api_key": "test-review-key", "model": "stub",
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
                assert cfg["api_key"] == "test-review-key"
                assert "test-secret-configured-key" not in str(messages) + str(cfg)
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
            for thread in list(reviewer.threads.values()):
                thread.join(3)
            assert not reviewer.threads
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
        delivered = reopened.events_after(worker)[-1]
        assert delivered["payload"]["text"] == notes[0] and delivered["payload"]["guidance"] is True
        replay, _ride = fold._project(reopened.events_after(worker), reopened, worker)
        assert replay[-1]["role"] == "system" and replay[-1]["content"] == notes[0], replay[-1]
        assert not reopened.project_supervision_settle(target, manager, "stale", "duplicate", None)
        assert reopened.events_after(manager) == [verdict]
        print("PASS periodic review is private, concurrent, redacted and restart-safe")

        # An unfittable newest event must not hide older evidence or stall
        # the review cursor.
        store.settings_put(uid, {"base_url": "http://example.test/v1",
                                 "api_key": "test-secret-configured-key", "model": "stub",
                                 "context_window": 16384, "vision": "off"})
        row2 = store.project_add(uid, "evidence", "scoped goal", 1)
        pid2, worker2 = row2["id"], row2["chat_id"]
        store.project_begin_turn(pid2, 1, 1)
        store.events_append(worker2, "tool_result", {"output": "older-marker " + "a" * 300})
        store.events_append(worker2, "tool_result", {"output": "huge " + "x" * 60000})
        for _ in range(3):
            store.project_supervision_finish_round(uid, pid2, worker2)
        target2, = [e for e in store.project_supervision_due(100) if e["project_id"] == pid2]
        calls2 = []

        def fake_chat2(cfg, messages):
            prompt = json.loads(messages[-1]["content"])
            calls2.append(prompt)
            return {"content": json.dumps({"verdict": "Reviewed older evidence."})}

        client.chat = fake_chat2
        try:
            reviewer2 = PeriodicReviewer(Engine(store, None, None))
            reviewer2.tick(threading.Event())
            for thread in list(reviewer2.threads.values()):
                thread.join(3)
                assert not thread.is_alive()
        finally:
            client.chat = original
        # Both projects can be due, and their review threads finish in either order.
        evidence_prompt, = [prompt for prompt in calls2 if prompt["project"] == pid2]
        assert "older-marker" in json.dumps(evidence_prompt)
        assert evidence_prompt["evidence"]["omitted_count"] >= 1
        state2 = Store(path, migrate_only=True).project_supervision_state(uid, pid2)
        assert state2["reviewed_after_seq"] == target2["pending_after_seq"], state2
        print("PASS oversized newest evidence keeps older evidence and counts an unfittable event as seen")

        # Oversized metadata is trimmed to budget instead of deferring forever.
        row3 = store.project_add(uid, "metadata", "x" * 60000, 1, ask="goal " + "g" * 60000)
        pid3, worker3 = row3["id"], row3["chat_id"]
        store.project_begin_turn(pid3, 1, 1)
        store.events_append(worker3, "assistant_message", {"text": "marker done"})
        for _ in range(3):
            store.project_supervision_finish_round(uid, pid3, worker3)
        calls3 = []
        client.chat = lambda cfg, messages: (calls3.append(messages), {"content": '{"verdict":"ok"}'})[1]
        try:
            reviewer3 = PeriodicReviewer(Engine(store, None, None))
            reviewer3.tick(threading.Event())
            for thread in list(reviewer3.threads.values()):
                thread.join(3)
                assert not thread.is_alive()
        finally:
            client.chat = original
        assert len(calls3) == 1
        meta_prompt = json.loads(calls3[0][-1]["content"])
        assert meta_prompt.get("metadata_note") and "marker done" in json.dumps(meta_prompt)
        print("PASS oversized review metadata is trimmed to the context budget")

        # A budget too small for the system prompt must fail instead of
        # spinning in the metadata trim loop.
        moderate = {"title": "t" * 200, "goal": "g" * 5000, "scope": "s" * 5000,
                    "todo_context": "c" * 2000, "prior_verdict": "v" * 500}
        for window in (4096, 5632):
            cfg = {"context_window": window, "max_output_tokens": 4096,
                   "compact_margin_tokens": 1024}
            try:
                _review_messages(store, target, cfg, dict(moderate))
            except ValueError as exc:
                assert "does not fit" in str(exc), exc
            else:
                raise AssertionError(f"window {window} must refuse instead of hanging")
        print("PASS tiny review budgets terminate and report metadata does not fit")

        # Reserving room for metadata_note and evidence keys lets trimmed
        # metadata fit the window instead of being refused every time.
        cfg = {"context_window": 8192, "max_output_tokens": 4096,
               "compact_margin_tokens": 1024}
        messages, cursor = _review_messages(store, target, cfg, dict(moderate))
        prompt = json.loads(messages[-1]["content"])
        assert prompt.get("metadata_note"), prompt
        assert cursor == target["pending_after_seq"]
        used = sum(len(m["content"]) for m in messages)
        assert used <= (8192 - 4096 - 1024) * 2, used
        print("PASS trimmed metadata reserves note and evidence keys and fits")

        # An event larger than the whole evidence allowance is counted as
        # seen rather than freezing the cursor forever.
        row4 = store.project_add(uid, "unfittable", "scoped goal", 1)
        pid4, worker4 = row4["id"], row4["chat_id"]
        store.project_begin_turn(pid4, 1, 1)
        store.events_append(worker4, "tool_result", {"output": "y" * 7000})
        store.events_append(worker4, "assistant_message", {"text": "later"})
        for _ in range(3):
            store.project_supervision_finish_round(uid, pid4, worker4)
        target4, = [e for e in store.project_supervision_due(100) if e["project_id"] == pid4]
        cfg4 = {"context_window": 8192, "max_output_tokens": 4096,
                "compact_margin_tokens": 1024}
        messages, cursor = _review_messages(store, target4, cfg4,
                                            {"title": "t", "goal": "g", "scope": "s",
                                             "todo_context": "", "prior_verdict": None})
        prompt = json.loads(messages[-1]["content"])
        assert cursor == target4["pending_after_seq"], (cursor, target4)
        assert prompt["evidence"]["omitted_count"] >= 1, prompt["evidence"]
        print("PASS unfittable event counted as seen advances the review cursor")
    print("TOTAL 1 FAIL 0")


if __name__ == "__main__":
    main()
