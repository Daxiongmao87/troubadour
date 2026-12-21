"""Goals and ideas.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""


from .base import (
    MAX_TEXT,
    MAX_TITLE,
    StoreError,
    _rolls_back,
    _text,
)


class PlanningMixin:
    """The user's goals and the idea cards (user-written and agent-suggested)."""

    # -- goals / ideas ---------------------------------------------------------------

    @_rolls_back
    def goal_add(self, user_id, title, subtitle="", section="goal", done=False):
        _text(title, "goal title", MAX_TITLE, required=True)
        _text(subtitle or "", "goal subtitle", MAX_TEXT)
        if section not in ("goal", "tracking"):
            section = "goal"
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO goals (user_id, title, subtitle, section, "
                "done, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, title, subtitle or "", section, int(bool(done)), self._now()))
            self._conn.commit()
            return cur.lastrowid

    def goal_list(self, user_id):
        rows = self._conn.execute(
            "SELECT id, title, subtitle, section, done, created_at "
            "FROM goals WHERE user_id = ? ORDER BY created_at DESC, id DESC",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def goal_update(self, user_id, goal_id, done=None, subtitle=None,
                    title=None, section=None):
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
        if section is not None:
            if section not in ("goal", "tracking"):
                raise StoreError("invalid goal section")
            sets.append("section = ?")
            vals.append(section)
        if not sets:
            return
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE goals SET {', '.join(sets)} "  # SET fragments are literals built above; values are bound  # nosec B608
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
            "ORDER BY created_at DESC, id DESC",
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
                f"UPDATE ideas SET {', '.join(sets)} "  # SET fragments are literals built above; values are bound  # nosec B608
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
            "ORDER BY created_at DESC, id DESC",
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
