"""Live remote execution node broker: multiplexed WS RPC, leases, authz (#80).

Owns active outbound WebSocket sessions from cross-platform remote nodes,
enforces server-side authorization (ownership, revocation, expiry, pause,
capability, allowed-paths, bounded transfers), manages project reservations
and exclusive desktop leases, supports immediate user interruption and
per-call cancellation, and never silently falls back to another execution
environment.
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import posixpath
import threading
import time
import uuid

#: Bounded file-transfer payload limit (10 MiB raw bytes).
MAX_TRANSFER_BYTES = 10 * 1024 * 1024

#: Maps every RPC method to (required_permission_flag, requires_desktop_lease, is_write).
METHOD_CAPABILITY = {
    "sysinfo": ("sysinfo", False, False),
    "fs.list": ("fs_read", False, False),
    "fs.read": ("fs_read", False, False),
    "fs.write": ("fs_write", False, True),
    "file.download": ("file_transfer", False, False),
    "file.upload": ("file_transfer", False, True),
    "shell.readonly": ("shell_readonly", False, False),
    "shell": ("shell", False, True),
    "app.launch": ("app_launch", False, True),
    "desktop.screenshot": ("desktop", True, False),
    "desktop.input": ("desktop", True, True),
}


class NodeError(RuntimeError):
    """Explicit failure talking to or authorizing a remote execution node."""


def _path_allowed(target: str, allowed_paths: list[str]) -> bool:
    """Fail-closed path-prefix check for FS/transfer methods."""
    if not allowed_paths:
        return False
    raw = str(target or "").strip()
    if not raw or "\x00" in raw:
        return False
    norm = raw.replace("\\", "/")
    # Reject explicit traversal segments before normalization
    if ".." in norm.split("/"):
        return False
    norm_clean = posixpath.normpath(norm)
    for root in allowed_paths:
        r_clean = posixpath.normpath(str(root).replace("\\", "/")).rstrip("/")
        if not r_clean:
            continue
        if norm_clean == r_clean or norm_clean.startswith(r_clean + "/"):
            return True
    return False


class NodeBroker:
    """Manages active outbound node WebSockets, multiplexed RPC, and leases."""

    def __init__(self, store):
        self.store = store
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.RLock()
        #: node_id -> {"ws": WebSocket, "user_id": int, "connected_at": float,
        #:             "last_pong": float, "interrupted_by_user": bool}
        self._conns: dict[int, dict] = {}
        #: req_id -> {"node_id": int, "future": concurrent.futures.Future, "chunks": list}
        self._pending: dict[str, dict] = {}
        #: node_id -> set of active reservation holders
        self._reservations: dict[int, set[str]] = {}
        #: node_id -> exclusive desktop lease holder string (or None)
        self._desktop_lease: dict[int, str] = {}

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    # -- connection lifecycle -------------------------------------------------

    def register(self, node_id: int, user_id: int, ws) -> None:
        old_ws = None
        with self._lock:
            prev = self._conns.get(node_id)
            if prev is not None and prev["ws"] is not ws:
                old_ws = prev["ws"]
            now = time.time()
            self._conns[node_id] = {
                "ws": ws,
                "user_id": user_id,
                "connected_at": now,
                "last_pong": now,
                "interrupted_by_user": False,
            }
        if old_ws is not None:
            self._close_ws_async(old_ws, 4000, "replaced by newer connection")

    def unregister(self, node_id: int, ws=None) -> None:
        fail_futs: list[concurrent.futures.Future] = []
        with self._lock:
            cur = self._conns.get(node_id)
            if cur is None or (ws is not None and cur["ws"] is not ws):
                return
            self._conns.pop(node_id, None)
            self._desktop_lease.pop(node_id, None)
            self._reservations.pop(node_id, None)
            for rid, item in list(self._pending.items()):
                if item["node_id"] == node_id:
                    self._pending.pop(rid, None)
                    fail_futs.append(item["future"])
        for fut in fail_futs:
            if not fut.done():
                fut.set_exception(NodeError("remote node disconnected"))

    def release_offer(self, node_id, ws, offer):
        with self._lock:
            conn = self._conns.get(node_id)
            if conn and conn["ws"] is ws and isinstance(offer, dict):
                conn["offer"] = offer

    def request_release(self, user_id, node_id, target):
        with self._lock:
            conn = self._conns.get(node_id)
            if not conn or conn["user_id"] != user_id:
                raise NodeError("Node offline")
            offer = conn.get("offer", {})
            if (offer.get("state") != "available" or not target or target != offer.get("target")
                    or not isinstance(offer.get("version"), str)):
                raise NodeError("Release unavailable or changed")
            if (conn.get("draining") or conn.get("interrupted_by_user")
                    or self._reservations.get(node_id) or self._desktop_lease.get(node_id)
                    or any(item["node_id"] == node_id for item in self._pending.values())):
                raise NodeError("Node busy or interrupted")
            if not self.store.node_release_start(user_id, node_id, target, offer["version"]):
                raise NodeError("Node paused, revoked, expired or updating")
            conn["draining"] = target
            self._send_ws_async(conn["ws"], {"type": "install_release", "target": target})

    def release_ready(self, node_id, ws, target, ready):
        with self._lock:
            conn = self._conns.get(node_id)
            if not conn or conn["ws"] is not ws or not target or conn.get("draining") != target:
                return False
            row = self.store.node_get(conn["user_id"], node_id)
            if (ready is not True or conn.get("interrupted_by_user") or not row
                    or row.get("paused") or row.get("revoked_at")):
                conn.pop("draining", None)
                self.store.node_release_finish(node_id, target, False)
                return False
            # Drop routing before the device fetches the offline-only ZIP.
            self.unregister(node_id, ws)
            return True

    def is_online(self, node_id: int) -> bool:
        with self._lock:
            return node_id in self._conns

    def node_status(self, node_row: dict) -> dict:
        """Annotate a stored node row with live status, leases, and reservations."""
        nid = node_row["id"]
        with self._lock:
            conn = self._conns.get(nid)
            desktop_holder = self._desktop_lease.get(nid)
            holders = sorted(self._reservations.get(nid, set()))
        if node_row.get("revoked_at"):
            status = "revoked"
        elif conn is None:
            status = "offline"
        elif node_row.get("paused") or conn.get("interrupted_by_user"):
            status = "paused"
        else:
            status = "online"
        return {
            **node_row,
            "status": status,
            "release": conn.get("offer") if conn else None,
            "update": self.store.node_release_status(nid),
            "online": conn is not None,
            "connected_at": int(conn["connected_at"]) if conn else None,
            "desktop_lease": desktop_holder,
            "reservations": holders,
        }

    def disconnect(self, user_id: int, node_id: int, code: int = 1000,
                   reason: str = "disconnected by owner") -> bool:
        ws = None
        with self._lock:
            conn = self._conns.get(node_id)
            if conn is not None and conn["user_id"] == user_id:
                ws = conn["ws"]
        self.unregister(node_id, ws=ws)
        if ws is not None:
            self._close_ws_async(ws, code, reason)
            return True
        return False

    def handle_user_interrupt(self, node_id: int, reason: str = "interrupted by local user") -> None:
        """Preempt all in-flight RPCs & desktop leases immediately when user interrupts."""
        fail_futs: list[concurrent.futures.Future] = []
        with self._lock:
            conn = self._conns.get(node_id)
            if conn is not None:
                conn["interrupted_by_user"] = True
            self._desktop_lease.pop(node_id, None)
            self._reservations.pop(node_id, None)
            for rid, item in list(self._pending.items()):
                if item["node_id"] == node_id:
                    self._pending.pop(rid, None)
                    fail_futs.append(item["future"])
        for fut in fail_futs:
            if not fut.done():
                fut.set_exception(NodeError(reason))

    def clear_user_interrupt(self, node_id: int) -> None:
        with self._lock:
            conn = self._conns.get(node_id)
            if conn is not None:
                conn["interrupted_by_user"] = False

    def push_permissions(self, node_id: int, permissions: dict, paused: bool) -> None:
        """Push updated permissions & pause state to a live node (node-side defense-in-depth)."""
        with self._lock:
            conn = self._conns.get(node_id)
            ws = conn["ws"] if conn else None
        if ws is not None:
            self._send_ws_async(ws, {
                "type": "policy_sync",
                "permissions": permissions,
                "paused": bool(paused),
            })

    # -- inbound WS frame handling --------------------------------------------

    def on_frame(self, node_id: int, frame: dict) -> None:
        """Process one JSON frame received from a connected node."""
        if not isinstance(frame, dict):
            return
        ftype = frame.get("type")
        if ftype == "pong" or ftype == "heartbeat":
            with self._lock:
                conn = self._conns.get(node_id)
                if conn is not None:
                    conn["last_pong"] = time.time()
            caps = frame.get("capabilities")
            self.store.node_touch(node_id, capabilities=caps if isinstance(caps, dict) else None)
            return
        if ftype == "user_interrupt":
            self.handle_user_interrupt(node_id, str(frame.get("reason") or "interrupted by local user"))
            return
        if ftype == "user_resume":
            self.clear_user_interrupt(node_id)
            return
        if ftype == "rpc_stream":
            rid = str(frame.get("id") or "")
            with self._lock:
                item = self._pending.get(rid)
                if item is not None and item["node_id"] == node_id:
                    chunk = str(frame.get("chunk") or "")
                    if len(item["chunks"]) < 512:
                        item["chunks"].append(chunk)
            return
        if ftype == "rpc_result":
            rid = str(frame.get("id") or "")
            with self._lock:
                item = self._pending.pop(rid, None)
            if item is None or item["node_id"] != node_id:
                return
            fut = item["future"]
            if fut.done():
                return
            if frame.get("ok"):
                res = frame.get("result")
                if item["chunks"] and isinstance(res, dict) and "stream" not in res:
                    res = dict(res)
                    res["stream"] = "".join(item["chunks"])
                fut.set_result(res)
            else:
                fut.set_exception(NodeError(str(frame.get("error") or "remote node operation failed")))

    # -- project scheduling: reservations & exclusive desktop leases ----------

    def reserve_node(self, user_id: int, node_id: int, holder: str,
                     desktop: bool = False) -> dict:
        """Reserve a remote node (and optionally its exclusive desktop lease) for a holder.

        Never silently substitutes another node or the managed sandbox: fails
        explicitly with :class:`NodeError` if offline, paused, revoked, at
        capacity, or desktop is held by another holder.
        """
        node = self.store.node_get(user_id, node_id)
        if node is None:
            raise NodeError("remote node not found")
        if node.get("revoked_at"):
            raise NodeError(f"remote node {node['name']!r} is revoked")
        if node.get("paused"):
            raise NodeError(f"remote node {node['name']!r} is paused")
        with self._lock:
            conn = self._conns.get(node_id)
            if conn is None:
                raise NodeError(f"remote node {node['name']!r} is offline")
            if conn.get("draining"):
                raise NodeError("Node updating")
            if conn.get("interrupted_by_user"):
                raise NodeError(f"remote node {node['name']!r} was interrupted by the user")
            holders = self._reservations.setdefault(node_id, set())
            limit = int(node["permissions"].get("max_concurrent") or 2)
            if holder not in holders and len(holders) >= limit:
                raise NodeError(
                    f"remote node {node['name']!r} is at capacity ({len(holders)}/{limit} active tasks)")
            if desktop:
                if not node["permissions"].get("desktop"):
                    raise NodeError(f"desktop permission is disabled on node {node['name']!r}")
                cur_desk = self._desktop_lease.get(node_id)
                if cur_desk is not None and cur_desk != holder:
                    raise NodeError(
                        f"desktop on node {node['name']!r} is currently held by {cur_desk!r}")
                self._desktop_lease[node_id] = holder
            holders.add(holder)
        return {"node_id": node_id, "holder": holder, "desktop": desktop}

    def release_node(self, node_id: int, holder: str) -> None:
        with self._lock:
            holders = self._reservations.get(node_id)
            if holders is not None:
                holders.discard(holder)
                if not holders:
                    self._reservations.pop(node_id, None)
            if self._desktop_lease.get(node_id) == holder:
                self._desktop_lease.pop(node_id, None)

    # -- authorized RPC execution ---------------------------------------------

    def _authorize(self, user_id: int, node_id: int, method: str, params: dict,
                   holder: str | None = None) -> dict:
        if method not in METHOD_CAPABILITY:
            raise NodeError(f"unsupported remote node operation {method!r}")
        perm_key, needs_desktop, _ = METHOD_CAPABILITY[method]
        node = self.store.node_get(user_id, node_id)
        if node is None:
            raise NodeError("remote node not found")
        if node.get("revoked_at"):
            raise NodeError(f"remote node {node['name']!r} is revoked; re-enrollment required")
        now = int(time.time())
        if node.get("token_expires_at") and int(node["token_expires_at"]) < now:
            raise NodeError(f"remote node {node['name']!r} credential has expired; re-enrollment required")
        if node.get("paused"):
            raise NodeError(f"remote node {node['name']!r} is paused by the owner")

        with self._lock:
            conn = self._conns.get(node_id)
            if conn is None:
                raise NodeError(f"remote node {node['name']!r} is offline")
            if conn.get("interrupted_by_user"):
                raise NodeError(f"remote node {node['name']!r} was interrupted by the local user")
            if needs_desktop:
                cur_desk = self._desktop_lease.get(node_id)
                if cur_desk is not None and holder and cur_desk != holder:
                    raise NodeError(
                        f"desktop on node {node['name']!r} is leased exclusively to {cur_desk!r}")

        perms = node["permissions"]
        if not perms.get(perm_key):
            raise NodeError(
                f"permission {perm_key!r} is disabled on node {node['name']!r}; "
                "enable it in Settings → Nodes")

        caps = node.get("capabilities") or {}
        if perm_key in caps and caps[perm_key] is False:
            raise NodeError(
                f"capability {perm_key!r} is not supported on node {node['name']!r} "
                f"({node['os']}/{node['arch']})")

        if method in ("fs.list", "fs.read", "fs.write", "file.download", "file.upload"):
            target = str((params or {}).get("path") or "")
            if not _path_allowed(target, perms.get("allowed_paths") or []):
                raise NodeError(
                    f"path {target!r} is outside allowed_paths on node {node['name']!r}")

        if method == "file.upload":
            b64 = str((params or {}).get("content_b64") or "")
            if len(b64) > int(MAX_TRANSFER_BYTES * 1.4):
                raise NodeError(f"file upload exceeds {MAX_TRANSFER_BYTES}-byte transfer limit")
            try:
                raw = base64.b64decode(b64, validate=True)
            except Exception as exc:
                raise NodeError(f"invalid base64 content: {exc}") from exc
            if len(raw) > MAX_TRANSFER_BYTES:
                raise NodeError(f"file upload exceeds {MAX_TRANSFER_BYTES}-byte transfer limit")
        return node

    def call(self, user_id: int, node_id: int, method: str, params: dict | None = None,
             timeout: float = 30.0, cancel_event: threading.Event | None = None,
             holder: str | None = None):
        """Synchronously invoke one authorized RPC on a connected remote node."""
        p = params if isinstance(params, dict) else {}
        perm_key = METHOD_CAPABILITY.get(method, ("unknown", False, False))[0]
        try:
            node = self._authorize(user_id, node_id, method, p, holder=holder)
        except NodeError as exc:
            if self.store.node_get(user_id, node_id) is not None:
                self.store.node_audit_add(user_id, node_id, method, perm_key, False, str(exc))
            raise

        with self._lock:
            conn = self._conns.get(node_id)
            if conn is None:
                raise NodeError(f"remote node {node['name']!r} is offline")
            ws = conn["ws"]
            if conn.get("draining"):
                raise NodeError("Node updating")
            req_id = uuid.uuid4().hex
            fut: concurrent.futures.Future = concurrent.futures.Future()
            self._pending[req_id] = {"node_id": node_id, "future": fut, "chunks": []}

        self._send_ws_async(ws, {
            "type": "rpc_call",
            "id": req_id,
            "method": method,
            "params": p,
            "permissions": node["permissions"],
        })

        deadline = time.monotonic() + max(1.0, float(timeout))
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    self._cancel_rpc(node_id, ws, req_id)
                    raise NodeError("remote node operation cancelled")
                rem = deadline - time.monotonic()
                if rem <= 0:
                    self._cancel_rpc(node_id, ws, req_id)
                    raise NodeError(f"remote node operation {method!r} timed out")
                try:
                    result = fut.result(timeout=min(0.15, rem))
                    self.store.node_audit_add(user_id, node_id, method, perm_key, True, "ok")
                    return result
                except concurrent.futures.TimeoutError:
                    continue
        except NodeError as exc:
            self.store.node_audit_add(user_id, node_id, method, perm_key, False, str(exc))
            raise
        finally:
            with self._lock:
                self._pending.pop(req_id, None)

    def _cancel_rpc(self, node_id: int, ws, req_id: str) -> None:
        with self._lock:
            self._pending.pop(req_id, None)
        self._send_ws_async(ws, {"type": "rpc_cancel", "id": req_id})

    def _send_ws_async(self, ws, payload: dict) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        async def _go():
            try:
                await ws.send_json(payload)
            except Exception:
                pass
        asyncio.run_coroutine_threadsafe(_go(), loop)

    def _close_ws_async(self, ws, code: int, reason: str) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        async def _go():
            try:
                await ws.close(code=code, reason=reason[:120])
            except Exception:
                pass
        asyncio.run_coroutine_threadsafe(_go(), loop)
