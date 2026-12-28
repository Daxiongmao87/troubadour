"""Durable, account-scoped model selection and one-way project-run promotion."""
from .base import _rolls_back

PROJECT_SCHEMA = """
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                spec TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                next_check_at REAL NOT NULL DEFAULT 0,
                checks INTEGER NOT NULL DEFAULT 0,
                -- retired worker caps: nothing reads these any more. Kept
                -- (always 0) so a database written by this version still
                -- opens in the previous one (rollback after an update).
                max_turns INTEGER NOT NULL DEFAULT 0,
                budget_chars INTEGER NOT NULL DEFAULT 0,
                spent_chars INTEGER NOT NULL DEFAULT 0,
                last_report TEXT,
                error TEXT,
                failure_streak INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                manager_chat_id INTEGER,
                stint INTEGER NOT NULL DEFAULT 1,
                stint_checks INTEGER NOT NULL DEFAULT 0,
                stint_chars INTEGER NOT NULL DEFAULT 0,
                review_reason TEXT,
                notified_at REAL NOT NULL DEFAULT 0,
                prev_report TEXT,
                ask TEXT,
                archived REAL NOT NULL DEFAULT 0,
                stall_count INTEGER NOT NULL DEFAULT 0,
                audit_objection TEXT,
                criteria TEXT,
                proposal TEXT,
                stakeholder_note TEXT,
                review_rounds INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS project_supervision (
                project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
                interval_turns INTEGER NOT NULL DEFAULT 3 CHECK (interval_turns > 0),
                worker_rounds INTEGER NOT NULL DEFAULT 0,
                pending_round INTEGER,
                pending_after_seq INTEGER,
                reviewed_round INTEGER NOT NULL DEFAULT 0,
                reviewed_after_seq INTEGER NOT NULL DEFAULT 0,
                interval_anchor INTEGER NOT NULL DEFAULT 0,
                retry_after REAL NOT NULL DEFAULT 0,
                retry_prompt_chars INTEGER, retry_route TEXT
            );
            CREATE TABLE IF NOT EXISTS project_questions (
                id INTEGER PRIMARY KEY,
                project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                worker_seq INTEGER NOT NULL, question TEXT NOT NULL, blocking INTEGER NOT NULL,
                answer TEXT, delivered INTEGER NOT NULL DEFAULT 0, retry_after REAL NOT NULL DEFAULT 0,
                retry_prompt_chars INTEGER, retry_route TEXT,
                UNIQUE(project_id, worker_seq));
            CREATE TABLE IF NOT EXISTS project_periodic_reviews (
                project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                reviewed_round INTEGER NOT NULL,
                verdict TEXT NOT NULL,
                guidance TEXT NOT NULL,
                delivered INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (project_id, reviewed_round)
            );

CREATE TABLE IF NOT EXISTS project_model_policy (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    default_model TEXT NOT NULL CHECK(default_model IN ('', 'main', 'subagent')),
    promotion INTEGER NOT NULL CHECK(promotion IN (0, 1))
);
CREATE TABLE IF NOT EXISTS project_model_runs (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stint INTEGER NOT NULL,
    worker_chat INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    start_seq INTEGER NOT NULL,
    initial_role TEXT NOT NULL CHECK(initial_role IN ('main', 'subagent')),
    initial_model TEXT NOT NULL,
    promotion_enabled INTEGER NOT NULL CHECK(promotion_enabled IN (0, 1)),
    promoted_model TEXT,
    promotion_reason TEXT,
    reviewed_round INTEGER,
    worker_seq INTEGER,
    PRIMARY KEY(project_id, stint)
);
"""


class ProjectModelsMixin:
    def project_model_policy(self, uid):
        row = self._conn.execute(
            "SELECT default_model, promotion FROM project_model_policy WHERE user_id=?",
            (uid,)).fetchone()
        return {"project_worker_default": row["default_model"] if row else "",
                "project_promotion": bool(row and row["promotion"])}

    def project_model_run(self, uid, pid, stint):
        row = self._conn.execute(
            """SELECT m.* FROM project_model_runs m JOIN projects p ON p.id=m.project_id
                WHERE p.user_id=? AND m.project_id=? AND m.stint=?""",
            (uid, pid, stint)).fetchone()
        return dict(row) if row else None

    def project_model_history(self, uid, pid):
        return [dict(row) for row in self._conn.execute(
            """SELECT m.* FROM project_model_runs m JOIN projects p ON p.id=m.project_id
                WHERE p.user_id=? AND m.project_id=? ORDER BY m.stint""",
            (uid, pid))]

    @_rolls_back
    def project_model_begin(self, uid, pid, chat, stint, role, model):
        """Pin the selected role for a stint, including retry/restart."""
        if role not in ("main", "subagent") or not isinstance(model, str) or not model:
            return None
        p = self.project_get_for(uid, pid)
        if (not p or p["chat_id"] != chat or p["stint"] != stint
                or p["status"] not in ("queued", "running")):
            return None
        current = self.project_model_run(uid, pid, stint)
        if current:
            return current
        policy = self.project_model_policy(uid)
        if not policy["project_worker_default"] or p["model_routing"]:
            return None
        self._conn.execute(
            """INSERT INTO project_model_runs
               (project_id, stint, worker_chat, start_seq, initial_role, initial_model, promotion_enabled)
               VALUES (?,?,?,?,?,?,?)""",
            (pid, stint, chat, self.events_last_seq(chat), role, model, int(policy["project_promotion"])))
        self._conn.commit()
        return self.project_model_run(uid, pid, stint)

    def _project_model_promotion_allowed(self, target, stint, to_model, reason, seq):
        """Read-only policy/evidence validation inside the review transaction."""
        uid, pid = target["user_id"], target["project_id"]
        p = self.project_get_for(uid, pid)
        policy = self.project_model_policy(uid)
        if (not policy["project_promotion"] or not p or p["stint"] != stint
                or p["chat_id"] != target["chat_id"] or p["model_routing"]
                or p["status"] not in ("queued", "running")
                or not self.settings_get(uid)["cross_chat_reads"]
                or not isinstance(to_model, str) or not to_model
                or not isinstance(reason, str) or not reason.strip()
                or type(seq) is not int or not 0 < seq <= target["pending_after_seq"]):
            return False
        # A cited event must be in the worker's own reviewed transcript.
        evidence = self._conn.execute(
            "SELECT 1 FROM events WHERE chat_id=? AND seq=?",
            (p["chat_id"], seq)).fetchone()
        return bool(evidence)
