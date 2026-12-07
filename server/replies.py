"""Reply notices: the rule that decides who may be pinged (gh #70).

Pure functions only, importable without a server, so the whole rule can be
exercised without booting a second FastAPI app. Three questions, three
different pieces of evidence -- collapsing them is what made the first draft of
this wrong twice, both times caught by measurement rather than by reading:

**Is this turn a completed reply?** ``final_reply_event`` judges the *row*: an
assistant row that is neither harness-written nor machine-authored. It cannot
ask "was a human asking?" -- the caller's tail starts after its own ``seq0``,
which already excludes the user echo row, so requiring a human row there vetoes
every real turn. That question is answered one level up by the turn's provenance
(``source == "user"``) and by :func:`is_direct_chat`.

**Has the person seen it?** ``is_seen`` compares the reply's per-chat ``seq``
with ``chats.last_read_seq``, the pair ``chats_list`` already subtracts for the
unread dot. A wall clock was tried first and is wrong: ``Store._now`` truncates
to whole seconds while ``last_read_at`` is fractional, so a reply landing in its
chat's own second compared as already-read (measured on a chat that had never
been opened).

**Which turn is this, so a retry cannot double it?** ``notice_ref`` returns the
closing row's *global* ``events.id``. Not ``seq``: seq restarts at 1 in every
chat, so two chats' first replies would share a key and one alert would be
swallowed by the other's dedup.

A live WebSocket viewer appears nowhere in this module. A hidden tab, a second
device and a chat left open in the background all hold sockets, and none of them
means the reply was read; that conflation was gh #70's central complaint about
the old ``hub.count`` gate.
"""

#: Stored row kinds that report an interruption instead of an answer.
#:
#: A stopped turn keeps its partial text in the log, and a boot heal writes
#: ``interrupted`` over an unclosed one (``server/storage/schema.py:
#: _heal_interrupted_turns``). Treating either tail as completion would ping for
#: a turn that never answered, and re-ping on every stop-and-retry, so one of
#: these anywhere in the tail vetoes the candidate. Failures keep their own,
#: louder surface: ``Engine._surface_done`` still posts the important row.
FAILURE_TYPES = ("interrupted", "error")

REPLY_NOTICE_TITLE = "Reply ready"
"""The title of a reply notice, and half of what identifies its rows.

A fixed word, deliberately:

* it carries no reply text of its own -- the body is the reply's first words and
  the chat itself is one tap away, so a lock screen shows a preview, not a
  message someone might not want read over their shoulder;
* it makes our rows findable by one equality test, so "is this row a reply
  notice?" never depends on parsing prose (:func:`is_reply_notice`).

A constant title is also precisely why the target must be per-turn: Android
collapses a poll batch on ``(category, title, target)``
(``android/app/src/main/java/org/troubadour/app/Notify.java``), so with a fixed
title the target is the only thing keeping two replies apart.
"""


def turn_completed(tail) -> bool:
    """True when the rows after a turn began with success, not a stop or failure."""
    return not any((ev.get("type") or "") in FAILURE_TYPES for ev in tail)


def is_direct_chat(chat) -> bool:
    """True for a conversation the person reads as their own: main or side.

    Internal channels (scheduled tasks, heartbeats) and project transcripts
    (``kind='agent'``) are the inter-agent surface gh #38 made invisible by
    default. A reply there is not something the person solicited in a chat they
    are watching, and pinging for it would resurrect the noise #38 removed.
    """
    if not chat:
        return False
    return not bool(chat.get("internal")) and chat.get("kind") != "agent"


def _is_real_reply(ev) -> bool:
    """True when an assistant row is an answer, not provenance or a handoff.

    Two exclusions, both about the row itself:

    * ``harness`` -- the "Stopped." line and the supervisor's own notes
      (``agentcore/loop.py``, ``server/supervisor.py``) are written by the
      harness; the chat titler refuses to treat them as a reply either.
    * ``source == "engine"`` -- a machine-authored assistant row (gh #42), which
      no surface may present as the answer to a human question.
    """
    if (ev.get("type") or "") != "assistant_message":
        return False
    payload = ev.get("payload") or {}
    return not payload.get("harness") and payload.get("source") != "engine"


def final_reply_event(tail):
    """The row that closed ``tail`` with an answer, or None.

    The last assistant row that is a real reply (see :func:`_is_real_reply`). An
    attachment-only reply has no prose and is still a reply, so emptiness is
    never a filter -- that is the case gh #70 lists beside text-only and
    tool-assisted turns.

    **"Was a human asking?" is deliberately not asked here.** See the module
    docstring: the caller's tail cannot contain the echo row, so asking would
    veto every real turn. The authorship test lives in
    ``Engine._surface_done`` (``source == "user"``) and
    :func:`is_direct_chat`, where the evidence actually is.
    """
    for ev in reversed(list(tail)):
        if _is_real_reply(ev):
            return ev
    return None


def is_seen(*, reply_seq: int, chat_last_read_seq: int) -> bool:
    """True when the chat has been read past this reply, so alerting is redundant.

    One comparison, same units, both scoped to one chat: the reply row's ``seq``
    against ``chats.last_read_seq``, which ``Store.chat_mark_read`` raises to
    that chat's highest event seq whenever any device focuses it
    (``web/shell.js:markChatRead`` -> ``POST /api/chats/<id>/read``). This is the
    same pair ``chats_list`` subtracts to decide the unread dot, so the alert and
    the dot agree by construction rather than by luck.

    Because the cursor lives on the chat row and not in a device, reading on the
    phone stops the browser alerting and vice versa: the multi-device case for
    free, with no new state. Nothing in the read path advances it --
    ``GET /api/notifications`` never marks anything read, which is the difference
    between "alert only what nobody has seen" and "alert nothing at all".
    """
    return int(reply_seq or 0) <= int(chat_last_read_seq or 0)


def notice_ref(chat_id: int, event_id: int) -> int:
    """The stable per-turn identity: the closing reply row's global id.

    Re-evaluating the same turn yields the same id, so a reconnect, an offline
    catch-up or a retried write cannot produce a second notice; a later turn in
    the same chat differs, so it alerts again; a turn in another chat can never
    collide -- which is why this is ``events.id`` and not ``events.seq``.
    ``chat_id`` stays in the signature because every caller is already
    chat-scoped, and it keeps the identity readable in one place if the storage
    key ever moves.
    """
    return int(event_id)


def notice_target(chat_id: int, event_id: int) -> str:
    """The deep link, and therefore the per-turn half of Android's dedup key.

    ``chat/<chat id>/<global event id>``: ``parseDeepLink`` (``web/android.js``)
    reads ``chat`` plus the id and ignores the rest, so a tap opens exactly the
    right chat -- asserted against the shipped parser by
    ``tests/test_reply_notifications.py`` -- and the trailing element keeps two
    turns of one chat from sharing a key. That is the requirement "distinct turns
    with identical titles must not disappear", decided by this string.
    """
    return f"chat/{int(chat_id)}/{int(event_id)}"


def is_reply_notice(row) -> bool:
    """True when a stored notification row is one of ours.

    Three cheap tests, all of them needed: ``feed_items.ref_id`` carries
    approval ids on ``needs_you`` rows (gh #61), so a ``ref_id`` may only be read
    as an event id once the kind and the title both match.
    """
    if (row.get("kind") or "") != "work_done":
        return False
    if (row.get("title") or "") != REPLY_NOTICE_TITLE:
        return False
    return int(row.get("ref_id") or 0) > 0


def notice_body(text) -> str:
    """A preview of the reply: whitespace collapsed, stored whole.

    No length cut, deliberately, and this changed under me. The first version
    capped it at 200 because ``Engine._surface_done`` cut its digest to 200, and
    "match the sibling notice" was the evidence. gh #124 (merged to main while
    this PR was open) removed that cut -- a digest body is stored whole and
    bounded only where it is DISPLAYED, at ``server/android.py:NOTIFY_BODY_MAX``,
    a pre-existing device bound. Keeping a stored cut here would be exactly what
    #124 set out to remove: a limit with no requirement behind it, that also
    makes the two notice shapes disagree about what a body is. Storage is not
    the display surface.
    """
    return " ".join(str(text or "").split())


__all__ = [
    "FAILURE_TYPES",
    "REPLY_NOTICE_TITLE",
    "final_reply_event",
    "is_direct_chat",
    "is_reply_notice",
    "is_seen",
    "notice_body",
    "notice_ref",
    "notice_target",
    "turn_completed",
]
