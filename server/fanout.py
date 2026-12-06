"""User-wide fan-out of transient UI frames (gh #65).

``server/engine.py`` owns turns and is at the repo's 1000-line ceiling;
this seam holds the one rule that decides WHO a transient frame goes to,
which is a routing question, not a turn question.

The rule: a frame that describes the ACCOUNT -- what the agent is called,
what it looks like -- is addressed to the user, not to the chat where the
agent happened to make the change. ``identity_updated`` fires from
``agentcore/loop.py`` wherever ``identity.set`` / ``persona.write`` ran,
and per-chat fan-out therefore repainted exactly one tab: whichever one
was lucky enough to be open on that chat. Every other surface -- a second
browser tab, the owner's Android app -- kept the stale identity until it
was reloaded or restarted.

``chat_renamed`` is deliberately NOT in ``USER_WIDE``: its payload names
the chat it renames, so ``Engine.broadcast_chat_renamed`` stays the owner
of that call and this module stays single-purpose. Both frame types share
:func:`publish_user`, so the audience rule is written once.

SCOPE LIMIT, stated for whoever operates a multi-process deployment: the
hub is in-process. Fan-out reaches the sockets registered in the process
that emitted the frame. Under several uvicorn workers, or several
instances behind separate hubs, a tab attached to another worker is not
reached by the broadcast -- the 8-second shell poll re-reading ``/api/me``
is what heals it, within 8 s. A user-wide bus is the fix for that and is
out of scope here.
"""
from __future__ import annotations

import logging

log = logging.getLogger("troubadour.fanout")

#: Transient frame types that describe the account rather than one chat.
#:
#: COST OF MEMBERSHIP, read this before adding a type: emit() resolves the
#: audience with TWO synchronous reads per frame -- ``store.chat_owner``
#: (one SELECT) and ``store.chats_list(user_id, include_internal=True)``
#: (a scan of the account's chats), plus a ``hub.count`` per chat. That is
#: fine for frames that fire a handful of times per install, which is the
#: only thing in here today. A type that fires per turn would put a
#: full-account scan on the turn thread -- it needs an audience cache or a
#: subscriber index on the hub first, not a line in this set.
USER_WIDE = {"identity_updated"}


def _logsafe(value) -> str:
    """An id in a form that is safe to put in a log line.

    CodeQL flags interpolating a caller-supplied value into a log entry
    (log injection: the value could carry a newline and forge a second
    line). ``int()`` is the sanitizer rather than a suppression -- chat and
    user ids are integers everywhere in this codebase, so nothing a reader
    needs is lost, and a value that is not an integer cannot resolve a chat
    either, so it is reported as such instead of being echoed."""
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return "<not-an-id>"


def user_of(store, chat_id: int) -> int | None:
    """Whose chat this is, or None if there is no such chat.

    The audience is read off the stored row and never passed in by the
    caller: a fan-out keyed on an asserted user id is how one tenant's
    private rename would land in another tenant's open socket.
    """
    try:
        return store.chat_owner(chat_id)
    except Exception:  # noqa: BLE001 - a lost frame beats a lost turn
        log.exception("identity fan-out: could not resolve chat %s",
                      _logsafe(chat_id))
        return None


def _publish_origin(hub, frame: dict) -> int:
    """Last-resort delivery: publish to the chat the frame came from.

    Returns how many sockets it reached, so a degraded send is never
    counted as a broadcast.
    """
    cid = frame.get("chat_id")
    if cid is None:
        return 0
    # The id always comes from a frame this module's callers built (engine
    # turns, broadcast_chat_renamed), never from a tool argument -- but this
    # is the degradation path, so coerce: a non-integer cannot resolve a chat
    # anyway, and publishing to a garbage key would only hide the bug.
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        log.warning("identity fan-out: refusing to publish to a non-chat id")
        return 0
    reached = hub.count(cid)
    if reached:
        hub.publish(cid, frame)
    return reached


def publish_user(store, hub, user_id, frame: dict) -> int:
    """Send one transient frame to every chat of ``user_id`` that is watched.

    Chats with no subscriber are skipped, so an unwatched thread costs no
    writes. Nothing here stores a row, bumps unread, or creates a Feed or
    notification entry -- the same contract ``broadcast_chat_renamed``
    keeps for titles, and the reason these frames stay in
    ``engine._TRANSIENT``.

    If the audience cannot be read, the frame still goes to the chat it was
    emitted from: that was the entire behaviour before gh #65, so a store
    read that fails degrades to the old one-tab repaint instead of to no
    repaint at all.

    Returns the number of SUBSCRIBERS reached (a chat may hold several), so a
    test can assert delivery instead of inferring it from a repaint.
    """
    if user_id is None:
        # Two different causes land here -- the row is gone, or user_of's own
        # read failed -- and only the second has a traceback above this line.
        # Say so at WARNING either way, so an operator triaging a lost
        # broadcast does not have to open a traceback to learn which happened.
        log.warning("identity fan-out: no audience for %s frame on chat %s"
                    " - publishing to the originating chat only",
                    frame.get("type"), _logsafe(frame.get("chat_id")))
        return _publish_origin(hub, frame)
    try:
        chats = store.chats_list(user_id, include_internal=True)
    except Exception:  # noqa: BLE001 - a lost frame beats a lost turn
        # Losing the audience must not cost the tab that is definitely
        # watching, for the same reason as above.
        log.exception("identity fan-out: could not list chats for %s"
                      " - publishing to the originating chat only",
                      _logsafe(user_id))
        return _publish_origin(hub, frame)
    sent = 0
    for c in chats:
        cid = c["id"]
        reached = hub.count(cid)
        if reached > 0:
            hub.publish(cid, {**frame, "chat_id": cid})
            # One chat can hold several subscribers, so the count is of
            # SUBSCRIBERS, not chats -- hub.publish() delivers to all of them.
            sent += reached
    return sent
