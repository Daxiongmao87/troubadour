"""Schema creation, additive migrations and boot-time healing.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import sqlite3

from .trigger_schema import TRIGGER_SCHEMA
from .base import (
    ANCHOR_TITLE,
    OUT_OF_TURN_EVENT_TYPES,
    TERMINAL_EVENT_TYPES,
    _FEED_SCHEMA,
    _rolls_back,
)
from .extensions import EXTENSION_SCHEMA


class SchemaMixin:
    """Creates every table, applies the additive migrations, and heals state a crash left behind (interrupted turns, orphan approvals)."""

    @_rolls_back
    def _create_schema(self, *, migrate_only: bool = False):
        had_topics_seen = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'feed_topics_seen'"
        ).fetchone() is not None
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                pass_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'member',
                created_at INTEGER NOT NULL
            );
            """ + EXTENSION_SCHEMA + """
            CREATE TABLE IF NOT EXISTS server_config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_hash TEXT UNIQUE NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                created_by INTEGER NOT NULL,
                max_uses INTEGER NOT NULL DEFAULT 1,
                uses INTEGER NOT NULL DEFAULT 0,
                expires_at INTEGER,
                revoked_at INTEGER,
                used_by INTEGER,
                used_at INTEGER,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (used_by) REFERENCES users(id) ON DELETE SET NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS settings (
                user_id INTEGER PRIMARY KEY,
                base_url TEXT NOT NULL DEFAULT '',
                api_key TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                policy TEXT NOT NULL DEFAULT 'standard',
                show_reasoning TEXT NOT NULL DEFAULT 'collapsed',
                vision TEXT NOT NULL DEFAULT 'auto',
                proactive TEXT NOT NULL DEFAULT 'only-important',
                quiet_hours TEXT NOT NULL DEFAULT '{"on":false,"start":"01:00","end":"05:00"}',
                nightly_last REAL NOT NULL DEFAULT 0,
                nightly_compose_last REAL NOT NULL DEFAULT 0,
                paused INTEGER NOT NULL DEFAULT 0,
                agent_name TEXT NOT NULL DEFAULT '',
                agent_avatar INTEGER,
                greeted_at INTEGER NOT NULL DEFAULT 0,
                subagent_base_url TEXT NOT NULL DEFAULT '',
                subagent_api_key TEXT NOT NULL DEFAULT '',
                subagent_model TEXT NOT NULL DEFAULT '',
                user_first TEXT NOT NULL DEFAULT 'pause',
                feed_research_last REAL NOT NULL DEFAULT 0,
                llm_concurrency INTEGER NOT NULL DEFAULT 0,
                subagent_concurrency INTEGER NOT NULL DEFAULT 0,
                scrolling_headlines INTEGER NOT NULL DEFAULT 0,
                scrolling_headlines_chars INTEGER NOT NULL DEFAULT 0,
                scrolling_headlines_days INTEGER,
                show_feed_count INTEGER NOT NULL DEFAULT 1,
                notification_prefs TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS feed_topics_seen (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                topic_norm TEXT NOT NULL,
                seen_at REAL,
                PRIMARY KEY (user_id, topic_norm)
            );
            CREATE TABLE IF NOT EXISTS heartbeat_observations (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                observations TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'side',
                internal INTEGER NOT NULL DEFAULT 0,
                title_source TEXT NOT NULL DEFAULT 'legacy',
                auto_titled_at REAL NOT NULL DEFAULT 0,
                title_retry_after REAL NOT NULL DEFAULT 0,
                title_failures INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                last_read_at REAL NOT NULL DEFAULT 0,
                last_read_seq INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                seq INTEGER NOT NULL,
                type TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE (chat_id, seq),
                FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER,
                tool TEXT NOT NULL,
                class TEXT NOT NULL,
                args TEXT NOT NULL DEFAULT '{}',
                purpose TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                decision TEXT,
                created_at INTEGER NOT NULL,
                resolved_at INTEGER,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS grants (
                user_id INTEGER NOT NULL,
                tool TEXT NOT NULL,
                grant TEXT NOT NULL DEFAULT 'always',
                PRIMARY KEY (user_id, tool),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                subtitle TEXT NOT NULL DEFAULT '',
                section TEXT NOT NULL DEFAULT 'goal',
                done INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS ideas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'user',
                state TEXT NOT NULL DEFAULT 'open',
                created_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER,
                title TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'file',
                path TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
""" + TRIGGER_SCHEMA + """
            CREATE TABLE IF NOT EXISTS crons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                prompt TEXT NOT NULL,
                cron TEXT NOT NULL,
                next_run REAL,
                expires REAL,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS cron_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cron_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                triggered_by TEXT NOT NULL DEFAULT 'scheduler',
                started_at INTEGER NOT NULL,
                finished_at INTEGER,
                status TEXT NOT NULL DEFAULT 'running',
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS skills (
                user_id INTEGER NOT NULL,
                skill_id TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (user_id, skill_id),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS card_templates (
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                spec_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (user_id, name),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS card_reservations (
                chat_id INTEGER NOT NULL,
                card_seq INTEGER NOT NULL,
                token_hash TEXT NOT NULL,
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (chat_id, card_seq),
                FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS interests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                topic TEXT NOT NULL COLLATE NOCASE,
                kind TEXT NOT NULL CHECK (kind IN ('interest', 'open_question', 'watch')),
                state TEXT NOT NULL CHECK (state IN ('active', 'dormant', 'retired')),
                evidence TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                UNIQUE (user_id, topic, kind)
            );
            CREATE TABLE IF NOT EXISTS interest_pages (
                interest_id INTEGER PRIMARY KEY REFERENCES interests(id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                body TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER,
                direction TEXT NOT NULL DEFAULT 'user',
                name TEXT NOT NULL,
                mime TEXT NOT NULL,
                size INTEGER NOT NULL,
                path TEXT NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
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
            /* gh #93: one row per acceptance, snapshotting the evidence
               claimed at submit time so a later submission cannot rewrite
               what the owner accepted; the owner's mark lives here too. */
            CREATE TABLE IF NOT EXISTS project_acceptances (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                accepted_at REAL NOT NULL,
                submitted_at REAL,
                summary TEXT NOT NULL DEFAULT '',
                evidence_json TEXT NOT NULL DEFAULT '[]',
                evidence_detail_json TEXT NOT NULL DEFAULT '[]',
                verdicts_json TEXT NOT NULL DEFAULT '[]',
                not_done TEXT NOT NULL DEFAULT '',
                notes_json TEXT NOT NULL DEFAULT '[]',
                mark TEXT,
                marked_at REAL,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_project_acceptances_user
                ON project_acceptances(user_id, accepted_at DESC);
            CREATE TABLE IF NOT EXISTS project_cycles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                cycle_num INTEGER NOT NULL,
                stakeholder_request TEXT NOT NULL,
                scope TEXT NOT NULL,
                constraints_json TEXT NOT NULL DEFAULT '[]',
                deliverables_json TEXT NOT NULL DEFAULT '[]',
                plan_summary TEXT NOT NULL DEFAULT '',
                final_criteria_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'planning',
                revision INTEGER NOT NULL DEFAULT 1,
                final_review_json TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                finalized_at REAL,
                stakeholder_accepted_at REAL,
                UNIQUE (project_id, cycle_num),
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_project_cycles_proj
                ON project_cycles(project_id, cycle_num);
            CREATE TABLE IF NOT EXISTS project_todos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                cycle_id INTEGER NOT NULL,
                key TEXT NOT NULL,
                title TEXT NOT NULL,
                assignment TEXT NOT NULL,
                dependencies_json TEXT NOT NULL DEFAULT '[]',
                acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
                validation_plan_json TEXT NOT NULL DEFAULT '[]',
                state TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                blocked_reason TEXT,
                evidence_json TEXT NOT NULL DEFAULT '[]',
                review_history_json TEXT NOT NULL DEFAULT '[]',
                deliverable_ref TEXT,
                criteria_version INTEGER NOT NULL DEFAULT 1,
                stale_reason TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                accepted_at REAL,
                UNIQUE (cycle_id, key),
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
                FOREIGN KEY (cycle_id) REFERENCES project_cycles(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS project_specialists (
                todo_id INTEGER PRIMARY KEY REFERENCES project_todos(id) ON DELETE CASCADE,
                assignment_json TEXT NOT NULL,
                draft_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_project_todos_cycle
                ON project_todos(cycle_id, state);
            CREATE TABLE IF NOT EXISTS project_plan_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                cycle_id INTEGER NOT NULL,
                revision INTEGER NOT NULL,
                actor TEXT NOT NULL,
                rationale TEXT NOT NULL,
                diff_json TEXT NOT NULL DEFAULT '{}',
                stakeholder_authorized INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
                FOREIGN KEY (cycle_id) REFERENCES project_cycles(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS project_validations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                cycle_id INTEGER NOT NULL,
                todo_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                condition_text TEXT NOT NULL DEFAULT '',
                method_text TEXT NOT NULL DEFAULT '',
                required_evidence TEXT NOT NULL DEFAULT '',
                threshold_text TEXT NOT NULL DEFAULT '',
                journey_refs_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending',
                na_reason TEXT NOT NULL DEFAULT '',
                evidence_refs_json TEXT NOT NULL DEFAULT '[]',
                deliverable_state TEXT NOT NULL DEFAULT '',
                checked_at REAL,
                checked_by TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                UNIQUE (todo_id, category),
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
                FOREIGN KEY (cycle_id) REFERENCES project_cycles(id) ON DELETE CASCADE,
                FOREIGN KEY (todo_id) REFERENCES project_todos(id) ON DELETE CASCADE
            );
            """
        )
        self._conn.execute(_FEED_SCHEMA)
        # gh #61 G2: the heart is the reader's grade on a card; the
        # nightly writer reads it as selection signal. One row per
        # (account, card, reaction); account deletion takes it with
        # the card, and the UNIQUE pair is what a toggle deletes.
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS feed_reactions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "user_id INTEGER NOT NULL, item_id INTEGER NOT NULL, "
            "kind TEXT NOT NULL DEFAULT 'like', created_at REAL NOT NULL, "
            "UNIQUE (user_id, item_id, kind), "
            "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,"
            "FOREIGN KEY (item_id) REFERENCES feed_items(id) "
            "ON DELETE CASCADE)")
        self._migrate_feed_posts()
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS feed_notice_items (
                item_id INTEGER PRIMARY KEY REFERENCES feed_items(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                watch_id INTEGER,
                settled INTEGER NOT NULL DEFAULT 0,
                summary_id INTEGER REFERENCES feed_items(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS feed_notice_waiting
                ON feed_notice_items(user_id, settled);
            CREATE INDEX IF NOT EXISTS feed_notice_summary
                ON feed_notice_items(summary_id);
            """
        )
        columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(feed_notice_items)")}
        if "watch_id" not in columns:
            self._conn.execute("ALTER TABLE feed_notice_items ADD COLUMN watch_id INTEGER")
        self._conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS feed_notice_watch "
                           "ON feed_notice_items(user_id, watch_id)")
        # gh #80: cross-platform remote execution nodes, single-use browser
        # enrollments, and per-operation audit log.
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS nodes (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id          INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                device_id        TEXT    NOT NULL,
                name             TEXT    NOT NULL,
                os               TEXT    NOT NULL DEFAULT 'unknown',
                arch             TEXT    NOT NULL DEFAULT 'unknown',
                version          TEXT    NOT NULL DEFAULT '',
                capabilities     TEXT    NOT NULL DEFAULT '{}',
                permissions      TEXT    NOT NULL DEFAULT '{}',
                token_hash       TEXT    NOT NULL,
                token_expires_at INTEGER NOT NULL DEFAULT 0,
                paused           INTEGER NOT NULL DEFAULT 0,
                revoked_at       INTEGER,
                last_seen_at     INTEGER NOT NULL DEFAULT 0,
                created_at       INTEGER NOT NULL,
                UNIQUE(user_id, device_id)
            );
            CREATE INDEX IF NOT EXISTS nodes_user_idx ON nodes(user_id);
            CREATE INDEX IF NOT EXISTS nodes_token_idx ON nodes(token_hash);

            CREATE TABLE IF NOT EXISTS node_update_policy (
                node_id INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
                automatic INTEGER NOT NULL DEFAULT 0,
                queued INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS node_updates (
                node_id INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
                target TEXT NOT NULL,
                version TEXT NOT NULL,
                phase TEXT NOT NULL,
                last_success INTEGER
            );

            CREATE TABLE IF NOT EXISTS node_enrollments (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                enroll_id        TEXT    NOT NULL UNIQUE,
                code_hash        TEXT    NOT NULL UNIQUE,
                device_id        TEXT    NOT NULL,
                name             TEXT    NOT NULL,
                os               TEXT    NOT NULL DEFAULT 'unknown',
                arch             TEXT    NOT NULL DEFAULT 'unknown',
                version          TEXT    NOT NULL DEFAULT '',
                capabilities     TEXT    NOT NULL DEFAULT '{}',
                user_id          INTEGER REFERENCES users(id) ON DELETE CASCADE,
                approved_name    TEXT    NOT NULL DEFAULT '',
                approved_at      INTEGER,
                consumed_at      INTEGER,
                expires_at       INTEGER NOT NULL,
                created_at       INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS node_audit (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id          INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                node_id          INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
                action           TEXT    NOT NULL,
                capability       TEXT    NOT NULL DEFAULT '',
                ok               INTEGER NOT NULL DEFAULT 1,
                detail           TEXT    NOT NULL DEFAULT '',
                created_at       INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS node_audit_node_idx
                ON node_audit(node_id, id DESC);
        """)
        # gh #38: first additive migration in this store (sqlite has
        # no ADD COLUMN IF NOT EXISTS): the duplicate-column try/
        # except guard is the convention future columns follow.
        try:
            self._conn.execute("ALTER TABLE settings ADD COLUMN "
                               "show_reasoning TEXT NOT NULL "
                               "DEFAULT 'collapsed'")
            self._conn.commit()
        except sqlite3.OperationalError:
            pass  # fresh CREATE already added it
        # audit H-1: when the account was last seen. Backfilled once from
        # its newest session so an existing account is not "dormant".
        try:
            self._conn.execute("ALTER TABLE users ADD COLUMN last_seen "
                               "INTEGER NOT NULL DEFAULT 0")
            self._conn.commit()
        except sqlite3.OperationalError:
            pass  # already migrated
        self._conn.execute(
            "UPDATE users SET last_seen = MAX(created_at, COALESCE("
            "(SELECT MAX(created_at) FROM sessions s WHERE s.user_id = "
            "users.id), 0)) WHERE last_seen = 0")
        self._conn.commit()
        try:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'member'")
            self._conn.commit()
        except sqlite3.OperationalError:
            pass
        # Ensure at least one owner exists on upgrades: first account (lowest id).
        has_owner = self._conn.execute(
            "SELECT 1 FROM users WHERE role = 'owner' LIMIT 1").fetchone()
        if not has_owner:
            first_u = self._conn.execute(
                "SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
            if first_u:
                self._conn.execute(
                    "UPDATE users SET role = 'owner' WHERE id = ?", (first_u["id"],))
                self._conn.commit()
        chat_read_migrated = False
        for col_stmt in (
            "ALTER TABLE chats ADD COLUMN last_read_at REAL NOT NULL DEFAULT 0",
            "ALTER TABLE chats ADD COLUMN last_read_seq INTEGER NOT NULL DEFAULT 0",
        ):
            try:
                self._conn.execute(col_stmt)
                self._conn.commit()
                chat_read_migrated = True
            except sqlite3.OperationalError:
                pass
        if chat_read_migrated:
            self._conn.execute(
                "UPDATE chats SET last_read_at = updated_at, "
                "last_read_seq = COALESCE((SELECT MAX(seq) FROM events e "
                "WHERE e.chat_id = chats.id), 0) "
                "WHERE last_read_at = 0 AND last_read_seq = 0")
            self._conn.commit()
        chat_title_migrated = False
        for col_stmt in (
            "ALTER TABLE chats ADD COLUMN title_source TEXT NOT NULL DEFAULT 'legacy'",
            "ALTER TABLE chats ADD COLUMN auto_titled_at REAL NOT NULL DEFAULT 0",
            "ALTER TABLE chats ADD COLUMN title_retry_after REAL NOT NULL DEFAULT 0",
            "ALTER TABLE chats ADD COLUMN title_failures INTEGER NOT NULL DEFAULT 0",
        ):
            try:
                self._conn.execute(col_stmt)
                self._conn.commit()
                chat_title_migrated = True
            except sqlite3.OperationalError:
                pass
        for stmt in (
            "ALTER TABLE settings ADD COLUMN proactive TEXT NOT NULL DEFAULT 'only-important'",
            "ALTER TABLE settings ADD COLUMN quiet_hours TEXT NOT NULL DEFAULT '{\"on\":false,\"start\":\"01:00\",\"end\":\"05:00\"}'",
            "ALTER TABLE settings ADD COLUMN nightly_last REAL NOT NULL DEFAULT 0",
            "ALTER TABLE ideas ADD COLUMN source TEXT NOT NULL DEFAULT 'user'",
            "ALTER TABLE ideas ADD COLUMN state TEXT NOT NULL DEFAULT 'open'",
            "ALTER TABLE ideas ADD COLUMN link_kind TEXT",
            "ALTER TABLE ideas ADD COLUMN link_id INTEGER",
            "ALTER TABLE settings ADD COLUMN paused INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN vision TEXT NOT NULL DEFAULT 'auto'",
            "ALTER TABLE crons ADD COLUMN active INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE interests ADD COLUMN source TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE settings ADD COLUMN feed_prompt TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE settings ADD COLUMN compact_chars INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN cross_chat_reads "
            "INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE settings ADD COLUMN agent_name TEXT NOT NULL"
            " DEFAULT ''",
            "ALTER TABLE settings ADD COLUMN agent_avatar INTEGER",
            "ALTER TABLE settings ADD COLUMN greeted_at INTEGER NOT "
            "NULL DEFAULT 0",
            # gh #58: token-based compaction. context_window is the
            # account override (0 = auto), context_window_detected the
            # write-through cache of what /models said, token_ratio a
            # per-model measured chars/token map maintained by the
            # loop's calibration.
            "ALTER TABLE settings ADD COLUMN context_window INTEGER "
            "NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN context_window_detected "
            "INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN token_ratio TEXT NOT "
            "NULL DEFAULT '{}'",
            # gh #61: the feed gains the row-death path it never had
            # (dismissed_at) and a real actionable flag, because ref_id
            # is the approval-id namespace for needs_you rows and must
            # not also carry a boolean.
            "ALTER TABLE feed_items ADD COLUMN actionable INTEGER "
            "NOT NULL DEFAULT 0",
            "ALTER TABLE feed_items ADD COLUMN dismissed_at REAL",
            # gh #67: compose/deliver split -- a feed row composed
            # inside the quiet window carries the moment that window
            # ends and stays hidden until then; the nightly pass keeps
            # a second cadence for the compose half.
            "ALTER TABLE feed_items ADD COLUMN deliver_at REAL",
            # Where a researched card's facts came from: a JSON list of
            # {title, url, published}. A card the writer could not source
            # has none, and the UI shows no source line for it.
            "ALTER TABLE feed_items ADD COLUMN sources TEXT",
            "ALTER TABLE settings ADD COLUMN nightly_compose_last "
            "REAL NOT NULL DEFAULT 0",
            # gh #75: optional endpoint for subagents only. Blank =
            # inherit the main model (loop.subagent_cfg); the secret
            # follows api_key's mask-on-read rule.
            "ALTER TABLE settings ADD COLUMN subagent_base_url "
            "TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE settings ADD COLUMN subagent_api_key "
            "TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE settings ADD COLUMN subagent_model "
            "TEXT NOT NULL DEFAULT ''",
            # Who gets the model first when a chat and background work share
            # it, and how many requests each endpoint takes at once
            # (0 = no limit). See agentcore/llm_gate.py.
            "ALTER TABLE settings ADD COLUMN user_first "
            "TEXT NOT NULL DEFAULT 'pause'",
            # when the Feed last researched and wrote (its own cadence)
            "ALTER TABLE settings ADD COLUMN feed_research_last "
            "REAL NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN llm_concurrency "
            "INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN scrolling_headlines "
            "INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN scrolling_headlines_chars "
            "INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN scrolling_headlines_days INTEGER",
            "ALTER TABLE settings ADD COLUMN show_feed_count "
            "INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE settings ADD COLUMN notification_prefs "
            "TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE chats ADD COLUMN internal INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN subagent_concurrency "
            "INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE settings ADD COLUMN project_routing TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE projects ADD COLUMN model_routing TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE projects ADD COLUMN failure_streak INTEGER NOT NULL DEFAULT 0",
            # A project's worker is capped per stint and reports to the
            # manager (the chat that created it). A stint ending in a
            # done claim, a request for input or its cap parks the
            # project in review until the manager decides.
            "ALTER TABLE projects ADD COLUMN manager_chat_id INTEGER",
            "ALTER TABLE project_supervision ADD COLUMN reviewed_round INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE project_supervision ADD COLUMN reviewed_after_seq INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE project_supervision ADD COLUMN interval_anchor INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE project_supervision ADD COLUMN retry_after REAL NOT NULL DEFAULT 0",
            "ALTER TABLE project_supervision ADD COLUMN retry_prompt_chars INTEGER",
            "ALTER TABLE project_supervision ADD COLUMN retry_route TEXT",
            "ALTER TABLE project_questions ADD COLUMN retry_prompt_chars INTEGER",
            "ALTER TABLE project_questions ADD COLUMN retry_route TEXT",
            "ALTER TABLE projects ADD COLUMN stint INTEGER NOT NULL "
            "DEFAULT 1",
            "ALTER TABLE projects ADD COLUMN stint_checks INTEGER NOT "
            "NULL DEFAULT 0",
            "ALTER TABLE projects ADD COLUMN stint_chars INTEGER NOT "
            "NULL DEFAULT 0",
            "ALTER TABLE projects ADD COLUMN review_reason TEXT",
            "ALTER TABLE projects ADD COLUMN notified_at REAL NOT NULL "
            "DEFAULT 0",
            "ALTER TABLE projects ADD COLUMN prev_report TEXT",
            # The owner's own words for what they asked (the spec is the
            # manager's reading of it), whether the project is archived
            # (when), how many stints in a row ended with the same report,
            # and the independent reader's objection to an accept.
            "ALTER TABLE projects ADD COLUMN ask TEXT",
            "ALTER TABLE projects ADD COLUMN archived REAL NOT NULL "
            "DEFAULT 0",
            "ALTER TABLE projects ADD COLUMN stall_count INTEGER NOT NULL "
            "DEFAULT 0",
            "ALTER TABLE projects ADD COLUMN audit_objection TEXT",
            # The checklist the manager committed to at the start (JSON:
            # [{text, origin}]); what the manager submitted for stakeholder
            # review (JSON); the stakeholder's words when they asked for
            # changes; and how many times they have.
            "ALTER TABLE projects ADD COLUMN criteria TEXT",
            "ALTER TABLE projects ADD COLUMN proposal TEXT",
            "ALTER TABLE projects ADD COLUMN stakeholder_note TEXT",
            "ALTER TABLE projects ADD COLUMN review_rounds INTEGER NOT NULL "
            "DEFAULT 0",
            # gh #12: a cron's consecutive failures (reset by a success) and
            # its last run's outcome, so it backs off, stops, and shows it.
            "ALTER TABLE crons ADD COLUMN failures INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE crons ADD COLUMN last_status TEXT",
            "ALTER TABLE crons ADD COLUMN revision INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE crons ADD COLUMN recovery TEXT",
            "ALTER TABLE crons ADD COLUMN recovery_run INTEGER",
            # gh #11: a one-off task (a wake-up after a restart): it fires the
            # first time it is due -- also late, after downtime -- then turns off
            "ALTER TABLE crons ADD COLUMN once INTEGER NOT NULL DEFAULT 0",
        ):
            try:
                self._conn.execute(stmt)
                self._conn.commit()
            except sqlite3.OperationalError:
                pass  # already present
        if not had_topics_seen:
            existing = self._conn.execute(
                "SELECT user_id, topic, created_at FROM interests "
                "WHERE state = 'active' AND source IN ('owner', 'world')"
            ).fetchall()
            for r in existing:
                norm = " ".join(str(r["topic"] or "").split()).casefold()
                if norm:
                    self._conn.execute(
                        "INSERT OR IGNORE INTO feed_topics_seen (user_id, topic_norm, seen_at) "
                        "VALUES (?, ?, ?)",
                        (r["user_id"], norm, float(r["created_at"] or 1)),
                    )
        self._conn.commit()
        # gh #61: GET /feed read the whole table twice per poll with no
        # index on user_id at all; every read is (user_id, id) shaped.
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_feed_user "
                           "ON feed_items (user_id, id)")
        # gh #61: ref_id=1 was the actionable flag on authored posts.
        # Move it to its own column and clear the borrowed value, so
        # ref_id means one thing again. Idempotent: after the first run
        # no post row carries ref_id 1.
        self._conn.execute("UPDATE feed_items SET actionable = 1, "
                           "ref_id = NULL WHERE kind = 'post' "
                           "AND ref_id = 1")
        self._conn.commit()
        # gh #48: the anchored assistant chat. Pre-upgrade users keep
        # their most recently active chat as the anchor (that is what)
        # cron and nightly already treated as main); chat-less users
        # get a fresh one. Idempotent: both statements skip users who
        # already have an anchor.
        now = self._now()
        self._conn.execute(
            "UPDATE chats SET kind = 'assistant' WHERE id IN ("
            "SELECT id FROM (SELECT id, ROW_NUMBER() OVER ("
            "PARTITION BY user_id ORDER BY updated_at DESC, id DESC) rn"
            " FROM chats WHERE user_id NOT IN ("
            "SELECT user_id FROM chats WHERE kind = 'assistant'))"
            " WHERE rn = 1)")
        self._conn.execute(
            "INSERT INTO chats (user_id, title, kind, created_at, "
            "updated_at) SELECT u.id, ?, 'assistant', ?, ? "
            "FROM users u WHERE u.id NOT IN ("
            "SELECT user_id FROM chats WHERE kind = 'assistant')",
            (ANCHOR_TITLE, now, now))
        self._conn.commit()
        self._migrate_chat_kinds()
        if chat_title_migrated:
            # #41: run conservative provenance backfill AFTER kind normalization
            # so legacy kind='main' generic 'New chat' threads normalized to
            # 'side' become eligible ('default') while custom titles stay 'legacy'.
            self._conn.execute(
                "UPDATE chats SET title_source = 'anchor' WHERE kind = 'assistant'")
            self._conn.execute(
                "UPDATE chats SET title_source = 'system' "
                "WHERE kind = 'agent' OR COALESCE(internal, 0) = 1")
            self._conn.execute(
                "UPDATE chats SET title_source = 'default' "
                "WHERE kind = 'side' AND COALESCE(internal, 0) = 0 "
                "AND title = 'New chat'")
            self._conn.commit()
        # #43 migrate_only: schema-only on a live DB. Skip every heal that
        # touches rows another process may still own - expiring approvals,
        # healing open turns, migrating retired cap reviews, and the
        # acceptance-ledger backfill (#93). They run on normal restart only.
        if not migrate_only:
            # A claimed task may already have caused effects. Never replay it.
            self._conn.execute("UPDATE trigger_events SET status='interrupted', "
                               "payload=NULL, prompt=NULL WHERE status='running'")
            self._conn.commit()
            self._expire_orphan_approvals()
            self._heal_interrupted_turns()
            self._migrate_acceptance_backfill()
            # #24: the old worker used "cap" only for its retired automatic
            # turn/character limit. Keep the same session, counters and reports.
            # Completion claims, owner decisions and archived projects stay put.
            self._conn.execute(
                "UPDATE projects SET status='queued', next_check_at=0, "
                "review_reason=NULL, notified_at=0 "
                "WHERE status='review' AND review_reason='cap' AND archived=0")
            self._conn.commit()
            # gh #261: rows orphaned by chat deletions that predate the
            # cascade fix - a row-touching heal, so migrate_only skips it
            # like the others above.
            self._migrate_orphan_attachments()

    @_rolls_back
    def _migrate_orphan_attachments(self):
        """gh #261: chat deletion never cascaded attachment rows - the table
        declares no foreign key on chat_id (only user_id does), while the
        events table cascades and the database runs with foreign_keys=ON.
        The delete path now cascades explicitly; this removes the rows that
        predate it and, best-effort, their stored bytes. Rows with no chat
        binding are Feed images and drafts and stay. A dangling row still
        referenced elsewhere (avatar or an event of an existing chat - 4124)
        is kept; the heal is irreversible, the protection bounds it."""
        rows = self._conn.execute(
            "SELECT id, path FROM attachments WHERE chat_id IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM chats c "
            "WHERE c.id = attachments.chat_id)").fetchall()
        paths = self._drop_unreferenced_attachments(rows)
        self._conn.commit()
        for path in paths:
            try:
                self.attachment_remove_file(path)
            except OSError:
                pass

    @_rolls_back
    def _migrate_chat_kinds(self):
        """Heal the rows the pre-#63/#64 code wrote (gh #63, gh #64).

        Three statements, each idempotent, run after the #48 anchor
        backfill so a freshly promoted anchor is already final:

        * ``main`` -> ``side``: the fossil has no group in the sidebar,
          and its rows are the user's own threads.
        * an anchor still titled ``Assistant`` -> :data:`ANCHOR_TITLE`.
          Only the literal this code wrote is renamed: #48 promoted
          pre-existing chats to anchors and no column records whether a
          human typed those titles.
        * a ``side`` chat whose events hold no HUMAN turn -> ``agent``.
          That is a machine transcript, which is why #35 hid ``side``
          behind the agent toggle in the first place. A chat with NO
          events stays ``side`` -- a fresh thread belongs to the user.
        """
        self._conn.execute("UPDATE chats SET kind = 'side' "
                           "WHERE kind = 'main'")
        self._conn.execute("UPDATE chats SET title = ? "
                           "WHERE kind = 'assistant' AND title = 'Assistant'",
                           (ANCHOR_TITLE,))
        self._conn.execute(
            "UPDATE chats SET kind = 'agent' WHERE kind = 'side' "
            "AND EXISTS (SELECT 1 FROM events e WHERE e.chat_id = chats.id)"
            " AND NOT EXISTS (SELECT 1 FROM events e"
            " WHERE e.chat_id = chats.id AND e.type = 'user_message'"
            " AND COALESCE(json_extract(e.payload, '$.source'), 'user')"
            " = 'user')")
        self._conn.commit()

    @_rolls_back
    def _expire_orphan_approvals(self):
        """Close the approvals a dead process left waiting (audit E-3).

        An attended approval is a thread parked in ``Engine.gate``; a
        restart kills the thread, and nothing will ever read the answer.
        The row stayed ``pending`` for ever: the Approvals tab and the
        page title counted it, and Allow did nothing. At boot this
        process owns no gate, so every pending row of a human chat is
        an orphan: it is closed as ``expired`` (never "denied" -- no
        person said that), its transcript card resolves, and the Feed
        row that pointed at it stops counting as unread. Project chats
        are excluded: the unattended project gate records an approval
        and moves on by design, and that row is still the user's to
        answer. Idempotent: a closed row is not pending again.
        """
        rows = self._conn.execute(
            "SELECT id, user_id, chat_id FROM approvals "
            "WHERE status = 'pending' AND (chat_id IS NULL OR chat_id "
            "NOT IN (SELECT chat_id FROM projects))").fetchall()
        for r in rows:
            with self._lock:
                self._conn.execute(
                    "UPDATE approvals SET status = 'resolved', "
                    "decision = 'expired', resolved_at = ? "
                    "WHERE id = ? AND status = 'pending'",
                    (self._now(), r["id"]))
                self._conn.commit()
            self.feed_mark_seen_ref(r["user_id"], r["id"])
            alive = r["chat_id"] and self._conn.execute(
                "SELECT 1 FROM chats WHERE id = ?",
                (r["chat_id"],)).fetchone()
            if alive:
                self.events_append(r["chat_id"], "approval_resolved",
                                   {"approval_id": r["id"],
                                    "decision": "expired"})

    @_rolls_back
    def _heal_interrupted_turns(self):
        """Close the turns a dead process left open (gh #65).

        At boot this process owns no turn: the engine's busy set is
        in-memory and starts empty. So a chat whose newest event is not
        one of :data:`TERMINAL_EVENT_TYPES` is a turn that died
        mid-flight, and nothing will ever write its closing row. The
        transcript then reads "in progress" forever -- and the client,
        which re-derives busy from replayed history, painted a Stop
        button that survived every reload and every restart, because the
        lie was regenerated from the database at each boot. Writing the
        closing row makes the transcript and the server's own answer
        agree. Idempotent: the row it writes is itself terminal, so a
        second boot heals nothing.

        Writes through :meth:`events_append`, the one owner of the
        seq/lock discipline (#50), never a bare INSERT.

        gh #22: the row judged is the newest one that belongs to a turn.
        Rows in :data:`OUT_OF_TURN_EVENT_TYPES` (a notice background work
        posted after the chat's last turn closed) are looked past: keying
        on them rewrote every finished chat that last received a notice
        as a turn that "ended before it finished". A dead turn with a
        notice after it is still healed, and a chat holding only notices
        has no turn to heal.
        """
        marks = ",".join("?" * len(TERMINAL_EVENT_TYPES))
        skip = ",".join("?" * len(OUT_OF_TURN_EVENT_TYPES))
        rows = self._conn.execute(
            "SELECT e.chat_id FROM events e JOIN"  # only "?" placeholders are interpolated  # nosec B608
            " (SELECT chat_id, MAX(seq) AS m FROM events"
            f"  WHERE type NOT IN ({skip})"  # nosec B608
            "  GROUP BY chat_id) t ON t.chat_id = e.chat_id AND t.m = e.seq"
            f" WHERE e.type NOT IN ({marks})",
            (*OUT_OF_TURN_EVENT_TYPES, *TERMINAL_EVENT_TYPES)).fetchall()
        for r in rows:
            self.events_append(
                r["chat_id"], "interrupted",
                {"text": "That turn ended before it finished; nothing is"
                         " running now."})

    @_rolls_back
    def _migrate_feed_posts(self):
        """Extend the feed kind constraint while preserving existing rows."""
        self._conn.execute("BEGIN IMMEDIATE")
        schema = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'feed_items'"
        ).fetchone()[0]
        if "'post'" not in schema:
            columns = ("id, user_id, chat_id, title, body, kind, important, "
                       "created_at, seen_at")
            if "ref_id" in schema:
                columns += ", ref_id"
            self._conn.execute("ALTER TABLE feed_items RENAME TO old_feed_items")
            self._conn.execute(_FEED_SCHEMA)
            self._conn.execute(
                f"INSERT INTO feed_items ({columns}) SELECT {columns} FROM old_feed_items")  # column names come from the table definition, not input  # nosec B608
            self._conn.execute(
                "UPDATE sqlite_sequence SET seq = MAX(seq, (SELECT seq FROM "
                "sqlite_sequence WHERE name = 'old_feed_items')) WHERE "
                "name = 'feed_items' AND EXISTS (SELECT 1 FROM sqlite_sequence "
                "WHERE name = 'old_feed_items')")
            self._conn.execute(
                "INSERT INTO sqlite_sequence (name, seq) SELECT 'feed_items', seq "
                "FROM sqlite_sequence WHERE name = 'old_feed_items' AND NOT EXISTS "
                "(SELECT 1 FROM sqlite_sequence WHERE name = 'feed_items')")
            self._conn.execute("DROP TABLE old_feed_items")
        self._conn.commit()
