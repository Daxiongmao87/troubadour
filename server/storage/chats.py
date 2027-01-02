"""Chats and their append-only event log.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import json
import time

from .base import (
    ANCHOR_TITLE,
    CHAT_KINDS,
    StoreError,
    _rolls_back,
)


class ChatsMixin:
    """Chats, the anchored assistant chat, and the events written into them."""

    # -- chats + events ------------------------------------------------------------

    def chats_list(self, user_id, include_internal=False):
        sql = (
            "SELECT c.id, c.title, c.kind, COALESCE(c.internal, 0) AS internal, "
            "COALESCE(c.title_source, 'legacy') AS title_source, "
            "COALESCE(c.auto_titled_at, 0) AS auto_titled_at, "
            "c.updated_at, c.last_read_at, c.last_read_seq, "
            "COALESCE(a.last_agent_at, 0) AS last_agent_at, "
            "COALESCE(a.last_agent_seq, 0) AS last_agent_seq "
            "FROM chats c "
            "LEFT JOIN ("
            "  SELECT chat_id, MAX(created_at) AS last_agent_at, "
            "         MAX(seq) AS last_agent_seq "
            "  FROM events "
            "  WHERE type IN ('assistant_message', 'card', 'notice', "
            "                 'assistant_partial') "
            "     OR (type = 'attachment' AND "
            "         COALESCE(json_extract(payload, '$.kind'), '') != 'frame') "
            "  GROUP BY chat_id"
            ") a ON a.chat_id = c.id "
            "WHERE c.user_id = ? "
            "  AND (? = 1 OR COALESCE(c.internal, 0) = 0) "
            "ORDER BY CASE WHEN c.kind = 'assistant' THEN 0 ELSE 1 END, "
            "c.updated_at DESC"
        )
        rows = self._conn.execute(sql, (user_id, 1 if include_internal else 0)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["internal"] = bool(d.get("internal"))
            last_agent_seq = int(d.pop("last_agent_seq") or 0)
            last_read_seq = int(d.pop("last_read_seq") or 0)
            last_agent_at = float(d.get("last_agent_at") or 0)
            last_read_at = float(d.get("last_read_at") or 0)
            d["unread"] = False if d["internal"] else bool(
                (last_agent_seq > last_read_seq)
                or (last_agent_at > 0 and last_agent_at > last_read_at)
            )
            # Visible state for the idle auto-title chore (#309): a side
            # chat still waiting on its contextual title, whether the
            # model has not run yet or every attempt so far failed.
            # Derived from the same eligibility fields as
            # chats_pending_auto_title, minus context/backoff, so the
            # sidebar can say "pending" instead of showing a bare
            # first-message title with no indication.
            d["title_pending"] = bool(
                d.get("kind") == "side"
                and d.get("title_source") in ("default", "first_message")
                and not d.get("auto_titled_at")
            )
            out.append(d)
        return out

    @_rolls_back
    def chat_mark_read(self, user_id, chat_id, through=None):
        """Acknowledge only the displayed prefix. Older clients omit through."""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE chats SET "
                "last_read_at = MAX(last_read_at, ?, COALESCE("
                "  (SELECT MAX(created_at) FROM events WHERE chat_id = ? "
                "   AND (? IS NULL OR seq <= ?)), 0)), "
                "last_read_seq = MAX(last_read_seq, COALESCE("
                "  (SELECT MAX(seq) FROM events WHERE chat_id = ? "
                "   AND (? IS NULL OR seq <= ?)), 0)) "
                "WHERE id = ? AND user_id = ?",
                (now if through is None else 0, chat_id, through, through,
                 chat_id, through, through, chat_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            row = self._conn.execute(
                "SELECT last_read_at FROM chats WHERE id = ? AND user_id = ?",
                (chat_id, user_id)).fetchone()
        return float(row["last_read_at"]) if row else now

    @_rolls_back
    def _insert_chat(self, user_id, title, kind, internal=False,
                     _commit=True):
        # #110 review, round 5 (Codex P2): _commit=False lets a caller
        # compose this insert into its own transaction (create_user
        # with an invite use) instead of committing a half-composed
        # registration. The default still commits, as chat_create and
        # assistant_chat rely on.
        now = self._now()
        now_f = time.time()
        clean = (title or "").strip()
        final_title = clean or "New chat"
        if kind == "assistant":
            source = "anchor"
        elif internal or kind == "agent":
            source = "system"
        elif final_title == "New chat":
            source = "default"
        else:
            source = "manual"
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO chats (user_id, title, kind, internal, title_source, "
                "auto_titled_at, title_retry_after, title_failures, created_at, "
                "updated_at, last_read_at, last_read_seq) "
                "VALUES (?, ?, ?, ?, ?, 0, 0, 0, ?, ?, ?, 0)",
                (user_id, final_title, kind, 1 if internal else 0, source,
                 now, now, now_f))
            if _commit:
                self._conn.commit()
        return self.chat_get(user_id, cur.lastrowid)

    @_rolls_back
    def chat_create(self, user_id, title, kind="side", internal=False,
                    _commit=True):
        """A new chat owned by ``user_id`` -- never an anchor.

        gh #64: the default was ``main``, a stamp meaning "this row
        predates #48" rather than "a primary chat", and the sidebar paid
        a heading for it. gh #63: the anchor is minted by
        :meth:`create_user` and :meth:`assistant_chat` through
        :meth:`_insert_chat`, so no caller can hand a second
        ``assistant`` row into existence through this door.

        ``_commit=False`` (#110 review, round 8, Codex P1) lets a
        caller compose this insert into its own transaction -- see
        ``ProjectsMixin.project_add``: a nested commit releases the
        SQLite write lock, so a fence set after it can snapshot
        between the chat and the project insert and revert the
        acknowledged project on rollback.
        """
        if kind not in CHAT_KINDS:
            raise StoreError(f"unknown chat kind {kind!r}")
        if kind == "assistant":
            raise StoreError("the assistant anchor is not created here")
        return self._insert_chat(user_id, title, kind, internal=internal,
                                 _commit=_commit)

    @_rolls_back
    def internal_channel(self, user_id, title="Scheduled tasks"):
        """Return/create an invisible internal background channel (#38)."""
        row = self._conn.execute(
            "SELECT id FROM chats WHERE user_id = ? AND kind = 'agent' "
            "AND COALESCE(internal, 0) = 1 AND title = ? ORDER BY id ASC LIMIT 1",
            (user_id, title)).fetchone()
        if row is not None:
            return int(row["id"])
        return int(self._insert_chat(user_id, title, "agent", internal=True)["id"])

    def chat_owner(self, chat_id):
        """The user a chat belongs to, or None if there is no such chat.

        gh #65: a user-wide frame needs the audience, and the audience
        must come from the stored row, never from whatever the caller
        asserts -- a fan-out keyed on a caller-supplied user id is how a
        private name change would leak into someone else's open tab.
        """
        row = self._conn.execute(
            "SELECT user_id FROM chats WHERE id = ?", (chat_id,)).fetchone()
        return None if row is None else int(row["user_id"])

    def chat_get(self, user_id, chat_id):
        row = self._conn.execute(
            "SELECT id, user_id, title, kind, COALESCE(internal, 0) AS internal, "
            "COALESCE(title_source, 'legacy') AS title_source, "
            "COALESCE(auto_titled_at, 0) AS auto_titled_at, "
            "COALESCE(title_retry_after, 0) AS title_retry_after, "
            "COALESCE(title_failures, 0) AS title_failures, "
            "created_at, updated_at FROM chats WHERE id = ? AND user_id = ?",
            (chat_id, user_id)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["internal"] = bool(d.get("internal"))
        return d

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
            if cur.rowcount == 0:
                raise StoreError("chat not found")
            # gh #261: attachments.chat_id carries no foreign key (only
            # user_id does), so the chats DELETE does not cascade here the
            # way it does for events - remove the rows explicitly or every
            # chat deletion leaks attachment metadata. A row still
            # referenced elsewhere - the agent avatar, or an event of a
            # chat that still exists (4124) - is kept, row and file.
            rows = self._conn.execute(
                "SELECT id, path FROM attachments WHERE chat_id = ?",
                (chat_id,)).fetchall()
            paths = self._drop_unreferenced_attachments(rows)
            self._conn.commit()
        # Files are unlinked only after the commit: a rolled-back delete
        # must leave the chat's bytes intact for a retry.
        for path in paths:
            try:
                self.attachment_remove_file(path)
            except OSError:
                pass

    @_rolls_back
    def chat_rename(self, user_id, chat_id, title):
        self._guard_assistant(user_id, chat_id, "renamed")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE chats SET title = ?, title_source = 'manual', "
                "title_failures = 0, title_retry_after = 0, updated_at = ? "
                "WHERE id = ? AND user_id = ?",
                (title, self._now(), chat_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("chat not found")
        return self.chat_get(user_id, chat_id)

    @_rolls_back
    def chat_set_title_if_default(self, user_id, chat_id, title):
        with self._lock:
            self._conn.execute(
                "UPDATE chats SET title = ?, title_source = 'first_message', "
                "updated_at = ? WHERE id = ? AND user_id = ? "
                "AND title = 'New chat' AND title_source = 'default'",
                (title, self._now(), chat_id, user_id))
            self._conn.commit()

    def chats_pending_auto_title(self, user_id, now, *, max_failures=0,
                                 limit=5, offset=0):
        """Visible side chats eligible for one contextual auto-title (#41)."""
        rows = self._conn.execute(
            "SELECT id, user_id, title, title_source, auto_titled_at, "
            "title_failures, title_retry_after, updated_at "
            "FROM chats WHERE user_id = ? AND kind = 'side' "
            "AND COALESCE(internal, 0) = 0 "
            "AND title_source IN ('default', 'first_message') "
            "AND auto_titled_at = 0 "
            "AND (? <= 0 OR title_failures < ?) AND title_retry_after <= ? "
            "ORDER BY updated_at DESC LIMIT ? OFFSET ?",
            (user_id, int(max_failures), int(max_failures), float(now), int(limit),
             max(0, int(offset)))).fetchall()
        return [dict(r) for r in rows]

    def chat_conversation_messages(self, chat_id, limit=24):
        """Earliest user/assistant messages in a chat, ignoring tool chatter (#41)."""
        rows = self._conn.execute(
            "SELECT seq, type, payload, created_at FROM events "
            "WHERE chat_id = ? AND type IN ('user_message', 'assistant_message') "
            "ORDER BY seq ASC LIMIT ?",
            (chat_id, int(limit))).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["payload"] = json.loads(d["payload"]) if d["payload"] else {}
            except ValueError:
                d["payload"] = {}
            out.append(d)
        return out

    @_rolls_back
    def chat_apply_auto_title(self, user_id, chat_id, title, now=None):
        """Atomically apply one background auto-title if still eligible (#41).

        Returns True only when the row was updated. A concurrent worker or an
        in-flight manual rename changes title_source/auto_titled_at and makes
        this conditional UPDATE a clean no-op (rowcount == 0).
        """
        ts = float(time.time() if now is None else now)
        with self._lock:
            cur = self._conn.execute(
                "UPDATE chats SET title = ?, title_source = 'auto', "
                "auto_titled_at = ?, title_failures = 0, title_retry_after = 0 "
                "WHERE id = ? AND user_id = ? AND kind = 'side' "
                "AND COALESCE(internal, 0) = 0 "
                "AND title_source IN ('default', 'first_message') "
                "AND auto_titled_at = 0",
                (title, ts, chat_id, user_id))
            self._conn.commit()
            return cur.rowcount == 1

    @_rolls_back
    def chat_record_auto_title_failure(self, user_id, chat_id, now=None, *,
                                       base_backoff_s=300, max_backoff_s=86400):
        """Record a failed auto-title attempt with exponential backoff (#41).

        Never modifies title, title_source, or auto_titled_at.
        """
        ts = float(time.time() if now is None else now)
        with self._lock:
            row = self._conn.execute(
                "SELECT title_failures FROM chats WHERE id = ? AND user_id = ? "
                "AND title_source IN ('default', 'first_message') "
                "AND auto_titled_at = 0",
                (chat_id, user_id)).fetchone()
            if row is None:
                return False
            fails = int(row["title_failures"] or 0) + 1
            delay = min(float(base_backoff_s) * (2 ** (fails - 1)),
                        float(max_backoff_s))
            self._conn.execute(
                "UPDATE chats SET title_failures = ?, title_retry_after = ? "
                "WHERE id = ? AND user_id = ? "
                "AND title_source IN ('default', 'first_message') "
                "AND auto_titled_at = 0",
                (fails, ts + delay, chat_id, user_id))
            self._conn.commit()
            return True

    def assistant_chat(self, user_id, _commit=True):
        """The anchored main chat (gh #48). One per user; created on
        demand so a read between migration steps never fails.

        ``_commit=False`` (#110 review, round 8, Codex P1) composes
        the anchor insert into the caller's transaction -- see
        ``ProjectsMixin.project_add``: a nested commit mid-method
        releases the SQLite write lock and breaks the fence's
        drain synchronization for the caller's later writes.
        """
        row = self._conn.execute(
            "SELECT id FROM chats WHERE user_id = ? AND kind = "
            "'assistant' ORDER BY id LIMIT 1", (user_id,)).fetchone()
        if row:
            return row["id"]
        return self._insert_chat(user_id, ANCHOR_TITLE, "assistant",
                                 _commit=_commit)["id"]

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
    def events_append(self, chat_id, type, payload, *, _commit=True):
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
            if _commit:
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

    def user_message_has_qid(self, chat_id, qid):
        """True when this chat already stores a user_message carrying the
        client's qid (#251: a Retry whose first send only had a late echo)."""
        row = self._conn.execute(
            "SELECT 1 FROM events WHERE chat_id = ? AND type = 'user_message'"
            " AND json_extract(payload, '$.qid') = ? LIMIT 1",
            (chat_id, int(qid))).fetchone()
        return row is not None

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

    def events_of_type(self, chat_id, type):
        """Every stored event of one type in a chat, oldest first (#258:
        the rewind markers a history reader must honour)."""
        rows = self._conn.execute(
            "SELECT id, chat_id, seq, type, payload, created_at FROM events "
            "WHERE chat_id = ? AND type = ? ORDER BY seq ASC", (chat_id, type)).fetchall()
        return [dict(r, payload=json.loads(r["payload"])) for r in rows]

    def events_recall(self, user_id, like=None, chat_id=None,
                      types=None, after_id=0, limit=200, descending=False,
                      exclude_internal=False):
        """gh #71: owner-scoped search over stored event payloads.
        The owner predicate joins through chats.user_id inside the
        WHERE clause -- filtering a cross-user scan afterwards
        would make result counts an existence oracle for other
        users' chats. LIKE over the JSON payload scans; at this
        table's size that is the honest first step (FTS5 is the
        documented follow-up on the issue). `like` arrives with
        the caller's LIKE metacharacters already escaped.
        ``descending`` (gh #732 sidebar search) reverses the scan
        so the most recent match comes first; the default keeps
        the oldest-first paging ``chat.recall`` has always used."""
        sql = ("SELECT e.id, e.chat_id, e.seq, e.type, e.payload, "
               "e.created_at, c.title AS chat_title, c.kind AS chat_kind "
               "FROM events e JOIN chats c ON c.id = e.chat_id "
               "WHERE c.user_id = ? AND e.id > ?")
        args = [user_id, int(after_id)]
        if chat_id is not None:
            sql += " AND e.chat_id = ?"
            args.append(int(chat_id))
        if exclude_internal:
            sql += " AND COALESCE(c.internal, 0) = 0"
        if types:
            sql += (" AND e.type IN ("
                    + ",".join("?" * len(types)) + ")")
            args.extend(types)
        if like:
            sql += " AND e.payload LIKE ? ESCAPE '\\'"
            args.append(f"%{like}%")
        sql += " ORDER BY e.id " + ("DESC" if descending else "ASC") + " LIMIT ?"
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
