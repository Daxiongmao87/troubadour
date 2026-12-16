"""Exercise routing for the real reviewer with synthetic model endpoints."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentcore import client  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402
from server.project_periodic import PeriodicReviewer  # noqa: E402

MAIN, SUB = "http://main.test/v1", "http://sub.test/v1"
MAIN_KEY, SUB_KEY = "fixture-main-key", "fixture-subagent-key"


def exercise(path, *, account="", override="", configured=True, question=False,
             sub_error=None):
    store = Store(str(path))
    uid = store.create_user("review-route@example.test", "test passphrase")
    settings = {"base_url": MAIN, "model": "main-model", "api_key": MAIN_KEY,
                "project_routing": account}
    if configured:
        settings.update(subagent_base_url=SUB, subagent_model="sub-model", subagent_api_key=SUB_KEY)
    store.settings_put(uid, settings)
    row = store.project_add(uid, "review routing", f"goal {MAIN_KEY} {SUB_KEY}" if configured else "goal", 1)
    pid, worker = row["id"], row["chat_id"]
    store.project_set(pid, {"model_routing": override})
    store.project_begin_turn(pid, 1, 1)
    if question:
        store.project_ask(uid, pid, worker, "Can I proceed?", True)
    else:
        for _ in range(3):
            store.project_supervision_finish_round(uid, pid, worker)
    due = store.project_questions_due if question else store.project_supervision_due
    entry, = due(time.time())
    calls = []

    def chat(cfg, messages):
        calls.append((cfg["base_url"], cfg.get("_overflow", {}).get("base_url")))
        assert cfg["_priority"] == "background"
        assert MAIN_KEY not in str(messages) and SUB_KEY not in str(messages)
        if cfg["base_url"] == SUB and sub_error:
            raise client.LLMError(sub_error)
        return {"content": json.dumps({"verdict": "OK", "guidance": "Continue."})}

    with patch.object(client, "chat", side_effect=chat):
        PeriodicReviewer(Engine(store, None, None)).run(entry, threading.Event())
    if question:
        done = store.project_questions(uid, pid)[0]["answer"] == "Continue."
    else:
        done = store.project_supervision_state(uid, pid)["reviewed_round"] == entry["pending_round"]
    return calls, done


def main():
    cases = (
        ("account main", dict(account="main"), [(MAIN, None)], True),
        ("main override", dict(account="subagent", override="main", question=True), [(MAIN, None)], True),
        ("subagent override", dict(account="main", override="subagent", question=True), [(SUB, None)], True),
        ("automatic separate", {}, [(SUB, None)], True),
        ("automatic main", dict(configured=False), [(MAIN, None)], True),
        ("unconfigured subagent", dict(configured=False, override="subagent"), [], False),
        ("overflow", dict(override="overflow"), [(MAIN, SUB)], True),
        ("explicit fallback", dict(override="fallback", question=True, sub_error="network error: refused"),
         [(SUB, None), (MAIN, None)], True),
        ("no implicit fallback", dict(sub_error="network error: refused"), [(SUB, None)], False),
        ("no fallback on throttling", dict(override="fallback", sub_error="LLM HTTP 429 busy"),
         [(SUB, None)], False),
    )
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for i, (name, options, expected_calls, expected_done) in enumerate(cases):
            result = exercise(Path(tmp) / f"{i}.db", **options)
            passed = result == (expected_calls, expected_done)
            failed += not passed
            print(f"{'PASS' if passed else 'FAIL'} {name}: {result}")
    print(f"TOTAL {len(cases)} FAIL {failed}")
    return failed != 0


if __name__ == "__main__":
    sys.exit(main())
