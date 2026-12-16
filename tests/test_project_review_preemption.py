"""Foreground preemption leaves periodic reviews and questions ready to resume."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentcore import client, llm_gate  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402
from server.project_periodic import PeriodicReviewer  # noqa: E402


def check_resume(path, question):
    store = Store(str(path))
    uid = store.create_user("review-preemption@example.test", "test passphrase")
    store.settings_put(uid, {"base_url": "http://example.test/v1", "model": "stub",
                             "subagent_api_key": "test-review-key"})
    row = store.project_add(uid, "preemptible review", "scoped goal", 1)
    pid, worker = row["id"], row["chat_id"]
    store.project_begin_turn(pid, 1, 1)
    if question:
        store.project_ask(uid, pid, worker, "Should I continue?", True)
    else:
        for _ in range(3):
            store.project_supervision_finish_round(uid, pid, worker)

    due = store.project_questions_due if question else store.project_supervision_due
    stop = threading.Event()
    reviewer = PeriodicReviewer(Engine(store, None, None))
    entry, = due(time.time())
    # The real transport/gate signal for a request cancelled to free a user slot.
    with patch.object(client, "chat", side_effect=llm_gate.Preempted), \
            patch.object(config, "BACKGROUND_BACKOFF_S", 3600):
        reviewer.run(entry, stop)
    assert due(time.time()) == [entry], "preemption must not defer or settle the request"
    manager = store.internal_channel(uid, f"Project {pid} supervision")
    assert store.events_after(manager) == [] and store.events_after(store.assistant_chat(uid)) == []
    if question:
        assert not store.project_due(), "the worker must still await its answer"

    output = {"content": json.dumps({"verdict": "Reviewed.", "guidance": "Continue."})}
    with patch.object(client, "chat", return_value=output) as chat:
        reviewer.tick(stop)
        for thread in list(reviewer.threads.values()):
            thread.join(5)
            assert not thread.is_alive()
        assert chat.call_count == 1
    assert not due(time.time())
    if question:
        assert store.project_questions(uid, pid)[0]["answer"] == "Continue."
    else:
        assert store.project_supervision_state(uid, pid)["reviewed_round"] == entry["pending_round"]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        for question in (False, True):
            check_resume(Path(tmp) / f"{question}.db", question)
            print(f"PASS preempted {'worker question' if question else 'periodic review'} resumes next tick")
    print("TOTAL 2 FAIL 0")


if __name__ == "__main__":
    main()
