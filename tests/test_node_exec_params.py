"""#308: node.exec with `params` passed as a bare string.

On ab609ed a shell call whose `params` was the command string itself reached the
node and failed with a bare "cmd is required" (9 of 45 owner failures in one
audit window). Pinned here: a bare string is accepted for shell ops, any other
non-object is refused with the expected shape, and object params are untouched.

Run alone: `python3 tests/test_node_exec_params.py`
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agentcore import exec_env


class _Env(exec_env.RemoteNodeEnv):
    def __init__(self):
        self.seen = []
        self.node_row = {"id": 1}

    def run(self, op, params=None, cancel_event=None, holder=None):
        self.seen.append((op, params))
        return {"ok": True}


def _call(args):
    env = _Env()
    orig = exec_env.resolve_environment
    exec_env.resolve_environment = lambda *a, **k: env
    try:
        return exec_env.execute("node.exec", args, 1, None, None, {"_node_broker": object()}), env
    finally:
        exec_env.resolve_environment = orig


def test_bare_string_becomes_cmd_for_shell():
    (ok, _), env = _call({"node_id": 1, "op": "shell", "params": "echo hi"})
    assert ok and env.seen == [("shell", {"cmd": "echo hi"})], env.seen


def test_bare_string_becomes_cmd_for_shell_readonly():
    (ok, _), env = _call({"node_id": 1, "op": "shell.readonly", "params": "ls"})
    assert ok and env.seen == [("shell.readonly", {"cmd": "ls"})], env.seen


def test_object_params_unchanged():
    (ok, _), env = _call({"node_id": 1, "op": "shell", "params": {"cmd": "x", "timeout": 5}})
    assert ok and env.seen == [("shell", {"cmd": "x", "timeout": 5})], env.seen


def test_string_for_other_op_names_the_shape_and_sends_nothing():
    (ok, msg), env = _call({"node_id": 1, "op": "fs.read", "params": "/etc/hosts"})
    assert not ok and "params must be an object" in msg and env.seen == [], (ok, msg, env.seen)


def test_list_params_refused():
    (ok, msg), env = _call({"node_id": 1, "op": "shell", "params": ["ls"]})
    assert not ok and "params must be an object" in msg and env.seen == []


def test_missing_params_still_reaches_node():
    (ok, _), env = _call({"node_id": 1, "op": "sysinfo"})
    assert ok and env.seen == [("sysinfo", {})], env.seen


if __name__ == "__main__":
    fails = 0
    for n, f in sorted(globals().items()):
        if n.startswith("test_"):
            try:
                f(); print("PASS", n)
            except Exception as e:  # noqa: BLE001
                fails += 1; print("FAIL", n, repr(e))
    sys.exit(1 if fails else 0)
