"""The Feed: authored posts, events, reactions, reports.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import json
import re
import time

from .base import (
    StoreError,
    _FEED_COLS,
    _rolls_back,
)


def _with_sources(row) -> dict:
    """A feed row as a dict, its stored sources parsed to a list (never None)."""
    d = dict(row)
    try:
        parsed = json.loads(d.get("sources") or "[]")
    except (TypeError, ValueError):
        parsed = []
    d["sources"] = parsed if isinstance(parsed, list) else []
    return d


class FeedMixin:
    """Rows of the Feed tab, and the grades the reader gives them."""

    # -- feed items -----------------------------------------------------------

    def feed_title_since(self, user_id, title, since):
        """True when this account already has a card with exactly this title
        created after ``since`` (epoch seconds): the check that keeps a
        project's status card from being posted again every stint."""
        return self._conn.execute(
            "SELECT 1 FROM feed_items WHERE user_id = ? AND title = ? "
            "AND created_at > ? LIMIT 1",
            (int(user_id), str(title), float(since))).fetchone() is not None

    @_rolls_back
    def feed_add(self, user_id, kind, title, body, chat_id=None,
                 important=False, ref_id=None, actionable=False,
                 deliver_at=None, seen=False, sources=None, batch_notice=False,
                 watch_id=None):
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
        cited = json.dumps([
            {"title": str(s.get("title") or ""),
             "url": str(s["url"]),
             "published": str(s.get("published") or ""),
             "image": int(s["image"]) if str(s.get("image") or "").isdigit() else None}
            for s in (sources or [])
            if isinstance(s, dict) and re.match(r"https?://", str(s.get("url") or ""))
        ]) if sources else None
        with self._lock:
            if batch_notice and watch_id is not None and self.feed_watch_reported(user_id, watch_id):
                return None
            cur = self._conn.execute(
                "INSERT INTO feed_items (user_id, chat_id, title, body, "
                "kind, important, created_at, seen_at, ref_id, actionable, "
                "deliver_at, sources) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, chat_id, title, body or "", kind,
                 1 if important else 0, now, now if seen else None, ref_id,
                 1 if actionable else 0,
                 float(deliver_at) if deliver_at is not None else None,
                 cited if cited and cited != "[]" else None))
            if batch_notice and not seen and kind == "post" and cited and cited != "[]":
                self._conn.execute(
                    "INSERT INTO feed_notice_items(item_id, user_id, watch_id) VALUES (?, ?, ?)",
                    (cur.lastrowid, user_id, watch_id))
            self._conn.commit()
            row = self._conn.execute(
                f"SELECT {_FEED_COLS} FROM feed_items WHERE id = ?",  # _FEED_COLS is a module constant  # nosec B608
                (cur.lastrowid,)).fetchone()
            return _with_sources(row) if row else {"id": cur.lastrowid}

    def _content_clause(self):
        """SQL that keeps only what the Feed TAB shows: posts (the writer now
        writes only researched ones, each citing its source) and the welcome
        cards a new account opens onto. Everything else in this table --
        approvals, project status, digests, cron summaries, "work done",
        heartbeat notes -- is a notification: it reaches the person through
        chat and the phone, never the Feed. So are the old first-person
        "I can ..." offers (actionable posts), which the owner rejected: the
        reference, muse.ai, has researched posts in its Feed and nothing else.
        """
        from ..onboarding import CARDS
        titles = [c[0] for c in CARDS]
        clause = ("kind = 'post' AND (actionable = 0 OR title IN ("
                  + ", ".join("?" * len(titles)) + "))")
        return clause, titles

    def feed_list(self, user_id, after_id=0, limit=None, before_id=None,
                  now=None, content_only=False, unread_only=False):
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
        sql = (f"SELECT {_FEED_COLS} FROM feed_items WHERE user_id = ? "  # _FEED_COLS is a module constant  # nosec B608
               "AND id > ? AND dismissed_at IS NULL "
               "AND (deliver_at IS NULL OR deliver_at <= ?)")
        vals = [user_id, after_id, float(now)]
        if content_only:
            clause, args = self._content_clause()
            sql += " AND " + clause
            vals += args
        if unread_only:
            sql += " AND seen_at IS NULL"
        if before_id is not None:
            sql += " AND id < ?"
            vals.append(int(before_id))
        sql += " ORDER BY id DESC"
        if limit:
            sql += " LIMIT ?"
            vals.append(int(limit))
        rows = self._conn.execute(sql, vals).fetchall()
        return [_with_sources(r) for r in reversed(rows)]

    def feed_source_urls(self, user_id, limit=300):
        """URLs the account's recent posts already cite, so the same story is
        not written up twice."""
        rows = self._conn.execute(
            "SELECT sources FROM feed_items WHERE user_id = ? AND "
            "sources IS NOT NULL ORDER BY id DESC LIMIT ?",
            (user_id, int(limit))).fetchall()
        urls = set()
        for r in rows:
            try:
                for src in json.loads(r["sources"]):
                    if isinstance(src, dict) and src.get("url"):
                        urls.add(src["url"])
            except (TypeError, ValueError):
                continue
        return urls

    def feed_watch_reported(self, user_id, interest_id):
        """Dedupe a source watch while its discovery waits for the batch."""
        row = self._conn.execute(
            "SELECT 1 FROM feed_notice_items WHERE user_id = ? AND watch_id = ?",
            (user_id, interest_id)).fetchone()
        return row is not None

    def feed_notice_due(self, user_id, now, delay):
        """Return one mature window of live, newly published posts."""
        first = self._conn.execute(
            "SELECT MIN(created_at) AS start "
            "FROM feed_items JOIN feed_notice_items ON id = item_id "
            "WHERE feed_notice_items.user_id = ? AND settled = 0",
            (user_id,)).fetchone()["start"]
        if first is None or first + delay > now:
            return []
        rows = self._conn.execute(
            "SELECT id, title, body, sources, dismissed_at, important, deliver_at "
            "FROM feed_items JOIN feed_notice_items ON id = item_id "
            "WHERE feed_notice_items.user_id = ? AND settled = 0 "
            "AND created_at <= ? ORDER BY created_at, id",
            (user_id, first + delay)).fetchall()
        return [_with_sources(row) for row in rows]

    @_rolls_back
    def feed_notice_settle(self, user_id, item_ids, body, now, deliver_at, important=False):
        """Commit a window and its optional phone notification together."""
        with self._lock:
            # Claim and verify the exact batch in the same SQLite transaction
            # as its summary. A competing flush or restart cannot double-send.
            updated = self._conn.executemany(
                "UPDATE feed_notice_items SET settled = 1 "
                "WHERE user_id = ? AND item_id = ? AND settled = 0",
                ((user_id, item_id) for item_id in item_ids))
            if updated.rowcount != len(item_ids):
                self._conn.rollback()
                return None
            summary_id = None
            if body:
                summary = self._conn.execute(
                    "INSERT INTO feed_items(user_id, title, body, kind, created_at, deliver_at, important) "
                    "VALUES (?, 'New in your Feed', ?, 'digest', ?, ?, ?)",
                    (user_id, body, now, deliver_at, int(important)))
                summary_id = summary.lastrowid
                self._conn.executemany(
                    "UPDATE feed_notice_items SET summary_id = ? WHERE user_id = ? AND item_id = ?",
                    ((summary_id, user_id, item_id) for item_id in item_ids))
            self._conn.commit()
            return summary_id

    def feed_since(self, user_id, since, now=None, limit=50, *, after_id=0):
        """Rows that became visible after ``since`` and by ``now``.

        A notification cursor must follow *delivery*, not row ids: a row
        composed inside quiet hours gets its id early and is revealed
        when the window ends (gh #67), so an id cursor would skip it. The
        moment a row became visible is ``deliver_at`` when it was held,
        else ``created_at``. Oldest first; dismissed rows never count.
        """
        if now is None:
            now = time.time()
        rows = self._conn.execute(
            f"SELECT {_FEED_COLS}, EXISTS (SELECT 1 FROM feed_notice_items "  # constant columns  # nosec B608
            "WHERE summary_id = feed_items.id) AS feed_summary "
            "FROM feed_items WHERE user_id = ? AND dismissed_at IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM feed_notice_items WHERE item_id = feed_items.id) "
            "AND (COALESCE(deliver_at, created_at) > ? OR "
            "(? > 0 AND COALESCE(deliver_at, created_at) = ? AND id > ?)) "
            "AND COALESCE(deliver_at, created_at) <= ? "
            "ORDER BY COALESCE(deliver_at, created_at), id LIMIT ?",
            (user_id, float(since), after_id, float(since), after_id,
             float(now), int(limit))).fetchall()
        return [dict(r) for r in rows]

    def feed_unseen(self, user_id, content_only=False):
        """Rows this account has never opened (gh #61).

        ``GET /feed`` used to read the entire table a second time per
        poll and count in Python; this is the same number off the index,
        and it does not grow with the table.
        """
        sql = ("SELECT COUNT(*) AS n FROM feed_items WHERE user_id = ? "
               "AND seen_at IS NULL AND dismissed_at IS NULL "
               "AND (deliver_at IS NULL OR deliver_at <= ?)")
        vals: list = [user_id, time.time()]
        if content_only:
            clause, args = self._content_clause()
            sql += " AND " + clause
            vals += args
        row = self._conn.execute(sql, vals).fetchone()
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
    def feed_mark_seen_ref(self, user_id, ref_id, kind="needs_you",
                           _commit=True):
        """Mark the feed row naming one approval as seen (gh #61).

        A needs_you row whose approval was decided on the Approvals tab
        or in the chat stayed unread forever and kept the badge lit;
        resolving the approval IS the resolution of that row.

        ``_commit=False`` (#110 review, round 9) lets
        ``approvals_resolve`` compose this mark into the same
        transaction as the decision itself, so a fence landing between
        the two cannot strand a resolved approval with an unsignaled
        waiting slot.
        """
        if ref_id is None:
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE feed_items SET seen_at = ? WHERE user_id = ? "
                "AND kind = ? AND ref_id = ? AND seen_at IS NULL",
                (time.time(), user_id, kind, int(ref_id)))
            if _commit:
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
