"""Accounts and sessions: users, password check, session tokens.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import hashlib
import json
import logging
import secrets
import sqlite3

from .. import config

log = logging.getLogger("troubadour.storage.accounts")

from .base import (
    ANCHOR_TITLE,
    StoreError,
    WriteFencedError,
    _EMAIL_RE,
    _SEEN_EVERY_S,
    _hash_password,
    _rolls_back,
    _verify_password,
)


class AccountsMixin:
    """Users and their login sessions."""

    # -- users / sessions / settings ---------------------------------------------

    @_rolls_back
    def create_user(self, email, password, role=None, _commit=True, *, _public=False):
        # #110 review, round 5 (Codex P2): the anchor chat is created
        # inside this method's transaction, before its commit -- a
        # fence set after the user row commits must not make the
        # nested _insert_chat refuse on an already-durable account
        # (registration 503s, retry fails "email already registered").
        # _commit=False lets create_user_with_invite compose the user,
        # the anchor chat and the invite use into a single commit; the
        # default still commits, as the account routes and adduser rely
        # on.
        if not isinstance(email, str) or not isinstance(password, str):
            raise StoreError("email and password must be text")
        email = email.strip().lower()
        if not _EMAIL_RE.match(email):
            raise StoreError("invalid email")
        if not password or len(password) < 6:
            raise StoreError("password must be at least 6 characters")
        if role is not None and role not in ("owner", "member"):
            raise StoreError("role must be owner or member")
        with self._lock:
            if _public and self.registration_mode() != "open":
                raise StoreError("registration is closed on this server")
            assigned = role
            if assigned is None:
                has_owner = self._conn.execute(
                    "SELECT 1 FROM users WHERE role = 'owner' LIMIT 1"
                ).fetchone()
                assigned = "member" if has_owner else "owner"
            try:
                cur = self._conn.execute(
                    "INSERT INTO users (email, pass_hash, role, created_at, "
                    "last_seen) VALUES (?, ?, ?, ?, ?)",
                    (email, _hash_password(password), assigned, self._now(),
                     self._now()))
            except sqlite3.IntegrityError:
                raise StoreError("email already registered")
            user_id = cur.lastrowid
            self._conn.execute(
                "INSERT INTO settings (user_id) VALUES (?)", (user_id,))
            self._insert_chat(user_id, ANCHOR_TITLE, "assistant",
                              _commit=_commit)
            if _commit:
                self._conn.commit()
        return user_id

    @_rolls_back
    def issue_setup(self, expires):
        """Run from the host before exposing a new installation."""
        if type(expires) is not int or expires <= self._now():
            raise StoreError("choose a future expiry")
        if self._conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise StoreError("accounts already exist, sign in instead")
        token = secrets.token_urlsafe(32)
        record = json.dumps([hashlib.sha256(token.encode()).hexdigest(), expires])
        self._conn.executemany(
            "INSERT OR REPLACE INTO server_config(key,value,updated_at) VALUES (?,?,?)",
            [("registration_mode", "closed", self._now()), ("owner_setup", record, self._now())])
        self._conn.commit()
        return token

    @_rolls_back
    def claim_setup(self, token, email, password):
        """Check and consume in the same write transaction as owner creation."""
        raw = self.server_config_get("owner_setup")
        if not raw or self._conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise StoreError("setup is unavailable, sign in or ask the operator")
        digest, expires = json.loads(raw)
        if (self._now() >= expires or not isinstance(token, str)
                or not secrets.compare_digest(hashlib.sha256(token.strip().encode()).hexdigest(), digest)):
            raise StoreError("check your setup code or ask the operator for a new one")
        uid = self.create_user(email, password, role="owner", _commit=False)
        self._conn.execute("DELETE FROM server_config WHERE key='owner_setup'")
        self._conn.execute(
            "INSERT INTO server_config(key,value,updated_at) VALUES (?,?,?)",
            (f"setup_step_{uid}", "model", self._now()))
        self._conn.commit()
        return uid

    def get_user_by_email(self, email):
        row = self._conn.execute(
            "SELECT id, email, pass_hash, role, created_at FROM users "
            "WHERE email = ?", ((email or "").strip().lower(),)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def check_password(user_row, password):
        return bool(user_row) and _verify_password(
            password or "", user_row["pass_hash"])

    def get_user(self, user_id):
        row = self._conn.execute(
            "SELECT id, email, role, created_at FROM users WHERE id = ?",
            (user_id,)).fetchone()
        return dict(row) if row else None

    def owner_user(self):
        row = self._conn.execute(
            "SELECT id, email, role, created_at FROM users "
            "WHERE role = 'owner' ORDER BY id ASC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    @_rolls_back
    def set_user_role(self, user_id, role):
        if role not in ("owner", "member"):
            raise StoreError("role must be owner or member")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE users SET role = ? WHERE id = ?", (role, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("user not found")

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
                "SELECT u.id, u.email, u.role, u.created_at, u.last_seen, "
                "s.created_at AS session_created FROM sessions s "
                "JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
                (self._token_hash(token),)).fetchone()
            if row is None:
                return None
            now = self._now()
            if now - row["session_created"] > config.SESSION_TTL_S:
                # #97: an expired session's reap is a write, and the
                # fence refuses writes -- but the session is expired
                # either way, so a refused reap must not turn the
                # clean "not signed in" into an error. The stale row
                # is reaped by the next sign-in instead: new_session
                # sweeps every expired session when it mints a token.
                # #110 review (round 3): say so in the log, so an
                # operator can see how many reaps a fence window
                # deferred instead of guessing from table growth.
                try:
                    self.drop_session(token)
                except WriteFencedError:
                    log.info("expired session reap deferred by write fence")
                return None
            if now - row["last_seen"] >= _SEEN_EVERY_S:
                # #97: the incidental last_seen refresh is not
                # authentication. While the fence refuses writes, skip
                # it and still return the authenticated user -- refusing
                # here would fail every read-only request (viewing chats,
                # /api/system/updates) for a signed-in user whose stamp
                # is an hour old, and the stamp would never advance, so
                # every later request would fail the same way until the
                # update finished. The stamp stays stale, so the next
                # request after the fence lifts retries the touch.
                try:
                    self.touch_user(row["id"], now)
                except WriteFencedError:
                    pass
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

    def user_ids(self):
        """Every account id, ascending (gh #39 warm-start pass)."""
        rows = self._conn.execute(
            "SELECT id FROM users ORDER BY id").fetchall()
        return [r["id"] for r in rows]

    def users_list(self):
        rows = self._conn.execute("SELECT id FROM users").fetchall()
        return [r["id"] for r in rows]
