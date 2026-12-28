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
import weakref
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
    WriteFencedError,
    _FEED_COLS,
    _FEED_SCHEMA,
    _rolls_back,
)
from .storage.card_templates import CardTemplatesMixin
from .storage.cards import CardsMixin
from .storage.chats import ChatsMixin
from .storage.feed import FeedMixin
from .storage.files import FilesMixin
from .storage.interests import InterestsMixin
from .storage.invites import InvitesMixin
from .storage.nodes import NodesMixin
from .storage.planning import PlanningMixin
from .storage.project_models import ProjectModelsMixin
from .storage.project_supervision import ProjectSupervisionMixin
from .storage.projects import ProjectsMixin
from .storage.replies import ReplyMixin
from .storage.schedule import ScheduleMixin
from .storage.schema import SchemaMixin
from .storage.settings import SettingsMixin
from .storage.triggers import TriggersMixin
from .storage.work_cycles import WorkCyclesMixin


class Store(SchemaMixin, TriggersMixin, AccountsMixin, InvitesMixin, SettingsMixin, ChatsMixin,
            InterestsMixin, PlanningMixin, FeedMixin, ScheduleMixin,
            ProjectsMixin, ProjectModelsMixin, ProjectSupervisionMixin, WorkCyclesMixin, FilesMixin, CardTemplatesMixin,
            CardsMixin, NodesMixin, ApprovalsMixin, ReplyMixin):
    """Owns all persistent state for the Troubadour server."""

    def __init__(self, db_path, *, migrate_only: bool = False):
        self._lock = threading.RLock()
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = str(path)
        self._local = threading.local()
        # every thread's connection, with a weak reference to its thread, so
        # the connection of a thread that has ended can be closed (see _reap).
        # Not keyed by thread id: ids are reused, and a reused id orphaned
        # the dead thread's connection.
        self._conns: list = []
        self._conns_lock = threading.Lock()
        # #97: boot-time schema/heal writes are exempt from the write fence
        # (see _rolls_back): a server restarting mid-update must be able to
        # heal its own interrupted turns or it can never pass its health
        # check. Set for _create_schema only, then cleared. Thread-local
        # (#110 review, round 8): a shared flag let another thread's
        # decorated write bypass the fence while __init__ was still
        # running; only the __init__ thread is exempt now.
        self._fence_exempt_local = threading.local()
        self._fence_exempt_local.active = True
        try:
            self._create_schema(migrate_only=migrate_only)
        finally:
            self._fence_exempt_local.active = False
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
            self._reap()
            # 30 s, not the 5 s default: a writer waiting behind another
            # thread's commit (a slow disk, a busy host) raised "database
            # is locked" into a turn, a gate or a request.
            # check_same_thread=False only so _reap may close it once its
            # thread has ended; it is still used by that one thread alone.
            conn = sqlite3.connect(self._db_path, timeout=30,
                                   check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
            with self._conns_lock:
                self._conns.append((weakref.ref(threading.current_thread()), conn))
        return conn

    def _reap(self):
        """Close the connections of threads that have ended.

        Every chat turn, background pass and watcher runs on a thread of its
        own, and each opened a connection that was never closed: measured,
        300 short threads left 273 file handles open after garbage collection,
        and the live server hit "Too many open files" (2026-11-30).
        """
        with self._conns_lock:
            keep, conns = [], []
            for ref, c in self._conns:
                t = ref()
                (keep if t is not None and t.is_alive() else conns).append((ref, c))
            self._conns = keep
        for _ref, c in conns:
            try:
                c.close()
            except sqlite3.Error:
                pass

    @staticmethod
    def _now():
        return int(time.time())
