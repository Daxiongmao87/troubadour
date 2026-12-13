"""Live remote execution node broker: multiplexed WS RPC, leases, authz (#80).

Owns active outbound WebSocket sessions from cross-platform remote nodes,
enforces server-side authorization (ownership, revocation, expiry, pause,
capability, allowed-paths, bounded transfers), manages project reservations
and exclusive desktop leases, supports immediate user interruption and
per-call cancellation, and never silently falls back to another execution
environment.

How long a call may take belongs to the caller: the declared duration is the
wait, bounded by the ceiling the node advertises and the operator's
``TROUBADOUR_NODE_RPC_MAX_S``, and an abandoned command is reported with the
disposition the node actually observed (#296).
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import math
import posixpath
import re
import threading
import time
import uuid

# Release offers are node-reported and shown verbatim in Settings; validate
# and normalize them before storing (issue #138).
_OFFER_STATES = {"manual", "current", "available", "unpublished", "incompatible", "unavailable"}
_SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_TARGET_RE = re.compile(r"^[a-f0-9]{64}$")
_OFFER_NOTES_MAX = 65536  # mirrors the signed release manifest cap

from . import config

#: Bounded file-transfer payload limit (10 MiB raw bytes).
MAX_TRANSFER_BYTES = 10 * 1024 * 1024

#: The ceiling a Troubadour node puts on a declared command timeout
#: (``nodes/troubadour_node/handlers.py: MAX_COMMAND_TIMEOUT_S``). A node says so
#: itself through the ``timeout_max_s`` capability; a node that predates #296 does
#: not, so the broker assumes the ceiling every node actually enforces rather than
#: inventing a shorter wait that would abandon a command the node may still run.
ASSUMED_NODE_TIMEOUT_CEILING_S = 300.0

#: What a caller may add to the duration it declared before the broker reports a
#: timeout. It covers the node's own teardown and nothing else: terminate, then
#: kill, waiting ``TERMINATE_GRACE_S`` and ``KILL_GRACE_S`` (2 s each) for the exit
#: the node then reports, plus a round trip for that report. It is not a work
#: budget and never was: the work's budget is the number the caller declared.
RPC_TIMEOUT_GRACE_S = 5.0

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
    "desktop.input": ("desktop_control", True, True),
}


class NodeError(RuntimeError):
    """Explicit failure talking to or authorizing a remote execution node."""


def _declared_seconds(value, label: str) -> float | None:
    """A declared duration as seconds: a positive number, or None for none.

    0 means "nothing declared" and falls through to the node's own default, which
    is what ``handlers.py`` has always done with ``float(p.get("timeout") or 60)``.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise NodeError(f"{label} must be a number of seconds, got {value!r}")
    try:
        # A model that writes "120" means the same thing as 120, and the node has
        # always taken float(params["timeout"]), so a numeric string is read.
        seconds = float(value)
    except (TypeError, ValueError):
        raise NodeError(f"{label} must be a number of seconds, got {value!r}") from None
    if not math.isfinite(seconds):
        raise NodeError(f"{label} must be a finite number of seconds, got {value!r}")
    if seconds < 0:
        raise NodeError(f"{label} must be a non-negative number of seconds, got {value!r}")
    return seconds if seconds > 0 else None


def declared_timeout(params: dict | None = None, explicit: float | None = None) -> float | None:
    """How long the caller says this one call may take, or None if it said nothing.

    The two channels mean the same thing, so the longer intent wins rather than one
    quietly overriding the other: ``params.timeout`` is the number the node itself
    honours, and the ``timeout`` argument is the same declaration made by a
    programmatic caller (#296: neither reached the broker's own 30 s default).
    """
    wants = [_declared_seconds(explicit, "timeout"),
             _declared_seconds((params or {}).get("timeout"), "params.timeout")]
    known = [w for w in wants if w is not None]
    return max(known) if known else None


def node_timeout_ceiling(capabilities: dict | None) -> float:
    """The most this node will run one command for, as the node advertises it."""
    advertised = (capabilities or {}).get("timeout_max_s")
    if (isinstance(advertised, (int, float)) and not isinstance(advertised, bool)
            and math.isfinite(float(advertised)) and float(advertised) > 0):
        return float(advertised)
    return ASSUMED_NODE_TIMEOUT_CEILING_S


def rpc_timeout_policy(capabilities: dict | None, broker_max_s: float = 0.0) -> dict:
    """What one call to this node may declare, and where that limit comes from.

    The effective ceiling is the minimum of what the node allows and what this
    server's operator allows (0 = no ceiling of the server's own). It is returned
    rather than kept internal so ``env.list`` can hand it to the caller instead of
    the caller having to read it out of source (#296, acceptance criterion 5).
    """
    node_max = node_timeout_ceiling(capabilities)
    broker_max = float(broker_max_s or 0.0)
    limit = min(node_max, broker_max) if broker_max > 0 else node_max
    where = f"node ceiling {node_max:g}s"
    if broker_max > 0:
        where += f", TROUBADOUR_NODE_RPC_MAX_S {broker_max:g}s"
    return {
        "max_timeout_s": limit,
        "node_max_timeout_s": node_max,
        "broker_max_timeout_s": broker_max,
        "grace_s": RPC_TIMEOUT_GRACE_S,
        "undeclared_timeout_s": limit + RPC_TIMEOUT_GRACE_S,
        "policy": f"min({where}) = {limit:g}s, plus {RPC_TIMEOUT_GRACE_S:g}s to stop the command",
    }


def resolve_rpc_wait(declared: float | None, capabilities: dict | None,
                     broker_max_s: float = 0.0,
                     node_name: str = "") -> tuple[float, dict]:
    """(how long the broker will wait, the policy it derived that from).

    A declared timeout is the wait, up to the ceiling; above the ceiling the call
    is refused here, the moment it is made, naming the requested and the permitted
    number - not after the wait ran out as though the command had hung.
    """
    policy = rpc_timeout_policy(capabilities, broker_max_s)
    limit = policy["max_timeout_s"]
    if declared is None:
        return policy["undeclared_timeout_s"], policy
    if declared > limit:
        broker_binds = (policy["broker_max_timeout_s"] > 0
                        and policy["broker_max_timeout_s"] <= policy["node_max_timeout_s"])
        hint = (f", or raise TROUBADOUR_NODE_RPC_MAX_S to at least {declared:g}s"
                if broker_binds else
                ", or raise the node's MAX_COMMAND_TIMEOUT_S")
        raise NodeError(
            f"timeout {declared:g}s is more than node {node_name!r} may take: the permitted "
            f"maximum is {limit:g}s ({policy['policy']}). Ask for {limit:g}s or less"
            + hint + ".")
    return declared + RPC_TIMEOUT_GRACE_S, policy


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

    def __init__(self, store, rpc_max_s: float | None = None):
        self.store = store
        #: The server's own ceiling on one call, 0 for none of its own; the node's
        #: advertised ceiling still applies (`TROUBADOUR_NODE_RPC_MAX_S`).
        self.rpc_max_s = float(config.NODE_RPC_MAX_S if rpc_max_s is None
                               else rpc_max_s)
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
                    item["source"] = "disconnect"
                    self._pending.pop(rid, None)
                    fail_futs.append(item["future"])
        for fut in fail_futs:
            if not fut.done():
                fut.set_exception(NodeError("remote node disconnected"))

    def release_offer(self, node_id, ws, offer):
        with self._lock:
            conn = self._conns.get(node_id)
            if not (conn and conn["ws"] is ws):
                return
            if not isinstance(offer, dict) or offer.get("state") not in _OFFER_STATES:
                conn["offer"] = {"state": "incompatible"}
                self._schedule_release(conn["user_id"], node_id, conn["offer"])
                return
            state = offer["state"]
            if state != "available":
                conn["offer"] = {"state": state}
                self._schedule_release(conn["user_id"], node_id, conn["offer"])
                return
            version, target, notes = offer.get("version"), offer.get("target"), offer.get("notes")
            if (not isinstance(version, str) or not _SEMVER_RE.fullmatch(version)
                    or not isinstance(target, str) or not _TARGET_RE.fullmatch(target)
                    or not isinstance(notes, str) or len(notes) > _OFFER_NOTES_MAX):
                conn["offer"] = {"state": "incompatible"}
                self._schedule_release(conn["user_id"], node_id, conn["offer"])
                return
            conn["offer"] = {"state": state, "version": version,
                             "target": target, "notes": notes}
            self._schedule_release(conn["user_id"], node_id, conn["offer"])

    def set_automatic(self, user_id, node_id, enabled):
        with self._lock:
            conn = self._conns.get(node_id)
            offer = conn.get("offer") if conn else None
            self.store.node_set_policy(user_id, node_id, enabled, queued=not bool(offer))
            if enabled and offer:
                self._schedule_release(user_id, node_id, offer)

    def _schedule_release(self, user_id, node_id, offer):
        # Called under the same lock as reservations and manual requests.
        policy = self.store.node_policy(node_id)
        if not policy["automatic"]:
            return
        job = self.store.node_release_status(node_id)
        if job.get("phase") == "installing":
            return
        if (offer.get("state") != "available" or not isinstance(offer.get("target"), str)
                or job.get("target") == offer.get("target")):
            if policy["queued"] and offer.get("state") != "unavailable":
                self.store.node_set_policy(user_id, node_id, True)
            return
        try:
            self.request_release(user_id, node_id, offer["target"])
        except NodeError:
            if not policy["queued"]:
                self.store.node_set_policy(user_id, node_id, True, queued=True)
            return
        self.store.node_audit_add(user_id, node_id, "node.release", "admin", True, "automatic")

    def confirm_release_hello(self, node_id, ws, frame, user_id):
        """Finish an installing update only on a fresh connection's hello.

        The connection that was told to install is still marked ``draining``
        until release_ready unregisters it; a hello sent on that same
        connection must not self-report success.
        """
        with self._lock:
            conn = self._conns.get(node_id)
            if not conn or conn["ws"] is not ws or conn.get("draining"):
                return False
            pending = self.store.node_release_status(node_id)
            if pending.get("phase") != "installing":
                return False
            healthy = (frame.get("update_error") != pending["target"]
                       and frame.get("installed_digest") == pending["target"]
                       and frame.get("version") == pending["version"]
                       and isinstance(frame.get("capabilities"), dict)
                       and bool(frame["capabilities"]))
            self.store.node_release_finish(node_id, pending["target"], healthy)
            self.store.node_audit_add(user_id, node_id, "node.release", "admin", healthy,
                                      "verified reconnect" if healthy else "target not running")
            return True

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
            release_busy = any(item["node_id"] == nid for item in self._pending.values())
        if node_row.get("revoked_at"):
            status = "revoked"
        elif conn is None:
            status = "offline"
        elif node_row.get("paused") or conn.get("interrupted_by_user"):
            status = "paused"
        else:
            status = "online"
        policy = self.store.node_policy(nid)
        update = self.store.node_release_status(nid)
        if update.get("phase") == "installing":
            policy["queued"] = False
        elif status == "offline" and policy["automatic"]:
            policy["queued"] = True
        return {
            **node_row,
            "status": status,
            "release": conn.get("offer") if conn else None,
            "release_busy": release_busy,
            "update": update,
            "update_policy": policy,
            "online": conn is not None,
            "connected_at": int(conn["connected_at"]) if conn else None,
            "desktop_lease": desktop_holder,
            "reservations": holders,
        }

    def timeout_policy(self, node_row: dict) -> dict:
        """What one call to this node may declare as its timeout, and why."""
        return rpc_timeout_policy((node_row or {}).get("capabilities"), self.rpc_max_s)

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
                conn.pop("observation", None)
                conn.pop("screen_call", None)
            self._desktop_lease.pop(node_id, None)
            self._reservations.pop(node_id, None)
            for rid, item in list(self._pending.items()):
                if item["node_id"] == node_id:
                    item["source"] = "disconnect"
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
            if conn:
                conn.pop("observation", None)
                conn.pop("screen_call", None)
            cancelled = []
            for rid, item in list(self._pending.items()):
                op = item.get("method")
                if item["node_id"] != node_id or op not in ("desktop.screenshot", "desktop.input"):
                    continue
                if paused or not permissions.get("desktop") or (
                        op == "desktop.input" and not permissions.get("desktop_control")):
                    self._pending.pop(rid)
                    cancelled.append((rid, item["future"]))
            if not permissions.get("desktop"):
                self._desktop_lease.pop(node_id, None)
        for rid, future in cancelled:
            if not future.done():
                future.set_exception(NodeError("desktop permission withdrawn"))
            if ws is not None:
                self._send_ws_async(ws, {"type": "rpc_cancel", "id": rid})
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
                item = self._pending.get(rid)
                if item is None or item["node_id"] != node_id:
                    return
                self._pending.pop(rid)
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
                if item.get("method") == "desktop.input":
                    fut.set_exception(NodeError("Action unconfirmed. Inspect the screen before retrying."))
                elif item.get("method") == "desktop.screenshot":
                    fut.set_exception(NodeError("Node could not capture the requested screen."))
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
                if conn.get("observation", (holder,))[0] != holder:
                    conn.pop("observation", None)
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
        if method == "desktop.input" and (
                not perms.get("desktop") or caps.get("desktop_control") is not True
                or caps.get("desktop") is not True):
            raise NodeError("Desktop control requires an interactive session with screen sharing")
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
             timeout: float | None = None, cancel_event: threading.Event | None = None,
             holder: str | None = None):
        """Synchronously invoke one authorized RPC on a connected remote node.

        How long the call may take is the caller's decision, not the broker's:
        ``params.timeout`` - the same number the node honours - or the ``timeout``
        argument declares it, and the broker waits that long plus a grace for the
        node to stop the command and report what it did. A declaration above the
        node's ceiling is refused before anything is sent (#296: this used to wait
        a hardcoded 30 s that nothing on the call path could raise, so the
        declared number was inert and any long command reported a timeout).
        """
        p = params if isinstance(params, dict) else {}
        perm_key = METHOD_CAPABILITY.get(method, ("unknown", False, False))[0]
        try:
            node = self._authorize(user_id, node_id, method, p, holder=holder)
            declared = declared_timeout(p, timeout)
            wait_s, policy = resolve_rpc_wait(declared, node.get("capabilities"),
                                              self.rpc_max_s, node["name"])
            if declared is not None:
                p_timeout = _declared_seconds(p.get("timeout"), "params.timeout")
                if p_timeout is None or p_timeout < declared:
                    p = {**p, "timeout": declared}
        except NodeError as exc:
            if self.store.node_get(user_id, node_id) is not None:
                self.store.node_audit_add(user_id, node_id, method, perm_key, False, str(exc))
            raise

        with self._lock:
            conn = self._conns.get(node_id)
            if conn is None:
                raise NodeError(f"remote node {node['name']!r} is offline")
            if method in ("desktop.screenshot", "desktop.input"):
                if not holder or self._desktop_lease.get(node_id) != holder:
                    raise NodeError("desktop access requires the active chat's desktop lease")
                node = self._authorize(user_id, node_id, method, p, holder=holder)
                observed = conn.pop("observation", None)
                if method == "desktop.input" and (
                        not observed or observed[:2] != (holder, p.get("screen"))):
                    raise NodeError("The desktop changed. Request another screenshot.")
            ws = conn["ws"]
            if conn.get("draining"):
                raise NodeError("Node updating")
            req_id = uuid.uuid4().hex
            if method in ("desktop.screenshot", "desktop.input"):
                conn["screen_call"] = req_id
            fut: concurrent.futures.Future = concurrent.futures.Future()
            pending_item = {"node_id": node_id, "method": method, "future": fut,
                            "chunks": [], "source": "node"}
            self._pending[req_id] = pending_item

        self._send_ws_async(ws, {
            "type": "rpc_call",
            "id": req_id,
            "method": method,
            "params": p,
            "permissions": node["permissions"],
        })

        started = time.monotonic()
        deadline = started + wait_s
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    kind, detail = self._abandon(node_id, ws, req_id, fut, pending_item)
                    if kind == "completed":
                        why = "the node reported the command had already finished"
                    elif kind == "reported":
                        why = f"the node reported: {detail}"
                    else:
                        why = ("the node did not answer the cancel, so the remote command "
                               "may still be running on it")
                    raise NodeError(f"remote node operation {method!r} cancelled; {why}")
                rem = deadline - time.monotonic()
                if rem <= 0:
                    waited = time.monotonic() - started
                    kind, detail = self._abandon(node_id, ws, req_id, fut, pending_item)
                    if kind == "completed":
                        # The command finished while the broker was waiting for it
                        # to be stopped. Completed work is handed back, not dropped.
                        self.store.node_audit_add(
                            user_id, node_id, method, perm_key, True,
                            f"ok after {waited:.0f}s, past the "
                            f"{wait_s - RPC_TIMEOUT_GRACE_S:g}s the node was allowed")
                        return detail
                    if kind == "reported":
                        # The node saw the command and says how it ended; that is
                        # the disposition, so it is the message.
                        raise NodeError(
                            f"remote node operation {method!r} timed out after "
                            f"{waited:.0f}s; the node reported: {detail}")
                    raise NodeError(
                        f"remote node operation {method!r} timed out after {waited:.0f}s "
                        f"(this node allows at most {policy['max_timeout_s']:g}s, plus "
                        f"{policy['grace_s']:g}s to stop what it started). It was told to "
                        f"cancel and did not answer within {RPC_TIMEOUT_GRACE_S:g}s, so the "
                        "remote command may still be running on the node - inspect it "
                        "before retrying.")
                try:
                    result = fut.result(timeout=min(0.15, rem))
                    if method in ("desktop.screenshot", "desktop.input"):
                        from agentcore.node_frame import decode
                        result = decode(node_id, result)
                        self._authorize(user_id, node_id, method, p, holder=holder)
                        with self._lock:
                            if (self._conns.get(node_id) is not conn or not holder
                                    or conn.get("screen_call") != req_id
                                    or self._desktop_lease.get(node_id) != holder
                                    or (cancel_event is not None and cancel_event.is_set())):
                                raise NodeError("desktop session ended before delivery")
                            if method == "desktop.input":
                                prior = p["screen"]
                                if (not result.screen or result.screen["frame_id"] == prior["frame_id"]
                                        or observed[2:] != (result.width, result.height)
                                        or any(prior[k] != result.screen[k] for k in prior if k != "frame_id")):
                                    raise NodeError("Action unconfirmed. Inspect the screen before retrying.")
                            elif "display" in p and (not result.screen or result.screen["display"] != p["display"]):
                                raise NodeError("Selected display was not returned.")
                            if result.screen:
                                conn["observation"] = (holder, result.screen, result.width, result.height)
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

    def _abandon(self, node_id: int, ws, req_id: str,
                 fut: concurrent.futures.Future,
                 pending_item: dict) -> tuple[str, object]:
        """Cancel an in-flight RPC and hold its slot open for the node's answer.

        The node is the only party that can see the remote process, so the broker
        keeps the request registered for one grace period to hear what became of it
        rather than asserting a disposition it never observed. Returns
        ``("completed", result)``, ``("reported", what the node said)``, or
        ``("unconfirmed", "")`` when the node stayed silent or disconnected.
        """
        self._send_ws_async(ws, {"type": "rpc_cancel", "id": req_id})
        if not fut.done():
            with self._lock:
                if req_id not in self._pending and not fut.done():
                    return "unconfirmed", ""
        try:
            return "completed", fut.result(timeout=RPC_TIMEOUT_GRACE_S)
        except concurrent.futures.TimeoutError:
            with self._lock:
                self._pending.pop(req_id, None)
            return "unconfirmed", ""
        except Exception as exc:
            if pending_item.get("source") == "disconnect" or not self.is_online(node_id):
                return "unconfirmed", ""
            return "reported", str(exc)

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
