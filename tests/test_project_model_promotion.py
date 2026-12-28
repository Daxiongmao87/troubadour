"""The live worker round boundary consumes a genuine manager promotion decision."""
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client
from server.db import Store
from server.engine import Engine
from server.project_periodic import PeriodicReviewer


class Manager:
    def ensure(self, uid):
        return {"mode": "stub"}

    def get_takeover(self, uid):
        return False


class Hub:
    def publish(self, chat_id, event):
        pass

    def count(self, chat_id):
        return 0


def run_case(default, enabled, valid, *, read=True, revoke=False, configured=True):
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "db"))
        uid = store.create_user("worker@test.example", "fixture")
        store.settings_put(uid, {"base_url": "http://main.test/v1", "model": "primary",
                                 "subagent_base_url": "http://sub.test/v1" if configured else "",
                                 "subagent_model": "secondary" if configured else "",
                                 "api_key": "fixture-main-secret", "subagent_api_key": "fixture-sub-secret" if configured else "",
                                 "project_worker_default": default, "project_promotion": enabled,
                                 "cross_chat_reads": read, "context_window": 32768, "vision": "off"})
        p = store.project_add(uid, "fix scoped check", "verify the fixture", 1)
        pid, chat = p["id"], p["chat_id"]
        engine = Engine(store, Manager(), Hub())
        reviewer = PeriodicReviewer(engine)
        stop = threading.Event()
        calls, decisions, errors = [], [], []
        complete_round = store.project_supervision_finish_round

        def finish(*args):
            complete_round(*args)
            due = store.project_supervision_due(time.time())
            if due and not decisions:
                reviewer.run(due[0], stop)

        def fake(cfg, messages, *args, **kwargs):
            if cfg["_chat_id"] != chat:
                try:
                    prompt = json.loads(messages[-1]["content"])
                    seqs = [e["seq"] for e in prompt.get("evidence", {}).get("events", [])
                            if e["kind"] == "assistant_progress"]
                    decisions.append((cfg["model"], bool(prompt.get("promotion")), seqs))
                    if revoke:
                        store.settings_put(uid, {"project_promotion": False})
                    return {"content": json.dumps({"verdict": "Observed repeated unsuccessful work.",
                            "guidance": "", "interval_turns": None,
                            "promotion": {"reason": "Repeated failed checks", "evidence_seq": seqs[-1] if valid and seqs else 99999}})}
                except Exception as exc:
                    errors.append(exc)
                    raise
            calls.append((cfg["model"], cfg.get("base_url"),
                          [m.get("tool_call_id") for m in messages if m.get("role") == "tool"]))
            if len(calls) <= 3:
                return {"content": "I still cannot finish this check.",
                        "tool_calls": [{"id": f"check-{len(calls)}", "name": "chat.attachments",
                                        "arguments": "{}"}], "usage": {}}
            return {"content": "preserved progress [project: continue]", "tool_calls": [], "usage": {}}

        with patch.object(store, "project_supervision_finish_round", side_effect=finish), \
                patch.object(client, "chat", side_effect=fake):
            engine._project_tick(p)
            until = time.monotonic() + 20
            while engine.is_busy(chat) or pid in engine._project_live:
                assert time.monotonic() < until, "worker did not settle"
                time.sleep(.01)
        assert not errors, errors
        assert len(calls) == 4, calls
        start = "secondary" if configured and default == "subagent" else "primary"
        expected = enabled and valid and read and not revoke and start == "secondary"
        assert [c[0] for c in calls] == [start] * 3 + ["primary" if expected else start], calls
        assert calls[-1][2] == ["check-1", "check-2", "check-3"], calls
        run = store.project_model_run(uid, pid, p["stint"])
        assert bool(run["promotion_reason"]) == expected, run
        assert decisions and decisions[0][1] == bool(enabled and read and start == "secondary"), decisions
        if expected:
            assert decisions[0][0] == "primary" and run["worker_seq"] in decisions[0][2], decisions
        print("PASS", default, enabled, valid, read, revoke, configured, calls, decisions)


if __name__ == "__main__":
    run_case("subagent", True, True)
    run_case("subagent", False, True)
    run_case("subagent", True, False)
    run_case("subagent", True, True, read=False)
    run_case("subagent", True, True, revoke=True)
    run_case("main", True, True)
    run_case("subagent", True, True, configured=False)
