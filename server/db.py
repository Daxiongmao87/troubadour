"""Persistent state for Troubadour, backed by stdlib sqlite3.

:class:`Store` is the single DB owner (contract): auth, sessions,
settings, chats, events, goals, ideas, crons, artifacts, skills,
approvals, grants, and the MEMORY/SOUL/IDENTITY memory files. Timestamps
are epoch ints. Password hashing: hashlib.scrypt, stored as
"scrypt$<salt-hex>$<dk-hex>".
"""
import functools
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from . import config

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# gh #68: files the user owns. AGENTS.md is how work gets done
# here, TOOLS.md this machine's quirks, USER.md who the user is.
# gh #67: two of them carry consent -- PROACTIVE_PREFERENCES.md says
# what may be spoken of, HEARTBEAT.md what the heartbeat re-asks.
MEMORY_NAMES = ("MEMORY", "SOUL", "IDENTITY", "AGENTS", "TOOLS", "USER",
                "PROACTIVE_PREFERENCES", "HEARTBEAT")
_MEMORY_TEMPLATE = "# {name}\n"
# gh #67: the consent files ship written out -- a bare heading is not
# a document a user can react to. The parenthetical lines guide
# without scheduling or denying anything (both parsers skip them).
_CONSENT_TEMPLATES = {
    "PROACTIVE_PREFERENCES": (
        "# PROACTIVE_PREFERENCES\n\n"
        "## Tell me about\n"
        "(topics you want brought to you; the Feed and check-ins "
        "follow this)\n\n"
        "## Never tell me about\n"
        "(one topic per line; these are refused before anything is "
        "written)\n\n"
        "## When\n"
        "(quiet hours live in Settings; the agent speaks inside them "
        "only)\n\n"
        "## How\n"
        "(how direct, how often, what tone)\n"
    ),
    "HEARTBEAT": (
        "# HEARTBEAT\n\n"
        "Questions the agent re-asks itself on its heartbeat. An "
        "empty list means the heartbeat stays silent.\n\n"
        "## Checks\n"
        "(one question per line, e.g. Is the deploy green?)\n"
    ),
}
# gh #63: the anchored main thread's label of record. Every write site
# and the sidebar read this one constant; the word the owner never
# chose no longer ships from a literal.
ANCHOR_TITLE = "Main Chat"
# gh #64: the whole taxonomy. ``assistant`` is the anchor, ``side`` the
# user's own threads, ``agent`` a machine transcript. ``main`` was never
# a category -- it is what a row was stamped with before #48 anchored
# the main thread -- so it is migrated away at boot and never written.
CHAT_KINDS = ("assistant", "side", "agent")
# gh #65: the event types that END a turn. A chat whose newest row is
# anything else belongs to a turn whose process died before it could
# write the closing line -- see Store._heal_interrupted_turns.
# ``interrupted`` is written only by that heal, never by a live turn.
TERMINAL_EVENT_TYPES = ("assistant_message", "error", "interrupted")


class StoreError(RuntimeError):
    """Raised for store-level failures (auth, not-found, persistence)."""


#: How stale ``users.last_seen`` may get before a request refreshes it.
_SEEN_EVERY_S = 3600

#: Ceilings for user-authored text (audit R-3). An unbounded title or
#: prompt reaches every list render and, for the Feed prompt, the model
#: request, so the store refuses what no screen could show anyway.
MAX_TITLE = 200
MAX_TEXT = 8000
MAX_PROMPT = 4000
MAX_SETTING = 2000


#: Settings columns that hold free text (never numbers or objects).
_TEXT_SETTINGS = ("base_url", "api_key", "model", "subagent_base_url",
                  "subagent_api_key", "subagent_model")


def _text(value, label, limit, required=False):
    """Validate one user-authored string and return it unchanged.

    Raises StoreError (a 400 at the HTTP edge) when ``value`` is not
    text, is empty while ``required``, or exceeds ``limit``. Never
    coerces: a number passed as a title is a client bug to report, not
    a value to store as "5".
    """
    if not isinstance(value, str):
        raise StoreError(f"{label} must be text")
    if required and not value.strip():
        raise StoreError(f"{label} required")
    if len(value) > limit:
        raise StoreError(f"{label} must be at most {limit} characters")
    return value


def _hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=1 << 14, r=8,
                        p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def _verify_password(password, stored):
    try:
        scheme, salt_hex, dk_hex = stored.split("$", 2)
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex),
                            n=1 << 14, r=8, p=1,
                            dklen=len(bytes.fromhex(dk_hex)))
        return scheme == "scrypt" and hmac.compare_digest(dk.hex(), dk_hex)
    except (ValueError, TypeError, AttributeError):
        return False


def _valid_hhmm(v):
    import re as _re
    return bool(_re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", v))


def _rolls_back(fn):
    """gh #50: one owner for write-transaction hygiene (Store._conn).

    A raise between a write method's first INSERT and its commit left
    that thread's connection holding the WAL write transaction open
    forever; every other connection's writes then died 'database is
    locked' until the process restarted (2026-11-16 incident). Roll
    THIS thread's transaction back on any raise, then re-raise: the
    caller still sees the original error, and rollback on a clean
    connection is a no-op. Apply to every method that writes.
    """

    @functools.wraps(fn)
    def inner(self, *a, **k):
        try:
            return fn(self, *a, **k)
        except BaseException:
            conn = getattr(self._local, "conn", None)
            if conn is not None:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass  # never mask the original failure
            raise

    return inner


_FEED_SCHEMA = """CREATE TABLE IF NOT EXISTS feed_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER,
                title TEXT NOT NULL,
                body TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL CHECK (
                    kind IN ('work_done','found','alert','digest','needs_you','post')),
                important INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                seen_at REAL,
                ref_id INTEGER,
                actionable INTEGER NOT NULL DEFAULT 0,
                dismissed_at REAL,
                deliver_at REAL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )"""

#: Every feed row's columns, in the order the store hands them back.
_FEED_COLS = ("id, user_id, chat_id, title, body, kind, important, "
              "created_at, seen_at, ref_id, actionable, dismissed_at, "
              "deliver_at")


class Store:
    """Owns all persistent state for the Troubadour server."""

    def __init__(self, db_path):
        self._lock = threading.RLock()
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = str(path)
        self._local = threading.local()
        self._create_schema()
        self._restrict_files()

    def _restrict_files(self):
        """Keep the database files owner-only (audit H-3).

        They hold API keys in the clear and password hashes; SQLite
        creates them 0644. The -wal/-shm files are created from the main
        file's mode, and are narrowed here too when they already exist.
        """
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(self._db_path + suffix, 0o600)
            except FileNotFoundError:
                pass

    @property
    def _conn(self):
        """This thread's sqlite connection, opened lazily.

        gh #20: one shared connection serialized every REST read behind
        engine-thread writes and exposed uncommitted rows mid-
        transaction; per-thread connections under WAL give readers
        snapshots instead. ``_lock`` remains for multi-statement writes.
        """
        conn = getattr(self._local, "conn", None)
        if conn is None:
            # 30 s, not the 5 s default: a writer waiting behind another
            # thread's commit (a slow disk, a busy host) raised "database
            # is locked" into a turn, a gate or a request
            conn = sqlite3.connect(self._db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    @_rolls_back
    def _create_schema(self):
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                pass_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL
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
                greeted_at INTEGER NOT NULL DEFAULT 0,
                subagent_base_url TEXT NOT NULL DEFAULT '',
                subagent_api_key TEXT NOT NULL DEFAULT '',
                subagent_model TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'side',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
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
                max_turns INTEGER NOT NULL,
                spent_chars INTEGER NOT NULL DEFAULT 0,
                budget_chars INTEGER NOT NULL,
                last_report TEXT,
                error TEXT,
                created_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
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
        ):
            try:
                self._conn.execute(stmt)
                self._conn.commit()
            except sqlite3.OperationalError:
                pass  # already present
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
        self._expire_orphan_approvals()
        self._heal_interrupted_turns()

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
        """
        marks = ",".join("?" * len(TERMINAL_EVENT_TYPES))
        rows = self._conn.execute(
            "SELECT e.chat_id FROM events e JOIN"
            " (SELECT chat_id, MAX(seq) AS m FROM events"
            "  GROUP BY chat_id) t ON t.chat_id = e.chat_id AND t.m = e.seq"
            f" WHERE e.type NOT IN ({marks})",
            TERMINAL_EVENT_TYPES).fetchall()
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
                f"INSERT INTO feed_items ({columns}) SELECT {columns} FROM old_feed_items")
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

    @staticmethod
    def _now():
        return int(time.time())

    # -- users / sessions / settings ---------------------------------------------

    @_rolls_back
    def create_user(self, email, password):
        if not isinstance(email, str) or not isinstance(password, str):
            raise StoreError("email and password must be text")
        email = email.strip().lower()
        if not _EMAIL_RE.match(email):
            raise StoreError("invalid email")
        if not password or len(password) < 6:
            raise StoreError("password must be at least 6 characters")
        with self._lock:
            try:
                cur = self._conn.execute(
                    "INSERT INTO users (email, pass_hash, created_at, "
                    "last_seen) VALUES (?, ?, ?, ?)",
                    (email, _hash_password(password), self._now(),
                     self._now()))
            except sqlite3.IntegrityError:
                raise StoreError("email already registered")
            user_id = cur.lastrowid
            self._conn.execute(
                "INSERT INTO settings (user_id) VALUES (?)", (user_id,))
            self._conn.commit()
        self._insert_chat(user_id, ANCHOR_TITLE, "assistant")
        return user_id

    def get_user_by_email(self, email):
        row = self._conn.execute(
            "SELECT id, email, pass_hash, created_at FROM users "
            "WHERE email = ?", ((email or "").strip().lower(),)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def check_password(user_row, password):
        return bool(user_row) and _verify_password(
            password or "", user_row["pass_hash"])

    def get_user(self, user_id):
        row = self._conn.execute(
            "SELECT id, email, created_at FROM users WHERE id = ?",
            (user_id,)).fetchone()
        return dict(row) if row else None

    @_rolls_back
    def new_session(self, user_id):
        """Sign ``user_id`` in: reap expired sessions, mint a token.

        Expired rows used to be deleted only when their own token came
        back, so the table only ever grew (audit H-2). Signing in is
        also being seen (audit H-1).
        """
        token = secrets.token_urlsafe(32)
        now = self._now()
        with self._lock:
            self._conn.execute(
                "DELETE FROM sessions WHERE created_at < ?",
                (now - config.SESSION_TTL_S,))
            self._conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at) "
                "VALUES (?, ?, ?)",
                (self._token_hash(token), user_id, now))
            self._conn.execute(
                "UPDATE users SET last_seen = ? WHERE id = ?",
                (now, user_id))
            self._conn.commit()
        return token

    def session_user(self, token):
        if not token:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT u.id, u.email, u.created_at, u.last_seen, "
                "s.created_at AS session_created FROM sessions s "
                "JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
                (self._token_hash(token),)).fetchone()
            if row is None:
                return None
            now = self._now()
            if now - row["session_created"] > config.SESSION_TTL_S:
                self.drop_session(token)
                return None
            if now - row["last_seen"] >= _SEEN_EVERY_S:
                self.touch_user(row["id"], now)
        return dict(row)

    @_rolls_back
    def touch_user(self, user_id, now=None):
        """Record that the account was just seen (audit H-1).

        Callers throttle: session_user only calls this once the stored
        stamp is an hour old, so a poll every few seconds is not a
        write every few seconds.
        """
        with self._lock:
            self._conn.execute(
                "UPDATE users SET last_seen = ? WHERE id = ?",
                (int(now or self._now()), user_id))
            self._conn.commit()

    def user_ids_seen_since(self, since, limit=None):
        """Ids of accounts seen at or after epoch ``since``, most
        recently seen first; at most ``limit`` of them when given."""
        sql = ("SELECT id FROM users WHERE last_seen >= ? "
               "ORDER BY last_seen DESC, id")
        args = [int(since)]
        if limit:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [r["id"] for r in self._conn.execute(sql, args).fetchall()]

    @_rolls_back
    def drop_session(self, token):
        with self._lock:
            self._conn.execute(
                "DELETE FROM sessions WHERE token_hash = ?",
                (self._token_hash(token),))
            self._conn.commit()

    @staticmethod
    def _token_hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def settings_get(self, user_id):
        row = self._conn.execute(
            "SELECT base_url, api_key, model, policy, show_reasoning, "
            "vision, "
            "proactive, quiet_hours, nightly_last, "
            "nightly_compose_last, paused, "
            "compact_chars, cross_chat_reads, agent_name, greeted_at, "
            "context_window, context_window_detected, token_ratio, "
            "subagent_base_url, subagent_api_key, subagent_model "
            "FROM settings "
            "WHERE user_id = ?",
            (user_id,)).fetchone()
        if row is None:
            raise StoreError("user not found")
        out = dict(row)
        out["paused"] = bool(out["paused"])
        out["cross_chat_reads"] = bool(out["cross_chat_reads"])
        return out

    def feed_prompt_get(self, user_id):
        """Return the account's saved Feed prompt."""
        row = self._conn.execute(
            "SELECT feed_prompt FROM settings WHERE user_id = ?",
            (user_id,)).fetchone()
        if row is None:
            raise StoreError("user not found")
        return row["feed_prompt"]

    @_rolls_back
    def feed_prompt_put(self, user_id, prompt):
        """Save or clear the account's Feed prompt."""
        _text(prompt, "Feed prompt", MAX_PROMPT)
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET feed_prompt = ? WHERE user_id = ?",
                (prompt, user_id))
            self._conn.commit()

    def paused(self, user_id):
        """True when the user has paused their agent (gh #39)."""
        row = self._conn.execute(
            "SELECT paused FROM settings WHERE user_id = ?",
            (user_id,)).fetchone()
        return bool(row and row["paused"])

    def user_ids(self):
        """Every account id, ascending (gh #39 warm-start pass)."""
        rows = self._conn.execute(
            "SELECT id FROM users ORDER BY id").fetchall()
        return [r["id"] for r in rows]

    @_rolls_back
    def settings_put(self, user_id, fields):
        """Update only keys present in ``fields``; "" clears a value.

        An api_key that looks like the GET display mask (leading ****,
        what the Settings UI round-trips back) keeps the stored key
        instead of being written (gh #3). Absent keys keep their value
        (gh #6: presence, not emptiness, means "change").
        """
        cur = self.settings_get(user_id)
        fields = dict(fields)
        # gh #75: both API keys reach the form already masked; the
        # **** round-trip means "keep the stored secret", never
        # "store this".
        for masked in ("api_key", "subagent_api_key"):
            if str(fields.get(masked, "")).startswith("****"):
                fields.pop(masked)
        # gh #58: the calibration map and the discovery cache have
        # dedicated writers; the generic settings form can never
        # round-trip them (same posture as nightly_last).
        fields.pop("token_ratio", None)
        fields.pop("context_window_detected", None)
        vals = dict(cur)
        if "paused" in fields and not isinstance(fields["paused"], bool):
            raise StoreError("paused must be true or false")
        if ("cross_chat_reads" in fields
                and not isinstance(fields["cross_chat_reads"], bool)):
            raise StoreError("cross_chat_reads must be true or false")
        for k, v in fields.items():
            if k in ("paused", "cross_chat_reads"):
                vals[k] = bool(v)
            elif k in vals:
                if k in _TEXT_SETTINGS:
                    _text(v, k, MAX_SETTING)
                vals[k] = v
        if vals["policy"] not in ("standard", "cautious"):
            raise StoreError("policy must be standard or cautious")
        if vals["show_reasoning"] not in ("off", "collapsed", "expanded"):
            raise StoreError(
                "show_reasoning must be off, collapsed or expanded")
        if vals["vision"] not in ("off", "auto", "on"):
            raise StoreError("vision must be off, auto or on")
        if "proactive" in vals and vals["proactive"] is not None:
            if vals["proactive"] not in ("off", "only-important", "all"):
                raise StoreError(
                    "proactive must be off, only-important or all")
        # quiet_hours shape validation
        if "quiet_hours" in vals and vals["quiet_hours"] is not None:
            qh = vals["quiet_hours"]
            if isinstance(qh, str):
                try:
                    qh = json.loads(qh)
                except Exception:
                    raise StoreError("quiet_hours must be an object")
            if not isinstance(qh, dict):
                raise StoreError("quiet_hours must be an object")
            if "on" not in qh or not isinstance(qh["on"], bool):
                raise StoreError("quiet_hours.on must be bool")
            for key in ("start", "end"):
                v = qh.get(key)
                if not isinstance(v, str) or not _valid_hhmm(v):
                    raise StoreError(
                        "quiet_hours.start/end must be HH:MM")
            vals["quiet_hours"] = json.dumps(qh)
        if "proactive" in vals and vals["proactive"] is not None:
            vals["proactive"] = str(vals["proactive"])
        vals.setdefault("proactive", "only-important")
        if vals.get("quiet_hours") is None:
            vals["quiet_hours"] = '{"on":false,"start":"01:00","end":"05:00"}'
        if "compact_chars" in vals:
            cc = vals["compact_chars"]
            # gh #49: 0 means "no local budget" (host default or off);
            # anything else is a positive char count, never a bool.
            if isinstance(cc, bool) or not isinstance(cc, int) or cc < 0:
                raise StoreError("compact_chars must be an "
                                 "integer >= 0")
        vals.setdefault("compact_chars", 0)
        if "context_window" in vals:
            cw = vals["context_window"]
            # gh #58: 0 / "" means auto (resolve per chain); any
            # other value is an explicit window in tokens.
            if cw == "" or cw is None:
                cw = 0
            elif isinstance(cw, str) and cw.strip().isdigit():
                cw = int(cw.strip())
            if isinstance(cw, bool) or not isinstance(cw, int) or cw < 0:
                raise StoreError("context_window must be an "
                                 "integer >= 0")
            vals["context_window"] = cw
        vals.setdefault("context_window", 0)
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET base_url = ?, api_key = ?, model = ?, "
                "policy = ?, show_reasoning = ?, vision = ?, proactive = ?, "
                "quiet_hours = ?, nightly_last = ?, paused = ?, "
                "compact_chars = ?, cross_chat_reads = ?, "
                "context_window = ?, subagent_base_url = ?, "
                "subagent_api_key = ?, subagent_model = ? "
                "WHERE user_id = ?",
                (vals["base_url"], vals["api_key"], vals["model"],
                 vals["policy"], vals["show_reasoning"], vals["vision"],
                 vals["proactive"], vals["quiet_hours"],
                 vals.get("nightly_last", 0),
                 1 if vals.get("paused") else 0,
                 int(vals["compact_chars"]),
                 1 if vals.get("cross_chat_reads") else 0,
                 int(vals["context_window"]),
                 vals.get("subagent_base_url", ""),
                 vals.get("subagent_api_key", ""),
                 vals.get("subagent_model", ""),
                 user_id))
            self._conn.commit()

    @_rolls_back
    def settings_set_nightly_last(self, user_id, value):
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET nightly_last = ? WHERE user_id = ?",
                (float(value), user_id))
            self._conn.commit()

    @_rolls_back
    def settings_set_nightly_compose_last(self, user_id, value):
        """gh #67: the compose half of the nightly pass keeps its own
        cadence: a quiet-hours night composes, queues, and retries
        delivery without re-running composition."""
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET nightly_compose_last = ? "
                "WHERE user_id = ?", (float(value), user_id))
            self._conn.commit()


    # -- gh #58: calibration + discovery write-through --------------------------

    _RATIO_MIN, _RATIO_MAX = 1.5, 8.0

    def settings_token_ratio(self, user_id):
        """The account's measured chars-per-token map, {model: float}.

        Parse-equals-{} on junk: a corrupt map degrades to "no
        samples yet", which the loop reads as the pessimistic
        default, never as an error."""
        row = self._conn.execute(
            "SELECT token_ratio FROM settings WHERE user_id = ?",
            (user_id,)).fetchone()
        if row is None:
            raise StoreError("user not found")
        try:
            data = json.loads(row["token_ratio"] or "{}")
        except (ValueError, TypeError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): float(v) for k, v in data.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)}

    @_rolls_back
    def settings_record_ratio(self, user_id, model, sample):
        """Fold one measured chars/token sample into the model's EMA.

        gh #58: the endpoint's own prompt_tokens against a request
        whose char count we computed is the only honest size signal;
        each turn contributes one sample. The EMA is the 0.8/0.2 mix
        (~5-sample smoothing) so one atypical request cannot flip the
        trigger, and the clamp stops a junk sample (a usage frame
        with the wrong scope) from poisoning it. Returns the new
        value."""
        sample = float(sample)
        sample = max(self._RATIO_MIN, min(self._RATIO_MAX, sample))
        cur = self.settings_token_ratio(user_id)
        prev = cur.get(model)
        new = sample if prev is None else prev * 0.8 + sample * 0.2
        new = max(self._RATIO_MIN, min(self._RATIO_MAX, new))
        cur[model] = new
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET token_ratio = ? WHERE user_id = ?",
                (json.dumps(cur), user_id))
            self._conn.commit()
        return new

    @_rolls_back
    def settings_set_window_detected(self, user_id, window):
        """Remember what /models discovery last said (gh #58).

        The Settings UI shows it as the auto value; 0 means "never
        discovered or undiscoverable"."""
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET context_window_detected = ? "
                "WHERE user_id = ?",
                (int(window), user_id))
            self._conn.commit()

    # -- chats + events ------------------------------------------------------------

    def chats_list(self, user_id):
        rows = self._conn.execute(
            "SELECT id, title, kind, updated_at FROM chats "
            "WHERE user_id = ? ORDER BY CASE WHEN kind = 'assistant' "
            "THEN 0 ELSE 1 END, updated_at DESC",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def _insert_chat(self, user_id, title, kind):
        now = self._now()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO chats (user_id, title, kind, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, title or "New chat", kind, now, now))
            self._conn.commit()
        return self.chat_get(user_id, cur.lastrowid)

    @_rolls_back
    def chat_create(self, user_id, title, kind="side"):
        """A new chat owned by ``user_id`` -- never an anchor.

        gh #64: the default was ``main``, a stamp meaning "this row
        predates #48" rather than "a primary chat", and the sidebar paid
        a heading for it. gh #63: the anchor is minted by
        :meth:`create_user` and :meth:`assistant_chat` through
        :meth:`_insert_chat`, so no caller can hand a second
        ``assistant`` row into existence through this door.
        """
        if kind not in CHAT_KINDS:
            raise StoreError(f"unknown chat kind {kind!r}")
        if kind == "assistant":
            raise StoreError("the assistant anchor is not created here")
        return self._insert_chat(user_id, title, kind)

    def chat_get(self, user_id, chat_id):
        row = self._conn.execute(
            "SELECT id, user_id, title, kind, created_at, updated_at "
            "FROM chats WHERE id = ? AND user_id = ?",
            (chat_id, user_id)).fetchone()
        return dict(row) if row else None

    @_rolls_back
    def chat_touch(self, user_id, chat_id):
        """gh #47: a scoped chat.read counts as activity on the chat
        it reads: bump updated_at so recency-ordered lists reflect
        it. Carries the same-user predicate (WHERE user_id): a
        foreign id updates nothing."""
        with self._lock:
            self._conn.execute(
                "UPDATE chats SET updated_at = ? "
                "WHERE id = ? AND user_id = ?",
                (self._now(), chat_id, user_id))
            self._conn.commit()

    def _guard_assistant(self, user_id, chat_id, verb):
        """The anchor is fixed (gh #48): rename and delete refuse it."""
        row = self._conn.execute(
            "SELECT kind FROM chats WHERE id = ? AND user_id = ?",
            (chat_id, user_id)).fetchone()
        if row and row["kind"] == "assistant":
            raise StoreError(f"the assistant chat cannot be {verb}")

    @_rolls_back
    def chat_delete(self, user_id, chat_id):
        self._guard_assistant(user_id, chat_id, "deleted")
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM chats WHERE id = ? AND user_id = ?",
                (chat_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("chat not found")

    @_rolls_back
    def chat_rename(self, user_id, chat_id, title):
        self._guard_assistant(user_id, chat_id, "renamed")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE chats SET title = ?, updated_at = ? WHERE id = ? "
                "AND user_id = ?", (title, self._now(), chat_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("chat not found")
        return self.chat_get(user_id, chat_id)

    @_rolls_back
    def chat_set_title_if_default(self, user_id, chat_id, title):
        with self._lock:
            self._conn.execute(
                "UPDATE chats SET title = ?, updated_at = ? WHERE id = ? "
                "AND user_id = ? AND title = 'New chat'",
                (title, self._now(), chat_id, user_id))
            self._conn.commit()

    def assistant_chat(self, user_id):
        """The anchored main chat (gh #48). One per user; created on
        demand so a read between migration steps never fails."""
        row = self._conn.execute(
            "SELECT id FROM chats WHERE user_id = ? AND kind = "
            "'assistant' ORDER BY id LIMIT 1", (user_id,)).fetchone()
        if row:
            return row["id"]
        return self._insert_chat(user_id, ANCHOR_TITLE, "assistant")["id"]

    def is_fresh(self, user_id):
        """First-login state (gh #48): no HUMAN turn anywhere and an
        empty SOUL. Engine-source turns are not human context (gh
        #42), so a cron or greeting that ran before the user's first
        visit does not consume freshness.

        SOUL is empty when it still holds only the seed template."""
        row = self._conn.execute(
            "SELECT 1 FROM events e JOIN chats c ON e.chat_id = c.id"
            " WHERE c.user_id = ? AND e.type = 'user_message'"
            " AND COALESCE(json_extract(e.payload, '$.source'), 'user')"
            " != 'engine' LIMIT 1", (user_id,)).fetchone()
        if row:
            return False
        return self.memory_read(user_id, "SOUL").strip() == "# SOUL"

    @_rolls_back
    def claim_greeting(self, user_id):
        """Atomically take the one-shot greeting claim (gh #48)."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE settings SET greeted_at = ? WHERE user_id = ?"
                " AND greeted_at = 0", (self._now(), user_id))
            self._conn.commit()
            return cur.rowcount == 1

    @_rolls_back
    def set_agent_name(self, user_id, name):
        with self._lock:
            cur = self._conn.execute(
                "UPDATE settings SET agent_name = ? WHERE user_id = ?",
                (name, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("user not found")

    @_rolls_back
    def events_append(self, chat_id, type, payload):
        with self._lock:
            seq = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM events "
                "WHERE chat_id = ?", (chat_id,)).fetchone()[0]
            now = self._now()
            cur = self._conn.execute(
                "INSERT INTO events (chat_id, seq, type, payload, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (chat_id, seq, type, json.dumps(payload), now))
            self._conn.execute(
                "UPDATE chats SET updated_at = ? WHERE id = ?",
                (now, chat_id))
            self._conn.commit()
        return {"id": cur.lastrowid, "chat_id": chat_id, "seq": seq,
                "type": type, "payload": payload, "created_at": now}

    def events_last_seq(self, chat_id):
        """Highest stored seq in this chat (0 when empty). Taken before
        a turn is submitted, it is the tip that scopes digest harvests
        to the events the turn itself stores (gh #53)."""
        row = self._conn.execute(
            "SELECT MAX(seq) FROM events WHERE chat_id = ?",
            (chat_id,)).fetchone()
        return int(row[0] or 0)

    def events_after(self, chat_id, after_seq=0, limit=None):
        sql = ("SELECT id, chat_id, seq, type, payload, created_at "
               "FROM events WHERE chat_id = ? AND seq > ? "
               "ORDER BY seq ASC")
        args = [chat_id, after_seq]
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        rows = self._conn.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

    def events_recall(self, user_id, like=None, chat_id=None,
                      types=None, after_id=0, limit=200):
        """gh #71: owner-scoped search over stored event payloads.
        The owner predicate joins through chats.user_id inside the
        WHERE clause -- filtering a cross-user scan afterwards
        would make result counts an existence oracle for other
        users' chats. LIKE over the JSON payload scans; at this
        table's size that is the honest first step (FTS5 is the
        documented follow-up on the issue). `like` arrives with
        the caller's LIKE metacharacters already escaped."""
        sql = ("SELECT e.id, e.chat_id, e.seq, e.type, e.payload "
               "FROM events e JOIN chats c ON c.id = e.chat_id "
               "WHERE c.user_id = ? AND e.id > ?")
        args = [user_id, int(after_id)]
        if chat_id is not None:
            sql += " AND e.chat_id = ?"
            args.append(int(chat_id))
        if types:
            sql += (" AND e.type IN ("
                    + ",".join("?" * len(types)) + ")")
            args.extend(types)
        if like:
            sql += " AND e.payload LIKE ? ESCAPE '\\'"
            args.append(f"%{like}%")
        sql += " ORDER BY e.id ASC LIMIT ?"
        args.append(int(limit))
        rows = self._conn.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

    def event_at(self, chat_id, seq):
        """One event by (chat_id, seq) -- the chat:seq handle the
        recall scout hands the drill (gh #71). Payload decoded
        like events_after; None when the address is not there."""
        r = self._conn.execute(
            "SELECT id, chat_id, seq, type, payload, created_at "
            "FROM events WHERE chat_id = ? AND seq = ?",
            (chat_id, int(seq))).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        return d

    def recent_user_messages(self, user_id, limit=30):
        """Return bounded, account-scoped excerpts of human chat messages."""
        rows = self._conn.execute(
            "SELECT e.chat_id, e.seq, e.created_at, e.payload "
            "FROM events e JOIN chats c ON c.id = e.chat_id "
            "WHERE c.user_id = ? AND e.type = 'user_message' "
            "AND COALESCE(json_extract(e.payload, '$.source'), 'user') = 'user' "
            "ORDER BY e.id DESC LIMIT ?", (user_id, limit)).fetchall()
        return [
            {"chat_id": row["chat_id"], "seq": row["seq"],
             "created_at": row["created_at"],
             "text": (json.loads(row["payload"]).get("text") or "")[:1000]}
            for row in rows
        ]

    #: Evidence kept per interest (newest first); an older message adds
    #: nothing the newer ones do not already show.
    INTEREST_EVIDENCE_MAX = 8
    INTEREST_TTL_S = 30 * 86400

    @staticmethod
    def _merge_evidence(old, new):
        """Union two evidence lists by (chat, seq), newest first, capped."""
        seen, out = set(), []
        for item in sorted(list(new) + list(old),
                           key=lambda e: (e["created_at"], e["seq"]),
                           reverse=True):
            key = (item["chat_id"], item["seq"])
            if key not in seen:
                seen.add(key)
                out.append(item)
        return out[:Store.INTEREST_EVIDENCE_MAX]

    @staticmethod
    def _evidence_days(evidence):
        return len({int(e["created_at"]) // 86400 for e in evidence})

    @_rolls_back
    def interest_record(self, user_id, topic, kind, state, evidence, now, source=""):
        """Record a grounded interest, merging with what the row already holds.

        A row seen again keeps its history: evidence is unioned (newest
        first, capped), expiry follows the newest message, a "tentative"
        re-derivation never demotes an active row, and a dormant topic
        whose evidence spans two distinct days is promoted -- repetition
        over time is what separates an interest from a passing mention.
        A watch with no page to read stays dormant (nothing to watch).
        An explicit retirement is preserved.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT id, state, evidence, source FROM interests "
                "WHERE user_id = ? AND topic = ? AND kind = ?",
                (user_id, topic, kind)).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO interests (user_id, topic, kind, state, "
                    "evidence, created_at, expires_at, source) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (user_id, topic, kind, state,
                     json.dumps(self._merge_evidence([], evidence)), now,
                     max(e["created_at"] for e in evidence) + self.INTEREST_TTL_S,
                     source))
            elif row["state"] != "retired":
                merged = self._merge_evidence(json.loads(row["evidence"]), evidence)
                new_source = source or row["source"]
                promotable = kind != "watch" and self._evidence_days(merged) >= 2
                new_state = ("active" if "active" in (row["state"], state)
                             or promotable else "dormant")
                if kind == "watch" and not new_source:
                    new_state = "dormant"
                self._conn.execute(
                    "UPDATE interests SET state = ?, evidence = ?, source = ?, "
                    "expires_at = ? WHERE id = ?",
                    (new_state, json.dumps(merged), new_source,
                     max(e["created_at"] for e in merged) + self.INTEREST_TTL_S,
                     row["id"]))
            self._conn.commit()

    @_rolls_back
    def interest_merge(self, user_id, keep_id, drop_id):
        """Fold one interest into another and delete it (a paraphrase pair).

        The kept row (the older one) holds both evidence lists and the
        stronger state; the dropped row goes away outright -- it was a
        duplicate, not something the person removed, so it must not
        linger as a "removed" topic.
        """
        with self._lock:
            rows = {r["id"]: r for r in self._conn.execute(
                "SELECT id, state, evidence FROM interests WHERE user_id = ? "
                "AND id IN (?, ?) AND state != 'retired'",
                (user_id, keep_id, drop_id)).fetchall()}
            if len(rows) != 2:
                return False
            merged = self._merge_evidence(json.loads(rows[keep_id]["evidence"]),
                                          json.loads(rows[drop_id]["evidence"]))
            state = ("active" if "active" in (rows[keep_id]["state"],
                                              rows[drop_id]["state"])
                     else "dormant")
            self._conn.execute(
                "UPDATE interests SET state = ?, evidence = ?, expires_at = ? "
                "WHERE id = ?",
                (state, json.dumps(merged),
                 max((e["created_at"] for e in merged), default=0)
                 + self.INTEREST_TTL_S, keep_id))
            self._conn.execute("DELETE FROM interests WHERE id = ?", (drop_id,))
            self._conn.commit()
            return True

    def interest_retired_topics(self, user_id, limit=20):
        """Topics the person removed, newest first (they must not return)."""
        rows = self._conn.execute(
            "SELECT topic FROM interests WHERE user_id = ? "
            "AND state = 'retired' ORDER BY id DESC LIMIT ?",
            (user_id, limit)).fetchall()
        return [r["topic"] for r in rows]

    def evidence_excerpts(self, user_id, refs):
        """Message text and chat title for (chat_id, seq) evidence refs.

        Account-scoped through the chat's owner. A ref whose chat or
        message is gone is simply absent from the result.
        """
        out = {}
        for chat_id, seq in refs:
            row = self._conn.execute(
                "SELECT e.payload, c.title FROM events e JOIN chats c "
                "ON c.id = e.chat_id WHERE c.user_id = ? AND e.chat_id = ? "
                "AND e.seq = ? AND e.type = 'user_message'",
                (user_id, chat_id, seq)).fetchone()
            if row:
                text = (json.loads(row["payload"]).get("text") or "").strip()
                out[(chat_id, seq)] = {"excerpt": " ".join(text.split())[:140],
                                       "chat_title": row["title"]}
        return out

    @_rolls_back
    def interest_watch(self, user_id, topic, url, now, ttl_s):
        """Watch one page the user named directly (gh #69 graduation).

        The nightly browser pass reads this row exactly like a
        distilled watch; the difference is provenance — the URL is
        the whole evidence, so the row starts active with empty
        evidence and lives ``ttl_s`` instead of expiring on message
        freshness. A retired topic stays retired: this refuses
        rather than silently overriding that intent.
        """
        with self._lock:
            self._conn.execute(
                "INSERT INTO interests (user_id, topic, kind, state, "
                "evidence, created_at, expires_at, source) "
                "VALUES (?, ?, 'watch', 'active', '[]', ?, ?, ?) "
                "ON CONFLICT (user_id, topic, kind) DO UPDATE SET "
                "state = 'active', source = excluded.source, "
                "expires_at = excluded.expires_at "
                "WHERE interests.state != 'retired'",
                (user_id, topic[:120], now, now + ttl_s, url))
            row = self._conn.execute(
                "SELECT id, state FROM interests WHERE user_id = ? "
                "AND topic = ? AND kind = 'watch'",
                (user_id, topic[:120])).fetchone()
            self._conn.commit()
            if row is None or row["state"] != "active":
                raise StoreError("that topic is retired; un-retire it "
                                 "before watching it again")
            return row["id"]

    def interest_list(self, user_id, now):
        """List the account's current interests and their chat evidence."""
        rows = self._conn.execute(
            "SELECT id, topic, kind, state, evidence, created_at, expires_at, source "
            "FROM interests WHERE user_id = ? AND state != 'retired' "
            "AND expires_at > ?", (user_id, now)).fetchall()
        out = [dict(row, evidence=json.loads(row["evidence"])) for row in rows]
        # newest activity first: what the person talked about last leads
        out.sort(key=lambda r: (max((e["created_at"] for e in r["evidence"]),
                                    default=r["created_at"]), r["id"]),
                 reverse=True)
        return out

    @_rolls_back
    def interest_retire(self, user_id, interest_id):
        """Retire an interest owned by this account."""
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE interests SET state = 'retired', evidence = '[]' "
                "WHERE user_id = ? AND id = ? "
                "AND state != 'retired'", (user_id, interest_id))
            if cursor.rowcount:
                self._conn.execute(
                    "DELETE FROM interest_pages WHERE interest_id = ?", (interest_id,))
            self._conn.commit()
            return cursor.rowcount == 1

    def interest_page(self, user_id, interest_id, url):
        """Load an account-owned watch baseline for the same URL."""
        row = self._conn.execute(
            "SELECT p.body FROM interest_pages p JOIN interests i ON i.id = p.interest_id "
            "WHERE i.user_id = ? AND i.id = ? AND p.url = ?",
            (user_id, interest_id, url)).fetchone()
        return row["body"] if row else ""

    @_rolls_back
    def interest_page_save(self, user_id, interest_id, url, body, now):
        """Replace the baseline while the account still watches this URL."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO interest_pages (interest_id, url, body) "
                "SELECT id, source, ? FROM interests WHERE user_id = ? AND id = ? "
                "AND state = 'active' AND source = ? AND expires_at > ? "
                "ON CONFLICT (interest_id) DO UPDATE SET "
                "url = excluded.url, body = excluded.body",
                (body, user_id, interest_id, url, now))
            self._conn.commit()

    def follow_up_sent(self, chat_id, interest_id, update_key=None):
        """Check the durable transcript for an already delivered check-in."""
        return self._conn.execute(
            "SELECT 1 FROM events WHERE chat_id = ? AND type = 'assistant_message' "
            "AND json_extract(payload, '$.follow_up_interest_id') = ? "
            "AND json_extract(payload, '$.follow_up_update_key') IS ? LIMIT 1",
            (chat_id, interest_id, update_key)).fetchone() is not None

    # -- goals / ideas ---------------------------------------------------------------

    @_rolls_back
    def goal_add(self, user_id, title, subtitle="", section="goal"):
        _text(title, "goal title", MAX_TITLE, required=True)
        _text(subtitle or "", "goal subtitle", MAX_TEXT)
        if section not in ("goal", "tracking"):
            section = "goal"
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO goals (user_id, title, subtitle, section, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, title, subtitle or "", section, self._now()))
            self._conn.commit()
            return cur.lastrowid

    def goal_list(self, user_id):
        rows = self._conn.execute(
            "SELECT id, title, subtitle, section, done, created_at "
            "FROM goals WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def goal_update(self, user_id, goal_id, done=None, subtitle=None,
                    title=None):
        sets, vals = [], []
        if done is not None:
            sets.append("done = ?")
            vals.append(1 if done else 0)
        if subtitle is not None:
            sets.append("subtitle = ?")
            vals.append(_text(subtitle, "goal subtitle", MAX_TEXT))
        if title is not None:
            sets.append("title = ?")
            vals.append(_text(title, "goal title", MAX_TITLE,
                              required=True))
        if not sets:
            return
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE goals SET {', '.join(sets)} "
                "WHERE id = ? AND user_id = ?", (*vals, goal_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("goal not found")

    @_rolls_back
    def goal_delete(self, user_id, goal_id):
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM goals WHERE id = ? AND user_id = ?",
                (goal_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("goal not found")

    @_rolls_back
    def idea_add(self, user_id, title, body="", source="user"):
        _text(title, "idea title", MAX_TITLE, required=True)
        _text(body or "", "idea body", MAX_TEXT)
        if source not in ("user", "agent"):
            source = "user"
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO ideas (user_id, title, body, source, state, "
                "created_at) VALUES (?, ?, ?, ?, 'open', ?)",
                (user_id, title, body or "", source, self._now()))
            self._conn.commit()
            return cur.lastrowid

    def idea_list(self, user_id):
        """The working list: every idea except the dismissed ones.

        gh #69: "Never" removes an idea from view without deleting
        the intent; the suppression consumers read it via
        idea_dismissals(), and a hard idea_delete() erases it.
        """
        rows = self._conn.execute(
            "SELECT id, title, body, source, state, created_at, "
            "link_kind, link_id "
            "FROM ideas WHERE user_id = ? AND state != 'dismissed' "
            "ORDER BY created_at DESC",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def idea_delete(self, user_id, idea_id):
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM ideas WHERE id = ? AND user_id = ?",
                (idea_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("idea not found")

    @_rolls_back
    def idea_update(self, user_id, idea_id, title=None, body=None):
        sets, vals = [], []
        if title is not None:
            sets.append("title = ?")
            vals.append(_text(title, "idea title", MAX_TITLE,
                              required=True))
        if body is not None:
            sets.append("body = ?")
            vals.append(_text(body, "idea body", MAX_TEXT))
        if not sets:
            return
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE ideas SET {', '.join(sets)} "
                "WHERE id = ? AND user_id = ?", (*vals, idea_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("idea not found")

    @_rolls_back
    def set_state(self, user_id, idea_id, state):
        """Move an idea between the states it can hold.

        gh #69: 'dismissed' is the "Never" intent — the row leaves
        idea_list and becomes a suppression input (idea_dismissals),
        it is not deleted.
        """
        if state not in ("open", "accepted", "snoozed", "dismissed"):
            raise StoreError("state must be open, accepted, snoozed "
                             "or dismissed")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE ideas SET state = ? WHERE id = ? AND user_id = ?",
                (state, idea_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("idea not found")

    # alias expected by some callers
    idea_set_state = set_state

    def idea_dismissals(self, user_id):
        """Ideas the user marked "Never" (gh #69).

        The suppression input for feed_posts.generate() and
        interests.distill(): the row left the working list but keeps
        its topic, so proactive writes can refuse it. A hard
        idea_delete() erases it for good.
        """
        rows = self._conn.execute(
            "SELECT id, title, body, source, created_at FROM ideas "
            "WHERE user_id = ? AND state = 'dismissed' "
            "ORDER BY created_at DESC",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def idea_promote(self, user_id, idea_id, kind, obj_id):
        """Accept an idea and link it to the object it became (gh #69).

        A graduated idea stops being a suggestion: it is accepted,
        and kind/obj_id say where its commitment now lives (cron,
        goal, watch). Chat-only graduation links nothing — the
        accepted state alone records that the user took it.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE ideas SET state = 'accepted', link_kind = ?, "
                "link_id = ? WHERE id = ? AND user_id = ?",
                (kind, obj_id, idea_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("idea not found")

    # -- feed items -----------------------------------------------------------

    @_rolls_back
    def feed_add(self, user_id, kind, title, body, chat_id=None,
                 important=False, ref_id=None, actionable=False,
                 deliver_at=None, seen=False):
        """Add a feed event or authored post to an account.

        gh #61: ``actionable`` is its own flag. It used to be written as
        ``ref_id=1``, which is the approval-id namespace on needs_you
        rows; one column must not carry two unrelated meanings.
        gh #67: ``deliver_at`` composes a row now and reveals it when
        the stamp passes -- a card written inside the quiet window is
        deferred, never dropped. ``seen`` files the row already read:
        the onboarding set is a welcome, not news, so it must not
        raise the tab badge.
        """
        if kind not in ("work_done", "found", "alert", "digest",
                        "needs_you", "post"):
            raise StoreError("invalid feed kind")
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO feed_items (user_id, chat_id, title, body, "
                "kind, important, created_at, seen_at, ref_id, actionable, "
                "deliver_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, chat_id, title, body or "", kind,
                 1 if important else 0, now, now if seen else None, ref_id,
                 1 if actionable else 0,
                 float(deliver_at) if deliver_at is not None else None))
            self._conn.commit()
            row = self._conn.execute(
                f"SELECT {_FEED_COLS} FROM feed_items WHERE id = ?",
                (cur.lastrowid,)).fetchone()
            return dict(row) if row else {"id": cur.lastrowid}

    def feed_list(self, user_id, after_id=0, limit=None, before_id=None,
                  now=None):
        """One account's live feed rows, oldest first.

        gh #61: a dismissed row is dead and never returned; ``limit``
        keeps only the newest N (the result is still oldest-first, so the
        caller's reverse is still newest-first); ``before_id`` pages
        older than a row the caller already holds.
        gh #67: a row whose ``deliver_at`` has not passed is not live
        yet -- the window end releases it. ``now`` lets a caller stand
        at a given minute and ask what is visible.
        """
        if now is None:
            now = time.time()
        sql = (f"SELECT {_FEED_COLS} FROM feed_items WHERE user_id = ? "
               "AND id > ? AND dismissed_at IS NULL "
               "AND (deliver_at IS NULL OR deliver_at <= ?)")
        vals = [user_id, after_id, float(now)]
        if before_id is not None:
            sql += " AND id < ?"
            vals.append(int(before_id))
        sql += " ORDER BY id DESC"
        if limit:
            sql += " LIMIT ?"
            vals.append(int(limit))
        rows = self._conn.execute(sql, vals).fetchall()
        return [dict(r) for r in reversed(rows)]

    def feed_unseen(self, user_id):
        """Rows this account has never opened (gh #61).

        ``GET /feed`` used to read the entire table a second time per
        poll and count in Python; this is the same number off the index,
        and it does not grow with the table.
        """
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM feed_items WHERE user_id = ? "
            "AND seen_at IS NULL AND dismissed_at IS NULL",
            (user_id,)).fetchone()
        return int(row["n"])

    @_rolls_back
    def feed_set_dismissed(self, user_id, item_id, dismissed):
        """Kill or revive one feed row (gh #61).

        Soft on purpose: the toast's Undo can revive the exact row
        without a trash-recovery flow, and every read path (list and
        unseen count) drops it the moment it is dismissed. Reviving a
        row also withdraws a report filed against it: Undo must leave
        no trace in what the writer avoids.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE feed_items SET dismissed_at = ? "
                "WHERE id = ? AND user_id = ?",
                (time.time() if dismissed else None, item_id, user_id))
            if not dismissed and cur.rowcount > 0:
                self._conn.execute(
                    "DELETE FROM feed_reactions WHERE user_id = ? "
                    "AND item_id = ? AND kind = 'report'",
                    (user_id, item_id))
            self._conn.commit()
            return cur.rowcount > 0

    @_rolls_back
    def feed_report(self, user_id, item_id):
        """Report one live card: kill it and remember it was refused.

        The card's ``⋯`` menu offers Report post next to Delete. On a
        single-owner install there is no moderator to send it to, so a
        report means "this was wrong for me": the row is dismissed
        (softly, so Undo works) and a 'report' reaction records the
        title for the writer to avoid (suppression.never_list). Returns
        False for a row that is not this account's live row.
        """
        with self._lock:
            # Check first: a no-op UPDATE still opens a transaction on
            # this thread's connection, and an open write transaction
            # blocks every other connection until it is closed.
            live = self._conn.execute(
                "SELECT 1 FROM feed_items WHERE id = ? AND user_id = ? "
                "AND dismissed_at IS NULL", (item_id, user_id)).fetchone()
            if live is None:
                return False
            now = time.time()
            self._conn.execute(
                "UPDATE feed_items SET dismissed_at = ? WHERE id = ? "
                "AND user_id = ?", (now, item_id, user_id))
            self._conn.execute(
                "INSERT OR IGNORE INTO feed_reactions (user_id, item_id, "
                "kind, created_at) VALUES (?, ?, 'report', ?)",
                (user_id, item_id, now))
            self._conn.commit()
            return True

    def feed_reported_titles(self, user_id, limit=20):
        """Titles of the cards this account reported, newest first.

        Dismissed by construction, so unlike the liked titles these are
        read without the live-row filter.
        """
        rows = self._conn.execute(
            "SELECT f.title FROM feed_reactions r JOIN feed_items f "
            "ON f.id = r.item_id WHERE r.user_id = ? AND r.kind = 'report' "
            "ORDER BY r.created_at DESC, r.id DESC LIMIT ?",
            (user_id, limit)).fetchall()
        return [r["title"] for r in rows]

    def feed_has_post(self, user_id):
        """True when the account has ever been given a ``post`` card,
        dismissed or not.

        What decides whether the onboarding set is owed: an account that
        deleted every card has had its welcome and must not be given it
        back, while one whose feed holds only event rows (approvals,
        digests) has not had one yet.
        """
        return self._conn.execute(
            "SELECT 1 FROM feed_items WHERE user_id = ? AND kind = 'post' "
            "LIMIT 1", (user_id,)).fetchone() is not None

    @_rolls_back
    def feed_react(self, user_id, item_id, kind="like"):
        """Toggle a heart on one live feed row (gh #61 G2).

        Returns whether the row is liked after the toggle, or None
        when the row is not this account's live row: a reaction
        attaches to what the reader can still see. The heart is the
        grading signal feed_posts.generate() reads next; nothing
        else consumes it (YAGNI until a second reader exists).
        """
        with self._lock:
            live = self._conn.execute(
                "SELECT 1 FROM feed_items WHERE id = ? AND user_id = ? "
                "AND dismissed_at IS NULL", (item_id, user_id)).fetchone()
            if live is None:
                return None
            cur = self._conn.execute(
                "DELETE FROM feed_reactions WHERE user_id = ? "
                "AND item_id = ? AND kind = ?", (user_id, item_id, kind))
            if cur.rowcount == 0:
                self._conn.execute(
                    "INSERT INTO feed_reactions (user_id, item_id, kind, "
                    "created_at) VALUES (?, ?, ?, ?)",
                    (user_id, item_id, kind, time.time()))
            self._conn.commit()
            return cur.rowcount == 0

    def feed_liked_titles(self, user_id):
        """Titles of live rows the reader hearted, newest heart first.

        The grading signal for feed_posts.generate(): a heart says
        which subjects to lean into. A dismissed row stops grading —
        the reader killed the card; the reaction survives so a
        restore revives the grade together with the row.
        """
        rows = self._conn.execute(
            "SELECT f.title FROM feed_reactions r JOIN feed_items f "
            "ON f.id = r.item_id WHERE r.user_id = ? AND r.kind = 'like' "
            "AND f.dismissed_at IS NULL "
            "ORDER BY r.created_at DESC, r.id DESC LIMIT 10",
            (user_id,)).fetchall()
        return [r["title"] for r in rows]

    def feed_liked_ids(self, user_id):
        """Ids of this account's hearted rows (gh #61 G2 UI state).

        One query for a whole Feed page, so the route marks each row
        without touching reactions per card.
        """
        rows = self._conn.execute(
            "SELECT item_id FROM feed_reactions WHERE user_id = ? "
            "AND kind = 'like'", (user_id,)).fetchall()
        return [r["item_id"] for r in rows]

    @_rolls_back
    def feed_mark_seen_ref(self, user_id, ref_id, kind="needs_you"):
        """Mark the feed row naming one approval as seen (gh #61).

        A needs_you row whose approval was decided on the Approvals tab
        or in the chat stayed unread forever and kept the badge lit;
        resolving the approval IS the resolution of that row.
        """
        if ref_id is None:
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE feed_items SET seen_at = ? WHERE user_id = ? "
                "AND kind = ? AND ref_id = ? AND seen_at IS NULL",
                (time.time(), user_id, kind, int(ref_id)))
            self._conn.commit()
            return cur.rowcount > 0

    @_rolls_back
    def feed_mark_seen(self, user_id, item_id):
        with self._lock:
            cur = self._conn.execute(
                "UPDATE feed_items SET seen_at = ? WHERE id = ? "
                "AND user_id = ? AND seen_at IS NULL",
                (time.time(), item_id, user_id))
            self._conn.commit()
            return cur.rowcount > 0

    @_rolls_back
    def cron_update(self, user_id, cron_id, prompt=None, cron=None,
                    active=None):
        sets, vals = [], []
        new_next = None
        if prompt is not None:
            sets.append("prompt = ?"); vals.append(prompt)
        if cron is not None:
            sets.append("cron = ?"); vals.append(str(cron))
            new_next = self._next_run(cron)
        if active is not None:
            sets.append("active = ?"); vals.append(1 if active else 0)
            if active and new_next is None:
                # re-enable must not replay the missed backlog: an inactive
                # cron's next_run was never advanced (#39 skip-advance rule)
                row = self._conn.execute(
                    "SELECT cron FROM crons WHERE id = ? AND user_id = ?",
                    (cron_id, user_id)).fetchone()
                if row is None:
                    raise StoreError("cron not found")
                new_next = self._next_run(row["cron"])
        if new_next is not None:
            sets.append("next_run = ?"); vals.append(new_next)
        if not sets:
            return
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE crons SET {', '.join(sets)} "
                "WHERE id = ? AND user_id = ?", (*vals, cron_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("cron not found")

    def users_list(self):
        rows = self._conn.execute("SELECT id FROM users").fetchall()
        return [r["id"] for r in rows]

    # -- crons ------------------------------------------------------------------------

    @_rolls_back
    def cron_add(self, user_id, prompt, cron, expires=None, active=True):
        _text(prompt, "cron prompt", MAX_TEXT, required=True)
        cron = str(cron)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO crons (user_id, prompt, cron, next_run, "
                "expires, created_at, active) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, prompt, cron, self._next_run(cron), expires,
                 self._now(), 1 if active else 0))
            self._conn.commit()
            return cur.lastrowid

    @staticmethod
    def _next_run(cron, after=None):
        """v1 cron formats: integer seconds, or 'HH:MM' daily."""
        now = time.time() if after is None else after
        cron = str(cron).strip()
        if cron.isdigit():
            return now + int(cron)
        if re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", cron):
            h, m = (int(x) for x in cron.split(":"))
            lt = time.localtime(now)
            candidate = time.mktime(
                (lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))
            if candidate <= now:
                candidate += 86400
            return candidate
        raise StoreError("cron must be seconds or HH:MM")

    def cron_list(self, user_id):
        rows = self._conn.execute(
            "SELECT id, prompt, cron, next_run, expires, created_at, "
            "active FROM crons WHERE user_id = ? ORDER BY next_run",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def cron_delete(self, user_id, cron_id):
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM crons WHERE id = ? AND user_id = ?",
                (cron_id, user_id))
            # gh #69: run history belongs to the cron; deleting the
            # task erases the log of its runs too.
            self._conn.execute(
                "DELETE FROM cron_runs WHERE cron_id = ? AND user_id = ?",
                (cron_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("cron not found")

    def crons_due(self, now=None):
        now = now or time.time()
        rows = self._conn.execute(
            "SELECT id, user_id, prompt, cron, next_run, expires "
            "FROM crons WHERE next_run <= ? AND active = 1 AND "
            "(expires IS NULL OR expires > ?)",
            (now, now)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def cron_mark_run(self, cron_id, cron_spec=None):
        spec = cron_spec or self._conn.execute(
            "SELECT cron FROM crons WHERE id = ?",
            (cron_id,)).fetchone()["cron"]
        with self._lock:
            self._conn.execute(
                "UPDATE crons SET next_run = ? WHERE id = ?",
                (self._next_run(spec), cron_id))
            self._conn.commit()

    @_rolls_back
    def cron_run_start(self, cron_id, user_id, triggered_by="scheduler"):
        """Open a run-history row for a fired cron (gh #69)."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO cron_runs (cron_id, user_id, triggered_by, "
                "started_at, status) VALUES (?, ?, ?, ?, 'running')",
                (cron_id, user_id, triggered_by, self._now()))
            self._conn.commit()
            return cur.lastrowid

    @_rolls_back
    def cron_run_finish(self, run_id, status):
        """Close a run row with what actually happened.

        A missing row (the cron was deleted while its last turn was
        still streaming) is a silent False: the watcher thread must
        not die over a row nobody will ever read.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE cron_runs SET status = ?, finished_at = ? "
                "WHERE id = ?", (status, self._now(), run_id))
            self._conn.commit()
            return cur.rowcount > 0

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
                f"UPDATE projects SET {sets} WHERE id = ?",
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

    def cron_runs(self, user_id, cron_id, limit=20):
        """Run history for one cron, newest first (gh #69)."""
        rows = self._conn.execute(
            "SELECT id, cron_id, triggered_by, started_at, finished_at, "
            "status FROM cron_runs WHERE user_id = ? AND cron_id = ? "
            "ORDER BY started_at DESC, id DESC LIMIT ?",
            (user_id, cron_id, limit)).fetchall()
        return [dict(r) for r in rows]

    # -- artifacts ----------------------------------------------------------------------

    @_rolls_back
    def artifacts_add(self, user_id, chat_id, title, kind, path):
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO artifacts (user_id, chat_id, title, kind, "
                "path, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, chat_id, title, kind, path, self._now()))
            self._conn.commit()
            return cur.lastrowid

    def artifacts_list(self, user_id):
        rows = self._conn.execute(
            "SELECT id, chat_id, title, kind, path, created_at "
            "FROM artifacts WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def artifact_get(self, artifact_id):
        row = self._conn.execute(
            "SELECT id, user_id, chat_id, title, kind, path, created_at "
            "FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        return dict(row) if row else None

    def artifact_abs_path(self, row):
        return Path(config.SANDBOX_ROOT) / str(row["user_id"]) / "config" \
            / row["path"]

    @_rolls_back
    def attachment_add(self, user_id, chat_id, name, mime, size, path,
                       direction="user"):
        """Insert one attachment row and return it as a dict.

        ``path`` is stored relative to UPLOAD_ROOT; ``direction`` records
        whether the attachment was uploaded ('user', the only value today)
        or served back into a turn later.
        """
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO attachments "
                "(user_id, chat_id, direction, name, mime, size, path, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, chat_id, direction, name, mime, size, path,
                 self._now()))
            self._conn.commit()
            return self.attachment_get(cur.lastrowid)

    def attachment_get(self, attachment_id):
        """Return the attachment row dict for ``attachment_id``, or None."""
        row = self._conn.execute(
            "SELECT id, user_id, chat_id, direction, name, mime, size, "
            "path, created_at FROM attachments WHERE id = ?",
            (attachment_id,)).fetchone()
        return dict(row) if row else None

    def attachment_abs_path(self, row):
        """Absolute path of an attachment's stored bytes: UPLOAD_ROOT / path."""
        return Path(config.UPLOAD_ROOT) / row["path"]

    # -- skills ---------------------------------------------------------------------------

    def skills_list(self, user_id):
        rows = self._conn.execute(
            "SELECT skill_id, description, path, enabled FROM skills "
            "WHERE user_id = ? AND enabled = 1 ORDER BY skill_id",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def skills_all(self, user_id):
        """gh #46: every skill incl. disabled ones (the UI list); the
        prompt catalog keeps skills_list (enabled only)."""
        rows = self._conn.execute(
            "SELECT skill_id, description, path, enabled FROM skills "
            "WHERE user_id = ? ORDER BY skill_id", (user_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["enabled"] = bool(d["enabled"])
            out.append(d)
        return out

    @_rolls_back
    def skills_set_enabled(self, user_id, skill_id, enabled):
        if not isinstance(enabled, bool):
            raise StoreError("enabled must be true or false")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE skills SET enabled = ? WHERE user_id = ? "
                "AND skill_id = ?", (1 if enabled else 0, user_id,
                                     skill_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("skill not found")

    @_rolls_back
    def skills_sync(self, user_id, rows):
        """gh #46: the skills table as a view over the skills
        directory. `enabled` is the only state the DB owns: upsert
        preserves it, vanished directories drop their rows."""
        ids = [r["skill_id"] for r in rows]
        with self._lock:
            for r in rows:
                self._conn.execute(
                    "INSERT INTO skills (user_id, skill_id, "
                    "description, path) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(user_id, skill_id) DO UPDATE SET "
                    "description = excluded.description, "
                    "path = excluded.path",
                    (user_id, r["skill_id"], r["description"],
                     r["path"]))
            if ids:
                self._conn.execute(
                    "DELETE FROM skills WHERE user_id = ? "
                    "AND skill_id NOT IN ("
                    + ",".join("?" * len(ids)) + ")",
                    (user_id, *ids))
            else:
                self._conn.execute(
                    "DELETE FROM skills WHERE user_id = ?", (user_id,))
            self._conn.commit()

    @_rolls_back
    def skills_delete(self, user_id, skill_id):
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM skills WHERE user_id = ? AND skill_id = ?",
                (user_id, skill_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("skill not found")

    # -- memory files -----------------------------------------------------------------------

    @staticmethod
    def _memory_path(user_id, name):
        if name not in MEMORY_NAMES:
            raise StoreError("unknown memory file")
        base = (Path(config.SANDBOX_ROOT) / str(user_id) / "config"
                / "workspace")
        base.mkdir(parents=True, exist_ok=True)
        return base / f"{name}.md"

    def memory_read(self, user_id, name):
        path = self._memory_path(user_id, name)
        if not path.exists():
            path.write_text(_CONSENT_TEMPLATES.get(
                name, _MEMORY_TEMPLATE.format(name=name)))
        return path.read_text()

    def memory_write(self, user_id, name, text):
        self._memory_path(user_id, name).write_text(text or "")

    def memory_mtime(self, user_id, name):
        """gh #68: last-edit stamp (epoch seconds) of a memory file;
        GET /memory answers with it so the UI can date each file."""
        return self._memory_path(user_id, name).stat().st_mtime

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

    def project_for_chat(self, chat_id):
        """The project whose transcript this chat is, or None (audit E-5)."""
        row = self._conn.execute(
            "SELECT * FROM projects WHERE chat_id = ?",
            (chat_id,)).fetchone()
        return dict(row) if row else None

    @_rolls_back
    def approvals_set(self, approval_id, decision):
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
            self._conn.commit()

    def grant_check(self, user_id, tool):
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
