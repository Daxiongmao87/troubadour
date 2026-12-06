"""Event emission for the agent engine (#23, #24, #28, #41, #97).

Split out of :mod:`server.engine` (CONTRIBUTING.md: no tracked file
over 1000 lines): the Engine class owns turns, the approval gate, cron
and supervision; this mixin owns publishing event rows to the Store
and the hub. It runs on an Engine instance, so it reaches ``store``,
``hub`` and ``streams`` through ``self``.
"""
from __future__ import annotations

import time

from .db import TERMINAL_EVENT_TYPES, WriteFencedError
from .storage.base import _refuse_if_fenced
from .streams import BLOCK_TYPES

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
            self.hub.publish(chat_id, {"id": None, "chat_id": chat_id,
                                       "seq": None, "type": type,
                                       "payload": payload,
                                       "created_at": time.time()})
            return {}
        self.streams.settled(chat_id, payload,
                             terminal=type in TERMINAL_EVENT_TYPES)
        row = self.store.events_append(chat_id, type, payload)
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

    def _fence_refusal(self) -> WriteFencedError | None:
        """The active fence as a refusal, or None when writes may proceed.

        Reuses :func:`server.storage.base._refuse_if_fenced` so the
        refusal text, retry window and refusal count are exactly the
        ones a refused Store write gets (#97, Codex P2 on #110). The
        count is one per refused action, not per check (#110 review,
        round 5): every call site here is terminal for that message --
        admission returns, the turn start raises before any write, the
        dequeue drains the next message -- so no Store write follows
        to count the same refusal a second time, and the
        ``write_fenced`` frame itself is transient (see :meth:`emit`:
        it never touches the Store).
        """
        try:
            from . import write_fence as _fence
        except ImportError:
            return None
        try:
            _refuse_if_fenced(_fence)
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
        for c in self.store.chats_list(user_id, include_internal=True):
            cid = c["id"]
            if self.hub.count(cid) > 0:
                self.hub.publish(cid, {**frame, "chat_id": cid})
