"""The summariser fold: persisted summary events, windowing, replay.

Owns the summariser's request (_fit_ask), the fold (_maybe_compact)
and the shared replay of the event log (_project/_replay) that both
the fold and run_turn use. Depends on agentcore.context,
agentcore.summary and agentcore.client.
"""
import json
import logging

from . import client
from .context import (_budget, _cap_chars, _context_chars, _DEFAULT_WINDOW,
                      _estimate, _window)
from .summary import _clamp_summary, _summary_head, _summary_tokens

log = logging.getLogger("troubadour.agent")

# gh #60: the transcript's whole vocabulary for a fold. Numbers and
# causes belong to the log; the chat gets one quiet line.
_COMPACTED = "Compacted the earlier conversation to fit the model's context."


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


def _is_image(row) -> bool:
    """The one predicate for "this attachment row is a picture".

    Owned by the projection because both halves of gh #76 ask the same
    question: which images ride the request, and which must be marked as
    absent. SVG keeps the exclusion it shipped with in the gh #45 attach
    path, which never recorded a reason for it."""
    mime = (row or {}).get("mime") or ""
    return mime.startswith("image/") and mime != "image/svg+xml"


def _img_window(turns):
    """Split image-bearing human turns into ``(ride, marked)``.

    ``TROUBADOUR_IMAGE_TURNS`` bounds what rides: image tokens are paid on
    every call, so the window is the honest cost knob (gh #76). What falls
    outside it is written into its own turn text rather than dropped in
    silence -- that silence made the owner re-upload one screenshot eight
    times, and the marker is what lets the agent answer "I saw it then, I
    cannot see it now" instead of inventing or denying.
    """
    from server import config as _config
    n = max(1, int(_config.IMAGE_TURNS))
    return turns[-n:], turns[:-n]


def _project(events):
    """Map stored events to the model's chat.completions view.

    Returns ``(messages, ride)``: the messages, and the ``[(index,
    attachment_rows)]`` pairs of the human turns whose images go out as
    content parts this call -- the newest ``TROUBADOUR_IMAGE_TURNS``, not
    merely the last turn (gh #76; gh #45 Phase 3 shipped one turn, which
    is what the owner hit). A human turn with pictures outside the window
    keeps a written trace in its own text, because replaying it as bare
    text -- or, for an image-only turn, as an empty string -- tells the
    model nothing about what it used to have. Engine rows are not human
    context (gh #42), hence the skip. Callers pass exactly the events to
    project -- _replay does the gh #49 windowing before calling this."""
    messages = []
    pending_calls = None
    image_turns = []
    for ev in events:
        t, p = ev["type"], ev["payload"]
        if t == "user_message":
            if p.get("source") == "engine":
                continue  # #42: machine turns are not human context
            atts = p.get("attachments") or []
            if any(_is_image(a) for a in atts):
                image_turns.append((len(messages), atts))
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
    ride, marked = _img_window(image_turns)
    for idx, atts in marked:
        names = ", ".join(str(a.get("name") or "image")
                          for a in atts if _is_image(a))
        text = messages[idx].get("content") or ""
        note = f"attachments: {names} (image not sent this turn)"
        messages[idx]["content"] = f"{text}\n\n{note}" if text else note
    return messages, ride


def _replay(store, chat_id):
    """Stored events -> model view, windowed at the newest summary.

    Returns (messages, ride, summary); ride is the gh #76 image window
    from _project. gh #49: when a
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
    messages, ride = _project(
        ev for ev in events if ev["seq"] > covers)
    return messages, ride, summary


def _fit_ask(head, tail, covered, limit):
    """The summariser request, oldest whole turn-groups dropped until it
    fits ``limit`` (gh #49's late-enable trap: the summariser rides the
    same endpoint and window, so an unbounded ask 400s before the fold
    can begin). Dropped rows stay in the log and the chat -- only the
    fold is lossy here, compaction's declared contract.

    Returns ``(ask, dropped)``, or ``(None, dropped)`` when one turn is
    itself larger than the limit and no drop can help.
    """
    groups: list[list] = [[]]
    for m in covered:
        if groups[-1] and m.get("role") == "user":
            groups.append([m])
        else:
            groups[-1].append(m)
    while len(groups) > 1:
        flat = [m for g in groups for m in g]
        if _context_chars(head + flat + tail) <= limit:
            break
        groups.pop(0)
    flat = [m for g in groups for m in g]
    ask = head + flat + tail
    dropped = len(flat) != len(covered)
    if _context_chars(ask) > limit:
        return None, dropped
    return ask, dropped


def _maybe_compact(store, chat_id, cfg, emit, system, messages,
                   schema_chars=0, force=False):
    """gh #49 + gh #58: fold history into a persisted ``summary``
    event when the request about to go out no longer fits its window.

    gh #58 re-pointed the trigger from characters to tokens: the
    budget is the resolved window minus the output and margin
    reserves, converted with the account's measured chars/token ratio
    (schemas charged; see _budget/_estimate), and compact_chars
    survives only as an advanced floor. ``force`` is the reactive
    path: the endpoint already said the request was too big, so the
    budget check is skipped and the fold is the recovery.

    Append-only: the store keeps every row; _replay just stops reading
    below summary["covers_to"]. The cut lands on a human user_message
    boundary -- and on a project chat, on the supervision row carrying
    turn_boundary (gh #72: the one machine turn that owns its chat) --
    never eating the current turn or the last _KEEP_TURNS human turns
    (tool rows follow their user row, so keeping the row keeps the
    group). Chained summaries fold forward: the head summary
    joins the summarizer input and the new covers_to supersedes the
    old, so each fold shrinks the request again and covered text is
    never re-summarized.

    gh #62: the fold is measured and it escalates. The summariser's
    OUTPUT is bounded (max_tokens = a tenth of the window, clamped, and
    a character ceiling on what gets stored), because an unbounded
    summary could come back barely smaller than the history it replaced
    -- the fold landed and the request was still over budget, which is
    the whole feature failing while reporting success. The candidate is
    measured before its row lands, and when it still does not fit the
    cut goes deeper: _KEEP_TURNS human turns, then 1, then 0 (the live
    turn is never eaten at any depth). What no cut reaches is the live
    turn itself, and gh #62 moved that case out of here: the fold says
    what it folded, and _fit -- run against the exact array at the
    moment of sending -- owns the promise that the request fits.

    Returns True only when a summary event landed -- the caller
    rebuilds the request from the store on True and sends as-is on
    False, so a fold that could not run can never loop. A fold that
    cannot run logs its reason and says nothing to the transcript: the
    turn is not over, and _fit still makes what goes out fit. The
    summarizer is one ordinary call with tools=None, so it can never
    spawn a tool round."""
    try:
        if not cfg.get("compact_enabled", True):
            return False
        budget, ratio = _budget(cfg)
        est_chars, est_tokens = _estimate(cfg, messages, schema_chars)
        cap = _cap_chars(cfg)
        if budget is None:
            # No resolved window (a caller outside the engine's
            # chain): the gh #49 character cap alone, unchanged.
            limit = cap if cap > 0 else int(_DEFAULT_WINDOW * ratio)
            if not force and (cap <= 0 or est_chars <= cap):
                return False
        else:
            # the char the fold's own ask must fit inside: the
            # summarizer rides the same endpoint and window, so an
            # unbounded ask 400s before the fold can begin (gh #49's
            # late-enable trap).
            limit = max(int(budget * ratio), 1)
            if not force and est_tokens <= budget:
                return False
        _replayed, _ride, summary = _replay(store, chat_id)
        head = _summary_head(summary)
        covers = int(summary.get("covers_to") or 0) if summary else 0
        events = store.events_after(chat_id, covers)
        user_seqs = [ev["seq"] for ev in events
                     if ev["type"] == "user_message"
                     and (ev["payload"].get("source") != "engine"
                          or ev["payload"].get("turn_boundary"))]
        ask_head = ([{"role": "system", "content": _SUMMARIZE_SYS}]
                    + head)
        ask_tail = [{"role": "user", "content": _SUMMARIZE_ASK}]
        cap_tokens = _summary_tokens(cfg)
        cap_chars = int(cap_tokens * ratio)
        # gh #62: the fold escalates. Its first cut is the gh #49
        # contract (keep _KEEP_TURNS human turns); when the summary that
        # cut produces still leaves the request over budget, the next cut
        # keeps fewer turns -- down to the live turn alone, which the
        # contract never lets a fold eat. A fold that reported
        # over-budget while deeper cuts were still available was giving
        # up, not measuring.
        #
        # But escalation has to be worth its cost, because the floor of
        # a fold is not the kept turns: it is the system prompt, the
        # tool schemas and the summary, none of which any cut can reach.
        # When that floor is itself over budget no cut helps, so the fold
        # stays at the contract depth (the least it may throw away) and
        # spends ONE summariser call, then says so. Guessing that by
        # trying every depth would pay three summaries and discard the
        # kept turns for nothing.
        ceiling = (str(budget) if budget is not None
                   else f"{limit} chars")
        cuts = [k for k in (_KEEP_TURNS, 1, 0) if len(user_seqs) >= k + 1]
        cuts = [k for k in cuts if (user_seqs[-(k + 1)] - 1) > covers]
        if not cuts:
            return False  # nothing older than the kept turns to fold
        deepest = cuts[-1]
        kept_deep, _ride = _project(
            ev for ev in events if ev["seq"] >= user_seqs[-(deepest + 1)])
        # The floor's summary is the LARGEST the clamp allows, so this is
        # an upper bound on the best any fold could ever measure.
        floor_msgs = ([system]
                      + _summary_head({"text": "x" * max(cap_chars, 1)})
                      + kept_deep)
        floor_chars, floor_tokens = _estimate(cfg, floor_msgs, schema_chars)
        # Two different questions, two different numbers. Is a deeper cut
        # worth paying for is answered against the aim (reachable below):
        # when the floor is over the aim no cut reaches it, so escalating
        # would buy loss and nothing else. Did the fold do everything it
        # may do is answered against the smallest aim it could ever hit,
        # max(aim, floor): a fold that gave up everything it is permitted
        # to give up succeeded, and calling that "still over budget" is
        # the sentence this task exists to remove.
        fold_limit = limit if budget is not None \
            else max(limit, floor_chars)
        if budget is None and floor_chars > limit:
            log.warning("fold chat=%s: compact_chars=%d is below the "
                        "agent's own prompt and tool schemas (%.0f "
                        "chars); the fold aims at the smallest request "
                        "it can make, not at the cap", chat_id, cap,
                        floor_chars)
        reachable = (floor_chars <= limit) if budget is None \
            else (floor_tokens <= budget)
        if not reachable:
            # Deeper than the contract is only worth cutting when a
            # deeper cut can actually reach the aim. It cannot here, so
            # the fold keeps the gh #49 depth and, once that cut is spent
            # (a later tool round re-checks the same array), there is
            # nothing left to fold. _fit still bounds the array that goes
            # out, so the turn is not sent blindly; what the fold refuses
            # to do is eat the kept turns round after round for a floor
            # that no cut can lower.
            if len(cuts) > 1:
                log.info("fold chat=%s mode=%s floor=%.0f tokens over %s: "
                         "the system prompt and tool schemas alone "
                         "exceed the aim; folding at the contract depth "
                         "only", chat_id,
                         "chars" if budget is None else "tokens",
                         floor_tokens, ceiling)
            cuts = [k for k in cuts if k == _KEEP_TURNS]
        landed = None
        for keep in cuts:
            boundary = user_seqs[-(keep + 1)]
            new_covers = boundary - 1
            covered, _ride = _project(ev for ev in events
                                         if ev["seq"] < boundary)
            if not covered:
                continue   # only non-projected rows in the span
            kept, _ride = _project(ev for ev in events
                                      if ev["seq"] >= boundary)
            ask, dropped = _fit_ask(ask_head, ask_tail, covered, limit)
            if ask is None:
                log.info("compaction skipped chat=%s mode=%s: one turn "
                         "exceeds the %d-char summariser budget",
                         chat_id,
                         "chars" if budget is None else "tokens", limit)
                return False
            try:
                resp = client.chat(cfg, ask, None, max_tokens=cap_tokens)
            except client.LLMError as exc:
                log.warning("compaction failed chat=%s: summariser "
                            "error: %s", chat_id, str(exc)[:300])
                return False
            text = (resp or {}).get("content")
            if not text:
                log.warning("compaction failed chat=%s: the summariser "
                            "returned no content", chat_id)
                return False
            text, clamped = _clamp_summary(text, cap_chars)
            # The candidate is measured BEFORE its row lands: a summary
            # is only worth writing when the request it produces fits.
            cand = ([system] + _summary_head({"text": text,
                                              "covers_to": new_covers})
                    + kept)
            after_chars, after_tokens = _estimate(cfg, cand, schema_chars)
            over = (after_chars > fold_limit) if budget is None \
                else (after_tokens > budget)
            landed = {"text": text, "covers": new_covers, "keep": keep,
                      "dropped": dropped, "clamped": clamped,
                      "chars": after_chars, "tokens": after_tokens,
                      "over": over,
                      "ask": (resp.get("usage") or {})
                      .get("prompt_tokens")}
            if not over:
                break
            log.info("fold chat=%s keep=%d left %.0f tokens over %s; "
                     "folding deeper", chat_id, keep, after_tokens,
                     ceiling)
        if landed is None:
            return False
        emit("summary", {"text": landed["text"],
                         "covers_to": landed["covers"]})
        # gh #60: the numbers are diagnostics for whoever runs the
        # server, not a message for whoever is chatting. They land on
        # one log line -- including the window and where it came from,
        # which gh #58 had riding the bubble; the assumed window's fix
        # already lives in the Settings field, so the transcript keeps
        # one quiet sentence and nothing else.
        log.info("compacted chat=%s mode=%s est_tokens=%.0f->%.0f "
                 "chars=%d->%d ratio=%.2f window=%d source=%s keep=%d "
                 "floor_tokens=%.0f reachable=%s summary_chars=%d "
                 "clamped=%s dropped_turns=%s fold_left_over=%s "
                 "budget=%s ask_prompt_tokens=%s",
                 chat_id, "chars" if budget is None else "tokens",
                 est_tokens, landed["tokens"], est_chars, landed["chars"],
                 ratio, _window(cfg), cfg.get("context_window_source"),
                 landed["keep"], floor_tokens, reachable,
                 len(landed["text"]), landed["clamped"],
                 landed["dropped"], landed["over"], budget, landed["ask"])
        emit("status", {"text": _COMPACTED})
        return True
    except Exception:  # noqa: BLE001 -- gh #49: never kill a turn
        log.exception("compaction failed unexpectedly chat=%s; the fit "
                      "still bounds what goes out", chat_id)
        return False
