"""#296: the timeout you pass to a remote node call is the time you get.

On `origin/main` f3f2be3 `node.exec` accepted `params.timeout` and the node
honoured up to 300 s of it, while the broker waited a hardcoded 30 s that nothing
on the call path could raise. Measured there, same node, same op::

    {"cmd": "sleep 20; echo OK20", "timeout": 120} -> ok=True
    {"cmd": "sleep 45; echo OK45", "timeout": 120} -> remote node operation 'shell' timed out

Two independent timeouts on one request, and the shorter, non-configurable one
always won. This suite is red on that commit for exactly that mechanism and pins
what replaces it:

1. a command longer than the old default finishes when the caller declares the
   time it needs (the A/B above, inverted);
2. a timeout above what the node permits is refused at the moment of the call,
   naming the requested and the permitted value, and nothing is sent to the node;
3. a call that declares no timeout is unchanged for fast ops, and its ceiling
   comes from the node, not from a 30 s default;
4. an abandoned command is reported as it really ended - terminated, or still
   running with its pid - derived from the node rather than asserted;
5. the effective ceiling (the minimum of the node's and the server's) is
   discoverable through `env.list`;
6. negative controls: a command that genuinely hangs past the timeout it asked
   for still fails inside that window plus a grace, and leaks no process -
   including a grandchild it backgrounded. A fix that made every timeout succeed
   would pass nothing here.

Run alone: `python3 tests/test_node_timeout.py` (no browser needed).
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("TROUBADOUR_ENV_FILE", "")
_TMP = tempfile.mkdtemp(prefix="tbnode296-")
os.environ.setdefault("TROUBADOUR_DB_PATH", f"{_TMP}/d.db")
os.environ.setdefault("TROUBADOUR_SANDBOX_ROOT", f"{_TMP}/sand")
os.environ.setdefault("TROUBADOUR_UPLOAD_ROOT", f"{_TMP}/up")
os.environ.setdefault("TROUBADOUR_SEARCH", "off")
os.environ.setdefault("TROUBADOUR_CRON_ENABLED", "false")
os.environ.setdefault("TROUBADOUR_NIGHTLY_ENABLED", "false")
os.environ.setdefault("TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS", "127.0.0.1,localhost")
os.environ.setdefault("TROUBADOUR_NODE_FILE_KEYSTORE", "1")
os.environ["TROUBADOUR_NODE_RPC_MAX_S"] = "0"   # pin the shipped default regardless of caller env

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "nodes"))

from server import config, deps  # noqa: E402
from server.db import Store  # noqa: E402
from server.node_broker import (ASSUMED_NODE_TIMEOUT_CEILING_S, NodeBroker,  # noqa: E402
                                NodeError, node_timeout_ceiling)
from agentcore import exec_env, tools  # noqa: E402
from troubadour_node import handlers  # noqa: E402
from troubadour_node.client import NodeDaemon  # noqa: E402
from troubadour_node.keystore import NodeKeystore  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
#: What the shipped node clamps a declared timeout to (`handlers.py`), and the
#: grace the broker may add to a declared timeout before reporting a disposition
#: it did not observe itself.
NODE_CEILING_S = 300.0
GRACE_S = 5.0
PERMS = {"sysinfo": True, "fs_read": True, "fs_write": True, "file_transfer": True,
         "shell_readonly": True, "shell": True, "app_launch": False, "desktop": False}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}".rstrip(), flush=True)


def skip(name: str, why: str) -> None:
    print(f"SKIP {name} [{why}]", flush=True)


def unique_sleep(base: float) -> str:
    """A `sleep` duration no other process on this host will be running.

    The leak checks look for the command by its command line, and a host under
    test has other shells whose command line happens to mention `sleep 20` (the
    terminal that started the suite, another suite). A duration with two random
    decimals exists nowhere but in the command this check just ran.
    """
    return f"sleep {base + random.uniform(0.01, 0.99):.2f}"


def live_processes(pattern: str) -> list[str]:
    """Every running process whose command line contains ``pattern``."""
    if not Path("/proc").is_dir():
        return []
    out = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            state = (entry / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        if pattern in raw and state != "Z":
            out.append(f"{entry.name}:{raw.strip()}")
    return out


class SimNode:
    """One connected node without a socket.

    It answers through the broker's real frame entry point and runs the real
    node-side handlers, so a check here exercises the code a socket would carry:
    only the transport is stood in for.
    """

    def __init__(self, node_id: int, mode: str = "exec", answer_after: float = 0.0):
        self.node_id = node_id
        # exec: run the real handlers. silent: go dead mid-command.
        # finish_late: ignore the cancel and bring back the finished work.
        self.mode = mode
        self.answer_after = answer_after
        self.broker: NodeBroker | None = None
        self.sent: list[dict] = []
        self.cancels: dict[str, threading.Event] = {}
        self.lock = threading.Lock()

    async def send_json(self, payload: dict) -> None:   # called on the broker's loop
        self._on_frame(payload)

    def _on_frame(self, payload: dict) -> None:
        with self.lock:
            self.sent.append(dict(payload))
        if payload.get("type") == "rpc_call":
            if self.mode != "silent":
                threading.Thread(target=self._run, args=(payload,), daemon=True).start()
        elif payload.get("type") == "rpc_cancel":
            ev = self.cancels.get(str(payload.get("id")))
            if ev is not None and self.mode != "finish_late":
                ev.set()

    def call_frames(self) -> list[dict]:
        with self.lock:
            return [f for f in self.sent if f.get("type") == "rpc_call"]

    def _reply(self, rid: str, **frame: object) -> None:
        assert self.broker is not None
        self.broker.on_frame(self.node_id, dict(frame, type="rpc_result", id=rid))

    def _run(self, call: dict) -> None:
        rid = str(call.get("id"))
        ev = threading.Event()
        self.cancels[rid] = ev
        try:
            if self.mode == "finish_late":
                ev.wait(self.answer_after)     # the cancel is ignored: the work finishes
                self._reply(rid, ok=True, result={"finished_anyway": True})
                return
            try:
                res = handlers.execute_rpc(
                    str(call.get("method") or ""), dict(call.get("params") or {}),
                    dict(call.get("permissions") or PERMS), cancel_event=ev)
            except Exception as exc:            # the node reports its own failure
                self._reply(rid, ok=False, error=str(exc))
                return
            self._reply(rid, ok=True, result=res)
        finally:
            self.cancels.pop(rid, None)


def enroll(store: Store, name: str, capabilities: dict, allowed_paths: list[str]) -> tuple[int, int]:
    """A node row owned by its own account, with the shell permission granted."""
    uid = store.create_user(f"{name.lower().replace(' ', '-')}@example.test", "secret-296")
    st = store.node_enroll_start(f"dev-{name}", name, "linux", "x86_64",
                                 capabilities=capabilities)
    store.node_enroll_approve(uid, st["user_code"])
    polled = store.node_enroll_poll(st["enroll_id"], f"dev-{name}")
    store.node_update(uid, polled["node_id"], {"permissions": dict(
        PERMS, allowed_paths=allowed_paths)})
    store.node_touch(polled["node_id"], capabilities=capabilities)
    return uid, polled["node_id"]


def broker_with_loop(store: Store, uid: int, node_id: int, node: SimNode) -> NodeBroker:
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    broker = NodeBroker(store)
    broker.bind_loop(loop)
    node.broker = broker
    broker.register(node_id, uid, node)
    return broker


def call(broker: NodeBroker, uid: int, nid: int, op: str, params: dict | None = None,
         timeout: float | None = None,
         cancel_event: threading.Event | None = None) -> tuple[bool, str, float]:
    t0 = time.monotonic()
    try:
        res = broker.call(uid, nid, op, params or {}, timeout=timeout,
                          cancel_event=cancel_event)
        return True, json.dumps(res, ensure_ascii=False), time.monotonic() - t0
    except NodeError as exc:
        return False, str(exc), time.monotonic() - t0


def test_broker_honours_the_declared_timeout():
    """The call path, with the real node handlers behind a simulated connection."""
    tmp = Path(tempfile.mkdtemp(prefix="tbnode296-unit-"))
    store = Store(str(tmp / "b.db"))
    uid, nid = enroll(store, "Sim Box", {"sysinfo": True, "shell": True,
                                         "timeout_max_s": NODE_CEILING_S}, [str(tmp)])
    node = SimNode(nid)
    broker = broker_with_loop(store, uid, nid, node)

    # AC3: nothing declared, fast op - unchanged.
    ok, msg, el = call(broker, uid, nid, "sysinfo")
    check("#296 a call with no declared timeout still returns a fast op (sysinfo unchanged)",
          ok and "cpu_count" in msg, f"elapsed={el:.2f}s {msg[:80]}")

    target = tmp / "note.txt"
    ok_w, _, _ = call(broker, uid, nid, "fs.write", {"path": str(target), "content": "unchanged"})
    ok_r, msg_r, _ = call(broker, uid, nid, "fs.read", {"path": str(target)})
    check("#296 a call with no declared timeout still returns a fast op (fs.read unchanged)",
          ok_w and ok_r and "unchanged" in msg_r, msg_r[:80])

    # AC3: how the declaration is read. A string number is the same intent, and 0
    # still means "nothing declared", which is what the node has always done.
    ok, msg, _ = call(broker, uid, nid, "shell", {"cmd": "sleep 1; echo OK-STR", "timeout": "8"})
    check("#296 a timeout written as a string is the same declaration",
          ok and "OK-STR" in msg, msg[:100])
    ok, msg, _ = call(broker, uid, nid, "shell", {"cmd": "sleep 1; echo OK-ZERO", "timeout": 0})
    check("#296 a timeout of 0 still means the node's own default",
          ok and "OK-ZERO" in msg, msg[:100])
    ok, msg, _ = call(broker, uid, nid, "shell", {"cmd": "echo hi", "timeout": "soon"})
    check("#296 a timeout that is not a number is refused by name, not by the node",
          not ok and "params.timeout" in msg, msg[:140])
    for bad_label, bad_val in [("negative", -5), ("bool", True), ("inf", float("inf"))]:
        ok, msg, _ = call(broker, uid, nid, "shell", {"cmd": "echo hi", "timeout": bad_val})
        check(f"#296 a {bad_label} timeout is refused by name",
              not ok and "params.timeout" in msg, msg[:140])

    # Programmatic timeout= argument reaches the node in params.timeout.
    frames_before = len(node.call_frames())
    ok, msg, _ = call(broker, uid, nid, "shell", {"cmd": "sleep 1; echo OK-ARG"}, timeout=8)
    forwarded = node.call_frames()[frames_before:]
    check("#296 programmatic call(timeout=...) is forwarded to the node as params.timeout",
          ok and "OK-ARG" in msg and forwarded and forwarded[-1]["params"].get("timeout") == 8.0,
          f"msg={msg[:80]} forwarded={forwarded[-1:]}")

    # AC2: an over-ceiling request is refused when it is made, not after 30 s.
    before = len(node.call_frames())
    ok, msg, el = call(broker, uid, nid, "shell", {"cmd": "echo hi", "timeout": 3600})
    check("#296 a timeout above the permitted ceiling fails immediately, naming requested and permitted",
          not ok and "3600" in msg and "300" in msg and el < 3.0,
          f"elapsed={el:.2f}s msg={msg[:120]}")
    check("#296 an over-ceiling call is never sent to the node",
          len(node.call_frames()) == before, f"frames={len(node.call_frames())}")

    # AC5: the ceiling is discoverable rather than readable out of source.
    listed = exec_env.list_environments(uid, store, None, broker)
    entry = next((e for e in listed if e.get("node_id") == nid), {})
    timeouts = entry.get("timeouts") or {}
    check("#296 env.list reports the effective timeout ceiling for the node",
          float(timeouts.get("max_timeout_s") or 0) == NODE_CEILING_S,
          json.dumps(timeouts)[:160])

    # AC5: the effective limit is the minimum of the node's ceiling and the server's.
    store2 = Store(str(tmp / "b2.db"))
    uid2, nid2 = enroll(store2, "Capped Box", {"sysinfo": True, "shell": True,
                                               "timeout_max_s": NODE_CEILING_S}, [str(tmp)])
    node2 = SimNode(nid2)
    broker2 = broker_with_loop(store2, uid2, nid2, node2)
    # The operator's ceiling; in production it comes from TROUBADOUR_NODE_RPC_MAX_S.
    broker2.rpc_max_s = 20.0
    ok, msg, el = call(broker2, uid2, nid2, "shell", {"cmd": "echo hi", "timeout": 60})
    check("#296 a declared timeout over the server ceiling is refused, naming the smaller limit",
          not ok and "60" in msg and "20" in msg and "TROUBADOUR_NODE_RPC_MAX_S" in msg,
          f"elapsed={el:.2f}s msg={msg[:180]}")
    caps2 = next((e for e in exec_env.list_environments(uid2, store2, None, broker2)
                  if e.get("node_id") == nid2), {}).get("timeouts") or {}
    check("#296 env.list reports the minimum of the node ceiling and the server ceiling",
          float(caps2.get("max_timeout_s") or 0) == 20.0, json.dumps(caps2)[:160])

    # When broker_max > node_max, the node ceiling is binding, so hint points at the node.
    broker2.rpc_max_s = 600.0
    ok, msg, _ = call(broker2, uid2, nid2, "shell", {"cmd": "echo hi", "timeout": 900})
    check("#296 when the node ceiling binds, over-ceiling error does not blame TROUBADOUR_NODE_RPC_MAX_S",
          not ok and "300" in msg and "raise TROUBADOUR_NODE_RPC_MAX_S" not in msg
          and "MAX_COMMAND_TIMEOUT_S" in msg, msg[:220])

    # Upgrade case: a legacy node advertising no timeout_max_s (or junk) falls back to
    # ASSUMED_NODE_TIMEOUT_CEILING_S, which matches handlers.MAX_COMMAND_TIMEOUT_S.
    check("#296 assumed legacy node ceiling matches handlers.MAX_COMMAND_TIMEOUT_S",
          ASSUMED_NODE_TIMEOUT_CEILING_S == handlers.MAX_COMMAND_TIMEOUT_S,
          f"{ASSUMED_NODE_TIMEOUT_CEILING_S} vs {handlers.MAX_COMMAND_TIMEOUT_S}")
    store_leg = Store(str(tmp / "leg.db"))
    uid_leg, nid_leg = enroll(store_leg, "Legacy Box", {"sysinfo": True, "shell": True}, [str(tmp)])
    broker_leg = broker_with_loop(store_leg, uid_leg, nid_leg, SimNode(nid_leg))
    caps_leg = next((e for e in exec_env.list_environments(uid_leg, store_leg, None, broker_leg)
                     if e.get("node_id") == nid_leg), {}).get("timeouts") or {}
    check("#296 legacy node without timeout_max_s advertises assumed ceiling + grace",
          float(caps_leg.get("max_timeout_s") or 0) == ASSUMED_NODE_TIMEOUT_CEILING_S
          and float(caps_leg.get("undeclared_timeout_s") or 0) == ASSUMED_NODE_TIMEOUT_CEILING_S + GRACE_S,
          json.dumps(caps_leg)[:160])
    check("#296 junk timeout_max_s advertisements fall back to assumed ceiling",
          all(node_timeout_ceiling({"timeout_max_s": junk}) == ASSUMED_NODE_TIMEOUT_CEILING_S
              for junk in ("300", 0, -1, True, float("inf"))),
          "junk check")

    # AC4 + AC6: a command that outlives what it asked for is stopped, and the
    # report says what was actually done to it.
    sleeper = unique_sleep(20)
    ok, msg, el = call(broker, uid, nid, "shell", {"cmd": sleeper, "timeout": 2})
    left = live_processes(sleeper)
    check("#296 a command that hangs past its declared timeout still times out, promptly",
          not ok and "timed out" in msg.lower() and el < 2 + 2 * GRACE_S,
          f"elapsed={el:.2f}s msg={msg[:120]}")
    check("#296 the timeout says in fact that the remote process was terminated, with its pid",
          "terminated (exit rc" in msg.lower() and "pid" in msg.lower(), msg[:200])
    if Path("/proc").is_dir():
        check("#296 a timed-out command leaves no process running on the node", not left,
              f"still_live={left}")
    else:
        skip("#296 a timed-out command leaves no process running on the node",
             "processes are only enumerable through /proc")

    # AC6: the guard is still there for a command that backgrounds a grandchild.
    sleeper = unique_sleep(30)
    ok, msg, el = call(broker, uid, nid, "shell",
                       {"cmd": f"{sleeper} & echo started; wait", "timeout": 2})
    time.sleep(0.4)
    left = live_processes(sleeper)
    if Path("/proc").is_dir():
        check("#296 stopping a timed-out command also stops what it backgrounded",
              not ok and el < 2 + 2 * GRACE_S and not left,
              f"elapsed={el:.2f}s still_live={left} msg={msg[:120]}")
    else:
        skip("#296 stopping a timed-out command also stops what it backgrounded",
             "process groups are only checkable through /proc")

    # AC4: when the node never answers, the broker must not claim a disposition.
    silent = SimNode(nid, mode="silent")
    ok, msg, el = call(broker_with_loop(store, uid, nid, silent), uid, nid,
                       "shell", {"cmd": "sleep 40", "timeout": 2})
    check("#296 a node that never answers gives a timeout saying the command may still be running",
          not ok and "may still be running" in msg.lower() and "terminat" not in msg.lower(),
          f"elapsed={el:.2f}s msg={msg[:200]}")
    check("#296 an unanswered call is abandoned inside its window plus the grace",
          el < 2 + 2 * GRACE_S + 4, f"elapsed={el:.2f}s")

    # AC3: with nothing declared the bound is the node's own ceiling, not 30 s.
    # A node that only ever allows 4 s must give the broker a 4 s + grace bound;
    # the old code ignored the node and waited 30 s whatever it was.
    store3 = Store(str(tmp / "b3.db"))
    uid3, nid3 = enroll(store3, "Tight Box", {"sysinfo": True, "shell": True,
                                              "timeout_max_s": 4.0}, [str(tmp)])
    ok, msg, el = call(broker_with_loop(store3, uid3, nid3, SimNode(nid3, mode="silent")),
                       uid3, nid3, "shell", {"cmd": "sleep 40"})
    check("#296 an undeclared call is bounded by the node's advertised ceiling, not 30 s",
          not ok and el < 4.0 + 2 * GRACE_S + 4, f"elapsed={el:.2f}s msg={msg[:120]}")

    # Work that finishes just after the deadline is handed back, not discarded.
    late = SimNode(nid, mode="finish_late", answer_after=GRACE_S + 2.6)
    ok, msg, el = call(broker_with_loop(store, uid, nid, late), uid, nid,
                       "shell", {"cmd": "sleep 9", "timeout": 2})
    check("#296 work that completes inside the grace window is returned, not discarded",
          ok and "finished_anyway" in msg, f"elapsed={el:.2f}s msg={msg[:120]}")

    # Cancel path: silent node -> unconfirmed; finish_late -> reported already finished.
    ev_silent = threading.Event()
    threading.Timer(0.4, ev_silent.set).start()
    ok, msg, _ = call(broker_with_loop(store, uid, nid, SimNode(nid, mode="silent")),
                      uid, nid, "shell", {"cmd": "sleep 40", "timeout": 10},
                      cancel_event=ev_silent)
    check("#296 cancelled call on silent node says command may still be running",
          not ok and "cancelled" in msg.lower() and "may still be running" in msg.lower()
          and "terminat" not in msg.lower(), msg[:180])

    ev_late = threading.Event()
    threading.Timer(0.4, ev_late.set).start()
    ok, msg, _ = call(broker_with_loop(store, uid, nid, SimNode(nid, mode="finish_late", answer_after=1.0)),
                      uid, nid, "shell", {"cmd": "sleep 9", "timeout": 10},
                      cancel_event=ev_late)
    check("#296 cancelled call whose command finished reports it had already finished",
          not ok and "cancelled" in msg.lower() and "already finished" in msg.lower(), msg[:180])

    # Mid-abandon disconnect: transport teardown is unconfirmed, never "the node reported".
    drop_broker = broker_with_loop(store, uid, nid, SimNode(nid, mode="silent"))
    threading.Timer(1.0 + GRACE_S + 0.5, drop_broker.unregister, args=(nid,)).start()
    ok, msg, _ = call(drop_broker, uid, nid, "shell", {"cmd": "sleep 40", "timeout": 1})
    check("#296 node disconnect during abandon is unconfirmed, not attributed to the node",
          not ok and "may still be running" in msg.lower()
          and "the node reported" not in msg.lower(), msg[:200])


def test_server_ceiling_is_a_setting():
    """The broker's ceiling is operator configuration, off by default."""
    check("#296 the server ceiling is a setting that defaults to no ceiling of its own",
          getattr(config, "NODE_RPC_MAX_S", None) == 0,
          f"NODE_RPC_MAX_S={getattr(config, 'NODE_RPC_MAX_S', 'absent')}")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_live_node_over_the_socket():
    """The issue's A/B, inverted, over a real WebSocket to a real node daemon."""
    if not Path("/proc").is_dir():
        skip("#296 the live checks", "the leak checks need /proc")
        return
    tmp = Path(tempfile.mkdtemp(prefix="tbnode296-live-"))
    allowed = tmp / "work"
    allowed.mkdir()

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    from server import app as app_mod

    uid = deps.store.create_user(f"live296_{int(time.time() * 1000)}@example.test",
                                 "secret-296")
    st = deps.store.node_enroll_start("dev-live296", "Live Box", "linux", "x86_64",
                                      capabilities={"sysinfo": True})
    deps.store.node_enroll_approve(uid, st["user_code"])
    polled = deps.store.node_enroll_poll(st["enroll_id"], "dev-live296")
    nid, token = polled["node_id"], polled["device_token"]
    deps.store.node_update(uid, nid, {"permissions": dict(
        PERMS, allowed_paths=[str(allowed)])})

    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app_mod.create_app(), host="127.0.0.1",
                                           port=port, log_level="warning"))
    t_srv = threading.Thread(target=server.run, daemon=True)
    t_srv.start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.05)

    ks = NodeKeystore(state_dir=tmp / "ks", use_os_keyring=False)
    ks.save_token(base, token, nid, polled["expires_at"])
    daemon = NodeDaemon(server_url=base, name="Live Box", keystore=ks, tls_verify=False,
                        heartbeat_s=2.0)
    t_d = threading.Thread(target=daemon.run_forever, daemon=True)
    t_d.start()
    cfg = {"_node_broker": deps.node_broker}
    try:
        if not daemon.connected_event.wait(timeout=20.0):
            check("#296 the live node daemon connects", False, "daemon never connected")
            return
        time.sleep(1.0)   # one hello/heartbeat so the advertised ceiling reaches the server

        def tool(op: str, params: dict | None = None):
            t0 = time.monotonic()
            ok, msg = tools.execute(uid, "node.exec",
                                    {"node_id": nid, "op": op, "params": params or {}},
                                    deps.store, None, cfg, 0)
            return ok, msg, time.monotonic() - t0

        ok, msg, el = tool("sysinfo")
        check("#296 a live node.exec with no declared timeout still answers a fast op",
              ok and "cpu_count" in msg, f"elapsed={el:.2f}s {msg[:80]}")

        # AC1 - the exact A/B from the issue, inverted: the command needs longer
        # than the old 30 s default and asks for 90 s.
        ok, msg, el = tool("shell", {"cmd": "sleep 35; echo OK35-live", "timeout": 90})
        check("#296 a 35 s command with params.timeout=90 returns ok with its real output",
              ok and "OK35-live" in msg and el >= 35.0 and el < 90 + GRACE_S,
              f"elapsed={el:.2f}s msg={msg[:140]}")

        # AC2 over the real path.
        ok, msg, el = tool("shell", {"cmd": "echo hi", "timeout": 5000})
        check("#296 node.exec refuses an over-ceiling timeout at once and names both numbers",
              not ok and "5000" in msg and "300" in msg and el < 3.0,
              f"elapsed={el:.2f}s msg={msg[:160]}")

        # AC5 over the real path: env.list says what a call may ask for.
        ok, msg = exec_env.execute("env.list", {}, uid, deps.store, None, cfg)
        entry = next((e for e in json.loads(msg) if e.get("node_id") == nid), {})
        timeouts = entry.get("timeouts") or {}
        check("#296 env.list on a live node advertises the timeout ceiling a call may ask for",
              ok and float(timeouts.get("max_timeout_s") or 0) == NODE_CEILING_S,
              json.dumps(timeouts)[:160])

        # AC4 + AC6 over the real path, through the agent tool.
        sleeper = unique_sleep(26)
        ok, msg, el = tool("shell", {"cmd": f"{sleeper} & echo started; wait", "timeout": 3})
        time.sleep(0.4)
        left = live_processes(sleeper)
        check("#296 a live command hung past its timeout fails inside the window and leaks nothing",
              not ok and "timed out" in msg.lower() and el < 3 + 2 * GRACE_S and not left,
              f"elapsed={el:.2f}s still_live={left} msg={msg[:120]}")
        check("#296 the live timeout states the disposition of the remote process in fact",
              "terminat" in msg.lower() or "still running" in msg.lower(), msg[:200])

        # A command that needs 4 s and asks for 6 s is never abandoned.
        ok, msg, el = tool("shell", {"cmd": "sleep 4; echo OK4", "timeout": 6})
        check("#296 a command inside its declared timeout is unaffected",
              ok and "OK4" in msg, msg[:100])
    finally:
        daemon.stop()
        t_d.join(timeout=5.0)
        server.should_exit = True
        t_srv.join(timeout=8.0)


def main() -> int:
    test_broker_honours_the_declared_timeout()
    test_server_ceiling_is_a_setting()
    test_live_node_over_the_socket()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
