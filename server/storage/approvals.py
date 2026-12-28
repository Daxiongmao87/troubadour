"""Approvals and standing grants.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import hashlib
import json

from .base import (
    StoreError,
    _rolls_back,
)

# These are deliberately not generic node.exec grants. The account option
# and its node/operation/provider-scoped permissions have separate storage.
SCREEN_APPROVAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS node_screen_policy (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1))
);
CREATE TABLE IF NOT EXISTS node_screen_requests (
    approval_id INTEGER PRIMARY KEY REFERENCES approvals(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    node_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    operation TEXT NOT NULL,
    provider TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS node_screen_grants (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    node_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    operation TEXT NOT NULL CHECK(operation IN ('desktop.screenshot', 'desktop.input')),
    provider TEXT NOT NULL,
    PRIMARY KEY (user_id, node_id, operation, provider)
);
"""


def _provider(settings):
    return hashlib.sha256(json.dumps([settings.get("base_url"), settings.get("model")]).encode()).hexdigest()


class ApprovalsMixin:
    """Approval requests raised by the agent, and the grants that answer them in advance."""

    def screen_standing_enabled(self, user_id):
        row = self._conn.execute(
            "SELECT enabled FROM node_screen_policy WHERE user_id=?", (user_id,)).fetchone()
        return bool(row and row["enabled"])

    @_rolls_back
    def screen_standing_put(self, user_id, enabled):
        if type(enabled) is not bool:
            raise StoreError("screen standing approval must be true or false")
        self._conn.execute(
            "INSERT INTO node_screen_policy(user_id,enabled) VALUES (?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled",
            (user_id, int(enabled)))
        if not enabled:
            self._conn.execute("DELETE FROM node_screen_grants WHERE user_id=?", (user_id,))
            self._conn.execute("DELETE FROM node_screen_requests WHERE user_id=?", (user_id,))
        self._conn.commit()

    def _screen_scope(self, user_id, args):
        if not self.screen_standing_enabled(user_id) or not isinstance(args, dict):
            return None
        nid, op = args.get("node_id"), args.get("op")
        if type(nid) is not int or not 1 <= nid <= 2**63 - 1 or op not in ("desktop.screenshot", "desktop.input"):
            return None
        node = self.node_get(user_id, nid)
        if not node or node["paused"] or node.get("revoked_at"):
            return None
        perms = node["permissions"]
        if not perms.get("desktop") or (op == "desktop.input" and not perms.get("desktop_control")):
            return None
        settings = self.settings_get(user_id)
        if not (settings.get("base_url") and settings.get("model")):
            user = self.get_user(user_id)
            settings = self.owner_shared_llm() if user and user.get("role") != "owner" else None
            if not settings:
                return None
        return nid, op, _provider(settings)

    def _screen_approval_scope(self, user_id, approval_id, args):
        scope = self._screen_scope(user_id, args)
        if scope is None:
            return None
        row = self._conn.execute(
            "SELECT node_id,operation,provider FROM node_screen_requests "
            "WHERE approval_id=? AND user_id=?", (approval_id, user_id)).fetchone()
        return scope if row and tuple(row) == scope else None

    def screen_standing_available(self, user_id, approval_id, args):
        return self._screen_approval_scope(user_id, approval_id, args) is not None

    def screen_grant_check(self, user_id, args, cfg):
        with self._lock:
            scope = self._screen_scope(user_id, args)
            if scope is None or scope[2] != _provider(cfg):
                return False
            return self._conn.execute(
                "SELECT 1 FROM node_screen_grants WHERE user_id=? AND node_id=? "
                "AND operation=? AND provider=?", (user_id, *scope)).fetchone() is not None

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
            if tool == "node.exec" and class_ == "sensitive-write":
                scope = self._screen_scope(user_id, args)
                if scope is not None:
                    self._conn.execute(
                        "INSERT INTO node_screen_requests VALUES (?,?,?,?,?)",
                        (cur.lastrowid, user_id, *scope))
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
            d["allow_always"] = (d["tool"] == "node.exec" and d["class"] == "sensitive-write"
                                 and not d["unattended"] and d["status"] == "pending"
                                 and self.screen_standing_available(user_id, d["id"], d["args"]))
            out.append(d)
        return out

    @_rolls_back
    def approvals_set(self, approval_id, decision, _commit=True):
        if decision not in ("allow_once", "always", "deny"):
            raise StoreError("invalid decision")
        with self._lock:
            row = self._conn.execute(
                "SELECT id, user_id, tool, status, class, args FROM approvals "
                "WHERE id = ?", (approval_id,)).fetchone()
            if row is None:
                raise StoreError("approval not found")
            if row["status"] != "pending":
                raise StoreError("approval already resolved")
            frame_scope = None
            if decision == "always" and row["tool"] == "node.exec" and row["class"] == "sensitive-write":
                frame_scope = self._screen_approval_scope(row["user_id"], approval_id, json.loads(row["args"]))
                if frame_scope is None:
                    raise StoreError("screen sharing needs one-time approval")
            self._conn.execute(
                "UPDATE approvals SET status = 'resolved', decision = ?, "
                "resolved_at = ? WHERE id = ?",
                (decision, self._now(), approval_id))
            if frame_scope is not None:
                self._conn.execute(
                    "INSERT OR IGNORE INTO node_screen_grants(user_id,node_id,operation,provider) "
                    "VALUES (?,?,?,?)", (row["user_id"], *frame_scope))
            elif decision == "always":
                self._conn.execute(
                    "INSERT OR IGNORE INTO grants (user_id, tool) "
                    "VALUES (?, ?)", (row["user_id"], row["tool"]))
            if row["tool"] == "node.exec" and row["class"] == "sensitive-write":
                self._conn.execute("DELETE FROM node_screen_requests WHERE approval_id=?", (approval_id,))
            if _commit:
                self._conn.commit()

    @_rolls_back
    def approvals_resolve(self, user_id, approval_id, decision):
        """Resolve an approval and clear its Feed row in one transaction.

        #110 review, round 9 (Codex P2): ``Engine.resolve_approval``
        used to call ``approvals_set`` and then ``feed_mark_seen_ref``
        as two separate fenced writes. A fence landing between them
        raised after the decision was durable, so the waiting approval
        slot was never signaled: the turn stayed blocked in ``gate()``
        while a retry failed with "approval already resolved". The
        decision, the standing grant, and the Feed seen-mark are one
        handoff, so they commit together -- the same ``_commit=False``
        composition ``project_add`` uses since round 8. Either the
        whole handoff commits (the drain waits on the open
        transaction, so the snapshot includes it) and the caller
        signals the slot, or the whole write is refused before
        anything commits and the approval stays pending, so a retry
        after the fence lifts still works.
        """
        self.approvals_set(approval_id, decision, _commit=False)
        self.feed_mark_seen_ref(user_id, approval_id, _commit=False)
        with self._lock:
            self._conn.commit()

    def grant_check(self, user_id, tool):
        if tool == "trigger.manage":
            return False  # every new or edited automation needs its own approval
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
