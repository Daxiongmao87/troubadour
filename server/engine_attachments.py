"""Attachment ownership for a send (gh #45).

Split out of :mod:`server.engine` (CONTRIBUTING.md: no tracked file over
1000 lines). :meth:`EngineAttachmentsMixin.own_attachments` resolves the
upload ids a message carries to this user's rows, or None when any id is
not this user's, so the whole message is refused.
"""
from __future__ import annotations


class EngineAttachmentsMixin:
    """Attachment ownership check shared by the send path."""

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
