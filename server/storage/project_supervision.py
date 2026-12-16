"""Durable worker-round cursor for project supervision (#24)."""

from .base import _rolls_back


class ProjectSupervisionMixin:
    """Record the latest pending periodic review without creating duplicate jobs."""

    @_rolls_back
    def project_supervision_finish_round(self, user_id, project_id, chat_id):
        with self._lock:
            row = self._conn.execute(
                """
                INSERT INTO project_supervision
                    (project_id, worker_rounds)
                SELECT id, 1 FROM projects
                 WHERE id = ? AND user_id = ? AND chat_id = ? AND status = 'running'
                ON CONFLICT(project_id) DO UPDATE SET
                    worker_rounds = worker_rounds + 1
                RETURNING worker_rounds, interval_turns, interval_anchor
                """,
                (project_id, user_id, chat_id),
            ).fetchone()
            if row and (row["worker_rounds"] - row["interval_anchor"]) % row["interval_turns"] == 0:
                self._conn.execute(
                    """UPDATE project_supervision
                          SET pending_round = worker_rounds, pending_after_seq = ?
                        WHERE project_id = ?""",
                    (self.events_last_seq(chat_id), project_id),
                )
            self._conn.commit()

    def project_supervision_state(self, user_id, project_id):
        row = self._conn.execute(
            """
            SELECT s.* FROM project_supervision s
              JOIN projects p ON p.id = s.project_id
             WHERE p.id = ? AND p.user_id = ?
            """,
            (project_id, user_id),
        ).fetchone()
        return dict(row) if row is not None else None

    def project_supervision_due(self, now):
        """Take a snapshot; claims are in the single project scheduler."""
        return [dict(row) for row in self._conn.execute(
            """
            SELECT s.*, p.user_id, p.chat_id, p.title, p.spec, p.ask
              FROM project_supervision s JOIN projects p ON p.id = s.project_id
             WHERE p.status IN ('running', 'queued') AND s.pending_round IS NOT NULL
                   AND s.retry_after <= ?
             ORDER BY p.id
            """,
            (now,),
        )]

    @_rolls_back
    def project_supervision_defer(self, project_id, until):
        self._conn.execute(
            "UPDATE project_supervision SET retry_after = ? WHERE project_id = ?",
            (until, project_id),
        )
        self._conn.commit()

    def project_supervision_last_verdict(self, project_id):
        row = self._conn.execute(
            """SELECT verdict FROM project_periodic_reviews WHERE project_id = ?
                ORDER BY reviewed_round DESC LIMIT 1""", (project_id,)
        ).fetchone()
        return row["verdict"] if row else ""

    @_rolls_back
    def project_supervision_settle(self, target, manager_chat, verdict, guidance, interval,
                                   cursor=None):
        """A newer trigger can queue during a review. Never clear it by accident."""
        pid, uid = target["project_id"], target["user_id"]
        reviewed_round = target["pending_round"]
        cursor = target["pending_after_seq"] if cursor is None else cursor
        row = self.project_get_for(uid, pid)
        if not row or row["chat_id"] != target["chat_id"] or row["status"] not in ("running", "queued"):
            return False
        state = self.project_supervision_state(uid, pid)
        if not state or state["reviewed_round"] >= reviewed_round:
            return False
        chat = self.chat_get(uid, manager_chat)
        if not chat or not chat["internal"] or chat["kind"] != "agent":
            return False
        self._conn.execute(
            """
            UPDATE project_supervision SET reviewed_round = ?, reviewed_after_seq = ?,
                pending_round = CASE WHEN pending_round <= ? THEN NULL ELSE pending_round END,
                pending_after_seq = CASE WHEN pending_round <= ? THEN NULL ELSE pending_after_seq END,
                interval_anchor = CASE WHEN ? IS NULL THEN interval_anchor ELSE worker_rounds END,
                interval_turns = COALESCE(?, interval_turns), retry_after = 0
              WHERE project_id = ?
            """,
            (reviewed_round, cursor, reviewed_round, reviewed_round, interval, interval, pid),
        )
        self._conn.execute(
            "INSERT INTO project_periodic_reviews (project_id, reviewed_round, verdict, guidance) VALUES (?, ?, ?, ?)",
            (pid, reviewed_round, verdict, guidance),
        )
        self.events_append(
            manager_chat, "assistant_message",
            {"text": verdict, "reviewed_round": reviewed_round, "worker_seq": cursor},
            _commit=False,
        )
        self._conn.commit()
        return True

    @_rolls_back
    def project_supervision_guidance(self, user_id, project_id, chat_id):
        """Persist guidance as transcript rows and advance delivery together.

        If a process stops between the commit and the next inference, normal
        replay includes those same rows. The next turn never inserts them again.
        """
        project = self.project_get_for(user_id, project_id)
        if not project or project["chat_id"] != chat_id or project["status"] != "running":
            return []
        rows = self._conn.execute(
            """SELECT reviewed_round, guidance FROM project_periodic_reviews
                WHERE project_id = ? AND delivered = 0 AND guidance != '' ORDER BY reviewed_round""",
            (project_id,),
        ).fetchall()
        result = []
        for row in rows:
            note = f"[Project manager guidance after round {row['reviewed_round']}] {row['guidance']}"
            self.events_append(
                chat_id, "user_message",
                {"text": note, "source": "engine", "keep": True, "guidance": True},
                _commit=False,
            )
            self._conn.execute(
                "UPDATE project_periodic_reviews SET delivered = 1 WHERE project_id = ? AND reviewed_round = ?",
                (project_id, row["reviewed_round"]),
            )
            result.append(note)
        if rows:
            self._conn.commit()
        return result

    def project_supervision_evidence(self, user_id, project_id, through_seq, after_seq=0):
        """Read this project's own tail; never read a caller-supplied chat ID."""
        import json

        rows = self._conn.execute(
            """SELECT e.seq, e.type, e.payload FROM events e
                 JOIN projects p ON p.chat_id = e.chat_id
                WHERE p.id = ? AND p.user_id = ? AND e.seq <= ? AND e.seq > ?
                  AND e.type IN ('assistant_message', 'assistant_progress', 'assistant_partial',
                                 'thinking', 'tool_call', 'tool_result', 'attachment',
                                 'error', 'user_message')
                ORDER BY e.seq DESC""",
            (project_id, user_id, through_seq, after_seq),
        )
        try:
            for row in rows:
                yield {**dict(row), "payload": json.loads(row["payload"])}
        finally:
            rows.close()
