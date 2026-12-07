"""gh #22: every way a turn ends writes a closing row.

A turn's closing row is one of ``TERMINAL_EVENT_TYPES``. When a turn ends
on anything else, the client keeps the composer busy for a turn that is
over, and the next boot's heal rewrites the finished turn as
"interrupted". gh #21 (PR #71) closed the one exit that did this (a tool
call written as plain text ended on a ``status`` row). This suite pins the
class, not the branch:

 S  static: every ``return`` in ``agentcore.loop.run_turn`` is directly
    preceded by a terminal emit, and the loop around them cannot fall off
    the end. The scanner is first shown a planted bad tail, so a scanner
    that sees nothing cannot pass.
 C  static: every ``run_turn(...)`` call site in server/ and agentcore/
    sits in a ``try`` whose broad handler writes an ``error`` row, since
    run_turn raises on a transport failure and leaves the closing row to
    its caller. Same planted control.
 B  behaviour: a tool call written as plain text every time ends the
    turn on a terminal row, and a reboot writes no ``interrupted`` row
    for it; a genuinely dead turn is still healed (vacuity control).
 N  the heal looks past notices: a finished chat that last received a
    notice is left alone, a dead turn with a notice after it is healed,
    a chat holding only notices is left alone.
 P  the system prompt says tools run only as structured calls, in every
    prompt shape, without itself containing markup the loop flags.
 U  subagent.spawn closes its transcript when run_turn raises, and
    reports an error ending to the parent instead of "(no answer)".

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. Pure store + scripted client.chat; no network.
"""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Pin the import-time DB path so importing server.db never touches a real
# data/troubadour.db (the same guard test_busy_replay.py uses).
os.environ.setdefault("TROUBADOUR_DB_PATH",
                      str(Path(tempfile.mkdtemp(prefix="tbtails-imp-"))
                          / "import.db"))

from agentcore import client, loop, prompts, tools  # noqa: E402
from server.db import Store, TERMINAL_EVENT_TYPES  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
TS = int(time.time())

# Written before anything is measured, so the static checks cannot pass on
# a scan that found nothing: run_turn has at least this many exits, and
# these three call sites exist.
MIN_RETURNS = 10
KNOWN_CALL_SITES = {("server/engine.py", "_run_turn"),
                    ("server/supervisor.py", "_project_turn"),
                    ("agentcore/tools.py", "_subagent")}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:200]}")


# --- S: the exits of run_turn ---------------------------------------------

def _terminal_emit(stmt) -> bool:
    if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
        return False
    call = stmt.value
    name = (call.func.id if isinstance(call.func, ast.Name)
            else call.func.attr if isinstance(call.func, ast.Attribute)
            else None)
    if name != "emit":
        return False
    return any(isinstance(a, ast.Constant) and a.value in TERMINAL_EVENT_TYPES
               for a in call.args)


def _blocks(node):
    """Statement lists directly owned by ``node`` (not nested defs)."""
    for field in ("body", "orelse", "finalbody"):
        stmts = getattr(node, field, None)
        if isinstance(stmts, list):
            yield stmts
    for h in getattr(node, "handlers", []) or []:
        yield h.body
    for c in getattr(node, "cases", []) or []:
        yield c.body


def scan_exits(fn) -> tuple[list[int], list[int]]:
    """(lines of every return, lines of returns with no terminal emit)."""
    seen, bad = [], []

    def walk(stmts):
        for i, st in enumerate(stmts):
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.ClassDef)):
                continue
            if isinstance(st, ast.Return):
                seen.append(st.lineno)
                if i == 0 or not _terminal_emit(stmts[i - 1]):
                    bad.append(st.lineno)
            for inner in _blocks(st):
                walk(inner)

    walk(fn.body)
    return seen, bad


def _breaks_out(loop_node) -> bool:
    """A break that leaves this loop (not one inside a nested loop)."""
    def walk(stmts):
        for st in stmts:
            if isinstance(st, ast.Break):
                return True
            if isinstance(st, (ast.For, ast.While, ast.AsyncFor,
                               ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.ClassDef)):
                continue
            for inner in _blocks(st):
                if walk(inner):
                    return True
        return False
    return walk(loop_node.body)


def falls_off(fn) -> bool:
    """True when control can reach the end of ``fn`` without a return.

    The shape run_turn has: its last statement is ``while True`` with no
    break of its own. Anything else counts as able to fall off.
    """
    last = fn.body[-1]
    return not (isinstance(last, ast.While)
                and isinstance(last.test, ast.Constant)
                and last.test.value is True
                and not _breaks_out(last))


def find_fn(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name == name:
            return node
    return None


def part_s() -> None:
    planted = ast.parse(
        "def run_turn(emit):\n"
        "    while True:\n"
        "        if a:\n"
        "            emit('assistant_message', {})\n"
        "            return\n"
        "        if b:\n"
        "            emit('status', {'text': 'not run'})\n"
        "            return\n"
        "        break\n")
    fn = find_fn(planted, "run_turn")
    seen, bad = scan_exits(fn)
    check("S0 control: the scanner flags a planted status-then-return",
          seen == [5, 8] and bad == [8], f"seen={seen} bad={bad}")
    check("S0b control: a loop that can break out counts as falling off",
          falls_off(fn))

    src = (ROOT / "agentcore" / "loop.py").read_text()
    fn = find_fn(ast.parse(src), "run_turn")
    if fn is None:
        check("S1 run_turn found in agentcore/loop.py", False)
        return
    seen, bad = scan_exits(fn)
    check("S1 the scan found run_turn's exits",
          len(seen) >= MIN_RETURNS, f"returns={len(seen)} at {seen}")
    check("S2 every return in run_turn follows a terminal emit",
          not bad, f"non-terminal tails at lines {bad}")
    check("S3 run_turn cannot fall off its end without a closing row",
          not falls_off(fn))


# --- C: the callers of run_turn --------------------------------------------

def _broad(handler) -> bool:
    t = handler.type
    return t is None or (isinstance(t, ast.Name)
                         and t.id in ("Exception", "BaseException"))


def _writes_error(handler) -> bool:
    # A literal "error" emit, or the fence-aware reporter
    # ``_emit_error_or_fenced`` (server/engine_events.py): a stored
    # ``error`` row when writes are allowed, a transient ``write_fenced``
    # frame when the fence refuses the store write. Either way the
    # failed turn is reported, never silently swallowed.
    for node in ast.walk(handler):
        if isinstance(node, ast.Call):
            f = node.func
            called = (f.id if isinstance(f, ast.Name)
                      else f.attr if isinstance(f, ast.Attribute) else None)
            if called == "_emit_error_or_fenced":
                return True
            if any(isinstance(a, ast.Constant) and a.value == "error"
                   for a in node.args):
                return True
    return False


def scan_call_sites(tree) -> list[tuple[str, int, bool]]:
    """(enclosing function, line, guarded) for every run_turn(...) call."""
    out = []

    def visit(node, fn_name, guards):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "run_turn":
                return            # the definition itself, not a call site
            fn_name, guards = node.name, ()
        if isinstance(node, ast.Call):
            f = node.func
            called = (f.id if isinstance(f, ast.Name)
                      else f.attr if isinstance(f, ast.Attribute) else None)
            if called == "run_turn":
                out.append((fn_name, node.lineno, any(guards)))
        if isinstance(node, ast.Try):
            ok = any(_broad(h) and _writes_error(h) for h in node.handlers)
            for st in node.body:
                visit(st, fn_name, guards + (ok,))
            for h in node.handlers:
                visit(h, fn_name, guards)
            for st in node.orelse + node.finalbody:
                visit(st, fn_name, guards)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, fn_name, guards)

    visit(tree, None, ())
    return out


def part_c() -> None:
    planted = ast.parse(
        "def guarded():\n"
        "    try:\n"
        "        run_turn(1)\n"
        "    except Exception as exc:\n"
        "        emit('error', {})\n"
        "def bare():\n"
        "    run_turn(2)\n"
        "def narrow():\n"
        "    try:\n"
        "        run_turn(3)\n"
        "    except ValueError:\n"
        "        emit('error', {})\n"
        "def fenced():\n"
        "    try:\n"
        "        run_turn(4)\n"
        "    except Exception as exc:\n"
        "        self._emit_error_or_fenced(1, 'boom')\n")
    got = scan_call_sites(planted)
    check("C0 control: the call-site scan tells guarded from unguarded",
          got == [("guarded", 3, True), ("bare", 7, False),
                  ("narrow", 10, False), ("fenced", 15, True)], str(got))

    sites = []
    for top in ("server", "agentcore"):
        for path in sorted((ROOT / top).rglob("*.py")):
            rel = str(path.relative_to(ROOT))
            for fn_name, line, ok in scan_call_sites(
                    ast.parse(path.read_text())):
                sites.append((rel, fn_name, line, ok))
    found = {(rel, fn) for rel, fn, _, _ in sites}
    check("C1 the known run_turn call sites were all found",
          KNOWN_CALL_SITES <= found, f"found={sorted(found)}")
    loose = [f"{rel}:{line} ({fn})" for rel, fn, line, ok in sites if not ok]
    check("C2 every run_turn call site writes an error row if it raises",
          not loose, f"unguarded: {loose}")


# --- B: a turn that ends on purpose is not healed --------------------------

class StubSandbox:
    def get_takeover(self, user_id):
        return False


class Scripted:
    def __init__(self, replies):
        self.replies = replies
        self.calls = 0

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        self.calls += 1
        text = self.replies[min(self.calls, len(self.replies)) - 1]
        return {"content": text, "reasoning": None, "tool_calls": [],
                "usage": {}, "finish_reason": "stop"}


PSEUDO = '<tool_call>{"name": "fs.read", "arguments": {"path": "/x"}}</tool_call>'


def tail(store, chat_id):
    rows = store.events_after(chat_id, 0)
    return rows[-1]["type"] if rows else None


def drive(store, uid, chat_id, scripted):
    store.events_append(chat_id, "user_message", {"text": "read /x"})
    real = client.chat
    client.chat = scripted.chat
    try:
        loop.run_turn(uid, chat_id, "read /x", store=store,
                      sandbox=StubSandbox(), cfg=dict(store.settings_get(uid)),
                      emit=lambda t, p: store.events_append(chat_id, t, p),
                      gate=lambda *a: "allow")
    finally:
        client.chat = real


def part_b(tmp: Path) -> None:
    db = tmp / "b.db"
    store = Store(str(db))
    uid = store.create_user(f"tails-b{TS}@x.io", "tails-pass-1")
    store.settings_put(uid, {"base_url": "http://fake/v1", "api_key": "k",
                             "model": "m"})
    always = store.chat_create(uid, "Pseudo always", "side")["id"]
    once = store.chat_create(uid, "Pseudo once", "side")["id"]
    dead = store.chat_create(uid, "Dead", "side")["id"]

    s1 = Scripted([PSEUDO])
    drive(store, uid, always, s1)
    s2 = Scripted([PSEUDO, "Here is /x."])
    drive(store, uid, once, s2)
    store.events_append(dead, "user_message", {"text": "go"})
    store.events_append(dead, "status", {"text": "working"})

    check("B0 control: the dead turn's tail is non-terminal before boot",
          tail(store, dead) == "status", f"tail={tail(store, dead)}")
    check("B1 pseudo every time: the turn ends on a terminal row",
          tail(store, always) in TERMINAL_EVENT_TYPES and s1.calls == 2,
          f"tail={tail(store, always)} calls={s1.calls}")
    check("B2 pseudo once: the turn ends on the answer",
          tail(store, once) == "assistant_message" and s2.calls == 2,
          f"tail={tail(store, once)} calls={s2.calls}")
    stored = json.dumps(store.events_after(always, 0))
    check("B3 the model's own text is retrievable after the turn",
          "fs.read" in stored and "model_text" in stored)
    n_always = len(store.events_after(always, 0))
    n_once = len(store.events_after(once, 0))
    store._conn.close()

    again = Store(str(db))
    check("B4 reboot writes no interrupted row for a turn that ended on purpose",
          len(again.events_after(always, 0)) == n_always
          and len(again.events_after(once, 0)) == n_once
          and "interrupted" not in (tail(again, always), tail(again, once)),
          f"always={tail(again, always)} once={tail(again, once)}")
    check("B5 control: a genuinely dead turn is still healed",
          tail(again, dead) == "interrupted", f"tail={tail(again, dead)}")
    again._conn.close()


# --- N: notices are not turn rows ------------------------------------------

def part_n(tmp: Path) -> None:
    db = tmp / "n.db"
    store = Store(str(db))
    uid = store.create_user(f"tails-n{TS}@x.io", "tails-pass-1")
    done = store.chat_create(uid, "Done then notice", "side")["id"]
    dead = store.chat_create(uid, "Dead then notice", "side")["id"]
    only = store.chat_create(uid, "Only notices", "side")["id"]
    plain = store.chat_create(uid, "Dead", "side")["id"]
    notice = {"feed_id": 1, "kind": "needs_you", "title": "t",
              "text": "a project needs you", "important": True}
    store.events_append(done, "user_message", {"text": "hi"})
    store.events_append(done, "assistant_message", {"text": "hello"})
    store.events_append(done, "notice", notice)
    store.events_append(dead, "user_message", {"text": "go"})
    store.events_append(dead, "tool_call", {"call_id": "c", "name": "shell",
                                            "args": {}})
    store.events_append(dead, "notice", notice)
    store.events_append(only, "notice", notice)
    store.events_append(plain, "user_message", {"text": "go"})
    counts = {c: len(store.events_after(c, 0))
              for c in (done, dead, only, plain)}
    check("N0 control: three of the four chats end on a notice before boot",
          [tail(store, c) for c in (done, dead, only)] == ["notice"] * 3
          and tail(store, plain) == "user_message")
    store._conn.close()

    again = Store(str(db))
    check("N1 a finished chat that last got a notice is left alone",
          len(again.events_after(done, 0)) == counts[done]
          and tail(again, done) == "notice", f"tail={tail(again, done)}")
    check("N2 a dead turn with a notice after it is still healed",
          tail(again, dead) == "interrupted"
          and len(again.events_after(dead, 0)) == counts[dead] + 1,
          f"tail={tail(again, dead)}")
    check("N3 a chat holding only notices is left alone",
          len(again.events_after(only, 0)) == counts[only])
    check("N4 control: a plain dead turn is healed",
          tail(again, plain) == "interrupted")
    again._conn.close()


# --- P: the prompt names the only channel tools run on ---------------------

def part_p(tmp: Path) -> None:
    line = getattr(prompts, "TOOL_CALLS", None)
    check("P0 prompts.TOOL_CALLS exists", isinstance(line, str) and line)
    if not line:
        return
    store = Store(str(tmp / "p.db"))
    uid = store.create_user(f"tails-p{TS}@x.io", "tails-pass-1")
    missing = []
    for vision in ("on", "auto", "off"):
        for web in (False, True):
            for caps in (False, True):
                text = prompts.system(uid, store, vision=vision, web=web,
                                      capabilities=caps)
                if line not in text:
                    missing.append((vision, web, caps))
    check("P1 every prompt shape carries the structured-call line",
          not missing, f"missing in {missing}")
    check("P2 the line itself is not markup the loop would flag",
          not loop._PSEUDO_TC.search(line))
    store._conn.close()


# --- U: the subagent call site ---------------------------------------------

def part_u(tmp: Path) -> None:
    store = Store(str(tmp / "u.db"))
    uid = store.create_user(f"tails-u{TS}@x.io", "tails-pass-1")
    real = loop.run_turn
    captured: list[int] = []

    def raising(user_id, chat_id, task, **kw):
        captured.append(chat_id)
        kw["emit"]("status", {"text": "started"})
        raise client.LLMError("LLM HTTP 502: scripted")

    def erroring(user_id, chat_id, task, **kw):
        captured.append(chat_id)
        kw["emit"]("error", {"text": "the model wrote a tool call as text"})

    def answering(user_id, chat_id, task, **kw):
        captured.append(chat_id)
        kw["emit"]("assistant_message", {"text": "sub done"})

    try:
        loop.run_turn = raising
        try:
            ok, out = tools._subagent(uid, "raise", store, None,
                                      {"subagent_max": 4})
        except Exception as exc:  # noqa: BLE001 - red-first: FAIL, not crash
            ok, out = True, f"raised out of _subagent: {exc!r}"
        cid = captured[-1]
        check("U1 a raising subagent turn closes its transcript on error",
              tail(store, cid) == "error", f"tail={tail(store, cid)}")
        check("U2 and tells the parent it failed, with the transcript",
              not ok and "502" in out and f"[agent chat {cid}]" in out,
              out[:120])
        loop.run_turn = erroring
        ok, out = tools._subagent(uid, "error", store, None,
                                  {"subagent_max": 4})
        check("U3 a subagent turn that ended on an error reports it",
              not ok and "tool call as text" in out and "(no answer)" not in out,
              out[:120])
        loop.run_turn = answering
        ok, out = tools._subagent(uid, "answer", store, None,
                                  {"subagent_max": 4})
        check("U4 control: an answered subagent turn is unchanged",
              ok and out.startswith("sub done\n[agent chat "), out[:120])
    finally:
        loop.run_turn = real
    store._conn.close()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tbtails-"))
    for part in (part_s, part_c):
        part()
    for part in (part_b, part_n, part_p, part_u):
        part(tmp)
    failed = [n for n, ok in RESULTS if not ok]
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
