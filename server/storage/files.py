"""Artifacts, attachments, skills and the MEMORY files.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

from pathlib import Path

from .. import config

from .extensions import ExtensionsMixin
from .base import (
    MEMORY_NAMES,
    StoreError,
    _CONSENT_TEMPLATES,
    _MEMORY_TEMPLATE,
    _rolls_back,
)


class FilesMixin(ExtensionsMixin):
    """Everything stored as a file under an account's sandbox directory, plus its index rows."""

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
            "FROM artifacts WHERE user_id = ? ORDER BY created_at DESC, id DESC",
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
            # Resolve the projection before commit. A failed read must
            # roll back while the upload handler can still discard its file.
            row = self.attachment_get(cur.lastrowid)
            self._conn.commit()
            return row

    def chat_attachments(self, user_id, chat_id):
        """Only posted files belong to a conversation. Uploads can still be drafts."""
        rows = self._conn.execute("""
            SELECT a.id, a.name, a.mime, a.size, a.created_at
              FROM attachments a
             WHERE a.user_id = ? AND a.id IN (
                SELECT json_extract(item.value, '$.id')
                  FROM events e JOIN chats c ON c.id = e.chat_id,
                       json_each(e.payload, '$.attachments') item
                 WHERE c.user_id = ? AND c.id = ?
                   AND e.type IN ('user_message', 'assistant_message', 'attachment')
             )
             ORDER BY a.id
        """, (user_id, user_id, chat_id))
        return [dict(row) for row in rows]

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

    def attachment_remove_file(self, path):
        """Unlink one attachment's stored bytes, best-effort (gh #261).

        The unlink is confined to UPLOAD_ROOT: a row whose stored path
        escapes the uploads tree (corruption, hand-editing) is skipped
        rather than trusted.
        """
        if not path:
            return
        root = Path(config.UPLOAD_ROOT).resolve()
        target = (root / str(path)).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return
        target.unlink(missing_ok=True)

    def posted_audio_source(self, user_id, chat_id, attachment_id):
        """A draft or a file posted only to another chat is out of scope."""
        return self._conn.execute("""
            SELECT 1 FROM events e JOIN chats c ON c.id = e.chat_id,
                   json_each(e.payload, '$.attachments') item
             WHERE c.user_id = ? AND c.id = ? AND e.type = 'user_message'
               AND json_extract(item.value, '$.id') = ?
             LIMIT 1
        """, (user_id, chat_id, attachment_id)).fetchone() is not None

    @_rolls_back
    def _drop_unreferenced_attachments(self, rows):
        """gh #261: delete the given (id, path) attachment rows that are not
        still referenced and return the paths whose stored bytes the caller
        unlinks after committing. Both cascade sites - chat_delete and the
        startup orphan heal - go through here so the protection lives in one
        place. The caller commits.

        "Still referenced" (review 4124): settings.agent_avatar names the
        row, or an event of a chat that still exists carries the id in
        $.attachments - chat_attachments' own json_each over existing chats,
        without its user/type filters, so any event carrying the id protects
        the row. Which files belong to a conversation is defined by the
        events that reference them, not by attachments.chat_id, and the send
        path checks only ownership, not the chat an attachment was uploaded
        in (engine.py) - so a row bound to a chat being deleted (or deleted
        before the cascade fix) may still back the agent avatar or a message
        of a chat that still exists.

        Card references (gh #268) are the third namespace, and the one a
        single json_each gets silently wrong: components NEST via
        ``children`` (cards.py _components recurses), so an attachment
        reference can sit arbitrarily deep under a container or a form.
        json_tree walks the whole document, so it reaches those nodes;
        json_each over ``$.spec.components`` would see top-level components
        only, return a smaller reference set without erroring, and drop the
        rows it failed to see along with their bytes - #268 looking fixed
        while destroying the images it exists to protect.

        The walk is deliberately NOT narrowed to ``e.type = 'card'``. This
        is a deletion guard, so the two failure directions are not
        symmetric: an over-inclusive match keeps a row (the pre-#261 leak,
        recoverable), a missed match deletes bytes (irreversible). Grep
        finds every app-side writer of ``source: "attachment"`` on a card
        event, but that is an absence claim about a JSON column no type
        system constrains. Measured on 100,000 events with 10,000 nested
        cards and 20 candidates: un-narrowed 0.171 s against 0.141 s for
        the existing query, 1.2x - narrowing to card events saves 0.103 s
        and is not worth the deletion risk.

        Known limit, disclosed (fable's independent review): ``path || '.id'``
        is unescaped, so an ANCESTOR key containing a double quote makes the
        walk miss that node silently - the destructive direction. It is not
        reachable through a card, because card specs go through _validate
        against the catalog (cards.py emit_card) and so their keys are fixed
        names, but a non-card event payload could in principle carry one.

        The reference set is asked once for all candidates (review 4144):
        one settings query and two events queries, all with IN, not one
        scan of the events table per row. Per-row scanning cost
        (attachments in the chat) x (events in the whole database) under
        the store lock - fable measured 4.76 s for 20 attachments over
        100,000 events, 0.28 s for the batched set.
        """
        rows = list(rows)
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        marks = ",".join("?" * len(ids))
        referenced = set()
        for row in self._conn.execute(
                "SELECT agent_avatar FROM settings WHERE agent_avatar IN ("  # only "?" placeholders are interpolated  # nosec B608
                + marks + ")", ids):
            referenced.add(row["agent_avatar"])
        for row in self._conn.execute(
                "SELECT DISTINCT json_extract(item.value, '$.id') AS aid "  # only "?" placeholders are interpolated  # nosec B608
                "FROM events e JOIN chats c ON c.id = e.chat_id, "
                "json_each(e.payload, '$.attachments') item "
                "WHERE json_extract(item.value, '$.id') IN (" + marks + ")",
                ids):
            referenced.add(row["aid"])
        # gh #268: a card component that shows an attachment. json_tree, not
        # json_each, because components nest under `children` and a one-level
        # projection would silently miss the deep ones. json_tree's `path` is
        # the path of the CONTAINER holding the current element, so the
        # sibling `id` of a `source` node is at `path || '.id'`.
        for row in self._conn.execute(
                "SELECT DISTINCT CAST(json_extract(e.payload, jt.path || '.id')"  # only "?" placeholders are interpolated  # nosec B608
                " AS INTEGER) AS aid FROM events e "
                "JOIN chats c ON c.id = e.chat_id, json_tree(e.payload, '$') jt "
                "WHERE jt.key = 'source' AND jt.atom = 'attachment' "
                "AND CAST(json_extract(e.payload, jt.path || '.id') AS INTEGER)"
                " IN (" + marks + ")",
                ids):
            referenced.add(row["aid"])
        paths = []
        drop = []
        for row in rows:
            if row["id"] not in referenced:
                paths.append(row["path"])
                drop.append(row["id"])
        if drop:
            self._conn.execute("DELETE FROM attachments WHERE id IN ("  # only "?" placeholders are interpolated  # nosec B608
                               + ",".join("?" * len(drop)) + ")", drop)
        return paths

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
                    "DELETE FROM skills WHERE user_id = ? "  # only "?" placeholders are interpolated  # nosec B608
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

    def _setup_memory(self, user_id, profile):
        """Only the winning profile transition writes. Retry a partial pair."""
        fields = (("identity", "IDENTITY"), ("preferences", "USER"))
        if any(not isinstance(profile.get(key, ""), str) for key, _ in fields):
            raise StoreError("profile fields must be text")
        try:
            for key, name in fields:
                value = profile.get(key, "").strip().replace("\r\n", "\n").replace("\r", "\n")
                if not value:
                    continue
                previous = self.memory_read(user_id, name).rstrip()
                if previous == value or previous.endswith("\n\n" + value):
                    continue
                self.memory_write(user_id, name, previous + "\n\n" + value + "\n")
        except (OSError, UnicodeError):
            raise StoreError("could not save your profile, retry to finish setup") from None

    def memory_write(self, user_id, name, text):
        self._memory_path(user_id, name).write_text(text or "")

    def memory_mtime(self, user_id, name):
        """gh #68: last-edit stamp (epoch seconds) of a memory file;
        GET /memory answers with it so the UI can date each file."""
        return self._memory_path(user_id, name).stat().st_mtime
