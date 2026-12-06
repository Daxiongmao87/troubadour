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
                RETURNING worker_rounds, interval_turns
                """,
                (project_id, user_id, chat_id),
            ).fetchone()
            if row and row["worker_rounds"] % row["interval_turns"] == 0:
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
