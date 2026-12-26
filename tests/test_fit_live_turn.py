"""Live-turn fit protects in-progress prose and the newest tool-call batch."""

from copy import deepcopy
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, context, fit, fold, loop, tools  # noqa: E402
from server.db import Store  # noqa: E402


RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")


def call(cid, text=None):
    return {"role": "assistant", "content": text,
            "tool_calls": [{"id": cid, "type": "function",
                            "function": {"name": "fs.read", "arguments": "{}"}}]}


def output(cid, text):
    return {"role": "tool", "content": text, "tool_call_id": cid}


cfg = {"context_window": 8000, "token_ratio": 2.0,
       "max_output_tokens": 500, "compact_margin_tokens": 500}
prose = "newly written assistant sentence with a midword boundary. " * 150
prior = "old history sentence. " * 265
old_output = "old tool result " * 400
new_output = "latest evidence " * 65
rows = [{"role": "system", "content": "I" * 2000},
        {"role": "user", "content": "earlier turn"},
        {"role": "assistant", "content": prior},
        {"role": "user", "content": "current question"},
        call("older-live", prose), output("older-live", old_output),
        call("newest-live"), output("newest-live", new_output)]
fitted, kinds = fit._fit(cfg, deepcopy(rows), 0)
check("live in-progress prose kept byte-for-byte", fitted[4]["content"] == prose,
      repr(kinds))
check("older live tool output pruned", fitted[5]["content"] == fit._FIT_TOOL)
check("latest tool output retained", fitted[7]["content"] == new_output)
check("request fits measured room", context._request_chars(cfg, fitted, 0)
      <= context._budget(cfg)[0] * context._ratio(cfg))
check("pairing and row order unchanged", [m.get("role") for m in rows] ==
      [m.get("role") for m in fitted] and fitted[4]["tool_calls"] == rows[4]["tool_calls"])
check("loss of earlier live output identified", "live_tools" in kinds)
check("old text loss identified separately", "older_rows" in kinds)

# A batch is an inference boundary, not a fixed number of results. Even
# when the floor is irreducible, do not splice live text or quietly clear
# the newest batch. Preserve IDs, order, and both results.
batch = [dict(rows[0]), dict(rows[3]), call("old", prose * 3),
         output("old", old_output), call("first")]
batch[-1]["tool_calls"].extend(call("second")["tool_calls"])
batch.extend([output("first", new_output), output("second", new_output + " two")])
orig_batch = deepcopy(batch)
out, kinds = fit._fit(cfg, batch, 0)
check("irreducible live prose is never elided", out[2]["content"] ==
      orig_batch[2]["content"])
check("newest whole batch is protected", out[-2:] == orig_batch[-2:])
check("irreducible overflow explicitly named", "protected" in kinds)
check("older tool output still pruned at protected floor", out[3]["content"] ==
      fit._FIT_TOOL)

# Replayed engine notes and appended continuation prompts are not fresh human turns.
with tempfile.TemporaryDirectory() as tmp:
    store = Store(str(Path(tmp) / "fit.db"))
    uid = store.create_user("live@fit.test", "pass-123")
    cid = store.chat_create(uid, "fit")["id"]
    store.events_append(cid, "user_message", {"text": "old question"})
    store.events_append(cid, "assistant_message", {"text": prior})
    store.events_append(cid, "user_message", {"text": "current question"})
    store.events_append(cid, "assistant_progress", {"text": prose, "block_id": "r1"})
    store.events_append(cid, "tool_call", {"round_id": "r1", "call_id": "a",
                                             "name": "fs.read", "args": {}})
    store.events_append(cid, "tool_result", {"call_id": "a", "ok": True,
                                               "output": old_output})
    store.events_append(cid, "user_message", {"text": "engine note", "source": "engine",
                                                "keep": True})
    replay, _, _ = fold._replay(store, cid)
    wire = [{"role": "system", "content": "I" * 2000}] + replay
    wire.extend([call("b"), output("b", new_output),
                 {"role": "user", "content": "continuation guidance"}])
    before = json.dumps(store.events_after(cid, 0), sort_keys=True)
    result, reasons = fit._fit(cfg, wire, 0)
    check("replay plus synthetic notes preserve live prose",
          any(m.get("content") == prose for m in result), repr(reasons))
    check("latest result survives continuation guidance",
          any(m.get("content") == new_output for m in result))
    check("projected wire contains only API keys", all(set(m) <=
          {"role", "content", "tool_calls", "tool_call_id"} for m in result))
    check("store never rewritten", before == json.dumps(store.events_after(cid, 0),
                                                         sort_keys=True))
    replay, _, _ = fold._replay(store, cid)
    image_wire = [{"role": "system", "content": "I" * 2000}] + replay
    class ImageStore:
        def attachment_get(self, _aid):
            return {"id": 1}

        def attachment_abs_path(self, _row):
            return "synthetic.png"

    img = loop.vision.data_url
    loop.vision.data_url = lambda _: "data:image/jpeg;base64,AA=="
    try:
        loop._attach_turn_images(image_wire, 1, [(2, [
            {"id": 1, "mime": "image/png"}])], ImageStore(), lambda *_: None)
    finally:
        loop.vision.data_url = img
    image_wire.extend([call("b"), output("b", new_output)])
    image_result, _ = fit._fit(cfg, image_wire, 0)
    check("image attachment preserves replayed live boundary",
          any(m.get("content") == prose for m in image_result))
    # Exercise actual send loop with accumulating progress and tool results.
    user = store.create_user("loop@fit.test", "pass-123")
    chat_id = store.chat_create(user, "live-loop")["id"]
    store.events_append(chat_id, "user_message", {"text": "earlier question"})
    store.events_append(chat_id, "assistant_message", {"text": prior})
    store.events_append(chat_id, "user_message", {"text": "current question"})
    transcript, requests = [], []
    tool_texts = [old_output, old_output, new_output]
    progress = [prose, prose[:3000], "final tool call"]
    final = "final assistant reply without any elision"

    class Sandbox:
        def get_takeover(self, _uid):
            return False

    def chat(_cfg, messages, schemas=None, **_kw):
        if schemas is None:
            # Exercise non-landing fold; only hard fit can handle the live growth.
            raise client.LLMError("fixture summarizer unavailable")
        requests.append((json.loads(json.dumps(messages)), len(json.dumps(schemas))
                         if schemas else 0))
        idx = len(requests) - 1
        if idx < len(progress):
            return {"content": progress[idx], "tool_calls": [
                {"id": f"call{idx}", "name": "fs.read", "arguments": "{}"}],
                "usage": {}}
        return {"content": final, "tool_calls": [], "usage": {}}

    def emit(kind, payload):
        transcript.append((kind, payload))
        store.events_append(chat_id, kind, payload)

    orig_chat, orig_exec = client.chat, tools.execute
    client.chat = chat
    tools.execute = lambda *_args: (True, tool_texts.pop(0))
    run_cfg = {**cfg, "context_window": 18000, "policy": "standard",
               "vision": "off", "base_url": "http://fixture/v1",
               "api_key": "k", "model": "m", "compact_chars": 0}
    try:
        loop.run_turn(user, chat_id, "current question", store=store, sandbox=Sandbox(),
                      cfg=run_cfg, emit=emit, gate=lambda *_: "deny")
    finally:
        client.chat, tools.execute = orig_chat, orig_exec
    sent = requests[-1][0]
    check("actual multi-round loop completes", any(t == "assistant_message" and
          p.get("text") == final for t, p in transcript), f"calls={len(requests)}")
    check("actual loop retains all live progress in final request",
          all(any(m.get("content") == p for m in sent) for p in progress))
    check("actual loop preserves latest tool result",
          any(m.get("role") == "tool" and new_output in m.get("content", "")
              for m in sent))
    check("actual loop produces explicit live-tool loss status",
          any(t == "status" and "earlier tool results" in p.get("text", "")
              for t, p in transcript), repr([p.get("text") for t,p in transcript if t == "status"]))
    check("actual loop retains stored progress",
          all(any(e["type"] == "assistant_progress" and e["payload"].get("text") == p
                  for e in store.events_after(chat_id, 0)) for p in progress))
    check("tool definitions remain available throughout this fixture",
          all(sc > 0 for _, sc in requests))
    check("actual loop sends within measured budget",
          all(context._request_chars(run_cfg, m, sc) <=
              context._budget(run_cfg)[0] * context._ratio(run_cfg)
              for m, sc in requests))

print(f"TOTAL {len(RESULTS)} FAIL {RESULTS.count(False)}")
sys.exit(1 if not all(RESULTS) else 0)
