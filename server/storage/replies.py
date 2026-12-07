"""Reply-notice writes: the durable half of gh #70.

Lives beside the other Feed writes because a reply notice *is* a
``feed_items`` row -- the transport the phone already polls
(``GET /api/notifications``) and the table the Feed tab already excludes
(``server/storage/feed.py:_content_clause`` keeps only ``kind='post'``, so a
notice can never appear in the Feed, the ticker, or the Feed unread count).
Its own module so that file does not acquire a second subject, and so the pure
rule (:mod:`server.replies`) and this write (SQL, locked) read separately.

One guarantee, stated once: **at most one row per turn.** The turn is
identified by the global id of the row that closed it
(:func:`server.replies.notice_ref`), and the insert is a single
``INSERT ... SELECT ... WHERE NOT EXISTS`` under ``self._lock``, so a reconnect
replay, an offline catch-up and a retried write all resolve to the row that
already exists.

A partial unique index would assert the same thing to the database and was
tried first. It is not usable here: ``feed_items`` predates this contract, so a
legacy pair of same-turn ``work_done`` rows would make ``CREATE UNIQUE INDEX``
fail at boot and take the app down over a duplicate nobody reads as turn-keyed.
A database that will not open is worse than a cosmetic duplicate, so idempotence
is the insert's own property and the index is deliberately left out.
"""

import time

from .base import (
    StoreError,
    _FEED_COLS,
    _rolls_back,
)

#: Rows that announce a turn, and the title that separates them from every
#: other ``work_done`` row (the gh #43 "Work done" digest). Both must match
#: before a ``ref_id`` may be read as an event id, because ``ref_id`` carries
#: approval ids on ``needs_you`` rows (gh #61). The write-side spelling of the
#: title is :data:`server.replies.REPLY_NOTICE_TITLE`;
#: ``tests/test_reply_notifications.py`` pins that the two agree.
_NOTICE_WHERE = ("user_id = ? AND kind = 'work_done'"
                 " AND title = 'Reply ready' AND ref_id IS NOT NULL")


class ReplyMixin:
    """Durable reply-notification candidates and the turns they cover."""

    @_rolls_back
    def reply_notice_add(self, user_id, chat_id, *, event_id, title, body):
        """Return this account's notice row for one turn, creating it once.

        The turn's identity is ``(user_id, 'work_done', title, ref_id=
        event_id)``. A second call for the same turn returns the row that
        already exists and writes nothing, so a caller may re-evaluate a turn
        as often as it likes -- which is exactly what a reconnect and a retry
        need.

        Raises StoreError on an unusable identity: a non-positive id would
        collide with every other bad write sharing ``ref_id`` 0 and would make
        "has this turn announced itself?" meaningless, so it is refused rather
        than stored.
        """
        event_id = int(event_id or 0)
        if event_id <= 0:
            raise StoreError("reply notice needs the closing event's id")
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO feed_items (user_id, chat_id, title, body, kind,"
                " important, created_at, ref_id)"
                " SELECT ?, ?, ?, ?, 'work_done', 0, ?, ?"
                " WHERE NOT EXISTS (SELECT 1 FROM feed_items"
                "  WHERE user_id = ? AND kind = 'work_done' AND title = ?"
                "   AND ref_id = ?)",
                (int(user_id), int(chat_id), str(title), str(body), now,
                 event_id, int(user_id), str(title), event_id))
            self._conn.commit()
            row = self._conn.execute(
                f"SELECT {_FEED_COLS} FROM feed_items WHERE user_id = ?"  # _FEED_COLS is a module constant  # nosec B608
                " AND kind = 'work_done' AND title = ? AND ref_id = ?",
                (int(user_id), str(title), event_id)).fetchone()
        return dict(row) if row else None

    def reply_notice_ids(self, user_id, chat_id):
        """Global ids of the closing rows in ``chat_id`` that already announced.

        Read-only and index-backed, so "has this turn announced itself yet?"
        costs one indexed lookup instead of a table scan.
        """
        rows = self._conn.execute(
            f"SELECT ref_id FROM feed_items WHERE {_NOTICE_WHERE}"  # _NOTICE_WHERE is a module constant  # nosec B608
            " AND chat_id = ? AND dismissed_at IS NULL ORDER BY ref_id",
            (int(user_id), int(chat_id))).fetchall()
        return [int(r["ref_id"]) for r in rows]

    def chat_read_seqs(self, user_id, chat_ids):
        """``{chat_id: last_read_seq}`` for this account's chats.

        One query, because dispatch asks about every chat a batch of notices
        touches. A chat the account does not own is absent, which the caller
        reads as cursor 0 -- the conservative direction: an unreadable cursor
        must never silently swallow somebody's alert.
        """
        ids = sorted({int(c) for c in (chat_ids or ()) if c})
        if not ids:
            return {}
        marks = ", ".join("?" * len(ids))
        rows = self._conn.execute(
            "SELECT id, last_read_seq FROM chats WHERE user_id = ?"
            # marks is "?" repeated -- placeholders only, every value bound
            f" AND id IN ({marks})",  # nosec B608
            [int(user_id), *ids]).fetchall()
        return {int(r["id"]): int(r["last_read_seq"] or 0) for r in rows}

    def event_seqs_by_id(self, user_id, event_ids):
        """``{event_id: seq}`` for global event ids, scoped to this account.

        The notice row stores the global id (the only thing that cannot collide
        across chats, ``server/replies.py:notice_ref``) but the read test needs
        the per-chat seq (the only thing comparable with
        ``chats.last_read_seq``). This is the bridge, one query for a whole
        batch. An id that no longer resolves is simply absent, which the caller
        reads as "no evidence it was read" -- the alert survives, a lost alert
        does not.
        """
        ids = sorted({int(e) for e in (event_ids or ()) if e})
        if not ids:
            return {}
        marks = ", ".join("?" * len(ids))
        rows = self._conn.execute(
            "SELECT e.id AS id, e.seq AS seq, e.chat_id AS chat_id"
            " FROM events e JOIN chats c ON c.id = e.chat_id"
            # marks is "?" repeated -- placeholders only, every value bound
            f" WHERE c.user_id = ? AND e.id IN ({marks})",  # nosec B608
            [int(user_id), *ids]).fetchall()
        return {int(r["id"]): (int(r["chat_id"]), int(r["seq"]))
                for r in rows}

__all__ = ["ReplyMixin"]
