"""The summariser fold: persisted summary events, windowing, replay.

Owns the summariser's request (_fit_ask), the fold (_maybe_compact)
and the shared replay of the event log (_project/_replay) that both
the fold and run_turn use. Depends on agentcore.context,
agentcore.summary and agentcore.client.
"""
import json
import logging

from .rewind import REWIND_NOTE, drop_rewound
from . import builtin_audio, cards, client
from .fit import TurnBoundary
from .context import (_budget, _cap_chars, _context_chars, _DEFAULT_WINDOW,
                      _estimate, _window)
from .summary import (SUMMARIZE_ASK_FRESH, SUMMARIZE_ASK_UPDATE,
                      SUMMARIZE_SYS_FRESH, SUMMARIZE_SYS_UPDATE, TAIL_SHARES,
                      _SUMMARY_HEADROOM_TOKENS, _clamp_summary,
                      _summary_head, _summary_tokens, extract_summary)

log = logging.getLogger("troubadour.agent")

# gh #60: the transcript's whole vocabulary for a fold. Numbers and
# causes belong to the log; the chat gets one quiet line.
_COMPACTED = "Compacted the earlier conversation to fit the model's context."


def _event_size(ev) -> int:
    """What one stored event weighs, for sizing the verbatim tail."""
    try:
        return len(json.dumps(ev["payload"], default=str))
    except (TypeError, ValueError):
        return 0


def _tail_boundary(events, user_seqs, share):
    """The human-turn boundary that keeps about ``share`` of the unsummarised
    conversation verbatim (the Pareto split: the newest ~20% stays word for
    word, only the older remainder is summarised).

    Whole turns only, so a tool call is never separated from its result, and
    never less than the live turn: the boundary is the OLDEST turn start whose
    tail still fits the share, else the newest turn start (the live turn alone).
    """
    total = sum(_event_size(ev) for ev in events) or 1
    sizes: dict = {}
    for ev in events:
        sizes[ev["seq"]] = _event_size(ev)
    ordered = sorted(sizes)
    suffix: dict = {}
    run = 0
    for seq in reversed(ordered):
        run += sizes[seq]
        suffix[seq] = run
    best = user_seqs[-1]
    for seq in reversed(user_seqs):
        if suffix.get(seq, 0) <= share * total:
            best = seq
        else:
            break
    return best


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

    ``TROUBADOUR_IMAGE_TURNS`` is an opt-in window (0, the default, sends
    every picture-bearing turn). What falls outside a configured window is written into its own turn text rather than dropped in
    silence -- that silence made a user re-upload one screenshot eight
    times, and the marker is what lets the agent answer "I saw it then, I
    cannot see it now" instead of inventing or denying.
    """
    from server import config as _config
    n = int(_config.IMAGE_TURNS)
    if n <= 0:
        return turns, []        # default: every picture-bearing turn rides
    return turns[-n:], turns[:-n]


def _project(events, store=None, chat_id=None):
    """Map stored events to the model's chat.completions view.

    Returns ``(messages, ride)``: the messages, and the ``[(index,
    attachment_rows)]`` pairs of the human turns whose images go out as
    content parts this call -- the newest ``TROUBADOUR_IMAGE_TURNS``, not
    merely the last turn (gh #76; gh #45 Phase 3 shipped one turn, which
    is what a user hit). A human turn with pictures outside the window
    keeps a written trace in its own text, because replaying it as bare
    text -- or, for an image-only turn, as an empty string -- tells the
    model nothing about what it used to have. Engine rows are not human
    context (gh #42), but they are instructions: one nobody has answered
    yet is the prompt of the turn now starting, so it goes out (gh #42
    dropped it too, and a cron or a project worker was never told its
    task). Once answered it leaves later turns' context, unless it is
    flagged ``keep`` -- a project note or an approval decision, which
    stays part of that chat's working memory. A turn that ended in an
    error counts as answered: its retry carries its own prompt. Callers
    pass exactly the events to project -- _replay does the gh #49
    windowing before calling this."""
    events = list(events)
    # A card can follow any result. Only fold it into that result when a
    # subsequent call in the same batch still needs adjacent tool rows.
    last_call = {e["payload"]["round_id"]: i for i, e in enumerate(events)
                 if e["type"] == "tool_call" and e["payload"].get("round_id")}
    answered = max((i for i, ev in enumerate(events)
                    if ev["type"] in ("assistant_message", "error")),
                   default=-1)
    messages = []
    live_marked = False
    round_id = None
    round_row = None
    pending_calls = None
    pending_cards: list[str] = []
    image_turns = []
    for i, ev in enumerate(events):
        t, p = ev["type"], ev["payload"]
        if t in ("user_message", "assistant_message", "error", "interrupted"):
            round_id = round_row = None
        if t == "user_message":
            if (p.get("source") == "engine" and i < answered
                    and not p.get("keep")):
                continue  # #42: an answered machine turn is not context
            atts = p.get("attachments") or []
            if any(_is_image(a) for a in atts):
                image_turns.append((len(messages), atts))
            boundary = (p.get("source") != "engine" or p.get("turn_boundary")
                        or (i > answered and not live_marked and not p.get("guidance")))
            row = TurnBoundary if boundary else dict
            if i > answered and boundary:
                live_marked = True
            messages.append(row(role="system" if p.get("guidance") else "user",
                                content=p.get("text", "") + (p.get("note") or "")
                                + builtin_audio.attachment_note(atts, store, chat_id)))
            pending_calls = None
            pending_cards.clear()
        elif t == "rewind":
            # #258: where history changed, and that its effects stayed
            messages.append({"role": "system", "content": REWIND_NOTE})
            pending_calls = None
            pending_cards.clear()
        elif t == "assistant_progress":
            round_id = p.get("block_id")
            round_row = {"role": "assistant", "content": p["text"]}
            messages.append(round_row)
            pending_calls = None
        elif t == "assistant_message":
            messages.append({"role": "assistant",
                             "content": p.get("text", "")})
            pending_calls = None
            pending_cards.clear()
        elif t == "card":
            # #35: project stored cards back into model context (bounded to 4000 chars)
            # while never breaking assistant(tool_calls) -> tool adjacency.
            rendered = cards.format_card_for_replay(p)
            if (round_row and messages and messages[-1]["role"] == "tool"
                    and pending_calls is None and last_call.get(round_id, -1) > i):
                # Cards can follow a result before the next call in this batch.
                messages[-1]["content"] += "\n" + rendered
            elif pending_calls is not None:
                pending_cards.append(rendered)
            else:
                round_id = round_row = None
                messages.append({"role": "assistant", "content": rendered})
        elif t == "tool_call":
            if p.get("round_id"):
                if p["round_id"] != round_id:
                    round_id = p["round_id"]
                    round_row = {"role": "assistant", "content": None}
                    messages.append(round_row)
                pending_calls = round_row.setdefault("tool_calls", [])
            elif pending_calls is None:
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
            content = f"ok={p.get('ok')} {out}"
            if pending_cards:
                extra = "\n".join(pending_cards)
                pending_cards.clear()
                content = content + "\n" + extra
            messages.append({"role": "tool",
                             "tool_call_id": p.get("call_id", ""),
                             "content": content})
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
    # #258: rows a rewind withdrew leave the view first, so a summary
    # written inside a withdrawn range is not the one that windows it
    events = drop_rewound(store.events_after(chat_id, 0))
    summary, covers = None, 0
    for ev in reversed(events):
        if ev["type"] == "summary":
            summary = ev["payload"]
            covers = int(summary.get("covers_to") or 0)
            break
    messages, ride = _project(
        (ev for ev in events if ev["seq"] > covers), store, chat_id)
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
    never eating the current turn or the newest ~20% of the conversation
    (whole turns; tool rows follow their user row, so keeping the row keeps
    the group). The summariser sees only the older ~80%. Chained summaries fold forward: the head summary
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
    cut goes deeper: a 20% tail, then 10%, then none (the live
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
        events = drop_rewound(store.events_after(chat_id, covers))
        user_seqs = [ev["seq"] for ev in events
                     if ev["type"] == "user_message"
                     and (ev["payload"].get("source") != "engine"
                          or ev["payload"].get("turn_boundary"))]
        # The anchored iterative form (Factory's finding, and how Claude Code
        # carries a summary across folds): with a memory already held the
        # summariser UPDATES it with the newly-covered span instead of
        # regenerating it, so what the new part does not change survives.
        updating = bool(head)
        ask_head = ([{"role": "system", "content":
                      SUMMARIZE_SYS_UPDATE if updating
                      else SUMMARIZE_SYS_FRESH}] + head)
        ask_tail = [{"role": "user", "content":
                     SUMMARIZE_ASK_UPDATE if updating
                     else SUMMARIZE_ASK_FRESH}]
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
        if not user_seqs:
            return False
        cuts = []                    # [(tail share, boundary seq)], deepest last
        for share in (*TAIL_SHARES, 0.0):
            boundary = (user_seqs[-1] if share == 0.0
                        else _tail_boundary(events, user_seqs, share))
            if (boundary - 1) > covers and boundary not in [c[1] for c in cuts]:
                cuts.append((share, boundary))
        if not cuts:
            return False  # nothing older than the kept tail to fold
        deepest = cuts[-1]
        kept_deep, _ride = _project(
            (ev for ev in events if ev["seq"] >= deepest[1]), store, chat_id)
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
            cuts = cuts[:1]
        landed = None
        for keep, boundary in cuts:
            new_covers = boundary - 1
            covered, _ride = _project(
                (ev for ev in events if ev["seq"] < boundary), store, chat_id)
            if not covered:
                continue   # only non-projected rows in the span
            kept, _ride = _project(
                (ev for ev in events if ev["seq"] >= boundary), store, chat_id)
            ask, dropped = _fit_ask(ask_head, ask_tail, covered, limit)
            if ask is None:
                log.info("compaction skipped chat=%s mode=%s: one turn "
                         "exceeds the %d-char summariser budget",
                         chat_id,
                         "chars" if budget is None else "tokens", limit)
                return False
            # room for the scratchpad and a reasoning model's thinking on top
            # of the summary itself; one retry with twice the room when the
            # reply was cut off before the summary closed
            text, complete, tries = None, False, 0
            for room in (cap_tokens + _SUMMARY_HEADROOM_TOKENS,
                         2 * (cap_tokens + _SUMMARY_HEADROOM_TOKENS)):
                tries += 1
                try:
                    resp = client.chat(cfg, ask, None, max_tokens=room)
                except client.LLMError as exc:
                    log.warning("compaction failed chat=%s: summariser "
                                "error: %s", chat_id, str(exc)[:300])
                    return False
                text, complete = extract_summary(
                    (resp or {}).get("content"),
                    (resp or {}).get("finish_reason"))
                if complete and text:
                    break
            if not text:
                log.warning("compaction failed chat=%s: the summariser "
                            "returned no content", chat_id)
                return False
            if not complete:
                log.warning("compaction failed chat=%s: the summary was cut "
                            "off twice (%d tokens allowed); not stored",
                            chat_id, room)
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
                 "chars=%d->%d ratio=%.2f window=%d source=%s tail_share=%.2f "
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
