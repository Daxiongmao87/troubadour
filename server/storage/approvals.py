"""Approvals and standing grants.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import json

from .base import (
    StoreError,
    _rolls_back,
)


class ApprovalsMixin:
    """Approval requests raised by the agent, and the grants that answer them in advance."""

    # -- approvals + grants -------------------------------------------------------------------

    @_rolls_back
    def approvals_create(self, user_id, chat_id, tool, class_, args,
                         purpose):
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO approvals (user_id, chat_id, tool, class, "
                "args, purpose, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, chat_id, tool, class_, json.dumps(args),
                 purpose or "", self._now()))
            self._conn.commit()
            return cur.lastrowid

    def approvals_get(self, approval_id):
        row = self._conn.execute(
            "SELECT id, user_id, chat_id, tool, class, args, purpose, "
            "status, decision, created_at, resolved_at FROM approvals "
            "WHERE id = ?", (approval_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["args"] = json.loads(d["args"])
        return d

    def approvals_list(self, user_id):
        rows = self._conn.execute(
            "SELECT id, chat_id, tool, class, args, purpose, status, "
            "decision, created_at, resolved_at, EXISTS(SELECT 1 FROM "
            "projects p WHERE p.chat_id = approvals.chat_id) AS "
            "unattended FROM approvals "
            "WHERE user_id = ? ORDER BY created_at DESC LIMIT 200",
            (user_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["args"] = json.loads(d["args"])
            d["unattended"] = bool(d["unattended"])
            out.append(d)
        return out

    @_rolls_back
    def approvals_set(self, approval_id, decision, _commit=True):
        if decision not in ("allow_once", "always", "deny"):
            raise StoreError("invalid decision")
        with self._lock:
            row = self._conn.execute(
                "SELECT id, user_id, tool, status FROM approvals "
                "WHERE id = ?", (approval_id,)).fetchone()
            if row is None:
                raise StoreError("approval not found")
            if row["status"] != "pending":
                raise StoreError("approval already resolved")
            self._conn.execute(
                "UPDATE approvals SET status = 'resolved', decision = ?, "
                "resolved_at = ? WHERE id = ?",
                (decision, self._now(), approval_id))
            if decision == "always":
                self._conn.execute(
                    "INSERT OR IGNORE INTO grants (user_id, tool) "
                    "VALUES (?, ?)", (row["user_id"], row["tool"]))
            if _commit:
                self._conn.commit()

    @_rolls_back
    def approvals_resolve(self, user_id, approval_id, decision):
        """Resolve an approval and clear its Feed row in one transaction.

        #110 review, round 9 (Codex P2): ``Engine.resolve_approval``
        used to call ``approvals_set`` and then ``feed_mark_seen_ref``
        as two separate fenced writes. A fence landing between them
        raised after the decision was durable, so the waiting approval
        slot was never signaled: the turn stayed blocked in ``gate()``
        while a retry failed with "approval already resolved". The
        decision, the standing grant, and the Feed seen-mark are one
        handoff, so they commit together -- the same ``_commit=False``
        composition ``project_add`` uses since round 8. Either the
        whole handoff commits (the drain waits on the open
        transaction, so the snapshot includes it) and the caller
        signals the slot, or the whole write is refused before
        anything commits and the approval stays pending, so a retry
        after the fence lifts still works.
        """
        self.approvals_set(approval_id, decision, _commit=False)
        self.feed_mark_seen_ref(user_id, approval_id, _commit=False)
        with self._lock:
            self._conn.commit()

    def grant_check(self, user_id, tool):
        if tool == "trigger.manage":
            return False  # every new or edited automation needs its own approval
        row = self._conn.execute(
            "SELECT 1 FROM grants WHERE user_id = ? AND tool = ?",
            (user_id, tool)).fetchone()
        return row is not None

    @_rolls_back
    def grant_add(self, user_id, tool):
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO grants (user_id, tool) "
                "VALUES (?, ?)", (user_id, tool))
            self._conn.commit()
