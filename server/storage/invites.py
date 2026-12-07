"""Server access config, invite links, and opt-in shared owner LLM endpoint.

One mixin of :class:`server.db.Store`. Invite tokens are generated with
``secrets.token_urlsafe(24)`` and stored only as SHA-256 hashes; the raw token
is returned once to the creator so they can copy and share the link.
"""
from __future__ import annotations

import hashlib
import secrets

from .. import config
from .base import StoreError, _rolls_back


def _invite_hash(token: str) -> str:
    return hashlib.sha256(str(token or "").strip().encode("utf-8")).hexdigest()


class InvitesMixin:
    """Server-wide access policy, account invite tokens, and shared LLM config."""

    def server_config_get(self, key: str, default=None):
        row = self._conn.execute(
            "SELECT value FROM server_config WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else default

    @_rolls_back
    def server_config_set(self, key: str, value: str):
        with self._lock:
            self._conn.execute(
                "INSERT INTO server_config (key, value, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                (key, str(value), self._now()),
            )
            self._conn.commit()

    def registration_mode(self) -> str:
        val = self.server_config_get("registration_mode")
        if val in config.REGISTRATION_MODES:
            return val
        return config.REGISTRATION

    def set_registration_mode(self, mode: str) -> str:
        m = str(mode or "").strip().lower()
        if m not in config.REGISTRATION_MODES:
            raise StoreError(
                f"registration mode must be one of {list(config.REGISTRATION_MODES)}"
            )
        self.server_config_set("registration_mode", m)
        return m

    def share_owner_endpoint(self) -> bool:
        return self.server_config_get("share_owner_endpoint", "0") == "1"

    def set_share_owner_endpoint(self, enabled: bool) -> bool:
        if not isinstance(enabled, bool):
            raise StoreError("share_owner_endpoint must be true or false")
        self.server_config_set("share_owner_endpoint", "1" if enabled else "0")
        return enabled

    def owner_shared_llm(self) -> dict | None:
        """Return the owner's configured LLM settings when sharing is opted in.

        Server-side only: callers must NEVER serialize ``base_url``, ``api_key``,
        or ``model`` from this dict back to a non-owner account.
        """
        if not self.share_owner_endpoint():
            return None
        owner = self.owner_user()
        if not owner:
            return None
        s = self.settings_get(owner["id"])
        if not (s.get("base_url") and s.get("model")):
            return None
        return {
            "owner_id": owner["id"],
            "base_url": s.get("base_url") or "",
            "api_key": s.get("api_key") or "",
            "model": s.get("model") or "",
            "subagent_base_url": s.get("subagent_base_url") or "",
            "subagent_api_key": s.get("subagent_api_key") or "",
            "subagent_model": s.get("subagent_model") or "",
            "context_window": int(s.get("context_window") or 0),
            "context_window_detected": int(s.get("context_window_detected") or 0),
        }

    @_rolls_back
    def invite_create(self, created_by: int, *, label: str = "",
                      max_uses: int = 1, expires_in_days: int = 7) -> tuple[str, dict]:
        label_clean = str(label or "").strip()[:80]
        try:
            uses_cap = int(max_uses)
        except (TypeError, ValueError):
            raise StoreError("max_uses must be an integer")
        if uses_cap < 0 or uses_cap > 100:
            raise StoreError("max_uses must be between 0 (unlimited) and 100")
        try:
            days = int(expires_in_days)
        except (TypeError, ValueError):
            raise StoreError("expires_in_days must be an integer")
        if days < 0 or days > 365:
            raise StoreError("expires_in_days must be between 0 (never) and 365")
        now = self._now()
        expires_at = (now + days * 86400) if days > 0 else None
        token = secrets.token_urlsafe(24)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO invites (token_hash, label, created_by, max_uses, "
                "uses, expires_at, created_at) VALUES (?, ?, ?, ?, 0, ?, ?)",
                (_invite_hash(token), label_clean, int(created_by), uses_cap,
                 expires_at, now),
            )
            self._conn.commit()
            inv_id = cur.lastrowid
        rows = self.invite_list(invite_id=inv_id)
        return token, rows[0]

    def _invite_status(self, row: dict, now: int) -> str:
        if row["revoked_at"]:
            return "revoked"
        if row["max_uses"] > 0 and row["uses"] >= row["max_uses"]:
            return "used"
        if row["expires_at"] and now > row["expires_at"]:
            return "expired"
        return "active"

    def invite_list(self, *, created_by: int | None = None,
                    invite_id: int | None = None) -> list[dict]:
        sql = (
            "SELECT i.id, i.label, i.created_by, i.max_uses, i.uses, "
            "i.expires_at, i.revoked_at, i.used_by, i.used_at, i.created_at, "
            "u.email AS creator_email, u.role AS creator_role, "
            "r.email AS used_by_email "
            "FROM invites i "
            "JOIN users u ON u.id = i.created_by "
            "LEFT JOIN users r ON r.id = i.used_by "
            "WHERE 1=1"
        )
        args = []
        if created_by is not None:
            sql += " AND i.created_by = ?"
            args.append(int(created_by))
        if invite_id is not None:
            sql += " AND i.id = ?"
            args.append(int(invite_id))
        sql += " ORDER BY i.id DESC LIMIT 100"
        now = self._now()
        out = []
        for r in self._conn.execute(sql, args).fetchall():
            d = dict(r)
            d["status"] = self._invite_status(d, now)
            out.append(d)
        return out

    @_rolls_back
    def invite_revoke(self, invite_id: int, *, actor_id: int, is_owner: bool) -> bool:
        with self._lock:
            sql = "UPDATE invites SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL"
            args = [self._now(), int(invite_id)]
            if not is_owner:
                sql += " AND created_by = ?"
                args.append(int(actor_id))
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur.rowcount > 0

    def _validate_invite_row(self, row, *, require_owner_creator: bool) -> tuple[bool, str]:
        if row is None:
            return False, "this invite link is not valid"
        if row["revoked_at"]:
            return False, "this invite link was revoked"
        if row["max_uses"] > 0 and row["uses"] >= row["max_uses"]:
            return False, "this invite link has already been used"
        if row["expires_at"] and self._now() > row["expires_at"]:
            return False, "this invite link has expired"
        if require_owner_creator and row["creator_role"] != "owner":
            return False, "this server accepts owner invites only"
        return True, ""

    def invite_inspect(self, token: str, *, require_owner_creator: bool = False) -> dict:
        if not token or not isinstance(token, str):
            return {"valid": False, "reason": "an invite link is required", "label": ""}
        row = self._conn.execute(
            "SELECT i.*, u.role AS creator_role FROM invites i "
            "JOIN users u ON u.id = i.created_by WHERE i.token_hash = ?",
            (_invite_hash(token),),
        ).fetchone()
        ok, why = self._validate_invite_row(row, require_owner_creator=require_owner_creator)
        return {"valid": ok, "reason": why, "label": (row["label"] if row and ok else "")}

    @_rolls_back
    def create_user_with_invite(self, email: str, password: str, token: str,
                                *, require_owner_creator: bool = False) -> int:
        """Atomically validate an invite, create the user, and consume one use."""
        if not token or not isinstance(token, str):
            raise StoreError("an invite link is required to create an account")
        with self._lock:
            row = self._conn.execute(
                "SELECT i.*, u.role AS creator_role FROM invites i "
                "JOIN users u ON u.id = i.created_by WHERE i.token_hash = ?",
                (_invite_hash(token),),
            ).fetchone()
            ok, why = self._validate_invite_row(
                row, require_owner_creator=require_owner_creator
            )
            if not ok:
                raise StoreError(why)
            # #110 review, round 5 (Codex P2): one transaction for the
            # whole composition -- user, anchor chat and invite use.
            # create_user commits on its own by default, so a fence
            # set after that commit used to make the nested
            # _insert_chat refuse on an already-durable account; with
            # _commit=False the single commit below settles all three.
            uid = self.create_user(email, password, _commit=False)
            self._conn.execute(
                "UPDATE invites SET uses = uses + 1, used_by = ?, used_at = ? "
                "WHERE id = ?",
                (uid, self._now(), row["id"]),
            )
            self._conn.commit()
            return uid
