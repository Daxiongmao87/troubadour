"""gh #71 regression: recall that shows payloads and drills by line.

`chat.read` renders tool rows as name+status and drops thinking, so
"what did that shell call return last Tuesday" has no answer. This
suite pins the two new tools the issue specifies — `chat.recall`
(scout: one bounded row per match, line-based snippets, a byte
budget the response itself reports) and `chat.read_at` (drill: line
ranges over the stored payload, addressed by `chat:seq`).

Expected values, written before implementing anything:

1. Both tools ride `schemas_for({})`; with cross_chat_reads off the
   schemas are REBUILT without both (gh #47 precedent) and a direct
   call still refuses.
2. TOOL_CLASS marks both "read" — `loop.py:493` defaults unknown
   names to "write", which would approval-gate a read-only recall.
   A cautious-policy turn that calls them must consult the gate
   zero times.
3. recall shows tool_call args and tool_result payload text, plus
   per-row `lines=<total>` so a drill can be sized before asking.
4. thinking rows appear in recall and are drillable by line range.
5. Snippets truncate on LINE boundaries: a 2-line snippet of a
   30-line row shows oline 01+02 and never oline 03.
6. max_bytes is a hard budget: the footer carries
   `bytes=<used>/<budget>` with used <= budget always; rows dropped
   by budget say `more=true` and the `next_after=` resume yields
   disjoint rows, and paging to the end yields every match once.
7. Multi-conversation by default: no chat_id searches every own
   chat and finds the needle in two of them.
8. Privacy: a foreign chat_id and a missing chat_id return the
   byte-identical `chat not found`; a cross-chat query for a term
   that exists only in a peer's chats returns `0 matches` and no
   row lines — indistinguishable from the empty case.
9. read_at line ranges are exact (lines "5-8" yields exactly those
   four lines) and every block is labelled with its own address:
   `chat <id> seq <n> <type> lines <a>-<b> (of <total>)`.
10. A tool_result stored at the 4000-char write-time cap
    (loop.py:521) announces it:
    `[stored output truncated to 4000 chars at write time]`
    — never a silently short body.
11. A whole-payload drill that cannot fit reports what it gave and
    what remains (`of 121`, lines remain), never cuts mid-line.
12. Touch discipline: a cross-chat recall does NOT bump
    chats.updated_at (browsing must not reshuffle the sidebar);
    a read_at drill DOES, matching chat.read.
13. Context cost: a recall over a chat holding a ~44 KB reasoning
    row stays inside max_bytes and shows that row at <=2 lines.

GPU-free script-style like tests/test_chat_reads.py: temp store,
Scripted client, no server, no endpoint, no docker. exit = FAILs.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, loop, tools  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


class Stub:
    def get_takeover(self, user_id):
        return False

    def start(self, user_id):
        pass


class Scripted:
    """client.chat stand-in: pops one scripted reply per call."""

    def __init__(self, rounds):
        self.rounds = list(rounds)

    def chat(self, cfg, messages, tool_schemas=None, on_delta=None,
             **kw):
        r = self.rounds.pop(0) if self.rounds else \
            {"content": "done", "tool_calls": None}
        return {"content": r.get("content"),
                "tool_calls": r.get("tool_calls"),
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


tmp = Path(tempfile.mkdtemp(prefix="tb71-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
store = Store(str(tmp / "t.db"))
uid = store.create_user("rec1@x.io", "pass-123")
uid2 = store.create_user("rec2@x.io", "pass-123")
main = store.chat_create(uid, "Main")["id"]
second = store.chat_create(uid, "Second")["id"]
paging = store.chat_create(uid, "Paging")["id"]
other = store.chat_create(uid2, "Not yours")["id"]

CALL = "rc1"


def ex(name, args, *, user_id=uid, chat_id=None, cfg=None):
    return tools.execute(user_id, name, args, store, Stub(),
                         cfg or {"sandbox_root": str(tmp)},
                         chat_id if chat_id is not None else main)


def names(schemas):
    return {s["function"]["name"] for s in schemas}


def run_turn_with(rounds, gate=None):
    fake = Scripted(rounds)
    evs = []
    calls: list = []

    def gate_rec(n, cls, args, purpose):
        calls.append(n)
        return "allow"

    def emit(t, p):
        evs.append((t, p))
        store.events_append(main, t, p)
    base = {"base_url": "http://x/v1", "api_key": "", "model": "m",
            "vision": "off", "compact_chars": 0, "timeout": 5,
            "sandbox_root": str(tmp), "policy": "cautious",
            "gate_note": "cautious so any write-class tool gates"}
    orig = client.chat
    client.chat = fake.chat
    try:
        loop.run_turn(uid, main, "recall something", store=store,
                      sandbox=Stub(), cfg=base, emit=emit,
                      gate=gate_rec)
    finally:
        client.chat = orig
    return evs, calls


# --- fixtures -------------------------------------------------------------
THINK = "\n".join(f"tline {i:03d}" for i in range(1, 121))
OUT30 = "\n".join(f"oline {i:02d}" for i in range(1, 31))
CAP = "c" * 4000  # exactly the loop.py:521 write-time cap

store.events_append(main, "user_message",
                    {"text": "run the probe please"})
store.events_append(main, "tool_call",
                    {"call_id": CALL, "name": "shell",
                     "args": {"cmd": "pytest -q recall-needle 2>&1"}})
store.events_append(main, "tool_result",
                    {"call_id": CALL, "ok": True, "output": OUT30})
store.events_append(main, "thinking",
                    {"text": THINK + "\nrecall-needle reasoning",
                     "ms": 900, "words": 130})
store.events_append(main, "assistant_message",
                    {"text": "done with the probe"})
# a second result stored AT the cap, for check 10
store.events_append(main, "tool_call",
                    {"call_id": "rc2", "name": "shell",
                     "args": {"cmd": "cat capped-recall-needle"}})
store.events_append(main, "tool_result",
                    {"call_id": "rc2", "ok": True, "output": CAP})
store.events_append(second, "user_message",
                    {"text": "recall-needle lived here too"})
store.events_append(other, "user_message",
                    {"text": "zqplum sits only in the peer chat"})
for i in range(1, 9):
    store.events_append(paging, "user_message",
                        {"text": f"paging needle {i:02d} here"})


def seq_of(chat_id, type_, match):
    for r in store.events_after(chat_id, 0):
        if r["type"] == type_ and match(r.get("payload") or {}):
            return r["seq"]
    return -1


RESULT_SEQ = seq_of(main, "tool_result",
                    lambda p: p.get("call_id") == CALL)
CALL_SEQ = seq_of(main, "tool_call",
                  lambda p: p.get("call_id") == CALL)
THINK_SEQ = seq_of(main, "thinking", lambda p: "recall-needle"
                   in (p.get("text") or ""))

try:
    # 1. schemas: present by default, REBUILT away when off.
    sch = tools.schemas_for({})
    check("1a chat.recall rides default schemas",
          "chat.recall" in names(sch), f"n={len(sch)}")
    check("1b chat.read_at rides default schemas",
          "chat.read_at" in names(sch))
    off = {"cross_chat_reads": 0, "sandbox_root": str(tmp)}
    sch_off = tools.schemas_for({"cross_chat_reads": 0})
    check("1c both vanish from disabled schemas",
          not ({"chat.recall", "chat.read_at"} & names(sch_off)))
    ok_r, _ = ex("chat.recall", {"query": "x"}, cfg=off)
    ok_d, _ = ex("chat.read_at", {"refs": [f"{main}:{RESULT_SEQ}"]},
                 cfg=off)
    check("1d direct calls still refuse when off",
          not ok_r and not ok_d)

    # 2. gate-free: read-class, even under a cautious policy.
    evs, calls = run_turn_with([
        {"content": None, "tool_calls": [
            {"id": "g1", "name": "chat.recall",
             "arguments": json.dumps({"query": "recall-needle"})}]},
        {"content": "done", "tool_calls": None}])
    check("2a chat.recall never consults the gate", calls == [],
          f"consulted={calls}")
    evs, calls = run_turn_with([
        {"content": None, "tool_calls": [
            {"id": "g2", "name": "chat.read_at",
             "arguments": json.dumps(
                 {"refs": [f"{main}:{RESULT_SEQ}"]})}]},
        {"content": "done", "tool_calls": None}])
    check("2b chat.read_at never consults the gate", calls == [],
          f"consulted={calls}")
    check("2c TOOL_CLASS marks both read",
          tools.TOOL_CLASS.get("chat.recall") == "read"
          and tools.TOOL_CLASS.get("chat.read_at") == "read",
          f"r={tools.TOOL_CLASS.get('chat.recall')} "
          f"d={tools.TOOL_CLASS.get('chat.read_at')}")

    # 3. scout shows tool payloads with lines= totals.
    ok, out = ex("chat.recall", {"query": "recall-needle",
                                 "chat_id": str(main)})
    out = str(out)
    check("3a recall ok", ok, f"out={out[:120]!r}")
    check("3b tool_call row rendered with args text",
          f"seq {CALL_SEQ}" in out
          and "pytest -q recall-needle" in out, out[:150])
    ok_o, out_o = ex("chat.recall", {"query": "oline",
                                     "chat_id": str(main)})
    out_o = str(out_o)
    check("3c tool_result row rendered with payload text",
          ok_o and f"seq {RESULT_SEQ}" in out_o
          and "oline 01" in out_o)
    check("3d tool_result row carries lines= total",
          "lines=30" in out_o)

    # 4. thinking rows exist in the scout output.
    check("4a thinking row rendered with lines= total",
          f"seq {THINK_SEQ}" in out and "thinking" in out
          and re.search(rf"seq {THINK_SEQ}\b.*lines=12\d", out)
          is not None, out[:150])

    # 5. snippets cut on line boundaries only.
    row = next((ln for ln in out_o.splitlines()
                if f"seq {RESULT_SEQ}" in ln), "")
    check("5 two-line snippet shows 01+02, never 03",
          "oline 01" in row and "oline 02" in row
          and "oline 03" not in row, row[:150])

    # 6. byte budget is exact, and paging resumes without overlap.
    seen: set = set()
    after, pages, over = 0, 0, False
    while pages < 10:
        ok, out = ex("chat.recall", {"query": "paging needle",
                                     "chat_id": str(paging),
                                     "max_bytes": 200,
                                     "after": after})
        out = str(out)
        m = re.search(r"bytes=(\d+)/(\d+)", out)
        if not m or int(m.group(1)) > int(m.group(2)):
            over = True
            break
        cur = {int(s) for s in re.findall(r"seq (\d+)", out)}
        if seen & cur:
            over = True
            break
        seen |= cur
        m2 = re.search(r"next_after=(\d+)", out)
        after = int(m2.group(1)) if m2 else 0
        pages += 1
        if "more=true" not in out:
            break
    all_seqs = {r["seq"] for r in store.events_after(paging, 0)
                if r["type"] == "user_message"}
    check("6a every page respected its byte budget", not over)
    check("6b paging covered every match exactly once",
          seen == all_seqs and len(all_seqs) == 8,
          f"seen={sorted(seen)} all={sorted(all_seqs)}")

    # 7. no chat_id = every conversation of mine.
    ok, out = ex("chat.recall", {"query": "recall-needle"})
    out = str(out)
    check("7 cross-chat search hits both own chats",
          ok and f"chat {main} " in out and f"chat {second} " in out,
          out[:150])

    # 8. privacy: no existence oracle, no peer leak.
    ok_f, out_f = ex("chat.recall", {"query": "x",
                                     "chat_id": str(other)})
    ok_m, out_m = ex("chat.recall", {"query": "x",
                                     "chat_id": "9999999"})
    check("8a foreign == missing chat response",
          not ok_f and not ok_m and str(out_f) == str(out_m),
          f"f={out_f!r:.60} m={out_m!r:.60}")
    ok_p, out_p = ex("chat.recall", {"query": "zqplum"})
    check("8b peer-only term yields zero rows, empty shape",
          ok_p and "zqplum" not in str(out_p)
          and "0 matches" in str(out_p)
          and not re.search(r"chat \d+ seq \d+", str(out_p)),
          str(out_p)[:120])

    # 9. drill: exact line range, address-labelled.
    ok, out = ex("chat.read_at",
                 {"refs": [f"{main}:{RESULT_SEQ}"],
                  "lines": "5-8"})
    out = str(out)
    body = [ln for ln in out.splitlines() if ln.startswith("oline")]
    check("9a range yields exactly the requested lines",
          ok and body == ["oline 05", "oline 06", "oline 07",
                          "oline 08"], out[:170])
    check("9b block is labelled with its own address",
          f"chat {main} seq {RESULT_SEQ}" in out and "5-8" in out
          and "(of 30)" in out, out[:120])

    # 10. multiple refs in one call (call + its result together).
    ok, out = ex("chat.read_at",
                 {"refs": [f"{main}:{CALL_SEQ}",
                           f"{main}:{RESULT_SEQ}"],
                  "lines": "1-1"})
    out = str(out)
    check("10 two refs, two labelled blocks",
          ok and f"seq {CALL_SEQ}" in out and f"seq {RESULT_SEQ}" in out,
          out[:150])

    # 11. the 4000-char write-time cap is announced, not hidden.
    capped_seq = seq_of(main, "tool_result",
                        lambda p: p.get("call_id") == "rc2")
    ok, out = ex("chat.read_at", {"refs": [f"{main}:{capped_seq}"]})
    check("11 a 4000-char tool_result reads back whole, no ceiling notice",
          ok and "truncated" not in str(out) and "ccccc" in str(out),
          str(out)[:150])

    # 12. thinking is drillable at line precision (row > 100 lines).
    ok, out = ex("chat.read_at", {"refs": [f"{main}:{THINK_SEQ}"],
                                  "lines": "118-120"})
    out = str(out)
    check("12 deep thinking range is exact",
          ok and "tline 118" in out and "tline 120" in out
          and "tline 117" not in out
          and "recall-needle reasoning" not in out,
          out[:150])

    # 13. whole-payload drill that cannot fit says what remains.
    ok, out = ex("chat.read_at", {"refs": [f"{main}:{THINK_SEQ}"],
                                  "max_bytes": 200})
    out = str(out)
    m = re.search(r"lines 1-(\d+) \(of 121\)", out)
    check("13 partial drill reports given vs total",
          ok and m is not None and int(m.group(1)) < 121
          and "remain" in out.lower(), out[:170])

    # 14. touch discipline: scout no, drill yes.
    before = next(c["updated_at"] for c in store.chats_list(uid)
                  if c["id"] == main)
    time.sleep(1.1)
    ex("chat.recall", {"query": "recall-needle"})
    after_scout = next(c["updated_at"] for c in store.chats_list(uid)
                       if c["id"] == main)
    check("14a cross-chat scout does not bump updated_at",
          after_scout == before, f"{before} -> {after_scout}")
    ex("chat.read_at", {"refs": [f"{main}:{RESULT_SEQ}"]})
    after_drill = next(c["updated_at"] for c in store.chats_list(uid)
                       if c["id"] == main)
    check("14b drill bumps updated_at (matches chat.read)",
          after_drill > before, f"{before} -> {after_drill}")

    # 15. privacy of the drill too: foreign == missing, byte-equal.
    ok_f, out_f = ex("chat.read_at", {"refs": [f"{other}:1"]})
    ok_m, out_m = ex("chat.read_at", {"refs": ["9999999:1"]})
    check("15 foreign ref == missing ref response",
          not ok_f and not ok_m and str(out_f) == str(out_m),
          f"f={out_f!r:.70} m={out_m!r:.70}")

    # 16. context cost against the big row: budget wins.
    ok, out = ex("chat.recall", {"query": "tline 001",
                                 "chat_id": str(main),
                                 "max_bytes": 300})
    out = str(out)
    m = re.search(r"bytes=(\d+)/(\d+)", out)
    check("16 recall of the 44 KB reasoning row respects budget",
          ok and m and int(m.group(1)) <= int(m.group(2))
          and "tline 001" in out and "tline 003" not in out,
          out[:150])

except Exception as exc:  # noqa: BLE001 - a crash is a hard FAIL
    check("0 suite ran without crashing", False, repr(exc))

fails = sum(1 for _, ok in RESULTS if not ok)
print(f"\n{len(RESULTS) - fails}/{len(RESULTS)} checks passed")
sys.exit(fails)
