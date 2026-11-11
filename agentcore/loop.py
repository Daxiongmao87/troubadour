"""The agent turn loop: replay events, call the LLM, run tools, gate.

Contract: run_turn(user_id, chat_id, text, *, store, sandbox, cfg,
emit, gate, depth=0). The caller persists user_message before calling.
Messages are rebuilt from stored events every turn; the loop is
unbounded — a turn ends only when the model stops calling tools.
"""
import json
import time

from . import client, prompts, tools



def _replay(store, chat_id):
    """Stored events -> chat.completions messages."""
    messages = []
    pending_calls = None
    for ev in store.events_after(chat_id, 0):
        t, p = ev["type"], ev["payload"]
        if t == "user_message":
            messages.append({"role": "user", "content": p.get("text", "")})
            pending_calls = None
        elif t == "assistant_message":
            messages.append({"role": "assistant",
                             "content": p.get("text", "")})
            pending_calls = None
        elif t == "tool_call":
            if pending_calls is None:
                pending_calls = []
                messages.append({"role": "assistant", "content": None,
                                 "tool_calls": pending_calls})
            pending_calls.append({
                "id": p.get("call_id", ""), "type": "function",
                "function": {"name": p.get("name", ""),
                             "arguments": json.dumps(p.get("args") or {})}})
        elif t == "tool_result":
            out = p.get("output", "")
            messages.append({"role": "tool",
                             "tool_call_id": p.get("call_id", ""),
                             "content": f"ok={p.get('ok')} {out}"[:6000]})
            pending_calls = None
    return messages


def run_turn(user_id, chat_id, text, *, store, sandbox, cfg, emit,
             gate, depth=0):
    cfg = dict(cfg)
    cfg["_gate"] = gate
    cfg["_depth"] = depth
    policy = cfg.get("policy", "standard")
    messages = [{"role": "system", "content": prompts.system(user_id,
                  store)}] + _replay(store, chat_id)
    takeover_notified = False
    while True:
        stop = cfg.get("_stop")
        if stop is not None and stop.is_set():
            emit("assistant_message", {"text": "Stopped."})
            return
        resp = client.chat(cfg, messages, tools.TOOL_SCHEMAS)
        calls = resp.get("tool_calls") or []
        content = resp.get("content")
        if not calls:
            emit("assistant_message", {"text": content or ""})
            return
        messages.append({"role": "assistant", "content": content,
                         "tool_calls": [
                             {"id": c["id"], "type": "function",
                              "function": {"name": c["name"],
                                           "arguments": c["arguments"]}}
                             for c in calls]})
        for c in calls:
            name = c["name"]
            try:
                args = json.loads(c["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            while sandbox.get_takeover(user_id):
                if not takeover_notified:
                    emit("status", {"text": "paused: user takeover"})
                    takeover_notified = True
                time.sleep(10)
            takeover_notified = False
            cls = tools.TOOL_CLASS.get(name, "write")
            decision = "allow"
            if cls != "read" and not store.grant_check(user_id, name):
                if cls == "sensitive-write" or policy == "cautious":
                    purpose = f"{name} " + json.dumps(args)[:140]
                    decision = gate(name, cls, args, purpose)
                    if decision == "always":
                        store.grant_add(user_id, name)
            emit("tool_call", {"call_id": c["id"], "name": name,
                               "args": args})
            if decision == "deny":
                ok, out = False, "user denied"
            else:
                ok, out = tools.execute(user_id, name, args, store,
                                        sandbox, cfg, chat_id)
            emit("tool_result", {"call_id": c["id"], "ok": bool(ok),
                                 "output": str(out)[:4000]})
            messages.append({"role": "tool", "tool_call_id": c["id"],
                             "content": f"ok={ok} {out}"[:6000]})
