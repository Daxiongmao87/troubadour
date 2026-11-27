"""Projects: long-running, unattended agent work.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import time

from .base import (
    StoreError,
    _rolls_back,
)


class ProjectsMixin:
    """Project rows and their turn bookkeeping."""

    # -- projects (gh #72) ------------------------------------------------------

    @_rolls_back
    def project_add(self, user_id, title, spec, now, max_turns,
                    budget_chars):
        """Queue a long-running project with its own agent-kind chat.

        gh #72: a project is a title plus a spec plus a supervision
        ledger: when the next check is due, checks spent, output
        chars spent against a budget. The transcript lives in a
        hidden ``agent`` chat, so project turns never appear in the
        main conversation. The ceilings have one owner (config); the
        caller passes them through.
        """
        now = float(now)
        chat = self.chat_create(user_id, (title or "project")[:60],
                                "agent")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO projects (user_id, chat_id, title, spec, "
                "status, next_check_at, checks, max_turns, spent_chars, "
                "budget_chars, created_at) "
                "VALUES (?, ?, ?, ?, 'queued', ?, 0, ?, 0, ?, ?)",
                (user_id, chat["id"], title, spec, now, int(max_turns),
                 int(budget_chars), now))
            self._conn.commit()
            return self.project_get(cur.lastrowid)

    def project_get(self, pid):
        row = self._conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (int(pid),)).fetchone()
        return dict(row) if row else None

    def project_get_for(self, user_id, pid):
        row = self._conn.execute(
            "SELECT * FROM projects WHERE id = ? AND user_id = ?",
            (int(pid), user_id)).fetchone()
        return dict(row) if row else None

    def project_list(self, user_id):
        rows = self._conn.execute(
            "SELECT * FROM projects WHERE user_id = ? ORDER BY id DESC",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def project_due(self, now=None):
        """Live projects whose next supervision check has arrived.

        ``waiting`` is deliberately not due: it resumes only when a
        note or an approval reaches it, never on a timer.
        """
        now = now or time.time()
        rows = self._conn.execute(
            "SELECT * FROM projects WHERE next_check_at <= ? AND "
            "status IN ('queued', 'running') ORDER BY next_check_at",
            (now,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def project_set(self, pid, fields):
        """Update the supervision ledger; this field set is the contract."""
        cols = {"status", "next_check_at", "checks", "max_turns",
                "spent_chars", "budget_chars", "last_report", "error",
                "started_at", "finished_at"}
        bad = set(fields) - cols
        if bad:
            raise StoreError(f"unknown project field(s): {sorted(bad)}")
        if not fields:
            return self.project_get(pid)
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE projects SET {sets} WHERE id = ?",  # keys are checked against the allow-list `cols` above  # nosec B608
                (*fields.values(), int(pid)))
            self._conn.commit()
        return self.project_get(pid)

    @_rolls_back
    def project_begin_turn(self, pid, checks, started_at):
        """Open one supervision turn unless the project was stopped.

        gh #72: cancelled is terminal the moment a stop lands. The
        launch flips the ledger to running in the same statement, so
        a stop arriving between the tick and the launch wins -- no
        read-then-write window for a late turn to overwrite it.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE projects SET status = 'running', checks = ?, "
                "started_at = ? WHERE id = ? AND status != 'cancelled'",
                (int(checks), float(started_at), int(pid)))
            self._conn.commit()
            return cur.rowcount > 0

    def project_for_chat(self, chat_id):
        """The project whose transcript this chat is, or None (audit E-5)."""
        row = self._conn.execute(
            "SELECT * FROM projects WHERE chat_id = ?",
            (chat_id,)).fetchone()
        return dict(row) if row else None
