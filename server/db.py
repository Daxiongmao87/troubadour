"""Persistent state for Troubadour, backed by stdlib sqlite3.

:class:`Store` is the single DB owner (contract): auth, sessions,
settings, chats, events, goals, ideas, crons, artifacts, skills,
approvals, grants, and the MEMORY/SOUL/IDENTITY memory files. Timestamps
are epoch ints. Password hashing: hashlib.scrypt, stored as
"scrypt$<salt-hex>$<dk-hex>".

The class is assembled from one mixin per domain (server/storage/):
schema, accounts, settings, chats (+ events), interests, planning
(goals, ideas), feed, schedule (crons), projects, files (artifacts,
attachments, skills, memory), approvals. Each mixin is stateless; this
file owns the lock, the per-thread connection and the file modes, and
re-exports the names the rest of the code imports from ``server.db``.
"""
import os
import sqlite3
import threading
import time
from pathlib import Path

from .storage.accounts import AccountsMixin
from .storage.approvals import ApprovalsMixin
from .storage.base import (  # noqa: F401  (re-exported: callers import these here)
    ANCHOR_TITLE,
    CHAT_KINDS,
    MEMORY_NAMES,
    StoreError,
    TERMINAL_EVENT_TYPES,
    _FEED_COLS,
    _FEED_SCHEMA,
    _rolls_back,
)
from .storage.chats import ChatsMixin
from .storage.feed import FeedMixin
from .storage.files import FilesMixin
from .storage.interests import InterestsMixin
from .storage.planning import PlanningMixin
from .storage.projects import ProjectsMixin
from .storage.schedule import ScheduleMixin
from .storage.schema import SchemaMixin
from .storage.settings import SettingsMixin


class Store(SchemaMixin, AccountsMixin, SettingsMixin, ChatsMixin,
            InterestsMixin, PlanningMixin, FeedMixin, ScheduleMixin,
            ProjectsMixin, FilesMixin, ApprovalsMixin):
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

    @staticmethod
    def _now():
        return int(time.time())
