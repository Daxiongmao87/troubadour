"""Common execution-environment abstraction for managed sandbox & remote nodes (#80).

Provides one uniform discovery & explicit-targeting surface across:
* ``ManagedSandboxEnv`` — Troubadour's isolated Linux desktop container
* ``RemoteNodeEnv`` — a user's own Windows, macOS, or Linux machine connected
  over outbound authenticated WebSocket RPC

Strict non-substitution invariant: targeting a remote node NEVER silently falls
back to the managed sandbox (or another node) when the target is offline,
paused, revoked, at capacity, or missing a required permission.
"""
from __future__ import annotations

import json

from server.node_broker import METHOD_CAPABILITY, NodeError

from . import node_frame

READ_OPS = frozenset(m for m, (_, _, is_w) in METHOD_CAPABILITY.items() if not is_w)

SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "env.list",
            "description": ("List managed sandbox and authorized remote nodes (OS, status, "
                            "perms, leases, timeouts)."),
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "node.exec",
            # Tool schema text is paid for on every request, so this says the
            # timeout contract in one clause and docs/remote-nodes.md carries the
            # rest (#296: the number was inert, and nothing said so).
            "description": ("Run one op on an authorized remote node "
                            "(sysinfo/fs/file/shell/app/desktop); params is an object, e.g. "
                            "shell takes {cmd:'...'}; params.timeout is the "
                            "seconds it gets, up to env.list timeouts.max_timeout_s. "
                            "desktop.screenshot takes optional display; after observing "
                            "a control-enabled node, send one desktop.input {frame_id, "
                            "action:'click', x, y} (preview pixels) or {frame_id, "
                            "action:'type', text} next."),
            "parameters": {
                "type": "object",
                "required": ["node_id", "op"],
                "additionalProperties": False,
                "properties": {
                    "node_id": {"type": "integer"},
                    "op": {"type": "string"},
                    "params": {"type": "object"},
                },
            },
        },
    },
]

NAMES = {s["function"]["name"] for s in SCHEMAS}


def tool_class(name: str, args: dict) -> str:
    if name == "env.list":
        return "read"
    op = str((args or {}).get("op") or "").strip()
    if op in ("desktop.screenshot", "desktop.input"):
        return "sensitive-write"
    return "read" if op in READ_OPS else "write"


class ExecutionEnvironment:
    """Common interface for sandbox and remote execution targets."""

    def describe(self) -> dict:
        raise NotImplementedError


class ManagedSandboxEnv(ExecutionEnvironment):
    """Managed per-user Linux sandbox container."""

    def __init__(self, user_id: int, sandbox):
        self.user_id = user_id
        self.sandbox = sandbox

    def describe(self) -> dict:
        status = "unknown"
        if self.sandbox is not None and hasattr(self.sandbox, "status"):
            try:
                st = self.sandbox.status(self.user_id)
                status = "online" if st.get("running") else "stopped"
            except Exception:
                status = "unknown"
        return {
            "id": "sandbox",
            "kind": "sandbox",
            "name": "Managed Linux Sandbox",
            "os": "linux",
            "arch": "container",
            "status": status,
            "capabilities": {
                "sysinfo": True,
                "fs_read": True,
                "fs_write": True,
                "shell_readonly": True,
                "shell": True,
                "desktop": True,
            },
        }


class RemoteNodeEnv(ExecutionEnvironment):
    """Explicitly targeted remote execution node owned by ``user_id``."""

    def __init__(self, user_id: int, node_row: dict, broker):
        self.user_id = user_id
        self.node_row = node_row
        self.broker = broker

    def describe(self) -> dict:
        st = self.broker.node_status(self.node_row) if self.broker else self.node_row
        return {
            "id": f"node:{st['id']}",
            "node_id": st["id"],
            "kind": "remote_node",
            "name": st["name"],
            "os": st["os"],
            "arch": st["arch"],
            "status": st.get("status", "offline"),
            "capabilities": st.get("capabilities") or {},
            "permissions": st.get("permissions") or {},
            "desktop_lease": st.get("desktop_lease"),
            "reservations": st.get("reservations") or [],
            # #296: what a node.exec on this node may declare as params.timeout,
            # so the limit is something the caller reads instead of guesses.
            "timeouts": (self.broker.timeout_policy(st)
                         if self.broker is not None else None),
        }

    def run(self, op: str, params: dict | None = None, cancel_event=None,
            holder: str | None = None):
        """One RPC. ``params.timeout`` is the declared duration and the broker
        honours it (#296), so nothing is passed here to overrule it."""
        if self.broker is None:
            raise NodeError("remote node broker is not active")
        return self.broker.call(
            self.user_id,
            self.node_row["id"],
            op,
            params or {},
            cancel_event=cancel_event,
            holder=holder,
        )


def list_environments(user_id: int, store, sandbox=None, broker=None) -> list[dict]:
    """Return unified discovery list: managed sandbox + all owner's remote nodes."""
    envs = [ManagedSandboxEnv(user_id, sandbox).describe()]
    if store is not None and hasattr(store, "nodes_list"):
        for row in store.nodes_list(user_id):
            envs.append(RemoteNodeEnv(user_id, row, broker).describe())
    return envs


def resolve_environment(user_id: int, target, store, sandbox=None, broker=None) -> ExecutionEnvironment:
    """Explicitly resolve ``'sandbox'`` or ``'node:<id>'`` / integer ``node_id``."""
    if target in ("sandbox", None):
        return ManagedSandboxEnv(user_id, sandbox)
    if isinstance(target, int) and not isinstance(target, bool):
        nid = target
    elif isinstance(target, str) and target.startswith("node:"):
        try:
            nid = int(target.split(":", 1)[1])
        except ValueError as exc:
            raise NodeError(f"invalid remote node target {target!r}") from exc
    else:
        raise NodeError(f"unknown execution environment target {target!r}")
    row = store.node_get(user_id, nid) if store is not None else None
    if row is None:
        raise NodeError(f"remote node {nid} not found (will not substitute sandbox)")
    return RemoteNodeEnv(user_id, row, broker)


def execute(name: str, args: dict, user_id: int, store, sandbox, cfg: dict) -> tuple[bool, str | node_frame.Frame]:
    broker = (cfg or {}).get("_node_broker")
    if broker is None:
        try:
            from server.deps import node_broker as _default_broker
            broker = _default_broker
        except Exception:
            broker = None
    if name == "env.list":
        return True, json.dumps(list_environments(user_id, store, sandbox, broker), ensure_ascii=False)
    a = args if isinstance(args, dict) else {}
    nid = a.get("node_id")
    op = str(a.get("op") or "").strip()
    if isinstance(nid, bool) or not isinstance(nid, int) or nid < 1:
        return False, "node_id must be a positive integer"
    if op not in METHOD_CAPABILITY:
        return False, f"unsupported node op {op!r}"
    # #308: models sometimes pass the shell command itself as `params`; the node
    # then reports a bare "cmd is required". Accept the bare string for the shell
    # ops and name the expected shape for anything else that is not an object.
    raw = a.get("params")
    if isinstance(raw, str) and op in ("shell", "shell.readonly"):
        a = {**a, "params": {"cmd": raw}}
    elif raw is not None and not isinstance(raw, dict):
        return False, "params must be an object, e.g. {\"cmd\": \"ls\"} for op shell"
    holder = (cfg or {}).get("_desktop_holder") or (
        f"project:{cfg['_project']}" if (cfg or {}).get("_project") else f"chat:{user_id}"
    )
    cancel_ev = (cfg or {}).get("_stop")
    try:
        env = resolve_environment(user_id, nid, store, sandbox, broker)
        assert isinstance(env, RemoteNodeEnv)
        if op in ("desktop.screenshot", "desktop.input"):
            if (env.node_row.get("capabilities") or {}).get("desktop") is False:
                return False, "Desktop is not supported on the selected node."
            if not cfg.get("_approved_frame"):
                return False, "Screen sharing requires one-time approval in a live chat."
            if broker is None:
                return False, "remote node broker is not active"
            params = a.get("params", {})
            if op == "desktop.input":
                prior = cfg.get("_observed_node")
                if not isinstance(prior, node_frame.Frame):
                    return False, "Inspect this desktop first in a separate request."
                params = prior.command(nid, params)
            elif (not isinstance(params, dict) or set(params) - {"display"}
                  or ("display" in params and (not isinstance(params["display"], str) or not params["display"]))):
                return False, "Select one display by name."
            holder = f"chat:{cfg['_chat_id']}"
            broker.reserve_node(user_id, nid, holder, desktop=True)
            try:
                if cfg.get("_standing_frame") and not store.screen_grant_check(user_id, a, cfg):
                    return False, "Standing screen approval was withdrawn."
                result = env.run(op, params, cancel_event=cancel_ev, holder=holder)
                if cfg.get("_standing_frame") and not store.screen_grant_check(user_id, a, cfg):
                    return False, "Standing screen approval was withdrawn; frame discarded. Input may have completed."
                return True, result
            finally:
                broker.release_node(nid, holder)
        res = env.run(op, a.get("params") or {}, cancel_event=cancel_ev, holder=holder)
        return True, json.dumps(res, ensure_ascii=False)
    except NodeError as exc:
        return False, str(exc)
