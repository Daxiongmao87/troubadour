"""Normal chat delegates and resumes through the real loop and one-slot gate."""

from __future__ import annotations
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["TROUBADOUR_SUBAGENT_ENABLED"] = "true"
os.environ["TROUBADOUR_ENV_FILE"] = ""
sys.path.insert(0, os.getcwd())
from agentcore import client, llm_gate, loop, tools  # noqa: E402
from server.db import Store  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)


class Sandbox:
    def get_takeover(self, _uid):
        return False


def run(fail):
    label = "failure" if fail else "success"
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "sub.db"))
        uid = store.create_user("sub@probe.test", "pass-123")
        parent = store.assistant_chat(uid)
        secret = "PARENT_ONLY_9D8406"
        sent = "CHILD_TASK_ONLY_3532AB"
        question = "Choose a specialist to perform one bounded task."
        task = (
            "Analyze this isolated synthetic work item without using other chat history: "
            + sent
        )
        store.events_append(parent, "user_message", {"text": secret})
        store.events_append(
            parent, "assistant_message", {"text": "Parent historical answer"}
        )
        store.events_append(parent, "user_message", {"text": question})
        requests = []

        def emit(t, p):
            store.events_append(parent, t, p)

        def fake(cfg, messages, schemas=None, on_delta=None, max_tokens=None):
            # only _chat_request is replaced: real client.chat gate stays.
            requests.append(
                {
                    "depth": cfg.get("_depth"),
                    "id": cfg["_chat_id"],
                    "messages": json.loads(json.dumps(messages)),
                    "names": [s["function"]["name"] for s in schemas or []],
                    "priority": cfg.get("_priority"),
                    "gate": cfg.get("_gate_call_id"),
                }
            )
            if len(requests) == 1:
                return {
                    "content": "Delegating the bounded task.",
                    "tool_calls": [
                        {
                            "id": "delegate",
                            "name": "subagent.spawn",
                            "arguments": json.dumps({"task": task}),
                        }
                    ],
                    "usage": {},
                }
            if cfg.get("_depth") == 1:
                if fail:
                    raise client.LLMError("LLM HTTP 502: scripted child failure")
                reply = (
                    ("child evidence " + sent)
                    if any(
                        m.get("role") == "user" and m.get("content") == task
                        for m in messages
                    )
                    else "child did not receive task"
                )
                return {"content": reply, "tool_calls": [], "usage": {}}
            evidence = next(
                (
                    m.get("content", "")
                    for m in messages
                    if m.get("tool_call_id") == "delegate"
                ),
                "",
            )
            good = (
                ("ok=False" in evidence and "scripted child failure" in evidence)
                if fail
                else ("ok=True" in evidence and "child evidence " + sent in evidence)
            )
            return {
                "content": (
                    "parent acknowledged " + label
                    if good
                    else "parent has no usable result"
                ),
                "tool_calls": [],
                "usage": {},
            }

        orig = client._chat_request
        cfg = {
            "base_url": "http://subagent-fixture/v1",
            "model": "fixture",
            "api_key": "test",
            "vision": "off",
            "policy": "standard",
            "context_window": 24000,
            "_priority": "user",
            "_llm_limits": {"http://subagent-fixture/v1": 1},
        }
        token = object()
        llm_gate.turn_begin(token, cfg["base_url"])
        client._chat_request = fake
        try:
            loop.run_turn(
                uid,
                parent,
                question,
                store=store,
                sandbox=Sandbox(),
                cfg=cfg,
                emit=emit,
                gate=lambda *_: "deny",
            )
        finally:
            client._chat_request = orig
            llm_gate.turn_end(token)
        child_req = next((r for r in requests if r["depth"] == 1), {})
        child = child_req.get("id")
        child_events = store.events_after(child, 0) if child else []
        pr_events = store.events_after(parent, 0)
        child_text = json.dumps(child_req.get("messages", []))
        user_rows = [
            m.get("content")
            for m in child_req.get("messages", [])
            if m["role"] == "user"
        ]
        result_rows = [
            e["payload"]
            for e in pr_events
            if e["type"] == "tool_result" and e["payload"].get("call_id") == "delegate"
        ]
        check(
            label + ": one-slot gated parent-child-parent completes",
            len(requests) == 3
            and [r["depth"] for r in requests] == [0, 1, 0]
            and len({r["gate"] for r in requests}) == 3
            and all(r["priority"] == "user" for r in requests),
            f"requests={[(r['depth'], r['id'], r['gate']) for r in requests]}",
        )
        check(
            label + ": tool announced in parent schemas and child chat distinct",
            "subagent.spawn" in requests[0]["names"]
            and child != parent
            and store.chat_get(uid, child)["internal"],
        )
        check(
            label + ": full child task delivered exactly",
            user_rows == [task],
            repr(user_rows),
        )
        check(
            label + ": child request excludes parent transcript-only sentinel",
            secret not in child_text and question not in child_text,
        )
        check(
            label + ": durable full task event",
            [
                e["payload"].get("text")
                for e in child_events
                if e["type"] == "user_message"
            ]
            == [task],
        )
        check(
            label + ": parent result links child and reports expected outcome",
            len(result_rows) == 1
            and result_rows[0]["ok"] is (not fail)
            and f"[agent chat {child}]" in result_rows[0]["output"]
            and (
                ("scripted child failure" if fail else "child evidence " + sent)
                in result_rows[0]["output"]
            ),
            repr(result_rows)[:200],
        )
        check(
            label + ": parent answer depends on real result",
            any(
                e["type"] == "assistant_message"
                and e["payload"].get("text") == "parent acknowledged " + label
                for e in pr_events
            ),
        )
        check(
            label + ": child closes with expected terminal row",
            bool(child_events)
            and child_events[-1]["type"] == ("error" if fail else "assistant_message"),
        )
        check(
            label + ": child cannot spawn another child",
            "subagent.spawn" not in child_req.get("names", []),
        )
        before = len(store.chats_list(uid, include_internal=True))
        # A model can fabricate a call even when its schema is absent.
        original = tools._subagent
        try:
            tools._subagent = lambda *_: (True, "unexpected nested dispatch")
            ok, output = tools.execute(
                uid,
                "subagent.spawn",
                {"task": "nested task"},
                store,
                Sandbox(),
                {"_delegated_child": True},
                child,
            )
        finally:
            tools._subagent = original
        check(
            label + ": fabricated nested call refused before dispatch",
            not ok
            and "nested" in output.lower()
            and len(store.chats_list(uid, include_internal=True)) == before,
        )
        store._conn.close()


if __name__ == "__main__":
    run(False)
    run(True)
    print(f"TOTAL {len(results)} FAIL {results.count(False)}")
    sys.exit(0 if all(results) else 1)
