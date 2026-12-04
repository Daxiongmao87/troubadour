"""Regression suite for gh #42: capability-aware generation budgets and
intelligent finish_reason=length recovery.

Red-before-fix pins for every defect targeted by #42:
1. Model capability discovery reads both context window and output limit from
   /models without fabricating limits when absent.
2. Arbitrary hardcoded max_tokens caps (150 in project_attention, 220 in
   feed_notifications) are removed so reasoning models do not starve.
3. Reasoning-only finish_reason=length exhaustion changes request conditions
   (never blinds-retries an identical request) and recovers without leaking
   private reasoning into user errors.
4. Restrictive max_tokens budget lifts within supported capacity on length hit.
5. Tight context window on finish_reason=length triggers compaction before retry.
6. Partial output on finish_reason=length resumes cleanly and stitches text;
   unrecoverable continuation preserves accumulated output.
7. Incomplete tool call arguments on finish_reason=length are NEVER executed,
   and previously completed side-effectful tools are NEVER replayed.
8. Provider hard limit halts cleanly after bounded condition-changing recovery.
9. Empty stop responses are handled distinctly from finish_reason=length.
10. Long productive tool chains (25+ steps) succeed without arbitrary turn
    ceilings, while non-progressing identical failure loops halt cleanly.
11. Cancellation (_stop) halts recovery/continuation immediately.
12. Background failures in internal channels stay internal per #38.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="tb42-"))
os.environ.update(
    TROUBADOUR_ENV_FILE="",
    TROUBADOUR_DB_PATH=str(TMP / "d.db"),
    TROUBADOUR_SANDBOX_ROOT=str(TMP / "sand"),
    TROUBADOUR_UPLOAD_ROOT=str(TMP / "up"),
    TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS="127.0.0.1,localhost",
)

from agentcore import client, loop, tools  # noqa: E402
from server import feed_notifications, project_attention  # noqa: E402
from server.bus import Hub  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


class StubSandbox:
    def __init__(self):
        self.commands: list[str] = []

    def ensure(self, uid):
        return None

    def get_takeover(self, uid):
        return False

    def run(self, uid, cmd, stdin=None):
        self.commands.append(cmd)
        return {"rc": 0, "out": f"ran:{len(self.commands)}:{cmd[:40]}", "err": ""}


def make_store(name: str):
    st = Store(str(TMP / f"{name}.db"))
    uid = st.create_user(f"{name}@example.test", "secret-pass-1")
    st.settings_put(uid, {"base_url": "http://127.0.0.1:9/v1", "model": "m",
                          "policy": "standard"})
    return st, uid


def run_chat_turn(store, uid, chat_id, text, fake_chat, *, cfg_extra=None,
                  sandbox=None, stop_ev=None):
    evs: list[tuple[str, dict]] = []
    store.events_append(chat_id, "user_message", {"text": text})

    def emit(t, p):
        evs.append((t, p))
        store.events_append(chat_id, t, p)

    cfg = {
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": "sk-test",
        "model": "test-model",
        "policy": "standard",
        "vision": "off",
        "compact_enabled": True,
        "context_window": 32768,
        "timeout": 30,
        "_priority": "user",
    }
    if stop_ev is not None:
        cfg["_stop"] = stop_ev
    if cfg_extra:
        cfg.update(cfg_extra)

    orig_chat = client.chat
    client.chat = fake_chat
    try:
        loop.run_turn(
            uid, chat_id, text,
            store=store,
            sandbox=sandbox or StubSandbox(),
            cfg=cfg,
            emit=emit,
            gate=lambda *a: "allow",
        )
    finally:
        client.chat = orig_chat
    return evs


# --- 1. Capability discovery (/models) ---------------------------------------
def test_capability_discovery():
    class ModelsHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.endswith("/models"):
                body = json.dumps({
                    "data": [
                        {"id": "cap-model", "max_model_len": 131072,
                         "max_output_tokens": 16384},
                        {"id": "nested-model", "meta": {"n_ctx": 65536},
                         "top_provider": {"max_completion_tokens": 8192}},
                        {"id": "unknown-model"},
                    ]
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), ModelsHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        has_fn = hasattr(client, "discover_capabilities")
        if not has_fn:
            check("1a discover_capabilities exists and discovers context+output limits",
                  False, "client.discover_capabilities missing")
            check("1b unknown model returns None limits without fabricating",
                  False, "client.discover_capabilities missing")
            return
        client.reset_window_cache()
        base = f"http://127.0.0.1:{port}/v1"
        c1 = client.discover_capabilities({"base_url": base, "model": "cap-model"})
        c2 = client.discover_capabilities({"base_url": base, "model": "nested-model"})
        c3 = client.discover_capabilities({"base_url": base, "model": "unknown-model"})
        check("1a discover_capabilities reads top-level and nested window+output caps",
              c1 == {"context_window": 131072, "max_output_tokens": 16384,
                     "vision": None}
              and c2 == {"context_window": 65536, "max_output_tokens": 8192,
                         "vision": None},
              f"c1={c1} c2={c2}")
        check("1b unknown model returns None limits without fabricating",
              c3 == {"context_window": None, "max_output_tokens": None,
                    "vision": None},
              f"c3={c3}")
    finally:
        srv.shutdown()


# --- 2. Removed arbitrary max_tokens caps in background callers --------------
def test_background_callers_no_arbitrary_caps():
    seen_attention: list[dict] = []
    seen_feed: list[dict] = []
    orig_chat = client.chat

    def fake_attention_chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        seen_attention.append({"cfg": dict(cfg), "max_tokens": max_tokens})
        return {
            "content": json.dumps({
                "notify": True, "target": "manager",
                "important": True, "text": "Milestone reached."
            }),
            "reasoning": "Thought carefully over 400 tokens before deciding.",
            "tool_calls": [],
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 100, "completion_tokens": 420},
        }

    def fake_feed_chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        seen_feed.append({"cfg": dict(cfg), "max_tokens": max_tokens})
        return {
            "content": json.dumps({
                "sentences": [{"text": "Release 2.0 shipped.", "items": [1]}]
            }),
            "reasoning": "Weighed all sources over 500 reasoning tokens.",
            "tool_calls": [],
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 200, "completion_tokens": 550},
        }

    try:
        client.chat = fake_attention_chat
        verdict = project_attention.decide(
            {"base_url": "http://127.0.0.1:9/v1", "model": "m",
             "proactive": "all", "paused": False, "timeout": 300},
            {"review_reason": "done-claimed", "last_report": "All checks passed.",
             "prev_report": "", "stint": 1},
        )
        check("2a project_attention drops arbitrary max_tokens=150 and timeout=10",
              verdict == ("Milestone reached.", True)
              and bool(seen_attention)
              and seen_attention[0]["max_tokens"] is None
              and seen_attention[0]["cfg"].get("timeout", 0) >= 30,
              f"verdict={verdict} seen={seen_attention}")

        client.chat = fake_feed_chat
        body = feed_notifications._compose(
            {"base_url": "http://127.0.0.1:9/v1", "model": "m"},
            [{"title": "Rel 2.0", "body": "Shipped today.",
              "sources": [{"url": "https://example.test/rel"}]}],
        )
        check("2b feed_notifications drops arbitrary max_tokens=220",
              "Release 2.0 shipped." in body
              and bool(seen_feed)
              and seen_feed[0]["max_tokens"] is None,
              f"seen={seen_feed} body={body[:80]}")
    finally:
        client.chat = orig_chat


# --- 3. Reasoning-only exhaustion changes request conditions & recovers ------
def test_reasoning_exhaustion_recovery():
    store, uid = make_store("reason")
    cid = store.chat_create(uid, "Project Report")["id"]
    calls: list[dict] = []

    def fake_chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        snap = json.loads(json.dumps(messages, default=str))
        calls.append({"messages": snap, "max_tokens": max_tokens})
        if len(calls) == 1:
            return {
                "content": None,
                "reasoning": "SECRET_PRIVATE_THOUGHT_TOKEN_XYZ " * 50,
                "tool_calls": [],
                "finish_reason": "length",
                "usage": {
                    "prompt_tokens": 500,
                    "completion_tokens": 4096,
                    "completion_tokens_details": {"reasoning_tokens": 4096},
                },
            }
        # Only succeed if the retry actually changed conditions (different
        # messages or higher/cleared max_tokens) instead of a blind replay!
        same_msgs = calls[1]["messages"] == calls[0]["messages"]
        same_cap = calls[1]["max_tokens"] == calls[0]["max_tokens"]
        if same_msgs and same_cap:
            return {
                "content": None,
                "reasoning": "still looping identically",
                "tool_calls": [],
                "finish_reason": "length",
                "usage": {"prompt_tokens": 500, "completion_tokens": 4096},
            }
        return {
            "content": "Project report complete: all checks passed.",
            "reasoning": "concise check",
            "tool_calls": [],
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 520, "completion_tokens": 80},
        }

    evs = run_chat_turn(store, uid, cid, "Report project status", fake_chat)
    msgs = [p["text"] for t, p in evs if t == "assistant_message"]
    errs = [p["text"] for t, p in evs if t == "error"]
    changed = (len(calls) == 2 and (
        calls[1]["messages"] != calls[0]["messages"]
        or calls[1]["max_tokens"] != calls[0]["max_tokens"]
    ))
    check("3a reasoning exhaustion changes request conditions instead of blind retry",
          changed, f"calls={len(calls)} same_msgs={len(calls)==2 and calls[1]['messages']==calls[0]['messages']}")
    check("3b reasoning exhaustion recovers cleanly with final content and no error",
          msgs == ["Project report complete: all checks passed."] and not errs,
          f"msgs={msgs} errs={errs}")


# --- 4. Restrictive max_tokens adjusted within supported capacity ------------
def test_restrictive_max_tokens_raised():
    store, uid = make_store("liftcap")
    cid = store.chat_create(uid, "Lift Cap")["id"]
    calls: list[dict] = []

    def fake_chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        calls.append({"max_tokens": max_tokens, "messages": json.loads(json.dumps(messages, default=str))})
        if len(calls) == 1:
            return {
                "content": None,
                "reasoning": "thinking...",
                "tool_calls": [],
                "finish_reason": "length",
                "usage": {"prompt_tokens": 400, "completion_tokens": 256},
            }
        if max_tokens is None or max_tokens > 256:
            return {
                "content": "Recovered after lifting budget.",
                "reasoning": None,
                "tool_calls": [],
                "finish_reason": "stop",
                "usage": {"prompt_tokens": 400, "completion_tokens": 40},
            }
        return {"content": None, "reasoning": "capped", "tool_calls": [],
                "finish_reason": "length", "usage": {"prompt_tokens": 400, "completion_tokens": 256}}

    evs = run_chat_turn(
        store, uid, cid, "Explain briefly", fake_chat,
        cfg_extra={"max_tokens": 256, "context_window": 32768,
                   "max_output_tokens_detected": 8192},
    )
    msgs = [p["text"] for t, p in evs if t == "assistant_message"]
    lifted = (len(calls) == 2 and calls[0]["max_tokens"] == 256
              and (calls[1]["max_tokens"] is None or calls[1]["max_tokens"] > 256))
    check("4 restrictive max_tokens is raised within supported capacity on finish_reason=length",
          lifted and msgs == ["Recovered after lifting budget."],
          f"caps={[c['max_tokens'] for c in calls]} msgs={msgs}")


# --- 5. Tight remaining context triggers compaction before retry -------------
def test_tight_context_compacts_on_length():
    store, uid = make_store("tightctx")
    cid = store.chat_create(uid, "Tight Context")["id"]
    for i in range(12):
        store.events_append(cid, "user_message", {"text": f"turn {i} " + "u" * 600})
        store.events_append(cid, "assistant_message", {"text": f"ans {i} " + "a" * 600})
    chat_calls: list[int] = []
    compacted_calls = [0]

    def fake_chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        if tools is None:
            compacted_calls[0] += 1
            return {
                "content": "<summary>## 1. Intent\nCompact memory of prior turns.</summary>",
                "reasoning": None, "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt_tokens": 1000, "completion_tokens": 60},
            }
        chat_calls.append(len(messages))
        if len(chat_calls) == 1:
            return {
                "content": None,
                "reasoning": "ran out of window",
                "tool_calls": [],
                "finish_reason": "length",
                "usage": {"prompt_tokens": 32200, "completion_tokens": 568},
            }
        return {
            "content": "Recovered after compaction freed context room.",
            "reasoning": None, "tool_calls": [], "finish_reason": "stop",
            "usage": {"prompt_tokens": 4000, "completion_tokens": 50},
        }

    evs = run_chat_turn(
        store, uid, cid, "Summarize next steps", fake_chat,
        cfg_extra={"context_window": 32768, "token_ratio": 3.5},
    )
    msgs = [p["text"] for t, p in evs if t == "assistant_message"]
    check("5 tight remaining context on finish_reason=length triggers compaction before retry",
          compacted_calls[0] >= 1 and len(chat_calls) == 2
          and chat_calls[1] < chat_calls[0]
          and msgs == ["Recovered after compaction freed context room."],
          f"compact={compacted_calls[0]} chat_lens={chat_calls} msgs={msgs}")


# --- 6. Partial output continuation + preservation on hard limit -------------
def test_partial_output_continuation():
    store, uid = make_store("partial")
    cid = store.chat_create(uid, "Partial Output")["id"]
    calls = [0]

    def fake_chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        calls[0] += 1
        if calls[0] == 1:
            return {
                "content": "Part one of the analysis. ",
                "reasoning": None, "tool_calls": [], "finish_reason": "length",
                "usage": {"prompt_tokens": 100, "completion_tokens": 4096},
            }
        return {
            "content": "Part two finishes cleanly.",
            "reasoning": None, "tool_calls": [], "finish_reason": "stop",
            "usage": {"prompt_tokens": 300, "completion_tokens": 60},
        }

    evs = run_chat_turn(store, uid, cid, "Write full analysis", fake_chat)
    msgs = [p["text"] for t, p in evs if t == "assistant_message"]
    check("6a partial output on finish_reason=length continues and stitches into one answer",
          calls[0] == 2 and len(msgs) == 1
          and "Part one of the analysis." in msgs[0]
          and "Part two finishes cleanly." in msgs[0],
          f"calls={calls[0]} msgs={msgs}")

    # Hard limit mid-continuation still preserves partial output
    cid2 = store.chat_create(uid, "Partial Hard Limit")["id"]
    calls2 = [0]

    def fake_hard(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        calls2[0] += 1
        if calls2[0] == 1:
            return {
                "content": "Preserved partial checkpoint.",
                "reasoning": None, "tool_calls": [], "finish_reason": "length",
                "usage": {"prompt_tokens": 100, "completion_tokens": 4096},
            }
        return {
            "content": None, "reasoning": "exhausted", "tool_calls": [],
            "finish_reason": "length",
            "usage": {"prompt_tokens": 300, "completion_tokens": 4096},
        }

    evs2 = run_chat_turn(store, uid, cid2, "Write long report", fake_hard)
    msgs2 = [p["text"] for t, p in evs2 if t == "assistant_message"]
    check("6b unrecoverable continuation preserves partial output rather than discarding it",
          calls2[0] == 2 and len(msgs2) == 1 and "Preserved partial checkpoint." in msgs2[0],
          f"calls={calls2[0]} msgs={msgs2}")


# --- 7. Incomplete tool calls & side-effect preservation ---------------------
def test_incomplete_tool_calls_and_side_effects():
    store, uid = make_store("inctool")
    cid = store.chat_create(uid, "Incomplete Tool")["id"]
    sb = StubSandbox()
    round_n = [0]
    exec_calls: list[tuple[str, dict]] = []
    orig_exec = tools.execute

    def spy_exec(user_id, name, args, store_, sandbox_, cfg_, chat_id_):
        exec_calls.append((name, dict(args)))
        return orig_exec(user_id, name, args, store_, sandbox_, cfg_, chat_id_)

    def fake_chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        round_n[0] += 1
        if round_n[0] == 1:
            # Round 1: legitimate side-effectful shell call
            return {
                "content": None, "reasoning": None,
                "tool_calls": [{"id": "c1", "name": "shell",
                                "arguments": json.dumps({"cmd": "echo side-effect-once"})}],
                "finish_reason": "tool_calls",
                "usage": {"prompt_tokens": 100, "completion_tokens": 30},
            }
        if round_n[0] == 2:
            # Round 2: cut off mid-arguments with finish_reason=length
            return {
                "content": None, "reasoning": None,
                "tool_calls": [{"id": "c2", "name": "fs.write",
                                "arguments": '{"path": "out.txt", "content": "unterminated...'}],
                "finish_reason": "length",
                "usage": {"prompt_tokens": 200, "completion_tokens": 4096},
            }
        # Round 3: verify tool_result for c2 mentions truncation/length, then finish
        return {
            "content": "Completed safely without replaying side effect.",
            "reasoning": None, "tool_calls": [], "finish_reason": "stop",
            "usage": {"prompt_tokens": 300, "completion_tokens": 40},
        }

    tools.execute = spy_exec
    try:
        evs = run_chat_turn(store, uid, cid, "Run and save", fake_chat, sandbox=sb)
    finally:
        tools.execute = orig_exec

    shell_runs = [c for c in exec_calls if c[0] == "shell"]
    fswrite_runs = [c for c in exec_calls if c[0] == "fs.write"]
    c2_res = [p for t, p in evs if t == "tool_result" and p.get("call_id") == "c2"]
    msgs = [p["text"] for t, p in evs if t == "assistant_message"]
    check("7a incomplete tool call on finish_reason=length is never executed and names length truncation",
          not fswrite_runs and bool(c2_res) and c2_res[0].get("ok") is False
          and "length" in str(c2_res[0].get("output", "")).lower(),
          f"fswrite={fswrite_runs} c2_res={c2_res}")
    check("7b completed side-effectful tool is preserved and never replayed",
          len(shell_runs) == 1 and msgs == ["Completed safely without replaying side effect."],
          f"shell_runs={shell_runs} msgs={msgs}")


# --- 8. Provider hard limit: bounded, secret/reasoning-free error ------------
def test_provider_hard_limit_privacy():
    store, uid = make_store("hardlim")
    cid = store.chat_create(uid, "Hard Limit")["id"]
    calls = [0]

    def fake_chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        calls[0] += 1
        return {
            "content": None,
            "reasoning": "PRIVATE_CHAIN_OF_THOUGHT_DO_NOT_LEAK sk-live-secret-999",
            "tool_calls": [],
            "finish_reason": "length",
            "usage": {
                "prompt_tokens": 400,
                "completion_tokens": 4096,
                "completion_tokens_details": {"reasoning_tokens": 4096},
            },
        }

    evs = run_chat_turn(store, uid, cid, "Compute", fake_chat)
    errs = [p["text"] for t, p in evs if t == "error"]
    all_non_thinking = " ".join(
        str(p.get("text", "")) for t, p in evs if t in ("error", "status", "assistant_message")
    )
    check("8 provider hard limit halts cleanly in bounded calls without leaking reasoning",
          calls[0] == 2 and len(errs) == 1 and "length" in errs[0].lower()
          and "PRIVATE_CHAIN_OF_THOUGHT_DO_NOT_LEAK" not in all_non_thinking
          and "sk-live-secret-999" not in all_non_thinking,
          f"calls={calls[0]} errs={errs}")


# --- 9. Empty stop is distinct from finish_reason=length ---------------------
def test_empty_stop_distinct():
    store, uid = make_store("emptystop")
    cid = store.chat_create(uid, "Empty Stop")["id"]
    calls: list[list] = []

    def fake_chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        calls.append(json.loads(json.dumps(messages, default=str)))
        if len(calls) == 1:
            return {"content": None, "reasoning": None, "tool_calls": [],
                    "finish_reason": "stop", "usage": {}}
        return {"content": "Clean stop answer.", "reasoning": None,
                "tool_calls": [], "finish_reason": "stop", "usage": {}}

    evs = run_chat_turn(store, uid, cid, "Hi", fake_chat)
    msgs = [p["text"] for t, p in evs if t == "assistant_message"]
    # Empty stop should NOT inject length-truncation continuation steer
    has_length_steer = any("length limit" in str(m.get("content", "")).lower()
                           for m in (calls[1] if len(calls) > 1 else []))
    check("9 empty stop handled distinctly from finish_reason=length",
          len(calls) == 2 and not has_length_steer and msgs == ["Clean stop answer."],
          f"calls={len(calls)} length_steer={has_length_steer} msgs={msgs}")


# --- 10. Long productive tasks succeed; runaway failure loops halt -----------
def test_long_task_and_runaway_loop():
    store, uid = make_store("longtask")
    cid = store.chat_create(uid, "Long Task")["id"]
    sb = StubSandbox()
    steps = [0]

    def fake_long(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        steps[0] += 1
        if steps[0] <= 25:
            return {
                "content": None, "reasoning": None,
                "tool_calls": [{"id": f"step-{steps[0]}", "name": "shell",
                                "arguments": json.dumps({"cmd": f"echo step {steps[0]}"})}],
                "finish_reason": "tool_calls",
                "usage": {"prompt_tokens": 200, "completion_tokens": 20},
            }
        return {
            "content": "Finished all 25 productive steps.",
            "reasoning": None, "tool_calls": [], "finish_reason": "stop",
            "usage": {"prompt_tokens": 600, "completion_tokens": 30},
        }

    evs = run_chat_turn(store, uid, cid, "Run 25 steps", fake_long, sandbox=sb)
    msgs = [p["text"] for t, p in evs if t == "assistant_message"]
    check("10a long productive task (25 steps) completes without arbitrary turn ceiling",
          steps[0] == 26 and msgs == ["Finished all 25 productive steps."],
          f"steps={steps[0]} msgs={msgs}")

    # Runaway identical failing tool loop halts cleanly instead of spinning forever
    cid2 = store.chat_create(uid, "Runaway")["id"]
    bad_steps = [0]

    def fake_runaway(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        bad_steps[0] += 1
        if bad_steps[0] > 12:
            # Safety guard for pre-fix RED run so the test itself terminates
            return {"content": "UNBOUNDED_SPIN_DETECTED", "reasoning": None,
                    "tool_calls": [], "finish_reason": "stop", "usage": {}}
        return {
            "content": None, "reasoning": None,
            "tool_calls": [{"id": f"bad-{bad_steps[0]}", "name": "fs.write",
                            "arguments": "{broken json"}],
            "finish_reason": "tool_calls",
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    evs2 = run_chat_turn(store, uid, cid2, "Spin", fake_runaway, sandbox=sb)
    errs2 = [p["text"] for t, p in evs2 if t == "error"]
    msgs2 = [p["text"] for t, p in evs2 if t == "assistant_message"]
    check("10b runaway non-progressing failure loop halts via progress detection",
          bad_steps[0] <= 6 and bool(errs2) and "UNBOUNDED_SPIN_DETECTED" not in str(msgs2),
          f"bad_steps={bad_steps[0]} errs={errs2} msgs={msgs2}")


# --- 11. Cancellation honored during recovery --------------------------------
def test_cancellation_during_recovery():
    store, uid = make_store("cancel")
    cid = store.chat_create(uid, "Cancel")["id"]
    stop_ev = threading.Event()
    calls = [0]

    def fake_cancel(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        calls[0] += 1
        stop_ev.set()
        return {
            "content": "Partial before cancel.",
            "reasoning": None, "tool_calls": [], "finish_reason": "length",
            "usage": {"prompt_tokens": 100, "completion_tokens": 200},
        }

    evs = run_chat_turn(store, uid, cid, "Go", fake_cancel, stop_ev=stop_ev)
    msgs = [p["text"] for t, p in evs if t == "assistant_message"]
    check("11 cancellation halts length continuation immediately without extra call",
          calls[0] == 1 and any("Stopped." in m for m in msgs),
          f"calls={calls[0]} msgs={msgs}")


# --- 12. Background failures in internal channels stay internal per #38 ------
def test_background_failures_stay_internal():
    store, uid = make_store("bg38")
    store.settings_put(uid, {"proactive": "all"})
    eng = Engine(store=store, manager=StubSandbox(), hub=Hub())
    notified: list[tuple] = []
    eng.notify_human = lambda *a, **kw: notified.append((a, kw))
    internal_cid = store.internal_channel(uid, "Background chore")
    main_cid = store.assistant_chat(uid)

    orig_chat = client.chat

    def always_length(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        return {
            "content": None,
            "reasoning": "long internal thought",
            "tool_calls": [],
            "finish_reason": "length",
            "usage": {"prompt_tokens": 100, "completion_tokens": 4096},
        }

    client.chat = always_length
    try:
        eng.submit_user_message(uid, internal_cid, "Run background chore",
                                source="engine", label="Background chore")
        deadline = time.time() + 10
        while eng.is_busy(internal_cid) and time.time() < deadline:
            time.sleep(0.05)
    finally:
        client.chat = orig_chat

    internal_errs = [e for e in store.events_after(internal_cid, 0) if e["type"] == "error"]
    main_notices = [e for e in store.events_after(main_cid, 0) if e["type"] in ("notice", "error")]
    check("12 internal background channel failure stays internal (zero main-chat/feed spam per #38)",
          bool(internal_errs) and not main_notices and not notified,
          f"internal_errs={len(internal_errs)} main_notices={main_notices} notified={notified}")


def test_review_regressions():
    """PR #50 review regressions: blank continuation checkpoint, full failure hash."""
    from agentcore import budgets
    store, uid = make_store("review50")
    cid = store.chat_create(uid, "review50")["id"]
    calls = [0]

    def partial_then_blank(cfg, messages, tools=None, on_delta=None, **kw):
        calls[0] += 1
        if calls[0] == 1:
            return {"content": "Section 1: Important preserved content.", "reasoning": None,
                    "tool_calls": [], "finish_reason": "length", "usage": {"prompt_tokens": 50, "completion_tokens": 200}}
        return {"content": "", "reasoning": None, "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt_tokens": 80, "completion_tokens": 0}}

    evs = run_chat_turn(store, uid, cid, "Write a detailed guide", partial_then_blank,
                        cfg_extra={"compact_enabled": False})
    msgs = [p["text"] for t, p in evs if t == "assistant_message"]
    check("13a blank continuation preserves accumulated partial output",
          len(msgs) == 1 and "Section 1: Important preserved content." in msgs[0],
          f"msgs={msgs}")

    tracker = budgets.LoopProgressTracker(limit=3)
    prefix = "x" * 240
    stalled = False
    for i in range(5):
        if tracker.record_failure_round([f"err:shell:{prefix}-attempt-{i}:traceback-prefix-same-{i}"]):
            stalled = True
    check("13b complete failure signature distinguishes distinct attempts sharing >200-char prefix",
          not stalled)

    # 13c: Budget lift clamps to remaining_context even when rem < req -> falls through to compaction
    diag_tight = budgets.CompletionDiagnosis(
        finish_reason="length", cause="length_context_tight",
        prompt_tokens=32256, completion_tokens=512, reasoning_tokens=0,
        requested_max_tokens=8192, remaining_context=512,
        incomplete_tool_count=0, has_reasoning=False,
        has_content=False, has_tool_calls=False,
    )
    plan_tight = budgets.plan_empty_length_recovery(
        diag_tight, {"max_output_tokens": 32768, "context_window": 32768},
        can_compact=True, compacted_for_length=False,
        budget_lifted=False, steered=False,
    )
    check("13c budget lift clamps to remaining_context and falls through to compaction",
          plan_tight["action"] == "compact_context", str(plan_tight))

    # 13d: Stop during continuation flushes accumulated partial_parts as assistant_partial
    store2, uid2 = make_store("review50stop")
    cid2 = store2.chat_create(uid2, "review50stop")["id"]
    stop_ev = threading.Event()
    calls2 = [0]

    def stop_on_second(cfg, messages, tools=None, on_delta=None, **kw):
        calls2[0] += 1
        if calls2[0] == 1:
            return {"content": "Chunk one already received. ", "reasoning": None,
                    "tool_calls": [], "finish_reason": "length",
                    "usage": {"prompt_tokens": 50, "completion_tokens": 200}}
        stop_ev.set()
        if on_delta:
            on_delta("Chunk two started")
        return {"content": "Chunk two started", "reasoning": None,
                "tool_calls": [], "finish_reason": "stop", "usage": {}}

    evs2 = run_chat_turn(store2, uid2, cid2, "Long write", stop_on_second,
                         cfg_extra={"compact_enabled": False}, stop_ev=stop_ev)
    partials = [p["text"] for t, p in evs2 if t == "assistant_partial"]
    check("13d Stop during continuation preserves accumulated partial_parts",
          any("Chunk one already received." in txt for txt in partials),
          f"partials={partials}")

    # 13e: Lifted budget leaves compact_margin_tokens headroom so _fit() does not trim prompt/tools
    from agentcore.loop import _fit
    diag_margin = budgets.CompletionDiagnosis(
        finish_reason="length", cause="length_reasoning_exhausted",
        prompt_tokens=500, completion_tokens=4096, reasoning_tokens=4096,
        requested_max_tokens=4096, remaining_context=32768 - 500,
        incomplete_tool_count=0, has_reasoning=True,
        has_content=False, has_tool_calls=False,
    )
    cfg_margin = {"context_window": 32768, "compact_margin_tokens": 1024, "token_ratio": 2.0}
    plan_margin = budgets.plan_empty_length_recovery(
        diag_margin, cfg_margin, can_compact=True,
        compacted_for_length=False, budget_lifted=False, steered=False,
    )
    lifted = plan_margin.get("next_max_tokens")
    sample_msgs = [{"role": "system", "content": "sys " * 40}, {"role": "user", "content": "hi " * 40}]
    _, fit_kinds = _fit({**cfg_margin, "max_output_tokens": lifted}, sample_msgs, 400, 1.0)
    check("13e lifted budget reserves compact_margin_tokens so _fit() keeps prompt and tools",
          plan_margin["action"] == "raise_budget" and lifted == 32768 - 500 - 1024 and not fit_kinds,
          f"plan={plan_margin} fit_kinds={fit_kinds}")

    # 13f PR#50: invalid-call stall signature must include raw arguments --
    # successive DIFFERENT malformed calls are not a non-progressing loop;
    # identical malformed calls still halt.
    sb13f = StubSandbox()
    cid13f = store.chat_create(uid, "invalid-raw-args")["id"]
    raw_rounds = [0]

    def fake_invalid_varying(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        raw_rounds[0] += 1
        if raw_rounds[0] > 12:
            return {"content": "SPIN_GUARD", "reasoning": None, "tool_calls": [],
                    "finish_reason": "stop", "usage": {}}
        return {
            "content": None, "reasoning": None,
            "tool_calls": [{"id": f"inv-{raw_rounds[0]}", "name": "fs.write",
                            "arguments": '{"path": "x", "content": "trunc' + str(raw_rounds[0])}],
            "finish_reason": "length",
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    evs13f = run_chat_turn(store, uid, cid13f, "Spin invalid", fake_invalid_varying, sandbox=sb13f)
    errs13f = [p["text"] for t, p in evs13f if t == "error"]
    check("13f distinct malformed tool calls are not a stall; raw args in signature",
          not any("non-progressing tool failure loop" in e for e in errs13f) and "SPIN_GUARD" not in str(errs13f),
          f"rounds={raw_rounds[0]} errs={errs13f}")


def main() -> int:
    test_capability_discovery()
    test_background_callers_no_arbitrary_caps()
    test_reasoning_exhaustion_recovery()
    test_restrictive_max_tokens_raised()
    test_tight_context_compacts_on_length()
    test_partial_output_continuation()
    test_incomplete_tool_calls_and_side_effects()
    test_provider_hard_limit_privacy()
    test_empty_stop_distinct()
    test_long_task_and_runaway_loop()
    test_cancellation_during_recovery()
    test_background_failures_stay_internal()
    test_review_regressions()
    failed = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
