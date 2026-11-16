"""The agent turn loop: replay events, call the LLM, run tools, gate.

Contract: run_turn(user_id, chat_id, text, *, store, sandbox, cfg,
emit, gate, depth=0). The caller persists user_message before calling.
Messages are rebuilt from stored events every turn; the loop is
unbounded — a turn ends only when the model stops calling tools.
"""
import json
import re
import shlex
import time

from . import client, prompts, tools, vision

_SHOT = re.compile(r"(/home/guest/workspace/screenshots/\S+\.png)")

class _StopStream(Exception):
    """Raised from the delta callback when Stop fires mid-stream."""




def _replay(store, chat_id):
    """Stored events -> chat.completions messages.

    Also returns the index and attachment rows of the LAST human
    user turn so run_turn can attach its images (gh #45 Phase 3).
    """
    messages = []
    pending_calls = None
    last_idx, last_atts = None, []
    for ev in store.events_after(chat_id, 0):
        t, p = ev["type"], ev["payload"]
        if t == "user_message":
            if p.get("source") == "engine":
                continue  # gh #42: machine turns are not human context
            last_idx = len(messages)
            last_atts = p.get("attachments") or []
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
    return messages, last_idx, last_atts


def _attach_shot(messages, sandbox, user_id, path, label, idx=None):
    """Append the screenshot at ``path`` as a vision part, text first;
    replace the previously attached shot so only the newest survives.
    The text part carries harness provenance (gh #19): the frame is
    auto-attached by the harness, never user input, and the user is
    watching the same stream — without this the model credits the
    user with "their screenshot"."""
    res = sandbox.run(user_id, f"base64 -w0 {shlex.quote(path)}")
    b64 = (res.get("out") or "").strip()
    if res.get("rc") != 0 or not b64:
        return idx
    if idx is not None:
        messages[idx] = {"role": "user",
                         "content": "[prior harness-attached frame]"}
    messages.append({"role": "user", "content": [
        {"type": "text",
         "text": f"[harness auto-attached sandbox desktop frame: "
                 f"{label}] — not user input; the user sees this same "
                 f"frame in their UI"},
        {"type": "image_url",
         "image_url": {"url": f"data:image/png;base64,{b64}"}}]})
    return len(messages) - 1


def _attach_latest_shot(messages, sandbox, user_id):
    """Attach the newest screenshot path found in replayed tool results."""
    for msg in reversed(messages):
        content = msg.get("content")
        if msg.get("role") == "tool" and isinstance(content, str):
            m = _SHOT.search(content)
            if m:
                return _attach_shot(messages, sandbox, user_id, m.group(1),
                                    "desktop (latest)")
    return None


def _vision_mode(cfg) -> str:
    """gh #45: the tri-state vision gate. Maps the legacy boolean
    (True -> auto, False -> off) so cfg dicts written before the
    setting keep behaving; unknown values degrade to auto."""
    v = cfg.get("vision", "auto")
    if v is True:
        return "auto"
    if v is False:
        return "off"
    return v if v in ("off", "auto", "on") else "auto"


def _attach_turn_images(messages, idx, rows, store, emit) -> None:
    """gh #45: the CURRENT turn's image attachments ride the request
    as OpenAI content parts (issue #45 Phase 3). Only the newest
    turn: image tokens are paid per call, so earlier turns replay as
    text. Each row refetches its disk path from the store (the event
    row is a projection, not a path) and is downscaled once by
    agentcore.vision. An undecodable row degrades loudly: a status
    event names it and the turn proceeds without that image."""
    if idx is None or not rows:
        return
    urls = []
    for r in rows:
        mime = r.get("mime") or ""
        if not mime.startswith("image/") or mime == "image/svg+xml":
            continue
        try:
            dbrow = store.attachment_get(r.get("id"))
            if dbrow is None:
                continue
            urls.append(vision.data_url(store.attachment_abs_path(dbrow)))
        except Exception:
            emit("status", {"text": f"attachment {r.get('name')} "
                                    "could not be encoded for vision "
                                    "— sent without it"})
    if not urls:
        return
    orig = messages[idx].get("content")
    parts = [{"type": "text", "text": orig if isinstance(orig, str)
              else ""}]
    parts += [{"type": "image_url", "image_url": {"url": u}}
              for u in urls]
    messages[idx] = {"role": "user", "content": parts}


def _has_img_parts(messages) -> bool:
    return any(isinstance(m.get("content"), list)
               and any(isinstance(p, dict)
                       and p.get("type") == "image_url"
                       for p in m["content"])
               for m in messages)


def _strip_img_parts(messages) -> None:
    """Fallback path: collapse every parts message back to its text,
    so the retry is what a non-vision endpoint can answer."""
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            txt = "\n".join(p.get("text", "") for p in c
                            if isinstance(p, dict)
                            and p.get("type") == "text").strip()
            m["content"] = txt or "(image attachment)"


def run_turn(user_id, chat_id, text, *, store, sandbox, cfg, emit,
             gate, depth=0):
    cfg = dict(cfg)
    cfg["_gate"] = gate
    cfg["_depth"] = depth
    policy = cfg.get("policy", "standard")
    replayed, t_idx, t_rows = _replay(store, chat_id)
    messages = [{"role": "system", "content": prompts.system(user_id,
                  store)}] + replayed
    if _vision_mode(cfg) != "off":
        _attach_turn_images(messages, (t_idx + 1) if t_idx is not None
                            else None, t_rows, store, emit)
    shot_idx = _attach_latest_shot(messages, sandbox, user_id) \
        if _vision_mode(cfg) != "off" else None
    takeover_notified = False
    img_stripped = False
    # gh #45: rows attached during tool rounds ride the final emit.
    turn_atts: list = []


    # gh #38: per-call reasoning accumulator. on_delta runs only
    # inside client.chat(), so rebinding think at the top of each
    # loop pass gives every LLM call its own thinking event.
    def _new_think():
        return {"text": "", "t0": None, "t1": None}
    think = _new_think()
    def on_delta(piece, channel="content"):
        """Stream one chunk on its channel; abort the call if Stop
        fired (gh #23: pre-fix, stop was only checked between whole
        calls). gh #38: reasoning chunks carry channel="reasoning"
        and never join the content bubble; content frames keep the
        old payload (absent channel = content, back-compatible)."""
        stop = cfg.get("_stop")
        if stop is not None and stop.is_set():
            raise _StopStream()
        if channel == "reasoning":
            think["text"] += piece
            now = time.monotonic()
            if think["t0"] is None:
                think["t0"] = now
            think["t1"] = now
            emit("assistant_delta", {"text": piece,
                                     "channel": "reasoning"})
        else:
            emit("assistant_delta", {"text": piece})

    while True:
        stop = cfg.get("_stop")
        if stop is not None and stop.is_set():
            emit("assistant_message", {"text": "Stopped."})
            return
        think = _new_think()
        try:
            resp = client.chat(cfg, messages, tools.TOOL_SCHEMAS,
                               on_delta=on_delta)
        except client.LLMError as exc:
            if (_vision_mode(cfg) == "auto" and not img_stripped
                    and _has_img_parts(messages)
                    and "LLM HTTP 4" in str(exc)
                    and re.search(r"image|modality|vision|multimodal",
                                  str(exc).lower())):
                _strip_img_parts(messages)
                img_stripped = True
                emit("status", {"text": "model rejected images — "
                                        "sent text only"})
                continue
            raise
        except _StopStream:
            emit("assistant_message", {"text": "Stopped."})
            return
        # gh #38: one thinking event per LLM call, above the reply it
        # precedes. ms is the observed reasoning-delta window; a
        # non-stream endpoint gives no timing, so ms is 0 there.
        rtext = think["text"] or (resp.get("reasoning") or "")
        if rtext:
            ms = (int((think["t1"] - think["t0"]) * 1000)
                  if think["t0"] is not None else 0)
            emit("thinking", {"text": rtext, "ms": ms,
                              "words": len(rtext.split())})
        calls = resp.get("tool_calls") or []
        content = resp.get("content")
        if not calls:
            payload = {"text": content or ""}
            if turn_atts:
                payload["attachments"] = turn_atts
            emit("assistant_message", payload)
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
            if ok and name == "message.attach":
                try:
                    turn_atts.append(json.loads(str(out)))
                except ValueError:
                    pass
            m = _SHOT.search(str(out)) if ok else None
            if m and _vision_mode(cfg) != "off":
                shot_idx = _attach_shot(messages, sandbox, user_id,
                                        m.group(1), name, shot_idx)
