"""Which stored events a chat rewind withdraws (gh #254 / #258).

The chat log is append-only: a rewind deletes nothing. It is a stored
``rewind`` event whose payload names ``from_seq``; every event with
``from_seq < seq < rewind.seq`` is withdrawn from the conversation, the
same non-destructive way the gh #49 ``summary`` marker windows the model
view with ``covers_to``. Several rewinds withdraw the union of their
ranges, and a rewind that is itself inside a withdrawn range withdraws
nothing more than the union already does (it was written before the
later rewind, so its range ends inside it or before it).

This module is the one owner of that rule. The model replay and the
compaction read (agentcore/fold.py) and the agent's own history tools
(agentcore/tools.py) call :func:`drop_rewound`; readers that keep the
full log on purpose are listed in docs/chat-rewind.md. No UI creates
rewind events any more (#313): only events stored by the removed
Edit & resend / Regenerate controls are honoured.
"""
from __future__ import annotations

#: What the model is told where a rewind sits in its view. Side effects of
#: the withdrawn turns are real and stay; the model must not assume they
#: were rolled back, nor repeat them blindly.
REWIND_NOTE = ("[harness note] The user rewound the conversation here: the "
               "messages that followed were withdrawn and are no longer part "
               "of it. Anything those turns did (files written, commands run, "
               "approvals given, messages sent) was not undone.")


def spans(events) -> list[tuple[int, int]]:
    """``[(from_seq, rewind_seq)]`` for every rewind event in ``events``."""
    out = []
    for ev in events:
        if ev["type"] == "rewind":
            try:
                out.append((int(ev["payload"].get("from_seq") or 0), int(ev["seq"])))
            except (TypeError, ValueError):
                continue  # a malformed marker withdraws nothing
    return out


def withdrawn(seq: int, ranges) -> bool:
    return any(a < seq < b for a, b in ranges)


def drop_rewound(events) -> list:
    """``events`` without the rows any rewind among them withdrew.

    The rewind events themselves stay (their seq is the open end of their
    own range) so a projection can tell the model where history changed;
    one inside another rewind's range is withdrawn like any other row."""
    events = list(events)
    ranges = spans(events)
    if not ranges:
        return events
    return [ev for ev in events if not withdrawn(int(ev["seq"]), ranges)]


def hidden_ids(store, rows) -> set:
    """Ids of ``rows`` (from any of the user's chats) that a rewind in
    their chat withdrew. For readers that page through raw rows and keep
    their own cursor (the agent's chat.read and chat.recall tools): they
    skip these ids but still advance past them."""
    out: set = set()
    for cid in {r["chat_id"] for r in rows}:
        ranges = spans(store.events_of_type(cid, "rewind"))
        if ranges:
            out |= {r["id"] for r in rows
                    if r["chat_id"] == cid and withdrawn(int(r["seq"]), ranges)}
    return out
