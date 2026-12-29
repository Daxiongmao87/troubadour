"""Remote execution nodes persistence: registry, one-time enrollments, audit (#80).

One mixin of :class:`server.db.Store` (see server/db.py). Every write carries
``@_rolls_back`` (enforced by tests/test_db_poison.py). Device tokens and
one-time enrollment codes are stored strictly as SHA-256 hashes; user passwords
are never touched or stored here.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time

from .base import StoreError, _rolls_back, _text

#: Least-privilege default permission set for every newly enrolled node (#80).
DEFAULT_NODE_PERMISSIONS = {
    "sysinfo": True,
    "fs_read": False,
    "fs_write": False,
    "file_transfer": False,
    "shell_readonly": False,
    "shell": False,
    "app_launch": False,
    "desktop": False,
    "desktop_control": False,
    "allowed_paths": [],
    "max_concurrent": 2,
}

NODE_PERMISSION_BOOLS = (
    "sysinfo",
    "fs_read",
    "fs_write",
    "file_transfer",
    "shell_readonly",
    "shell",
    "app_launch",
    "desktop",
    "desktop_control",
)

#: Enrollment codes expire after 10 minutes; device credentials default to 90 days.
ENROLL_TTL_S = 600
DEVICE_TOKEN_TTL_S = 90 * 24 * 3600


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize_node_permissions(raw) -> dict:
    """Parse and normalize a node permissions dict under least-privilege defaults."""
    data = {}
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except ValueError:
            data = {}
    elif isinstance(raw, dict):
        data = raw
    out: dict = {k: bool(data.get(k, DEFAULT_NODE_PERMISSIONS[k])) for k in NODE_PERMISSION_BOOLS}
    # A legacy view grant never implies control. Removing view also removes
    # control so granting view again cannot silently restore input.
    out["desktop"] = data.get("desktop") is True
    out["desktop_control"] = out["desktop"] and data.get("desktop_control") is True
    paths_in = data.get("allowed_paths")
    paths: list[str] = []
    if isinstance(paths_in, list):
        for p in paths_in[:32]:
            s = str(p or "").strip()
            if s and len(s) <= 512 and "\x00" not in s:
                paths.append(s)
    out["allowed_paths"] = paths
    try:
        mc = int(data.get("max_concurrent", DEFAULT_NODE_PERMISSIONS["max_concurrent"]))
    except (TypeError, ValueError):
        mc = DEFAULT_NODE_PERMISSIONS["max_concurrent"]
    out["max_concurrent"] = max(1, min(8, mc))
    return out


def _format_node_row(row) -> dict:
    caps = {}
    try:
        parsed = json.loads(row["capabilities"] or "{}")
        if isinstance(parsed, dict):
            caps = parsed
    except ValueError:
        caps = {}
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "device_id": row["device_id"],
        "name": row["name"],
        "os": row["os"],
        "arch": row["arch"],
        "version": row["version"],
        "capabilities": caps,
        "permissions": normalize_node_permissions(row["permissions"]),
        "token_expires_at": int(row["token_expires_at"] or 0),
        "paused": bool(row["paused"]),
        "revoked_at": row["revoked_at"],
        "last_seen_at": int(row["last_seen_at"] or 0),
        "created_at": int(row["created_at"] or 0),
    }


class NodesMixin:
    """Owner-scoped remote execution nodes, browser enrollments, and audit log."""

    @_rolls_back
    def node_enroll_start(self, device_id: str, name: str, os_name: str,
                          arch: str, version: str = "",
                          capabilities: dict | None = None,
                          ttl_s: int = ENROLL_TTL_S) -> dict:
        """Create a short-lived, single-use enrollment session (unauthenticated until approved)."""
        dev = _text(device_id, "device_id", 128, required=True)
        nm = _text(name or "My computer", "name", 120, required=True)
        os_s = _text(os_name or "unknown", "os", 40, required=True)
        arch_s = _text(arch or "unknown", "arch", 40, required=True)
        ver_s = _text(version or "", "version", 64, required=False)
        caps = capabilities if isinstance(capabilities, dict) else {}
        now = int(time.time())
        enroll_id = secrets.token_urlsafe(18)
        # Human-friendly short code (e.g. ABCD-EFGH) hashed at rest
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        code = "".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(
            secrets.choice(alphabet) for _ in range(4))
        code_hash = _sha256_hex(code)
        expires_at = now + max(60, min(int(ttl_s), 1800))
        with self._lock:
            self._conn.execute(
                "DELETE FROM node_enrollments WHERE expires_at < ?", (now - 3600,))
            self._conn.execute(
                "INSERT INTO node_enrollments "
                "(enroll_id, code_hash, device_id, name, os, arch, version, "
                "capabilities, expires_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (enroll_id, code_hash, dev, nm, os_s, arch_s, ver_s,
                 json.dumps(caps), expires_at, now))
            self._conn.commit()
        return {
            "enroll_id": enroll_id,
            "user_code": code,
            "expires_at": expires_at,
            "expires_in": expires_at - now,
        }

    @_rolls_back
    def node_enroll_approve(self, user_id: int, user_code: str,
                            name: str | None = None) -> dict:
        """Bind a pending single-use enrollment code to the authenticated user."""
        clean_code = (user_code or "").strip().upper()
        if not clean_code:
            raise StoreError("enrollment code is required")
        code_hash = _sha256_hex(clean_code)
        now = int(time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM node_enrollments WHERE code_hash = ?",
                (code_hash,)).fetchone()
            if row is None:
                raise StoreError("invalid enrollment code")
            if row["consumed_at"] is not None:
                raise StoreError("enrollment code has already been used")
            if int(row["expires_at"]) < now:
                raise StoreError("enrollment code has expired")
            if row["approved_at"] is not None and row["user_id"] != user_id:
                raise StoreError("enrollment code has already been claimed")
            approved_name = _text(name, "name", 120, required=False) if name else row["name"]
            self._conn.execute(
                "UPDATE node_enrollments SET user_id = ?, approved_name = ?, "
                "approved_at = ? WHERE id = ?",
                (user_id, approved_name or row["name"], now, row["id"]))
            self._conn.commit()
        return {
            "ok": True,
            "device_id": row["device_id"],
            "name": approved_name or row["name"],
            "os": row["os"],
            "arch": row["arch"],
        }

    @_rolls_back
    def node_enroll_poll(self, enroll_id: str, device_id: str,
                         token_ttl_s: int = DEVICE_TOKEN_TTL_S) -> dict:
        """Poll enrollment state; once approved, issue one revocable device token and consume."""
        eid = (enroll_id or "").strip()
        dev = (device_id or "").strip()
        now = int(time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM node_enrollments WHERE enroll_id = ? AND device_id = ?",
                (eid, dev)).fetchone()
            if row is None:
                raise StoreError("enrollment not found")
            if row["consumed_at"] is not None:
                return {"status": "consumed"}
            if int(row["expires_at"]) < now:
                return {"status": "expired"}
            if row["approved_at"] is None or row["user_id"] is None:
                return {"status": "pending", "expires_at": int(row["expires_at"])}

            uid = int(row["user_id"])
            raw_token = "tbn_" + secrets.token_urlsafe(36)
            tok_hash = _sha256_hex(raw_token)
            tok_exp = now + max(300, int(token_ttl_s))
            node_name = row["approved_name"] or row["name"]

            existing = self._conn.execute(
                "SELECT id, permissions FROM nodes WHERE user_id = ? AND device_id = ?",
                (uid, dev)).fetchone()
            if existing is not None:
                # Re-enrollment rotates credential, clears revocation, keeps least-privilege perms
                perms_json = json.dumps(normalize_node_permissions(existing["permissions"]))
                self._conn.execute(
                    "UPDATE nodes SET name = ?, os = ?, arch = ?, version = ?, "
                    "capabilities = ?, permissions = ?, token_hash = ?, "
                    "token_expires_at = ?, paused = 0, revoked_at = NULL, "
                    "last_seen_at = ? WHERE id = ?",
                    (node_name, row["os"], row["arch"], row["version"],
                     row["capabilities"], perms_json, tok_hash, tok_exp,
                     now, existing["id"]))
                node_id = int(existing["id"])
            else:
                cur = self._conn.execute(
                    "INSERT INTO nodes (user_id, device_id, name, os, arch, version, "
                    "capabilities, permissions, token_hash, token_expires_at, paused, "
                    "revoked_at, last_seen_at, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?)",
                    (uid, dev, node_name, row["os"], row["arch"], row["version"],
                     row["capabilities"], json.dumps(DEFAULT_NODE_PERMISSIONS),
                     tok_hash, tok_exp, now, now))
                node_id = int(cur.lastrowid)
            if json.loads(row["capabilities"]).get("signed_updates") is True:
                self._conn.execute(
                    "INSERT INTO node_update_policy(node_id,automatic) VALUES (?,1) "
                    "ON CONFLICT(node_id) DO NOTHING", (node_id,))

            self._conn.execute(
                "UPDATE node_enrollments SET consumed_at = ? WHERE id = ?",
                (now, row["id"]))
            self._conn.commit()
        return {
            "status": "approved",
            "node_id": node_id,
            "device_token": raw_token,
            "expires_at": tok_exp,
            "name": node_name,
        }

    def node_auth_by_token(self, raw_token: str, now: int | None = None) -> tuple[dict | None, str]:
        """Validate a device bearer token. Returns ``(node_dict, reason)``."""
        tok = (raw_token or "").strip()
        if not tok:
            return None, "missing device credential"
        th = _sha256_hex(tok)
        row = self._conn.execute(
            "SELECT * FROM nodes WHERE token_hash = ?", (th,)).fetchone()
        if row is None:
            return None, "invalid device credential"
        if row["revoked_at"] is not None:
            return None, "device credential revoked"
        ts = int(now if now is not None else time.time())
        if int(row["token_expires_at"] or 0) and int(row["token_expires_at"]) < ts:
            return None, "device credential expired"
        return _format_node_row(row), "ok"

    def nodes_list(self, user_id: int) -> list[dict]:
        """Return all nodes belonging to ``user_id`` (strict owner scoping)."""
        rows = self._conn.execute(
            "SELECT * FROM nodes WHERE user_id = ? ORDER BY id ASC",
            (user_id,)).fetchall()
        return [_format_node_row(r) for r in rows]

    def node_policy(self, node_id):
        row = self._conn.execute("SELECT * FROM node_update_policy WHERE node_id=?", (node_id,)).fetchone()
        return {"automatic": bool(row and row["automatic"]), "queued": bool(row and row["queued"])}

    @_rolls_back
    def node_set_policy(self, user_id, node_id, automatic, queued=False):
        if type(automatic) is not bool or type(queued) is not bool:
            raise StoreError("Expected boolean update settings")
        with self._lock:
            changed = self._conn.execute(
                "INSERT INTO node_update_policy(node_id,automatic,queued) "
                "SELECT id,?,? FROM nodes WHERE id=? AND user_id=? AND revoked_at IS NULL "
                "ON CONFLICT(node_id) DO UPDATE SET automatic=excluded.automatic,queued=excluded.queued",
                (automatic, queued and automatic, node_id, user_id)).rowcount
            if not changed:
                raise StoreError("node not found")
            self._conn.commit()

    def node_release_status(self, node_id: int) -> dict:
        row = self._conn.execute("SELECT * FROM node_updates WHERE node_id=?", (node_id,)).fetchone()
        return dict(row) if row else {}

    @_rolls_back
    def node_release_start(self, user_id: int, node_id: int, target: str, version: str) -> bool:
        with self._lock:
            changed = self._conn.execute(
                "INSERT INTO node_updates(node_id,target,version,phase) "
                "SELECT id,?,?,'installing' FROM nodes WHERE id=? AND user_id=? "
                "AND revoked_at IS NULL AND paused=0 AND (token_expires_at=0 OR token_expires_at>=?) "
                "ON CONFLICT(node_id) DO UPDATE SET target=excluded.target, "
                "version=excluded.version, phase='installing' WHERE phase!='installing'",
                (target, version, node_id, user_id, int(time.time()))).rowcount
            if changed:
                self._conn.execute("UPDATE node_update_policy SET queued=0 WHERE node_id=?", (node_id,))
            self._conn.commit()
            return bool(changed)

    @_rolls_back
    def node_release_finish(self, node_id: int, target: str, success: bool) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE node_updates SET phase=?, last_success=COALESCE(?,last_success) "
                "WHERE node_id=? AND target=? AND phase='installing'",
                ('installed' if success else 'failed', int(time.time()) if success else None,
                 node_id, target))
            self._conn.commit()

    def node_get(self, user_id: int, node_id: int) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM nodes WHERE user_id = ? AND id = ?",
            (user_id, int(node_id))).fetchone()
        return _format_node_row(row) if row else None

    @_rolls_back
    def node_touch(self, node_id: int, capabilities: dict | None = None,
                   version: str | None = None, os_name: str | None = None,
                   arch: str | None = None) -> None:
        now = int(time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT capabilities, version, os, arch FROM nodes WHERE id = ?",
                (int(node_id),)).fetchone()
            if row is None:
                return
            caps = json.dumps(capabilities) if isinstance(capabilities, dict) else row["capabilities"]
            ver = str(version)[:64] if version is not None else row["version"]
            os_s = str(os_name)[:40] if os_name is not None else row["os"]
            arch_s = str(arch)[:40] if arch is not None else row["arch"]
            self._conn.execute(
                "UPDATE nodes SET last_seen_at = ?, capabilities = ?, version = ?, "
                "os = ?, arch = ? WHERE id = ?",
                (now, caps, ver, os_s, arch_s, int(node_id)))
            self._conn.commit()

    @_rolls_back
    def node_update(self, user_id: int, node_id: int, body: dict) -> dict:
        """Rename, pause/resume, or update least-privilege permissions for one node."""
        if not isinstance(body, dict):
            raise StoreError("update body must be a JSON object")
        cur = self.node_get(user_id, node_id)
        if cur is None:
            raise StoreError("node not found")
        name = cur["name"]
        if "name" in body:
            name = _text(body["name"], "name", 120, required=True)
        paused = cur["paused"]
        if "paused" in body:
            if not isinstance(body["paused"], bool):
                raise StoreError("paused must be true or false")
            paused = body["paused"]
        perms = dict(cur["permissions"])
        if "permissions" in body:
            pin = body["permissions"]
            if not isinstance(pin, dict):
                raise StoreError("permissions must be a JSON object")
            allowed_keys = set(NODE_PERMISSION_BOOLS) | {"allowed_paths", "max_concurrent"}
            unknown = set(pin.keys()) - allowed_keys
            if unknown:
                raise StoreError(f"unknown permission field(s): {', '.join(sorted(unknown))}")
            for k in NODE_PERMISSION_BOOLS:
                if k in pin:
                    if not isinstance(pin[k], bool):
                        raise StoreError(f"permission {k!r} must be true or false")
                    perms[k] = pin[k]
            if pin.get("desktop_control") is True and not perms["desktop"]:
                raise StoreError("enable screen sharing before granting control")
            if "allowed_paths" in pin:
                if not isinstance(pin["allowed_paths"], list):
                    raise StoreError("allowed_paths must be a list of directory paths")
                perms["allowed_paths"] = pin["allowed_paths"]
            if "max_concurrent" in pin:
                if isinstance(pin["max_concurrent"], bool) or not isinstance(pin["max_concurrent"], int):
                    raise StoreError("max_concurrent must be an integer")
                perms["max_concurrent"] = pin["max_concurrent"]
            perms = normalize_node_permissions(perms)
        with self._lock:
            self._conn.execute(
                "UPDATE nodes SET name = ?, paused = ?, permissions = ? "
                "WHERE user_id = ? AND id = ?",
                (name, 1 if paused else 0, json.dumps(perms), user_id, int(node_id)))
            if not perms.get("desktop"):
                self._conn.execute("DELETE FROM node_screen_grants WHERE user_id=? AND node_id=?",
                                   (user_id, node_id))
                self._conn.execute("DELETE FROM node_screen_requests WHERE user_id=? AND node_id=?",
                                   (user_id, node_id))
            elif not perms.get("desktop_control"):
                self._conn.execute("DELETE FROM node_screen_grants WHERE user_id=? AND node_id=? "
                                   "AND operation='desktop.input'", (user_id, node_id))
                self._conn.execute("DELETE FROM node_screen_requests WHERE user_id=? AND node_id=? "
                                   "AND operation='desktop.input'", (user_id, node_id))
            self._conn.commit()
        return self.node_get(user_id, node_id)

    @_rolls_back
    def node_revoke(self, user_id: int, node_id: int) -> dict:
        """Permanently revoke a node's credential (requires explicit re-enrollment)."""
        cur = self.node_get(user_id, node_id)
        if cur is None:
            raise StoreError("node not found")
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                "DELETE FROM node_update_policy WHERE node_id=? AND EXISTS "
                "(SELECT 1 FROM nodes WHERE id=? AND user_id=?)", (node_id, node_id, user_id))
            self._conn.execute(
                "DELETE FROM node_updates WHERE node_id=? AND EXISTS "
                "(SELECT 1 FROM nodes WHERE id=? AND user_id=?)", (node_id, node_id, user_id))
            self._conn.execute(
                "UPDATE nodes SET revoked_at = ?, paused = 1 WHERE user_id = ? AND id = ?",
                (now, user_id, int(node_id)))
            self._conn.execute("DELETE FROM node_screen_grants WHERE user_id=? AND node_id=?",
                               (user_id, node_id))
            self._conn.execute("DELETE FROM node_screen_requests WHERE user_id=? AND node_id=?",
                               (user_id, node_id))
            self._conn.commit()
        return self.node_get(user_id, node_id)

    @_rolls_back
    def node_set_token_expiry(self, user_id: int, node_id: int, expires_at: int) -> None:
        """Update credential expiry timestamp (used by rotation & expiry tests)."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE nodes SET token_expires_at = ? WHERE user_id = ? AND id = ?",
                (int(expires_at), user_id, int(node_id)))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("node not found")

    @_rolls_back
    def node_audit_add(self, user_id: int, node_id: int, action: str,
                       capability: str, ok: bool, detail: str = "") -> int:
        now = int(time.time())
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO node_audit (user_id, node_id, action, capability, ok, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, int(node_id), str(action)[:80], str(capability)[:40],
                 1 if ok else 0, str(detail or "")[:500], now))
            self._conn.commit()
            return int(cur.lastrowid)

    def node_audit_list(self, user_id: int, node_id: int, limit: int = 50) -> list[dict]:
        rows = self._conn.execute(
            "SELECT id, node_id, action, capability, ok, detail, created_at "
            "FROM node_audit WHERE user_id = ? AND node_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (user_id, int(node_id), max(1, min(int(limit), 200)))).fetchall()
        return [
            {
                "id": r["id"],
                "node_id": r["node_id"],
                "action": r["action"],
                "capability": r["capability"],
                "ok": bool(r["ok"]),
                "detail": r["detail"],
                "created_at": int(r["created_at"]),
            }
            for r in rows
        ]
