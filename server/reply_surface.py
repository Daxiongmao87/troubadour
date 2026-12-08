"""Writing one reply notice for one finished turn (gh #70).

The seam between the pure rule (:mod:`server.replies`) and the store
(:meth:`server.storage.replies.ReplyMixin.reply_notice_add`), kept out of
``server/engine.py`` for two reasons: engine.py sits within a few dozen lines of
the 1,000-line ceiling, and "does this turn tell the person anything?" is easier
to review -- and to exercise -- without a live Engine, a Hub, or a sandbox.

The row is a ``feed_items`` row of ``kind='work_done'``, the transport the phone
already polls. There is deliberately **no** call to
:func:`server.feed.feed_post`: that helper is the proactive dial, and a reply
the person asked for is not a proactive message. gh #70 is exactly the case the
dial must not be able to suppress, so this writer bypasses it, and says so here
at the call site where a reviewer looking for the dial will find it.
"""

from .replies import (
    REPLY_NOTICE_TITLE,
    final_reply_event,
    is_direct_chat,
    is_seen,
    notice_body,
    notice_ref,
    turn_completed,
)

__all__ = ["surface_reply"]


def _preview(payload) -> str:
    """The notice's body: the reply's text, or the files it carried.

    An attachment-only reply has no prose to quote, and naming the file is the
    honest preview -- an empty notification is one the person cannot triage.
    """
    body = notice_body(payload.get("text") or "")
    if body:
        return body
    atts = payload.get("attachments")
    if isinstance(atts, list):
        names = [str(a.get("name") or "").strip() for a in atts
                 if isinstance(a, dict) and a.get("name")]
        body = " ".join(names[:3]).strip()
    return body


def surface_reply(store, user_id: int, chat_id: int, *, tail=None,
                  read_seqs=None):
    """Create the notice for a finished direct turn; return the row or None.

    Returns ``None`` -- nothing to notify, nothing written -- for every case
    gh #38 or gh #70 rules out: a stopped or failed turn, an internal channel
    or project transcript, a turn with no human question in it, a reply already
    read, and a turn with no reply-bearing row.

    ``tail`` lets a caller that already read the events pass them, so a turn
    does not pay for the same ``events_after`` twice; ``read_times`` lets a
    dispatch pass cursors it already batched. Both are caches only -- absent,
    each is read here.
    """
    if tail is None:
        tail = store.events_after(chat_id, 0)
    if not turn_completed(tail):
        # A stopped or failed turn earns its own, louder surface: an error gets
        # an important row, a cancellation gets silence. It must never read as
        # a reply that completed -- whoever stopped it is standing right there
        # watching it fail.
        return None
    if not is_direct_chat(store.chat_get(user_id, chat_id)):
        return None
    final = final_reply_event(tail)
    if final is None:
        return None
    event_id = int(final.get("id") or 0)
    if event_id <= 0:
        # No global id means the caller handed back a row shape this contract
        # cannot key on; guessing would risk colliding two turns.
        return None
    if read_seqs is None:
        read_seqs = store.chat_read_seqs(user_id, [chat_id])
    # Identity and the read test use different numbers on purpose: the row is
    # keyed by the global event id (no cross-chat collision), while the read
    # test needs the per-chat seq, the only thing comparable with
    # chats.last_read_seq. See server/replies.py:is_seen for why a clock and a
    # global id are each wrong here.
    if is_seen(reply_seq=int(final.get("seq") or 0),
               chat_last_read_seq=read_seqs.get(int(chat_id), 0)):
        return None
    return store.reply_notice_add(user_id, chat_id,
                                  event_id=notice_ref(chat_id, event_id),
                                  title=REPLY_NOTICE_TITLE,
                                  body=_preview(final.get("payload") or {}))
