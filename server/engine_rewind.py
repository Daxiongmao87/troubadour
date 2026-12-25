"""Rewind a chat to one of its user messages (gh #254 / #258).

Split out of :mod:`server.engine` (CONTRIBUTING.md: no tracked file over
1000 lines). Edit & resend and Regenerate both rewind: they store a
``rewind`` event that withdraws the later rows from the conversation
(agentcore/rewind.py owns that rule; nothing is deleted) and start a
turn from the kept point.

- ``edit``: withdraws the chosen user message and everything after it,
  then runs the new text through the normal turn start (echo row,
  attachments checked against the user, auto-title untouched).
- ``regen``: keeps the chosen user message, withdraws what followed, and
  starts a turn on it without writing a second ``user_message`` row.

Refused, with nothing written: another user's chat or a seq that is not a
visible human message of this chat (LookupError); a target inside text the
gh #49 fold has already summarised, which cannot be un-folded; a busy chat
or one with queued messages (#240 steering would land in the wrong
history); a paused agent (RewindRefused). An active write fence raises its
WriteFencedError, which the app answers 503 with Retry-After (#97). The
running turn is never stopped implicitly.
"""
from __future__ import annotations

import logging
import threading

from agentcore.rewind import drop_rewound

log = logging.getLogger("troubadour.engine")


class RewindRefused(Exception):
    """A rewind the engine will not do now; ``status`` is the HTTP code."""

    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status
        self.text = text


class EngineRewindMixin:
    """Edit & resend / Regenerate turn starts (see module docstring)."""

    def own_attachments(self, user_id: int, attachments) -> list[dict] | None:
        """Attachment rows for ``attachments`` ids, or None when any id is
        not this user's (gh #45: the whole message is refused then)."""
        atts: list[dict] = []
        for a in (attachments or []):
            # gh #660: only a real integer is an id (int() took true and
            # 1.9 as id 1); one too large for SQLite is simply not found.
            try:
                row = (None if isinstance(a, bool) or not isinstance(a, int)
                       else self.store.attachment_get(a))
            except OverflowError:
                row = None
            if row is None or row["user_id"] != user_id:
                return None
            atts.append({"id": row["id"], "name": row["name"],
                         "mime": row["mime"], "size": row["size"]})
        return atts

    def rewind(self, user_id: int, chat_id: int, to_seq: int, mode: str,
               text: str | None = None, attachments=None,
               qid: int | None = None) -> dict:
        """Store the rewind and start the turn; returns the rewind payload."""
        if mode not in ("edit", "regen"):
            raise RewindRefused(400, "mode must be edit or regen")
        if text is not None and not isinstance(text, str):
            raise RewindRefused(400, "text must be a string")
        if attachments is not None and not isinstance(attachments, list):
            raise RewindRefused(400, "attachments must be a list of upload ids")
        chat = self.store.chat_get(user_id, chat_id)
        if chat is None:
            raise LookupError("chat not found")
        events = drop_rewound(self.store.events_after(chat_id, 0))
        target = next((e for e in events if e["seq"] == to_seq
                       and e["type"] == "user_message"
                       and e["payload"].get("source", "user") == "user"
                       and not e["payload"].get("guidance")), None)
        if target is None:
            raise LookupError("not a message of this chat")
        covers = next((int(e["payload"].get("covers_to") or 0)
                       for e in reversed(events) if e["type"] == "summary"), 0)
        if to_seq <= covers:
            raise RewindRefused(409, "that message is already summarised and cannot be rewound")
        text = (text or "").strip()
        atts = self.own_attachments(user_id, attachments)
        if mode == "edit":
            if atts is None:
                raise RewindRefused(400, "attachment not found")
            if not text and not atts:
                raise RewindRefused(400, "the edited message is empty")
        if self.store.paused(user_id):
            raise RewindRefused(409, "agent paused")
        with self._lock:
            if chat_id in self._busy or self._queue.get(chat_id):
                raise RewindRefused(409, "a turn is running or messages are waiting; stop it first")
            refusal = self._fence_refusal()
            if refusal is None:
                self._busy.add(chat_id)
                self._stops[chat_id] = threading.Event()
        if refusal is not None:
            raise refusal  # #97: the app answers 503 with Retry-After
        # edit withdraws the chosen message too; regen keeps it
        payload = {"from_seq": to_seq - 1 if mode == "edit" else to_seq,
                   "to_seq": to_seq, "mode": mode}
        try:
            self.emit(chat_id, "rewind", payload)
        except Exception:
            self._release(chat_id)
            raise
        if mode == "edit":
            self._start_turn_guarded(user_id, chat_id, text, chat,
                                     attachments=atts, qid=qid)
        else:
            p = target["payload"]
            try:
                threading.Thread(target=self._run_turn, daemon=True,
                                 args=(user_id, chat_id, p.get("text", ""), "user",
                                       p.get("attachments") or [], None)).start()
            except Exception:  # noqa: BLE001 - a start failure must unclaim
                log.exception("regenerate failed to start")
                self._release(chat_id)
                raise
        return payload
