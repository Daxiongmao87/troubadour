"""Worker asks in its own chat. Answers survive restarts and never grant acceptance."""
import json
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client, project_tools  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402
from server.project_periodic import PeriodicReviewer  # noqa: E402
from test_project_rounds import Hub, Sandbox  # noqa: E402


def check(ok, label):
    assert ok, label
    print("PASS", label)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "state.db")
        config.UPLOAD_ROOT = str(Path(tmp) / "uploads")
        store = Store(path)
        uid = store.create_user("worker@example.invalid", secrets.token_urlsafe())
        store.settings_put(uid, {"base_url": "http://example.invalid/v1", "model": "main",
                                 "subagent_model": "worker", "context_window": 32768, "vision": "off"})
        row = store.project_add(uid, "questions", "test scope", 1)
        pid, chat = row["id"], row["chat_id"]
        main_chat = store.assistant_chat(uid)
        before = store.events_last_seq(main_chat)
        engine = Engine(store, Sandbox(), Hub())
        check("project.ask_manager" in project_tools.NAMES, "explicit worker question")
        cfg = {"_project": pid, "_engine": engine}
        check(not project_tools.execute("project.ask_manager", uid, {"question": "x", "wait": True},
                                        store, cfg, main_chat)[0], "cannot impersonate worker")
        seen = []
        replies = []
        manager_inputs = []
        batch = []
        marker = secrets.token_hex(16)
        asked = []
        from agentcore.streaming import StreamRound
        chunks = []
        stream = StreamRound(lambda kind, data: chunks.append(data), lambda: None)
        stream.tool_delta(0, "", marker)
        stream.tool_delta(0, "project.ask_manager", marker)
        stream.end()
        check(not chunks, "no provisional manager question text")
        check(marker not in str(project_tools.safe_question_call({"arguments": marker}, cfg)),
              "malformed questions retain no raw input")

        def fake(cfg, messages, schemas=None, **kw):
            assert cfg["_priority"] == "background" and cfg["model"] == "worker"
            if schemas is None:
                prompt = json.loads(messages[-1]["content"])
                manager_inputs.append(str(messages))
                replies.append(prompt["request_id"])
                return {"content": json.dumps({"verdict": "checked", "guidance": "answer " + prompt["question"]})}
            asked.append(len(asked))
            if not batch:
                batch.append(True)
                return {"tool_calls": [{"id": key, "name": "project.ask_manager",
                        "arguments": json.dumps({"question": key + " password=" + marker, "wait": True})} for key in ("A", "B")]}
            if not seen:
                check([m.get("tool_call_id") for m in messages if m.get("role") == "tool"
                       and "blocking question on its own" in m["content"]] == ["A", "B"],
                      "batched blocking questions get paired errors without suspending")
            seen.append(str(messages))
            if len(seen) <= 2:
                return {"tool_calls": [{"id": str(len(seen)), "name": "project.ask_manager",
                        "arguments": json.dumps({"question": f"Q{len(seen)} token={marker}", "wait": len(seen) == 2})}]}
            return {"content": "[project: continue]"}

        original = client.chat
        client.chat = fake
        try:
            engine._project_turn(row, 0, threading.Event())
            check(len(seen) == 2, "nonblocking continues and blocking releases the worker")
            check(len(asked) == 3 and len(store.project_questions(uid, pid)) == 2
                  and not replies, "the blocking question ends inference before a manager reply")
            events = store.events_after(chat, 0)
            check(marker not in json.dumps(store.project_questions(uid, pid))
                  and marker not in json.dumps(events) and marker not in str(seen)
                  and "[REDACTED]" in json.dumps(events), "stored requests, transcript and replay redact secrets")
            store = Store(path)
            engine = Engine(store, Sandbox(), Hub())
            check(store.project_get(pid)["status"] == "running", "manager question is not a user approval")
            check(not store.project_due(time.time() + 1), "restart respects pending question")
            reviewer = PeriodicReviewer(engine)
            stop = threading.Event()
            entry = store.project_questions_due(time.time())[0]
            reviewer.run(entry, stop)
            reviewer.run(entry, stop)
            check(len(replies) == 1, "stale reviewer does not repeat an answer")
            check(not store.project_due(time.time() + 1), "earlier reply cannot release a later wait")
            reviewer.tick(stop)
            for thread in list(reviewer.threads.values()):
                thread.join(5)
                assert not thread.is_alive()
            check(len(set(replies)) == 2, "two independent responses")
            check(all(marker not in request and "[REDACTED]" in request for request in manager_inputs),
                  "both manager calls received redacted questions")
            check(len(store.project_due(time.time() + 1)) == 1, "last answer resumes project")
            # Run the production scheduler for one wake. Capture the real
            # worker thread so the test can join it without a timing guess.
            launched = []
            start = threading.Thread.start

            def track(thread):
                launched.append(thread)
                start(thread)

            with patch.object(stop, "wait", side_effect=[False, True]), \
                    patch.object(threading.Thread, "start", track), \
                    patch.object(config, "PROJECT_ENABLED", True):
                engine.project_loop(stop)
                for thread in launched:
                    thread.join()
            check(bool(launched), "scheduler restarts the worker after the last blocking answer")
            check(len(seen) == 3 and "answer Q1" in seen[-1] and "answer Q2" in seen[-1],
                  "both answers reach the same worker")
            check(store.events_last_seq(main_chat) == before, "no main-chat notices")
            check(not Store(path).project_supervision_guidance(uid, pid, chat), "no duplicate injection")
            check(store.project_get(pid)["status"] == "running", "no implicit project acceptance")
            check(not store.project_questions(uid + 1, pid), "foreign audit denied")
            request = store.project_ask(uid, pid, chat, "Q3", True)
            store.project_set(pid, {"status": "waiting", "next_check_at": 0})
            reviewer.run(store.project_questions_due(time.time())[0], stop)
            check(store.project_questions(uid, pid)[-1]["answer"] == "answer Q3"
                  and replies[-1] == request, "manager can still answer during an approval wait")
            check(store.project_get(pid)["status"] == "waiting" and not store.project_due(),
                  "manager reply cannot bypass a separate approval")
        finally:
            client.chat = original


if __name__ == "__main__":
    main()
