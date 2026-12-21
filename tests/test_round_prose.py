"""Exercise a real turn and replay the persisted provider rounds (#188)."""
import itertools
import json
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client, fold, loop, tools  # noqa: E402
from server.db import Store  # noqa: E402


def check(label, ok):
    print("PASS" if ok else "FAIL", label)
    assert ok, label


def run(replies, stop_after_result=False):
    stop = threading.Event()
    cid = store.chat_create(uid, "rounds")["id"]
    store.events_append(cid, "user_message", {"text": "inspect"})
    frames = []

    def chat(cfg, messages, schemas, on_delta=None, **kw):
        frames.append(json.loads(json.dumps(messages)))
        answer, ids = replies.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if on_delta and answer:
            on_delta("private", "reasoning")
            on_delta(answer)
        return {"content": answer, "tool_calls": [
            {"name": "fs.list", "id": key, "arguments": "{}"} for key in ids]}

    def persist(kind, payload):
        store.events_append(cid, kind, payload)
        if stop_after_result and kind == "tool_result":
            stop.set()

    # Distinct tool results keep this replay fixture from tripping the #248
    # repeated-call progress steer; this test is about round prose/replay.
    seq = itertools.count()

    def tool_exec(*a, **k):
        return False, f"missing-{next(seq)}"

    with patch.object(client, "chat", chat), patch.object(tools, "execute", side_effect=tool_exec):
        try:
            loop.run_turn(uid, cid, "inspect", store=store, sandbox=Mock(get_takeover=lambda _: False),
                          cfg=dict(store.settings_get(uid), _stop=stop),
                          emit=persist,
                          gate=lambda *a: "allow_once")
        except client.LLMError as exc:
            store.events_append(cid, "error", {"text": str(exc)})
    return store.events_after(cid, 0), frames


with tempfile.TemporaryDirectory() as tmp:
    store = Store(str(Path(tmp) / "db"))
    uid = store.create_user("reader@example.test", "fixture")
    rows, frames = run([("First", "ab"), ("Second", "c"), ("", "d"), ("Done", "")])
    parts = [e["payload"] for e in rows if e["type"] == "assistant_progress"]
    check("only valid ordinary prose stored", [p["text"] for p in parts] == ["First", "Second"])
    check("each block matches its stream", len({p["block_id"] for p in parts}) == 2
          and all(any(e["type"] == "assistant_delta" and e["payload"]["block_id"] == p["block_id"]
                      for e in rows) for p in parts))
    check("only one terminal reply", [e["payload"]["text"] for e in rows
                                     if e["type"] == "assistant_message"] == ["Done"])
    replay, _ = fold._project(rows)
    check("multiple tool results stay with their round",
          [m["role"] for m in replay] == ["user", "assistant", "tool", "tool", "assistant",
                                            "tool", "assistant", "tool", "assistant"])
    check("provider and replay agree", [m["content"] for m in replay if m.get("tool_calls")]
          == [m["content"] for m in frames[-1] if m.get("tool_calls")] == ["First", "Second", None])
    for ending in [[("", ""), ("", "")], [(client.LLMError("failure"), "")],
                   [("<tool_call>invalid</tool_call>", ""), ("Done", "")]]:
        rows, _ = run([("Saved", "a")] + ending)
        check("later failure or retry preserves valid prose", [e["payload"]["text"] for e in rows
              if e["type"] == "assistant_progress"] == ["Saved"])

    rows, frames = run([("", "xy"), ("Done", "")])
    replay, _ = fold._project(rows)
    batches = [m for m in replay if m.get("tool_calls")]
    check("one tool-only batch matches provider context", len(batches) == 1
          and batches == [m for m in frames[-1] if m.get("tool_calls")]
          and [c["id"] for c in batches[0]["tool_calls"]] == ["x", "y"]
          and [m.get("tool_call_id") for m in replay] == [None, None, "x", "y", None])

    rows, _ = run([("Preserved", "a")], stop_after_result=True)
    replay, _ = fold._project(rows)
    check("Stop after result retains committed prose exactly once",
          [m["content"] for m in replay if m["role"] == "assistant"] == ["Preserved", "Stopped."])

    rows, _ = run([("First", "ab"), ("Second", "c"), ("Done", "")])
    for call_id in ("a", "b"):
        pos = next(i for i, e in enumerate(rows)
                   if e["type"] == "tool_result" and e["payload"]["call_id"] == call_id)
        rows.insert(pos + 1, {"type": "card", "payload": {"spec": "card-" + call_id}})
    projected, _ = fold._project(rows)
    check("a card within a batch preserves adjacent results",
          [m.get("tool_call_id") for m in projected[2:4]] == ["a", "b"]
          and "card-a" in projected[2]["content"])
    check("a card between batches stands between the result and next prose",
          projected[4]["role"] == "assistant" and "card-b" in projected[4]["content"]
          and projected[5]["content"] == "Second")

    cid = store.chat_create(uid, "compact mixed round")["id"]
    for _ in range(6):
        store.events_append(cid, "user_message", {"text": "previous " * 200})
        store.events_append(cid, "assistant_message", {"text": "previous reply"})
    for row in rows:
        if row["type"] in {"user_message", "assistant_progress", "tool_call", "tool_result", "card", "assistant_message"}:
            store.events_append(cid, row["type"], row["payload"])
    messages, _, _ = fold._replay(store, cid)
    cfg = dict(store.settings_get(uid), context_window=32768)
    system = {"role": "system", "content": "fixture"}
    with patch.object(client, "chat", return_value={"content": "<summary>Old turns</summary>"}):
        check("forced compaction lands a summary", fold._maybe_compact(
            store, cid, cfg, lambda t, p: store.events_append(cid, t, p), system, messages, force=True))
    kept, _, summary = fold._replay(store, cid)
    check("mixed turn survives compaction once, in order", summary and kept[-len(projected):] == projected
          and [m["content"] for m in kept if m.get("tool_calls")] == ["First", "Second"])
    check("stored transcript still has both segments", [e["payload"]["text"] for e in store.events_after(cid, 0)
          if e["type"] == "assistant_progress"] == ["First", "Second"])
