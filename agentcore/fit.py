"""The hard fit that guarantees the outgoing array respects its window.

Owns the trim ladder: the fit's bounds, the elide pass, the floor,
the room computation and the refusal judgement. The fit is the step
that makes "compacted, but still over budget" impossible. Depends on
agentcore.context (_budget/_cap_chars/_request_chars) and agentcore.summary
(_is_summary_head).
"""
import logging
import math

from .context import (_budget, _cap_chars, _request_chars, _row_call_chars,
                      _row_chars, _row_images, _row_text_chars)
from .summary import _is_summary_head

log = logging.getLogger("troubadour.agent")

# gh #62: what the fit gives up, said in the same register as the fold:
# one sentence, no numbers. "history" is everything older than the live
# turn; "turn" means the message being answered had to be shortened.
_FIT_HISTORY = "Trimmed older tool output and images to fit the model's context."
_FIT_TURN = "Shortened this conversation to fit the model's context window."


#: The floor pieces live past the conversation itself, each with its
#: own sentence: what the fit gives up when trimming rows was not
#: enough. One home for the ladder's vocabulary -- every kind ``_fit``
#: can return has exactly one status sentence here, and the turn loop
#: emits it when the transcript should say what was given up.
_FIT_SUMMARY = ("Shortened the summary of older history to fit the "
                "model's context window.")
_FIT_INSTRUCTIONS = ("Shortened the agent's own instructions to fit the "
                     "model's context window.")
_FIT_TOOLS = ("Sent without tool definitions to fit the model's context "
              "window.")
_FIT_STATUS = {"history": _FIT_HISTORY, "turn": _FIT_TURN,
               "summary": _FIT_SUMMARY,
               "instructions": _FIT_INSTRUCTIONS,
               "tools": _FIT_TOOLS}


#: A row trimmed below this is no longer carrying information worth
#: the round trip: the fit stops cutting a row here and moves on.
_MIN_MSG_CHARS = 200


#: What a cut leaves behind, so the model can tell trimmed content
#: from content that never existed.
_FIT_TOOL = "[tool output trimmed to fit the context window]"
_FIT_IMG = "[image dropped to fit the context window]"
_FIT_ELIDE = "[...trimmed to fit the context window...]"


#: The smallest a row can be after one elide pass: head, marker, tail.
#: A row at or below this cannot be cut again, so a trim pass whose
#: candidate test ignored it would re-pick the same row forever -- the
#: fit has to release a row exactly when cutting stops shrinking it.
_ELIDED_MIN = _MIN_MSG_CHARS + len(_FIT_ELIDE) + 2


def _elide(text, cap):
    """Keep the head and tail of ``text``, replace the middle. The ends
    of a tool result or a user turn carry its gist; the middle is what
    a window too small for the whole thing gets to lose.

    The result is never longer than ``text``. An elide is a loss and a
    trim loop decides what to cut next by whether the row got smaller,
    so an elide that came back bigger -- head and tail of a row shorter
    than head+marker+tail are the same text, counted twice -- hands the
    loop a row it can pick again forever. That is how the gh #62 spin
    started: the cut was not a cut."""
    if len(text) <= cap:
        return text
    keep = max(cap // 2, 40)
    kept = text[:keep] + "\n" + _FIT_ELIDE + "\n" + text[-keep:]
    return kept if len(kept) < len(text) else text


def _collapse_call(c):
    """A superseded call with its arguments emptied, its shape intact.

    Appended rows carry the nested OpenAI shape (a ``function`` dict);
    fixtures and older rows carry the flat one. Either keeps every key,
    ``id`` and ``name`` included, so the pairing the endpoint validates
    still matches; ``{}`` is valid JSON, so no endpoint can call the
    collapse malformed. Only the argument text -- content the agent
    provably already acted on -- is dropped."""
    if isinstance(c.get("function"), dict):
        return {**c, "function": {**c["function"], "arguments": "{}"}}
    return {**c, "arguments": "{}"}


def _fit_cap(size, over) -> int:
    """The cap that takes ``over`` chars out of a ``size``-char row: the
    smallest cut that reaches the target, and never a cut of nothing.

    ``over`` rounds up. Truncating it (gh #62 had ``int(excess())``)
    turned a fractional excess into a demanded loss of zero, which --
    with a row whose head+marker+tail measured exactly its own length --
    was a trim that could not terminate."""
    return max(_MIN_MSG_CHARS,
               size - math.ceil(over) - len(_FIT_ELIDE) - 2)


def _fit_floor(messages, schema_chars) -> float:
    """Chars no trim and no fold can reach: the system rows, the fold's
    summary head, the tool-call argument payloads of the turn being
    answered (truncating those would hand the endpoint invalid JSON),
    and the schemas.

    gh #62 named "the system prompt, the tool schemas and the summary"
    and stopped there, which was half right and half wrong in the two
    directions that matter. The live turn is NOT part of the floor: the
    fit cuts it, and cutting it is exactly what the fold could not do.
    The summary IS: the summariser call that produced it has already been
    paid for, its size was bounded at fold time by _clamp_summary, and a
    fit that shaved it to a marker spent the call to produce a worse
    request -- which is what it was doing before this was written down.
    What the fit gives up is tool output and old conversation rows, in
    that order; never the thing compaction wrote.

    Older turns' tool-call payloads are not floor either, and gh #62
    counted them as if they were. They are rows, and a fold replaces
    every row older than the kept window with the summary, so a chat long
    enough to have accumulated them read as a window too small for the
    agent's own skeleton -- chat 1005 measured floor=213227 against a
    room=93291, ~200000 of it payloads a fold deletes -- and the turn was
    refused with "raise the context window in Settings" while the
    compactor still had work it could have done. Only the payloads the
    live turn carries are floor even against the fit: a superseded
    call has run, so its arguments collapse to ``{}`` a rung below the
    tool outputs, and only a payload the turn being answered still
    needs is cuttable by nothing. Past this floor the fit cuts its own
    furniture -- the summary, the instructions, the schemas -- before
    anything is sent over the window rather than refused."""
    floor = float(schema_chars)
    live = max((i for i, m in enumerate(messages)
                if m.get("role") == "user"), default=0)
    for i, m in enumerate(messages):
        if m.get("role") == "system" or _is_summary_head(m):
            floor += _row_text_chars(m)
        if m.get("tool_calls") and i >= live:
            floor += _row_call_chars(m)
    return floor


def _cap_unreachable(cfg, floor, slack=1.0) -> bool:
    """True when compact_chars is the only bound and sits below the
    smallest well-formed request.

    With a resolved window the endpoint bounds the request whatever the
    cap says, so a cap below the floor is still worth chasing as far as
    the window allows. With no resolved window there is nothing else to
    protect, and cutting toward a figure the array can never reach is
    loss that buys nothing."""
    budget, _ratio = _budget(cfg)
    cap = _cap_chars(cfg)
    return budget is None and cap > 0 \
        and cap * slack < floor + _MIN_MSG_CHARS


def _fit_room(cfg, messages, schema_chars, slack=1.0):
    """(room_chars, floor_chars) for this array, or (None, None) when
    nothing bounds it (no resolved window and no compact_chars).

    ``room`` is what the fit aims at: the tighter of the endpoint's
    token budget and the operator's character cap. The two are not the
    same kind of number -- the budget is measured against the endpoint,
    the cap is a policy the operator chose -- and only the cap may move
    when it falls below ``floor + _MIN_MSG_CHARS``. Such a cap cannot be
    reached by any cut: the agent's own prompt and tool schemas alone
    exceed it. Aiming at it anyway would trim every row toward a figure
    the request can never meet and still send over it, so the aim rises
    to the smallest well-formed request. That is a change of aim, not a
    licence to oversend: an endpoint's own budget is never lifted.
    """
    budget, ratio = _budget(cfg)
    cap = _cap_chars(cfg)
    floor = _fit_floor(messages, schema_chars)
    smallest = floor + _MIN_MSG_CHARS
    if budget is None:
        if cap <= 0:
            return None, None
        if _cap_unreachable(cfg, floor, slack):
            return smallest, floor
        return cap * slack, floor
    room = budget * slack * ratio
    if cap > 0:
        room = min(room, max(cap * slack, smallest))
    return room, floor


def _fit(cfg, messages, schema_chars, slack=1.0):
    """Cut the array that is about to be sent until it fits its window.

    gh #62 + owner order 11-22: the fit never refuses. The fold's
    ladder can only cut history older than the live turn, and the live
    turn is not a bounded thing -- it is the message being answered
    plus every tool result the turn has already run plus its attached
    images. When a window cannot hold what a fold and a row-trim
    leave, the fit gives up its own furniture next: the fold's summary
    is shortened (``"summary"``), the agent's instructions are
    shortened (``"instructions"``), and finally the tool schemas are
    dropped for this request (``"tools"``). A degraded turn still
    answers; a refused turn answers nothing, and the one failure the
    old code named a Settings problem was a conversation this ladder
    can serve.

    The cost order is fixed: attached images first (largest, and the
    pixels survive on disk and in the user's transcript), then the
    oldest tool outputs, then the argument payloads of superseded tool
    calls (the calls ran; only their pairing has to survive), then the
    largest older rows of the conversation, then -- only when nothing
    else reached it -- the message being answered, then the floor
    pieces above. Each cut is measured before the next, so the smallest
    sufficient loss is what lands -- measured by accounting for the
    loss a cut made, not by re-serializing the array: the fit's cost is
    one pass over the rows whatever the array's size, and gh #62's
    per-pass re-serialization is what held the GIL for hours.

    Rows are never deleted or reordered -- ``shot_idx`` indexes this
    array by position -- and pairing survives: a tool row keeps its
    ``tool_call_id``, a superseded call keeps its ``id`` and ``name``,
    so the gh #49 trap (b) pin stands; the append-only store is
    untouched -- this edits the outgoing array, not the log.

    Returns ``(messages, kinds)``: ``kinds`` names, in ladder order,
    every loss the array paid -- ``"history"``, ``"turn"``,
    ``"summary"``, ``"instructions"``, ``"tools"`` -- empty when nothing
    moved. A caller that sees ``"tools"`` sends the request with no
    tool definitions. When even the bottom of the ladder is over the
    target, the smallest request is what goes out and the log says so:
    that remainder is the endpoint's bound to judge, not a settings
    error to announce.
    """
    room, floor = _fit_room(cfg, messages, schema_chars, slack)
    if room is None:
        return messages, []
    if _cap_unreachable(cfg, floor, slack):
        # The cap is the only bound here and it is below the smallest
        # request this agent can make: no cut reaches it and there is no
        # endpoint bound for a cut to defend, so trimming would be loss
        # bought with nothing. Send what there is and name the setting.
        log.warning("fit: compact_chars=%d is below this agent's smallest "
                    "possible request (%.0f chars); the array goes out "
                    "untrimmed", _cap_chars(cfg), floor + _MIN_MSG_CHARS)
        return messages, []

    sc = schema_chars
    over = _request_chars(cfg, messages, sc) - room
    if over <= 0:
        return messages, []
    kinds: list = []

    def mark(name):
        if name not in kinds:
            kinds.append(name)

    def cut(m, content, name="history"):
        """Give up one row's content and book what that row just lost.

        Every row this function touches it touches once, so the ladder
        below is bounded by the number of rows: no row can be picked
        again after a cut that did not shrink it."""
        nonlocal over
        before = _row_chars(cfg, m)
        m["content"] = content
        over -= before - _row_chars(cfg, m)
        mark(name)

    # 1. images, oldest first.
    for m in messages:
        if over <= 0:
            break
        c = m.get("content")
        if isinstance(c, list) and _row_images(m):
            txt = " ".join(str(p.get("text", "")) for p in c
                           if isinstance(p, dict)
                           and p.get("type") == "text").strip()
            cut(m, f"{txt}\n{_FIT_IMG}".strip())
    # 2. tool outputs, oldest first: the agent already read them and
    #    acted; the model that continues does not need their bodies.
    for m in messages:
        if over <= 0:
            break
        if (m.get("role") == "tool"
                and len(str(m.get("content") or "")) > len(_FIT_TOOL)):
            cut(m, _FIT_TOOL)
    # 2b. the argument payloads of superseded calls: every call older
    #     than the live turn has run, so its arguments are pairing
    #     furniture now. Chat 1005's floor was mostly this text -- a
    #     fold deletes it; a fit that cannot fold collapses it, which
    #     is the same loss at request level instead of store level.
    last_user = max((i for i, m in enumerate(messages)
                     if m.get("role") == "user"), default=None)
    if last_user is not None:
        for i, m in enumerate(messages):
            if over <= 0:
                break
            if m.get("tool_calls") and i < last_user:
                before = _row_chars(cfg, m)
                m["tool_calls"] = [_collapse_call(c)
                                   for c in m["tool_calls"]]
                lost = before - _row_chars(cfg, m)
                if lost > 0:
                    over -= lost
                    mark("history")
    # 3. the rest of the conversation, largest row first, never the
    #    message being answered (that one is step 4). One pass, biggest
    #    first: a row is only handed to _elide once, and only kept if
    #    the cut actually made it smaller.
    older = [m for i, m in enumerate(messages)
             if i != last_user and m.get("role") in ("user", "assistant")
             and isinstance(m.get("content"), str)
             and len(m["content"]) > _ELIDED_MIN
             and not _is_summary_head(m)]
    for m in sorted(older, key=lambda m: len(m["content"]), reverse=True):
        if over <= 0:
            break
        kept = _elide(m["content"], _fit_cap(len(m["content"]), over))
        if len(kept) < len(m["content"]):
            cut(m, kept)
    # 4. last resort among rows: the message being answered, shortened
    #    rather than dropped -- a partial question still beats a dead
    #    turn, and past this point the loss falls on the agent itself.
    if over > 0 and last_user is not None:
        m = messages[last_user]
        if isinstance(m.get("content"), str) \
                and len(m["content"]) > _ELIDED_MIN:
            kept = _elide(m["content"], _fit_cap(len(m["content"]), over))
            if len(kept) < len(m["content"]):
                cut(m, kept, "turn")
    # 5. the fold's summary: painful (it is the memory the summariser
    #    call paid for) and cheaper than losing the tools or the
    #    instructions wholesale.
    for m in messages:
        if over <= 0:
            break
        if (_is_summary_head(m) and isinstance(m.get("content"), str)
                and len(m["content"]) > _ELIDED_MIN):
            kept = _elide(m["content"], _fit_cap(len(m["content"]), over))
            if len(kept) < len(m["content"]):
                cut(m, kept, "summary")
    # 6. the agent's own instructions, largest first: an elided prompt
    #    changes how the model behaves; a refused turn has no behavior
    #    to change.
    system = [m for m in messages
              if m.get("role") == "system"
              and isinstance(m.get("content"), str)
              and len(m["content"]) > _ELIDED_MIN]
    for m in sorted(system, key=lambda m: len(m["content"]),
                    reverse=True):
        if over <= 0:
            break
        kept = _elide(m["content"], _fit_cap(len(m["content"]), over))
        if len(kept) < len(m["content"]):
            cut(m, kept, "instructions")
    # 7. the tool schemas: the request goes out without them and the
    #    model answers in text. This is the bottom of the ladder --
    #    ``over`` is booked the whole schema payload because
    #    ``_request_chars`` charged it.
    if over > 0 and sc > 0:
        over -= sc
        sc = 0
        mark("tools")
    if over > 0:
        # Nothing left that any cut can shorten: a live-turn payload
        # larger than the window, every row already at its marker.
        # Whether that is fatal is the endpoint's judgement, and it is
        # told the truth -- the smallest request goes out and its 400,
        # if any, carries its own bound.
        log.warning("fit: the array is at its smallest well-formed size "
                    "and still measures %d chars over the %d-char "
                    "target; sending the smallest request it can make",
                    int(over), int(room))
        return messages, kinds
    log.info("fit chat-window: trimmed to %d chars room kinds=%s",
             int(room), ",".join(kinds))
    return messages, kinds
