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

``chat_renamed`` is deliberately NOT in here: its payload names the chat
it renames, so ``Engine.broadcast_chat_renamed`` stays the owner of that
loop (gh #41) and this module stays single-purpose.
"""
from __future__ import annotations

import logging

log = logging.getLogger("troubadour.fanout")

#: Transient frame types that describe the account rather than one chat.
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


def publish_user(store, hub, user_id, frame: dict) -> int:
    """Send one transient frame to every chat of ``user_id`` that is watched.

    Chats with no subscriber are skipped, so an unwatched thread costs no
    writes. Nothing here stores a row, bumps unread, or creates a Feed or
    notification entry -- the same contract ``broadcast_chat_renamed``
    keeps for titles, and the reason these frames stay in
    ``engine._TRANSIENT``.

    Returns the number of sockets reached, so a test can assert delivery
    instead of inferring it from a repaint.
    """
    if user_id is None:
        return 0
    try:
        chats = store.chats_list(user_id, include_internal=True)
    except Exception:  # noqa: BLE001 - a lost frame beats a lost turn
        log.exception("identity fan-out: could not list chats for %s",
                      _logsafe(user_id))
        return 0
    sent = 0
    for c in chats:
        cid = c["id"]
        if hub.count(cid) > 0:
            hub.publish(cid, {**frame, "chat_id": cid})
            sent += 1
    return sent
