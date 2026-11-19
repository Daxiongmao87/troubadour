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

from . import client, prompts, skills as skills_mod, tools, vision

_SHOT = re.compile(r"(/home/guest/workspace/screenshots/\S+\.png)")

class _StopStream(Exception):
    """Raised from the delta callback when Stop fires mid-stream."""




_SUMMARIZE_SYS = (
    "You compress conversation history for an assistant that must "
    "continue the chat after the summarized part. Write a dense, "
    "factual summary: the user's goals, decisions, file paths, "
    "commands and their results, open questions, and anything the "
    "user asked to remember. No commentary, no preamble.")
_SUMMARIZE_ASK = ("Summarize the conversation above so the assistant "
                  "can continue without seeing it. Keep every fact.")
# gh #49: human user turns kept verbatim besides the current one.
_KEEP_TURNS = 2


def _summary_head(summary):
    """The persisted summary as the head message before the window.

    Kept out of the replayed list itself: run_turn prepends the
    whole head (system + summary) and derives the image-attach index
    from head length, so a summary that slipped inside the replayed
    window would shift that index and glue the parts onto the wrong
    turn (issue #49 trap (a))."""
    if not summary:
        return []
    return [{"role": "user",
             "content": "[Summary of the earlier conversation]\n"
                        + str(summary.get("text") or "")}]


def _project(events):
    """Map stored events to the model's chat.completions view.

    Returns (messages, last_idx, last_atts): the messages, the index
    into them of the LAST human user turn, and that turn's
    attachment rows, so run_turn can attach its images (gh #45
    Phase 3). Engine rows are not human context (gh #42), hence the
    skip. Callers pass exactly the events to project -- _replay does
    the gh #49 windowing before calling this."""
    messages = []
    pending_calls = None
    last_idx, last_atts = None, []
    for ev in events:
        t, p = ev["type"], ev["payload"]
        if t == "user_message":
            if p.get("source") == "engine":
                continue  # #42: machine turns are not human context
            last_idx = len(messages)
            last_atts = p.get("attachments") or []
            messages.append({"role": "user",
                             "content": p.get("text", "")})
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
                             "arguments": json.dumps(
                                 p.get("args") or {})}})
        elif t == "tool_result":
            out = p.get("output", "")
            messages.append({"role": "tool",
                             "tool_call_id": p.get("call_id", ""),
                             "content":
                                 f"ok={p.get('ok')} {out}"[:6000]})
            pending_calls = None
    return messages, last_idx, last_atts


def _replay(store, chat_id):
    """Stored events -> model view, windowed at the newest summary.

    Returns (messages, last_idx, last_atts, summary). gh #49: when a
    summary event exists the replay starts at its covers_to seq --
    the summarized rows leave the request by construction, never by
    rewriting, and the store keeps every row. The summary is
    returned SEPARATELY (not prepended into messages) so run_turn
    controls head placement and the image-attach index; see
    _summary_head. While no summary exists the view is byte-identical
    to the pre-#49 replay."""
    events = store.events_after(chat_id, 0)
    summary, covers = None, 0
    for ev in reversed(events):
        if ev["type"] == "summary":
            summary = ev["payload"]
            covers = int(summary.get("covers_to") or 0)
            break
    messages, last_idx, last_atts = _project(
        ev for ev in events if ev["seq"] > covers)
    return messages, last_idx, last_atts, summary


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


def _context_chars(messages):
    """Character estimate of an assembled request: text parts count
    full length, tool-call payloads count serialized. Brackets the
    endpoint's token window without a tokenizer -- gh #49."""
    total = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            total += len(c)
        elif isinstance(c, list):
            total += sum(len(str(p.get("text", ""))) for p in c
                         if isinstance(p, dict))
        total += len(json.dumps(m.get("tool_calls") or ""))
    return total


def _maybe_compact(store, chat_id, cfg, emit, system):
    """gh #49: when the assembled context exceeds
    cfg["compact_chars"], fold everything older than the last turns
    into a persisted ``summary`` event. Append-only: the store keeps
    every row; _replay just stops reading below summary["covers_to"].

    The cut lands on a human user_message boundary and never eats
    the current turn or the last _KEEP_TURNS human turns (tool rows
    follow their user row, so keeping the row keeps the group).
    Chained summaries fold forward: the head summary joins the
    summarizer input and the new covers_to supersedes the old, so
    each fold shrinks the request again and covered text is never
    re-summarized.

    One status event and an unshrunk turn on any failure (LLM error,
    empty content, unexpected raise): a turn must never die for a
    compaction that could not run. The summarizer is one ordinary
    call with tools=None, so it can never spawn a tool round."""
    try:
        limit = int(cfg.get("compact_chars") or 0)
        if limit <= 0:
            return
        replayed, _i, _a, summary = _replay(store, chat_id)
        head = _summary_head(summary)
        est = _context_chars([system] + head + replayed)
        if est <= limit:
            return
        covers = int(summary.get("covers_to") or 0) if summary else 0
        events = store.events_after(chat_id, covers)
        user_seqs = [ev["seq"] for ev in events
                     if ev["type"] == "user_message"
                     and ev["payload"].get("source") != "engine"]
        if len(user_seqs) < _KEEP_TURNS + 1:
            return  # nothing older than the kept turns to fold
        boundary = user_seqs[-(_KEEP_TURNS + 1)]
        new_covers = boundary - 1
        if new_covers <= covers:
            return  # the previous summary already reached here
        covered, _ci, _ca = _project(ev for ev in events
                                     if ev["seq"] < boundary)
        if not covered:
            return  # only non-projected rows in the span; nothing to
        # gh #49: the summarizer rides the SAME endpoint and window,
        # so on a late-enabled chat the covered span alone can exceed
        # the budget and the fold would 400 before it began. Fit the
        # ask inside the limit: drop the oldest WHOLE turn-groups
        # until it does. Dropped rows stay in the log and the chat --
        # only the fold is lossy here, compaction's declared
        # contract -- the drop is reported inside the status when
        ask_head = ([{"role": "system", "content": _SUMMARIZE_SYS}]
                    + head)
        ask_tail = [{"role": "user", "content": _SUMMARIZE_ASK}]
        groups: list[list] = [[]]
        for m in covered:
            if groups[-1] and m.get("role") == "user":
                groups.append([m])
            else:
                groups[-1].append(m)
        while len(groups) > 1:
            flat = [m for g in groups for m in g]
            if _context_chars(ask_head + flat + ask_tail) <= limit:
                break
            groups.pop(0)
        flat = [m for g in groups for m in g]
        dropped = len(flat) != len(covered)
        ask = ask_head + flat + ask_tail
        if _context_chars(ask) > limit:
            emit("status", {"text": f"compaction skipped: one turn "
                                    f"exceeds the {limit}-char "
                                    f"budget"})
            return
        try:
            resp = client.chat(cfg, ask, None)
        except client.LLMError as exc:
            emit("status", {"text": "compaction failed ("
                                    + str(exc)[:120] + "); context "
                                    "sent unshrunk"})
            return
        text = (resp or {}).get("content")
        if not text:
            emit("status", {"text": "compaction produced no "
                                    "summary; context sent unshrunk"})
            return
        emit("summary", {"text": text, "covers_to": new_covers})
        replayed2, _i2, _a2, summary2 = _replay(store, chat_id)
        after = _context_chars([system] + _summary_head(summary2)
                               + replayed2)
        tok = (resp.get("usage") or {}).get("prompt_tokens")
        emit("status", {"text": f"context compacted: ~{est} -> "
                                f"~{after} chars"
                                + (f" (summarizer saw {tok} prompt "
                                   f"tokens)" if tok else "")
                                + ("; turns older than the "
                                   "summarizer budget dropped (the "
                                   "chat log keeps them)"
                                   if dropped else "")
                                + ("; still over budget: the kept "
                                   "turns and the system prompt "
                                   "alone exceed it"
                                   if after > limit else "")})
    except Exception:  # noqa: BLE001 -- gh #49: never kill a turn
        emit("status", {"text": "compaction failed unexpectedly; "
                                "context sent unshrunk"})

# gh #55: a model that mis-serialises tool calls emits them on the
# text channel (live chat 405 seq 646); that text is not an answer.
_PSEUDO_TC = re.compile(r"<tool_call|<function=|<parameter=")


def run_turn(user_id, chat_id, text, *, store, sandbox, cfg, emit,
             gate, depth=0):
    cfg = dict(cfg)
    cfg["_gate"] = gate
    cfg["_depth"] = depth
    # gh #46: refresh the skills view before the prompt is built, so
    # a SKILL.md the agent wrote last turn -- by fs.write, shell, any
    # tool -- is in this turn's catalog. Sync failure is visible, not
    # fatal: a status event says so and the turn proceeds.
    if cfg.get("sandbox_root"):
        try:
            skills_mod.sync(store, cfg["sandbox_root"], user_id)
        except OSError as exc:
            emit("status", {"text": f"skill sync failed: {exc}"})
    policy = cfg.get("policy", "standard")
    system = {"role": "system",
              "content": prompts.system(user_id, store)}
    if not depth:
        # gh #49: fold old history before the request is assembled
        # so the size check sees exactly what this turn would send.
        _maybe_compact(store, chat_id, cfg, emit, system)
    replayed, t_idx, t_rows, summary = _replay(store, chat_id)
    head = [system] + _summary_head(summary)
    messages = head + replayed
    if _vision_mode(cfg) != "off":
        # gh #49 trap (a): the attach index counts the whole head,
        # so a present summary shifts it exactly once.
        _attach_turn_images(messages, (t_idx + len(head)) if t_idx
                            is not None else None, t_rows, store,
                            emit)
    shot_idx = _attach_latest_shot(messages, sandbox, user_id) \
        if _vision_mode(cfg) != "off" else None
    takeover_notified = False
    img_stripped = False
    # gh #55: a contentless completion retries exactly once; the
    # second blank ends the turn with a named error, never a third
    # upstream call.
    blank_retried = False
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
            resp = client.chat(cfg, messages, tools.schemas_for(cfg),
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
            text = (content or "").strip()
            if text and _PSEUDO_TC.search(text):
                # gh #55: a tool call rendered as plain text is not
                # an answer - name it, run nothing, end the turn.
                emit("status", {"text": "model emitted a tool call "
                                        "as plain text - not run"})
                return
            if not text:
                # gh #55: a blank completion does not end the turn
                # with an empty bubble; retry once on an unchanged
                # message list, then fail loudly with the cause.
                if not blank_retried:
                    blank_retried = True
                    continue
                fr = resp.get("finish_reason")
                emit("error", {"text": "model returned no content "
                                       "after retry"
                               + (f" (finish_reason={fr})"
                                  if fr else "")})
                return
            payload = {"text": content}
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
                    purpose = tools.approval_purpose(user_id, name,
                                                     args, store)
                    decision = gate(name, cls, args, purpose)
                    if decision == "always":
                        store.grant_add(user_id, name)
            emit("tool_call", {"call_id": c["id"], "name": name,
                               "args": args})
            try:
                # gh #49: an exception between the tool_call event
                # and its result used to escape run_turn and leave
                # the tool_call unpaired in the log -- every later
                # replay then sent an assistant tool_calls row with
                # no tool answer and the endpoint rejected the chat
                # forever. The pair is always written; the model
                # sees the failure and the log replays well-formed.
                if decision == "deny":
                    ok, out = False, "user denied"
                else:
                    ok, out = tools.execute(user_id, name, args,
                                            store, sandbox, cfg,
                                            chat_id)
            except Exception as exc:  # noqa: BLE001
                ok, out = False, f"no result: {exc!r}"
            emit("tool_result", {"call_id": c["id"], "ok": bool(ok),
                                 "output": str(out)[:4000]})
            if ok and name in ("chat.list", "chat.read"):
                # gh #47: chat reads are read-class (gate-free), so
                # this status event is the user's ONLY view of them.
                emit("status", {"text":
                    f"agent read chat {args.get('chat_id')} for "
                    f"context" if name == "chat.read"
                    else "agent looked through your chat list for "
                         "context"})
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
