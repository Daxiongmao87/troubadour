"""Pre-dispatch tool argument validation (live thread 1413 shell KeyError).

Live evidence: the model called ``shell`` with ``{"command": ...}`` instead
of ``{"cmd": ...}`` five times; each returned the raw
``tool error: KeyError('cmd')``. The schema knows ``cmd`` is required.

Contract pinned here:
  * malformed model args (wrong/missing key, empty args, unknown key) get an
    actionable message naming the tool, the missing required argument and
    the allowed keys -- never a raw Python exception repr;
  * the validation runs BEFORE the sandbox/tool body, so a bad call has no
    side effect;
  * valid calls still dispatch unchanged;
  * ``node.exec`` keeps its own params validation (its top-level schema is
    satisfied by node_id/op even when params lacks cmd).

Script-style like the other tests/: PASS/FAIL per check, non-zero exit on
any FAIL. In-process, no sandbox, no server.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agentcore import tool_args, tools  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class Box:
    """Sandbox stand-in that records every command it is asked to run."""

    def __init__(self) -> None:
        self.cmds: list[str] = []

    def run(self, uid, cmd, stdin=None, secrets=None):
        self.cmds.append(cmd)
        return {"rc": 0, "out": "ran", "err": ""}


def shell(args):
    box = Box()
    ok, out = tools.execute(1, "shell", args, None, box, {}, 1)
    return ok, out, box


# Wrong key: missing required cmd + unexpected command.
ok, out, box = shell({"command": "echo hi"})
check("wrong key names tool, missing cmd, allowed keys; no KeyError; not dispatched",
      not ok and "shell" in out
      and "missing required argument 'cmd'" in out
      and "allowed: cmd" in out
      and "unexpected argument(s): command" in out
      and "KeyError" not in out and not box.cmds, out)

# Empty args.
ok, out, box = shell({})
check("empty args report missing cmd with allowed keys and no side effect",
      not ok and "shell: missing required argument 'cmd'" in out
      and "(allowed: cmd)" in out and "KeyError" not in out and not box.cmds,
      out)

# Unknown key only (also missing cmd).
ok, out, box = shell({"bogus": "value"})
check("unknown key is rejected with missing cmd, unexpected key and allowed keys",
      not ok and "missing required argument 'cmd'" in out
      and "unexpected argument(s): bogus" in out
      and "allowed: cmd" in out and "KeyError" not in out and not box.cmds,
      out)

# Unknown key alongside the required one.
ok, out, box = shell({"cmd": "echo hi", "bogus": 1})
check("extra unknown key alongside cmd is rejected before dispatch",
      not ok and "unexpected argument(s): bogus" in out
      and "shell" in out and not box.cmds, out)

# Valid call still reaches the sandbox unchanged.
ok, out, box = shell({"cmd": "echo hi"})
check("valid shell call still dispatches exactly once",
      ok and out == "ran" and box.cmds == ["echo hi"], f"ok={ok} out={out!r} cmds={box.cmds}")

# shell.readonly gets the same pre-dispatch protection.
box = Box()
ok, out = tools.execute(1, "shell.readonly", {}, None, box, {}, 1)
check("shell.readonly missing cmd is validated with no raw KeyError and no dispatch",
      not ok and "missing required argument 'cmd'" in out
      and "KeyError" not in out and not box.cmds, out)

# A present but empty or non-string cmd is rejected pre-dispatch: empty
# would run an empty command, non-string leaked AttributeError on
# shell.readonly's .strip() and dispatched raw values on shell.
for args in ({"cmd": ""}, {"cmd": "   "}, {"cmd": 42}):
    ok, out, box = shell(args)
    check(f"shell bad cmd {args!r} rejected as non-empty string, no dispatch",
          not ok and "'cmd' must be a non-empty string" in out
          and "KeyError" not in out and "AttributeError" not in out
          and not box.cmds, out)

for args in ({"cmd": ""}, {"cmd": 42}):
    box = Box()
    ok, out = tools.execute(1, "shell.readonly", args, None, box, {}, 1)
    check(f"shell.readonly bad cmd {args!r} rejected, no AttributeError leak, no dispatch",
          not ok and "'cmd' must be a non-empty string" in out
          and "AttributeError" not in out and not box.cmds, out)

for args in ({"id": "x", "cmd": ""}, {"id": "x", "cmd": 42}):
    box = Box()
    ok, out = tools.execute(1, "secret.exec", args, None, box, {}, 1)
    check(f"secret.exec bad cmd {args!r} rejected pre-dispatch, no dispatch",
          not ok and "'cmd' must be a non-empty string" in out
          and not box.cmds, out)

# A valid secret.exec call passes validation and reaches the handler
# (which reports the missing vault without a configured one).
box = Box()
ok, out = tools.execute(1, "secret.exec", {"id": "x", "cmd": "echo"},
                        None, box, {}, 1)
check("valid secret.exec call passes validation to the handler",
      not ok and out == "secret vault not configured" and not box.cmds, out)

# node.exec top-level schema is satisfied; its own nested-cmd message is not
# intercepted by generic validation.
check("node.exec params without cmd passes generic validation to its handler",
      tool_args.argument_error("node.exec",
                               {"node_id": 1, "op": "shell", "params": {}}) is None)

# card.emit owns unwrapped-spec normalization; generic validation must not
# reject its documented top-level spec fields before emit_card sees them.
check("card.emit unwrapped spec fields stay with emit_card's own validator",
      tool_args.argument_error(
          "card.emit", {"title": "X", "components": [{"type": "divider"}]}) is None)

# Non-dict args get the same actionable shape rather than AttributeError.
ok, out = tools.execute(1, "shell", ["echo", "hi"], None, Box(), {}, 1)
check("non-object args are refused actionably",
      not ok and "shell: arguments must be an object" in out and "allowed: cmd" in out,
      out)

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if failed:
    sys.exit(1)
