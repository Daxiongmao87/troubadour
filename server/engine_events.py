"""Event emission for the agent engine (#23, #24, #28, #41, #97).

Split out of :mod:`server.engine` (CONTRIBUTING.md: no tracked file
over 1000 lines): the Engine class owns turns, the approval gate, cron
and supervision; this mixin owns publishing event rows to the Store
and the hub. It runs on an Engine instance, so it reaches ``store``,
``hub`` and ``streams`` through ``self``.
"""
from __future__ import annotations

import logging
import time

from . import fanout
from . import write_fence as _fence
from .db import TERMINAL_EVENT_TYPES, WriteFencedError
from .storage.base import _refuse_if_fenced
from .streams import BLOCK_TYPES

log = logging.getLogger("troubadour.engine")

# UI-only event frames: published live, never stored (gh #23, #24, #28, #41).
# ``write_fenced`` (#97 review) is one: a fence refusal notice, which must
# not itself need a DB write (a stored ``error`` would die on the fenced append).
_TRANSIENT = BLOCK_TYPES | {"queued", "unqueued", "identity_updated",
                           "chat_renamed", "write_fenced"}


class EngineEventsMixin:
    """Publish event rows to the Store and the hub (see module docstring)."""

    def emit(self, chat_id: int, type: str, payload: dict) -> dict:
        if type in _TRANSIENT:
            # gh #23/#24: UI-only frames. Never stored — deltas would
            # flood the log, and queued rows live in the engine plus
            # the snapshot endpoint; stored rows stay the transcript.
            if type in BLOCK_TYPES:
                payload = self.streams.frame(chat_id, type, payload)
            frame = {"id": None, "chat_id": chat_id, "seq": None,
                     "type": type, "payload": payload,
                     "created_at": time.time()}
            if type in fanout.USER_WIDE:
                # gh #65: this frame describes the ACCOUNT (what the agent
                # is called, what it looks like), not the chat it fired in.
                # Per-chat fan-out repainted exactly one tab and left every
                # other surface on the old avatar until it was reloaded;
                # fanout.py owns that routing rule.
                fanout.publish_user(self.store, self.hub,
                                    fanout.user_of(self.store, chat_id),
                                    frame)
            else:
                self.hub.publish(chat_id, frame)
            return {}
        self.streams.settled(chat_id, payload,
                             terminal=type in TERMINAL_EVENT_TYPES)
        row = self.store.events_append(chat_id, type, payload)
        self.hub.publish(chat_id, row)
        return row

    def emit_card_action_once(self, chat_id: int, card_seq: int,
                              payload: dict) -> dict | None:
        """Settle a card exactly once (gh #101: the conditional settle).

        The already-settled check and the append run atomically in
        the store, so two concurrent final calls cannot both persist
        a ``card_action`` event for the same card. Returns the stored
        row, or ``None`` when another call already settled the card --
        the stream/hub publish happens only on the winning call, so a
        loser never renders a settlement the log does not hold.
        """
        row = self.store.card_action_append_once(chat_id, card_seq,
                                                 payload)
        if row is None:
            return None
        self.streams.settled(chat_id, payload, terminal=False)
        self.hub.publish(chat_id, row)
        return row

    def emit_write_fenced(self, chat_id: int, exc: WriteFencedError,
                          qid: int | None = None,
                          queued: bool = False) -> None:
        """Fence refusal as a transient frame, never stored (#97 review).
        Reaches the socket while events_append() refuses every write;
        carries the retry window and the send's qid. ``queued`` marks a
        follow-up refused at queue admission while another turn is still
        running: the client must retire only that message's optimistic
        row, not clear the running turn's busy flag or stream (#110
        review, Codex P2). A turn refusal carries no such flag.
        """
        payload = {"text": f"{exc} Retry in about {exc.retry_after_s}s.",
                   "retry_after_s": exc.retry_after_s}
        if qid is not None:
            payload["qid"] = qid
        if queued:
            payload["queued"] = True
        self.emit(chat_id, "write_fenced", payload)

    def _qid_seen(self, chat_id: int, qid: int) -> bool:
        """#251: a re-sent qid is a no-op that re-tells the client its
        outcome. Queued: re-emit the queued frame. Stored: retire the
        pending row with an unqueued frame."""
        with self._lock:
            q = next((i for i in self._queue.get(chat_id, [])
                      if i["qid"] == qid), None)
        if q is not None:
            payload = {"qid": qid, "text": q["text"]}
            if q.get("attachments"):  # #263: the same frame as the original
                payload["attachments"] = q["attachments"]
            self.emit(chat_id, "queued", payload)
            return True
        if self.store.user_message_has_qid(chat_id, qid):
            self.emit(chat_id, "unqueued", {"qid": qid})
            return True
        return False

    def _emit_error_or_fenced(self, chat_id: int, text: str, *, action: str | None = None) -> None:
        """Report a turn failure as a stored ``error``, or transiently
        when the fence refuses the store write (#97, #110 review
        round 6, Codex P2; extended to the main-loop error path in
        round 8, Codex P2).

        A turn admitted just before the fence activates can fail before
        its main loop -- no model configured, the sandbox will not
        start, an attachment copy fails -- and the stored ``error``
        report then raises ``WriteFencedError`` itself. The same
        applies mid-loop: a turn already running when the fence lands
        fails on its next persisted event, and the plain ``error``
        emit in ``_run_turn``'s handler raised again, so the browser
        never learned the turn was over. Callers still release the
        busy claim in a ``finally``; this only makes sure the user
        hears why the turn ended. The fallback frame is a turn
        refusal, so it carries no ``queued`` flag (see
        :meth:`emit_write_fenced`). Other store failures propagate:
        the caller's ``finally`` still releases the claim.
        """
        try:
            payload = {"text": text}
            if action is not None:
                payload["action"] = action
            self.emit(chat_id, "error", payload)
        except WriteFencedError as exc:
            try:
                self.emit_write_fenced(chat_id, exc)
            except Exception:  # the hub must not strand the chat
                log.exception("could not deliver fence refusal")

    def _fail_turn_before_loop(self, chat_id: int, text: str, *, action: str | None = None) -> None:
        """Report a pre-loop turn failure, then release the claim.

        Lives here with :meth:`_emit_error_or_fenced`: the report runs
        before the main try/finally, so the release must not depend on
        it -- a fenced ``error`` emit raises ``WriteFencedError`` and
        would otherwise strand the chat busy after the fence lifts
        (#97, #110 review round 6, Codex P2). The fallback frame is a
        turn refusal, so it carries no ``queued`` flag.
        """
        try:
            self._emit_error_or_fenced(chat_id, text, action=action)
        finally:
            self._release(chat_id)

    def _fence_refusal(self) -> WriteFencedError | None:
        """The active fence as a refusal, or None when writes may proceed.

        Reuses :func:`server.storage.base._refuse_if_fenced` so the
        refusal text and retry window are exactly the ones a refused
        Store write gets (#97, Codex P2 on #110). The check is
        ``count=False`` (#110 review, round 8): engine-level admission
        refuses before any Store write is attempted, so counting them
        would inflate ``writes_refused`` in the job state -- only a
        turn that actually reaches a fenced Store call counts, at the
        Store seam. Every call site here is terminal for that
        message -- admission returns, the turn start raises before
        any write, the dequeue drains the next message -- so no Store
        write follows to count the same refusal a second time, and
        the ``write_fenced`` frame itself is transient (see
        :meth:`emit`: it never touches the Store).

        Precondition (#110 review, round 11): call only outside any
        open write transaction. No ``conn`` is passed to
        ``_refuse_if_fenced`` here, so its rollback branch is skipped
        -- correct for admission checks, where no transaction is open
        yet, but a caller inside a write transaction would leak it:
        the Store-seam refusal path passes its connection and rolls
        back before raising, while this path raises without touching
        any connection.
        """
        try:
            # No conn: admission only -- call outside any open write
            # transaction (see the docstring). The Store seam passes
            # its connection and rolls back; this path does not.
            _refuse_if_fenced(_fence, count=False)
        except WriteFencedError as exc:
            return exc
        return None

    def events_after(self, user_id: int, chat_id: int, after: int):
        if self.store.chat_get(user_id, chat_id) is None:
            return []
        return self.store.events_after(chat_id, after)

    def broadcast_chat_renamed(self, user_id: int, chat_id: int, title: str) -> None:
        """Notify open tabs for ``user_id`` of a silent title update (#41).

        Published as a transient WS frame only: never stored in the event log,
        never bumps unread counts, and never creates a Feed/notification row.
        """
        frame = {
            "id": None, "chat_id": chat_id, "seq": None,
            "type": "chat_renamed",
            "payload": {"chat_id": int(chat_id), "title": str(title)},
            "created_at": time.time(),
        }
        fanout.publish_user(self.store, self.hub, user_id, frame)
