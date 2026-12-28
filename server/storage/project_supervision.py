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
    def project_supervision_defer(self, project_id, until, *, prompt_chars=None, route=None):
        self._conn.execute(
            """UPDATE project_supervision SET retry_after = ?,
                retry_prompt_chars = COALESCE(?, retry_prompt_chars),
                retry_route = COALESCE(?, retry_route)
                WHERE project_id = ?""",
            (until, prompt_chars, route, project_id),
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
                                   cursor=None, promotion=None):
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
                interval_turns = COALESCE(?, interval_turns), retry_after = 0,
                retry_prompt_chars = NULL, retry_route = NULL
              WHERE project_id = ?
            """,
            (reviewed_round, cursor, reviewed_round, reviewed_round, interval, interval, pid),
        )
        self._conn.execute(
            "INSERT INTO project_periodic_reviews (project_id, reviewed_round, verdict, guidance) VALUES (?, ?, ?, ?)",
            (pid, reviewed_round, verdict, guidance),
        )
        if promotion is not None and self._project_model_promotion_allowed(target, *promotion):
            stint, to_model, reason, seq = promotion
            # This write belongs to the decorated review settlement itself.
            # It shares the cursor, review row and manager event's commit.
            self._conn.execute(
                """UPDATE project_model_runs SET promoted_model=?, promotion_reason=?,
                           reviewed_round=?, worker_seq=?
                    WHERE project_id=? AND stint=? AND worker_chat=?
                      AND start_seq < ? AND initial_role='subagent' AND promotion_enabled=1
                      AND promoted_model IS NULL""",
                (to_model, reason, reviewed_round, seq, pid, stint, row["chat_id"], seq),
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
        replies = self._conn.execute(
            "SELECT id, answer FROM project_questions WHERE project_id=? AND answer IS NOT NULL "
            "AND delivered=0 ORDER BY id", (project_id,)).fetchall()
        for reply in replies:
            note = f"[Project manager reply #{reply['id']}] {reply['answer']}"
            self.events_append(chat_id, "user_message",
                               {"text": note, "source": "engine", "keep": True,
                                "request_id": reply["id"]}, _commit=False)
            self._conn.execute("UPDATE project_questions SET delivered=1 WHERE id=?", (reply["id"],))
            result.append(note)
        if rows or replies:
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

    @_rolls_back
    def project_ask(self, uid, pid, worker, text, wait):
        row = self.project_get_for(uid, pid)
        if not row or row["chat_id"] != worker or row["status"] != "running":
            return None
        seq = self.events_last_seq(worker)
        self._conn.execute(
            "INSERT INTO project_questions(project_id, worker_seq, question, blocking) "
            "VALUES(?,?,?,?) ON CONFLICT(project_id, worker_seq) DO NOTHING",
            (pid, seq, text, int(wait)))
        item = self._conn.execute(
            "SELECT id FROM project_questions WHERE project_id=? AND worker_seq=?", (pid, seq)).fetchone()
        self._conn.commit()
        return item["id"]

    def project_questions(self, uid, pid):
        return [dict(row) for row in self._conn.execute(
            "SELECT q.* FROM project_questions q JOIN projects p ON p.id=q.project_id "
            "WHERE p.user_id=? AND p.id=? ORDER BY q.id", (uid, pid))]

    def project_awaiting_answer(self, pid):
        return bool(self._conn.execute(
            "SELECT 1 FROM project_questions WHERE project_id=? AND blocking AND answer IS NULL",
            (pid,)).fetchone())

    def project_questions_due(self, now):
        # Keep each project's explicit questions in order, including after a retry.
        return [dict(row) for row in self._conn.execute(
            """SELECT q.id AS request_id, q.project_id, q.worker_seq AS pending_after_seq,
                      q.question, q.blocking, q.retry_prompt_chars, q.retry_route,
                      p.user_id, p.title, p.ask, p.spec, p.chat_id,
                      COALESCE(s.worker_rounds, 0) AS pending_round, 0 AS reviewed_after_seq
               FROM project_questions q JOIN projects p ON q.project_id=p.id
               LEFT JOIN project_supervision s ON s.project_id=p.id
               WHERE q.answer IS NULL AND q.retry_after<=?
                 AND p.status IN ('running','queued','review','waiting')
                 AND NOT EXISTS (SELECT 1 FROM project_questions older
                     WHERE older.project_id=q.project_id AND older.answer IS NULL AND older.id<q.id)
               ORDER BY q.id""", (now,))]

    @_rolls_back
    def project_question_defer(self, request_id, until, *, prompt_chars=None, route=None):
        self._conn.execute(
            """UPDATE project_questions SET retry_after=?,
                retry_prompt_chars=COALESCE(?, retry_prompt_chars),
                retry_route=COALESCE(?, retry_route)
                WHERE id=? AND answer IS NULL""",
            (until, prompt_chars, route, request_id))
        self._conn.commit()

    @_rolls_back
    def project_answer(self, entry, manager, answer):
        uid, pid = entry["user_id"], entry["project_id"]
        chat = self.chat_get(uid, manager)
        if not chat or not chat["internal"] or chat["kind"] != "agent" or not answer.strip():
            return False
        changed = self._conn.execute(
            """UPDATE project_questions SET answer=?, retry_prompt_chars=NULL, retry_route=NULL
                WHERE id=? AND project_id=? AND answer IS NULL AND EXISTS (
                  SELECT 1 FROM projects WHERE id=? AND user_id=? AND chat_id=?
                    AND status IN ('running','queued','review','waiting'))""",
            (answer, entry["request_id"], pid, pid, uid, entry["chat_id"]))
        if not changed.rowcount:
            return False
        self.events_append(manager, "assistant_message",
                           {"text": answer, "request_id": entry["request_id"], "project_id": pid},
                           _commit=False)
        self._conn.commit()
        return True

    def project_supervision_summary(self, project):
        """Summarize persisted worker events, never the latest activity group."""
        pid = project["id"]
        state = self.project_supervision_state(project["user_id"], pid)
        row = self._conn.execute(
            """SELECT COUNT(CASE WHEN type='tool_call' THEN 1 END) AS calls, COUNT(CASE WHEN type='tool_result'
                   AND json_extract(payload,'$.ok')=0 THEN 1 END) AS errors
               FROM events WHERE chat_id=? AND type IN ('tool_call','tool_result')""",
            (project["chat_id"],)).fetchone()
        reviews = self._conn.execute(
            """SELECT COUNT(*) AS reviews, COUNT(NULLIF(guidance,'')) AS interventions
               FROM project_periodic_reviews WHERE project_id=?""", (pid,)).fetchone()
        questions = self._conn.execute(
            """SELECT COUNT(*) AS questions, COUNT(answer) AS answers
               FROM project_questions WHERE project_id=?""", (pid,)).fetchone()
        return {**dict(row), **dict(reviews), **dict(questions), "state": state,
                "waiting": self.project_awaiting_answer(pid),
                "verdict": self.project_supervision_last_verdict(pid),
                "model_run": self.project_model_run(project["user_id"], pid, project["stint"])}

    def project_review_history(self, uid, pid):
        return [dict(row) for row in self._conn.execute(
            """SELECT r.* FROM project_periodic_reviews r JOIN projects p ON p.id=r.project_id
               WHERE p.user_id=? AND p.id=? ORDER BY r.reviewed_round""", (uid, pid))]
