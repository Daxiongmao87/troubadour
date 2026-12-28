"""gh #72: agent-run projects, supervised during idle time.

The contract this pins, blocker by blocker:

  B1  a supervision tick submits the project turn and returns; the
      main chat's turn bookkeeping never carries a project turn
      (assert: tick returns fast while is_busy(project_chat) is true);
  B2  user_busy_human() is the idle predicate - agent-kind chats do
      NOT make a user busy for nightly/check-in/heartbeat purposes,
      while user_busy() keeps its any-chat meaning for the reaper;
  B3  depth-1 project turns are compacted (assert: 22 long turns keep
      every request bounded and the project chat grows a summary);
  B4  a sensitive-write inside a project turn never blocks a thread:
      the approval row + needs_you feed row exist, the project parks
      in waiting, and the tick's thread finished.

Plus the shipped surface: verdict classification (continue keeps the
worker going; done and needs-input are CLAIMS that park the project in
review and wake the manager, never ``done``), a continue verdict
scheduling the next check at once (no backoff ladder), no stint cap
on checks or output, the manager's accept being the only road to done,
stop and accept winning over a late verdict, no fixed ceiling on how many
projects run at once, project.note starting a fresh stint on a parked
project, the
main chat gaining zero events across a plain lifecycle, and project.*
schemas rebuilt away - not refused - when SUBAGENT_ENABLED=false.

Script-style like the other tests/: PASS/FAIL per check, exit
non-zero on any FAIL. Pure store + engine + scripted client.chat;
no network, no browser, no server.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, tools  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


class Hub:
    def publish(self, chat_id, ev):
        pass

    VIEWERS: set = set()

    def count(self, chat_id):
        return 1 if chat_id in self.VIEWERS else 0


class Manager:
    """Doubles as the sandbox the loop sees (get_takeover)."""

    def ensure(self, uid):
        return {"mode": "stub"}

    def run(self, uid, cmd, stdin=None):
        return {"rc": 0, "out": "stub out", "err": ""}

    def get_takeover(self, uid):
        return False


tmp = Path(tempfile.mkdtemp(prefix="tbprj-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
config.PROJECT_TICK_S = 1
store = Store(str(tmp / "d.db"))
# server/feed.feed_post resolves the store through the deps
# singleton; production has exactly one store per process, so
# the test points that singleton at its own Store and Feed rows
# land where the checks read them.
from server import deps as _deps_mod  # noqa: E402
_deps_mod.store = store
uid = store.create_user("prj@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k",
                         "model": "m", "proactive": "all",
                         "context_window": 16384})
eng = Engine(store, Manager(), Hub())


class Scripted:
    """Cycle through one action per tool-enabled call. Tool-less
    compaction and independent reviews keep their own responses.

    Actions: ("ok", text) answers text; ("sleep", s, text) sleeps and
    answers; ("tool",) answers an fs.read tool call; ("big",) answers
    a 4 KB-output tool call; ("sensitive",) answers a persona.write
    tool call (sensitive-write class); ("verdict", v, text) answers
    text ending with the machine verdict line.
    Every turn array is recorded so "the request stayed bounded" is
    a measured claim.
    """

    def __init__(self, actions):
        self.actions = list(actions)
        self.calls: list[dict] = []
        self.n = 0
        self.tool_n = 0

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        self.n += 1
        self.calls.append({"len": len(json.dumps(messages, default=str)),
                           "model": cfg["model"]})
        if not tools:
            # The fold's summariser rides this same client with no
            # tool schemas (client.chat(cfg, messages, None, ...)).
            # It always gets a text answer, so a fold that decides
            # to land mid-B3 can persist its summary row. The accept's
            # independent reader is the other tool-less caller: it says
            # NONE (every requirement shown) unless a test says otherwise.
            if "independent reviewer" in str(messages[0].get("content")):
                return {"content": READER_SAYS, "reasoning": None,
                        "tool_calls": [], "usage": {}}
            return {"content": "folded: earlier supervision work",
                    "reasoning": None, "tool_calls": [], "usage": {}}
        # Scripted actions belong to tool-carrying calls only: a fold
        # summary must not consume one, or how many rounds a script
        # yields drifts with prompt size and fold frequency (#444).
        self.tool_n += 1
        act = self.actions[(self.tool_n - 1) % len(self.actions)]
        kind = act[0]
        if kind == "sleep":
            time.sleep(act[1])
            return {"content": act[2], "reasoning": None,
                    "tool_calls": [], "usage": {}}
        if kind == "tool":
            return {"content": None, "reasoning": None,
                    "tool_calls": [{"id": f"c{self.n}", "name": "fs.read",
                                    "arguments": '{"path":"/x"}'}],
                    "usage": {}}
        if kind == "toolsleep":
            time.sleep(act[1])
            return {"content": None, "reasoning": None,
                    "tool_calls": [{"id": f"c{self.n}", "name": "shell",
                                    "arguments": '{"cmd":"ls"}'}],
                    "usage": {}}
        if kind == "big":
            return {"content": None, "reasoning": None,
                    "tool_calls": [{"id": f"c{self.n}", "name": "shell",
                                    "arguments": '{"cmd":"ls"}'}],
                    "usage": {}}
        if kind == "sensitive":
            return {"content": None, "reasoning": None,
                    "tool_calls": [{"id": f"c{self.n}",
                                    "name": "persona.write",
                                    "arguments":
                                        '{"name":"n","soul":"s"}'}],
                    "usage": {}}
        return {"content": act[1], "reasoning": None,
                "tool_calls": [], "usage": {}}


READER_SAYS = "NONE"
TOOL_BIG = "B" * 4096
EXEC_SEEN: list[str] = []
_orig_execute = tools.execute


def fake_execute(user_id, name, args, store, sandbox, cfg, chat_id):
    EXEC_SEEN.append(name)
    if name in ("shell", "fs.read"):
        return True, TOOL_BIG
    return True, "ok"


tools.execute = fake_execute
_orig_chat = client.chat



def new_project(title="ship the report", spec="write the 200-word report"):
    return store.project_add(uid, title, spec, time.time())


def wait_for(fn, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return fn()


def run_script(actions):
    scripted = Scripted(actions)
    client.chat = scripted.chat
    return scripted


def restore():
    client.chat = _orig_chat


def await_report_turn(chat_id, after_seq, timeout=10.0):
    """Wait until the manager's turn on a Project report posted after
    ``after_seq`` has run to its end. The scripted client must stay
    installed until then: a manager turn that outlives restore() would
    fall through to the real client and stall on a DNS lookup."""
    def settled():
        evs = store.events_after(chat_id, after_seq)
        return (any((e["payload"] or {}).get("label") == "Project report"
                    for e in evs)
                and any(e["type"] in ("assistant_message", "error")
                        for e in evs)
                and not eng.is_busy(chat_id))
    return wait_for(settled, timeout)


def feed_rows():
    con = store._conn.execute(
        "SELECT kind, important FROM feed_items WHERE user_id = ?",
        (uid,))
    return [(r[0], bool(r[1])) for r in con.fetchall()]


# ---------------------------------------------------------------- store
try:
    p = new_project()
    check("project_add returns a queued row with an agent-kind chat",
          p["status"] == "queued" and p["next_check_at"] >= 0,
          json.dumps({k: p.get(k) for k in
                      ("status", "next_check_at", "chat_id")}))
    chat = store.chat_get(uid, p["chat_id"])
    check("the project transcript is a hidden agent-kind chat",
          chat is not None and chat["kind"] == "agent",
          str(chat and chat["kind"]))
    due = [r["id"] for r in store.project_due(time.time())]
    check("project_due returns the due queued project",
          p["id"] in due, str(due))
    later = store.project_add(uid, "later", "s", time.time() + 900)
    due2 = [r["id"] for r in store.project_due(time.time())]
    check("project_due skips a not-yet-due project",
          later["id"] not in due2 and p["id"] in due2)
except Exception as exc:  # noqa: BLE001
    check("project_add returns a queued row with an agent-kind chat",
          False, repr(exc))
    check("the project transcript is a hidden agent-kind chat",
          False, repr(exc))
    check("project_due returns the due queued project", False, repr(exc))
    check("project_due skips a not-yet-due project", False, repr(exc))
    p = None

# ---------------------------------------------------------------- B2
try:
    main_chat = store.assistant_chat(uid)
    pc = p["chat_id"] if p else 0
    eng._busy.add(pc)
    check("user_busy() counts a project chat (reaper keeps seeing it)",
          eng.user_busy(uid))
    check("user_busy_human() excludes agent-kind chats",
          not eng.user_busy_human(uid))
    eng._busy.add(main_chat)
    check("user_busy_human() counts a human chat", eng.user_busy_human(uid))
    eng._busy.discard(main_chat)
    eng._busy.discard(pc)
except Exception as exc:  # noqa: BLE001
    for n in ("user_busy() counts a project chat (reaper keeps seeing it)",
              "user_busy_human() excludes agent-kind chats",
              "user_busy_human() counts a human chat"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- B1 + verdicts
try:
    p = new_project()
    pc = p["chat_id"]
    seq0_main = store.events_last_seq(store.assistant_chat(uid))
    s = run_script([("ok", "the report is drafted. [project: continue]")])
    t0 = time.time()
    eng._project_tick(store.project_get(p["id"]))
    dt = time.time() - t0
    check("B1: the tick submits and returns without waiting",
          dt < 0.25 and eng.is_busy(pc), f"dt={dt:.3f}s")
    finished = wait_for(lambda: not eng.is_busy(pc))
    restore()
    row = store.project_get(p["id"])
    check("the turn ran in the project chat and counted one check",
          finished and row["status"] == "running" and row["checks"] == 1,
          json.dumps({k: row[k] for k in ("status", "checks")}))
    n_evs = len(store.events_after(pc, 0))
    seq1_main = store.events_last_seq(store.assistant_chat(uid))
    check("the lifecycle added zero events to the main chat",
          seq1_main == seq0_main and n_evs > 0,
          f"main {seq0_main}->{seq1_main}, project rows {n_evs}")
    ev_types = [e["type"] for e in store.events_after(pc, 0)]
    check("the supervision turn is an engine-sourced row in its chat",
          "user_message" in ev_types and "assistant_message" in ev_types)
except Exception as exc:  # noqa: BLE001
    for n in ("B1: the tick submits and returns without waiting",
              "the turn ran in the project chat and counted one check",
              "the lifecycle added zero events to the main chat",
              "the supervision turn is an engine-sourced row in its chat"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- next check
try:
    p = new_project()
    deltas = []
    for i in range(4):
        row = store.project_get(p["id"])
        s = run_script([("ok", "more work. [project: continue]")])
        eng._project_tick(row)
        wait_for(lambda: not eng.is_busy(p["chat_id"]))
        restore()
        row = store.project_get(p["id"])
        deltas.append(round(row["next_check_at"] - time.time()))
    check("a continue verdict makes the next check due at once, every time (no ladder)",
          all(d <= 1 for d in deltas) and row["status"] == "running", str(deltas))
except Exception as exc:  # noqa: BLE001
    check("a continue verdict makes the next check due at once, every time (no ladder)",
          False, repr(exc))

# ---------------------------------------------------------------- done is a claim
try:
    p = new_project()
    main_chat = store.assistant_chat(uid)
    seq0 = store.events_last_seq(main_chat)
    digests0 = len([k for k, _ in feed_rows() if k == "digest"])
    Hub.VIEWERS = {main_chat}        # someone is watching: no "while you were away" card
    s = run_script([("ok", "all done. [project: done]")])
    eng._project_tick(store.project_get(p["id"]))
    wait_for(lambda: store.project_get(p["id"])["status"] == "review", 6)
    await_report_turn(main_chat, seq0)
    restore()
    row = store.project_get(p["id"])
    check("a done verdict is a claim: the project parks in review, not done",
          row["status"] == "review" and row["review_reason"] == "done-claimed"
          and not row["finished_at"] and row["last_report"], json.dumps(
              {k: row[k] for k in ("status", "review_reason")}))
    Hub.VIEWERS = set()
    check("a done claim posts no digest (only the manager's accept does)",
          len([k for k, _ in feed_rows() if k == "digest"]) == digests0)
    notes = [e for e in store.events_after(main_chat, seq0)
             if e["type"] == "user_message"
             and (e["payload"] or {}).get("label") == "Project report"]
    check("the manager (main chat) is told, once, with the claim and spec",
          len(notes) == 1 and "waiting for your decision" in
          notes[0]["payload"]["text"]
          and "write the 200-word report" in notes[0]["payload"]["text"]
          and "claim" in notes[0]["payload"]["text"],
          str(notes[:1])[:160])
    eng._project_notify(p["id"])
    again = [e for e in store.events_after(main_chat, seq0)
             if (e["payload"] or {}).get("label") == "Project report"]
    check("a second notify is a no-op (exactly-once)", len(again) == 1)
except Exception as exc:  # noqa: BLE001
    for n in ("a done verdict is a claim: the project parks in review, "
              "not done",
              "a done claim posts no digest (only the manager's accept "
              "does)",
              "the manager (main chat) is told, once, with the claim and "
              "spec",
              "a second notify is a no-op (exactly-once)"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- needs-input
try:
    p = new_project()
    seq0 = store.events_last_seq(store.assistant_chat(uid))
    s = run_script([("ok", "I need the file path. [project: needs-input]")])
    eng._project_tick(store.project_get(p["id"]))
    wait_for(lambda: store.project_get(p["id"])["status"] == "review", 6)
    await_report_turn(store.assistant_chat(uid), seq0)
    restore()
    row = store.project_get(p["id"])
    check("needs-input goes to the manager: review, reason needs-input",
          row["status"] == "review"
          and row["review_reason"] == "needs-input", str(row["status"]))
    due_now = [r["id"] for r in store.project_due(time.time())]
    check("a project in review is not due until the manager acts",
          p["id"] not in due_now, str(due_now))
except Exception as exc:  # noqa: BLE001
    for n in ("needs-input goes to the manager: review, reason needs-input",
              "a project in review is not due until the manager acts"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- B4 unattended approval
try:
    p = new_project()
    EXEC_SEEN.clear()
    s = run_script([("sensitive",),
                    ("ok", "it was denied, I will wait. "
                     "[project: needs-input]")])
    t0 = time.time()
    eng._project_tick(store.project_get(p["id"]))
    # the tick itself must not be the blocker; and with nobody at the
    # approval the thread must still finish (no ev.wait() forever).
    finished = wait_for(lambda: not eng.is_busy(p["chat_id"]), 4)
    dt = time.time() - t0
    restore()
    row = store.project_get(p["id"])
    appr = store._conn.execute(
        "SELECT tool FROM approvals WHERE user_id = ? AND chat_id = ?",
        (uid, p["chat_id"])).fetchall()
    needs = [t for t in appr if t[0] == "persona.write"]
    check("B4: the tick thread finished with the approval unresolved",
          finished and dt < 4, f"dt={dt:.2f}s finished={finished}")
    check("B4: the blocked write created the approval row",
          len(needs) == 1, str(appr))
    check("B4: the project parked waiting, not running",
          row["status"] in ("waiting", "running")
          and row["status"] == "waiting", str(row["status"]))
    check("B4: the gated tool never ran",
          "persona.write" not in EXEC_SEEN, str(EXEC_SEEN))
except Exception as exc:  # noqa: BLE001
    for n in ("B4: the tick thread finished with the approval unresolved",
              "B4: the blocked write created the approval row",
              "B4: the project parked waiting, not running",
              "B4: the gated tool never ran"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- no stint caps
try:
    p = new_project()
    store.project_set(p["id"], {"stint_checks": 5000, "stint_chars": 10 ** 8})
    seq0 = store.events_last_seq(store.assistant_chat(uid))
    s = run_script([("ok", "claim. [project: done]")])
    eng._project_tick(store.project_get(p["id"]))
    wait_for(lambda: store.project_get(p["id"])["status"]
             in ("review", "failed"), 6)
    await_report_turn(store.assistant_chat(uid), seq0)
    restore()
    row = store.project_get(p["id"])
    wchat = store.events_after(p["chat_id"], 0)
    check("5000 checks and 100M chars into a stint, the worker still runs and its verdict decides",
          row["status"] == "review" and row["review_reason"] == "done-claimed"
          and len(wchat) > 0,
          json.dumps({k: row[k] for k in ("status", "review_reason")}))
except Exception as exc:  # noqa: BLE001
    check("5000 checks and 100M chars into a stint, the worker still runs and its verdict decides",
          False, repr(exc))

# ---------------------------------------------------------------- a turn is not cut
try:
    # Keep the no-stint-cap control above the fixture's context-fit floor.
    # The separate 16k case below pins what happens when fit runs out of room.
    store.settings_put(uid, {"context_window": 24000})
    p = new_project()
    s = run_script([("big",)] * 80 + [("ok", "finished. [project: continue]")])
    eng._project_tick(store.project_get(p["id"]))
    # A busy runner can still be processing tool results at 40 seconds.
    # Require the scripted final reply and idle worker before checking the stint.
    finished = wait_for(
        lambda: s.tool_n >= 81 and not eng.is_busy(p["chat_id"])
        and store.project_get(p["id"])["status"] == "running", timeout=120)
    restore()
    row = store.project_get(p["id"])
    rounds = len([e for e in store.events_after(p["chat_id"], 0)
                  if e["type"] == "tool_result"])
    # (fold summaries do not consume scripted actions, so all 80
    # scripted rounds run: well past the 7 rounds a 30000-char budget
    # used to allow is what matters)
    check("one worker turn runs all 80 tool rounds; no output budget cuts it off",
          finished and rounds == 80 and s.tool_n == 81 and row["stint_chars"] > 100000,
          f"finished={finished} stint_chars={row['stint_chars']} tool rounds={rounds} tool_n={s.tool_n} n={s.n} status={row['status']}")
    check("a long turn ending in continue keeps the project running, not handed back",
          row["status"] == "running" and row["review_reason"] is None,
          f"{row['status']} {row['review_reason']}")
except Exception as exc:  # noqa: BLE001
    for n in ("one worker turn runs all 80 tool rounds; no output budget cuts it off",
              "a long turn ending in continue keeps the project running, not handed back"):
        check(n, False, repr(exc))
finally:
    store.settings_put(uid, {"context_window": 16384})

try:
    p = new_project()
    s = run_script([("toolsleep", 0.25)] * 60 + [("ok", "end. [project: continue]")])
    eng._project_tick(store.project_get(p["id"]))
    wait_for(lambda: s.n >= 2, 10)
    t0 = time.time()
    stopped = eng.stop(uid, p["chat_id"])
    finished = wait_for(lambda: not eng.is_busy(p["chat_id"]), 6)
    took = time.time() - t0
    rounds = len([e for e in store.events_after(p["chat_id"], 0)
                  if e["type"] == "tool_result"])
    restore()
    check("Stop interrupts a RUNNING worker turn, not only the next one",
          stopped and finished and took < 2.5 and rounds < 20,
          f"stopped={stopped} finished={finished} took={took:.1f}s rounds={rounds}")
    store.project_set(p["id"], {"status": "cancelled", "next_check_at": 0})
except Exception as exc:  # noqa: BLE001
    check("Stop interrupts a RUNNING worker turn, not only the next one",
          False, repr(exc))

# ---------------------------------------------------------------- 16k context fit (#453)
try:
    p = new_project()
    s = run_script([("big",)] * 80 + [("ok", "finished. [project: continue]")])
    eng._project_tick(store.project_get(p["id"]))
    settled = wait_for(lambda: store.events_last_seq(p["chat_id"]) > 0
                       and not eng.is_busy(p["chat_id"]), 25)
    restore()
    evs = store.events_after(p["chat_id"], 0)
    calls = [e["payload"]["call_id"] for e in evs if e["type"] == "tool_call"]
    results = [e["payload"] for e in evs if e["type"] == "tool_result"]
    dropped = [e for e in evs if e["type"] == "status"
               and e["payload"].get("text") ==
               "Sent without tool definitions to fit the model's context window."]
    replies = [e for e in evs if e["type"] == "assistant_message"
               and not e["payload"].get("harness")]
    check("16k worker names context degradation before answering without tools",
          settled and len(dropped) == len(replies) == 1
          and evs.index(dropped[0]) < evs.index(replies[0])
          and 0 < len(results) == s.tool_n < 80,
          f"rounds={len(results)} tool_requests={s.tool_n} statuses={len(dropped)}"
          f" replies={len(replies)}")
    row = store.project_get(p["id"])
    check("16k fit preserves completed work without marking the project done",
          settled and bool(calls) and calls == [r["call_id"] for r in results]
          and all(r["ok"] and r["output"] == TOOL_BIG for r in results)
          and row["status"] == "running" and row["review_reason"] is None,
          f"calls={len(calls)} results={len(results)} status={row['status']}")
    store.project_set(p["id"], {"status": "cancelled", "next_check_at": 0})
except Exception as exc:  # noqa: BLE001
    for n in ("16k worker names context degradation before answering without tools",
              "16k fit preserves completed work without marking the project done"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- stop wins
try:
    p = new_project()
    # Flake fix ("stopped=False" once in five): this section's own
    # project_set(cancelled) raced the turn thread's cancelled
    # guard - _project_turn returns without starting when the row
    # reads cancelled before project_begin_turn (engine.py "the
    # stop landed between the tick and this launch"), busy is
    # already released when stop() runs, and "nothing running" is
    # the correct answer. That guard is pinned by the next check;
    # this one is about stop reaching a RUNNING turn, so the
    # section now waits until the scripted request is in flight -
    # past every guard - before flipping the row and stopping.
    slots = wait_for(lambda: not eng._project_live, 10)
    s = run_script([("sleep", 1.0, "late. [project: done]")])
    eng._project_tick(store.project_get(p["id"]))
    inflight = wait_for(lambda: s.n >= 1, 10)
    busy_seen = inflight and eng.is_busy(p["chat_id"])
    store.project_set(p["id"], {"status": "cancelled",
                                "finished_at": time.time(),
                                "next_check_at": 0})
    stopped = eng.stop(uid, p["chat_id"])
    finished = wait_for(lambda: not eng.is_busy(p["chat_id"]), 6)
    restore()
    row = store.project_get(p["id"])
    check("stop reaches the running project turn",
          slots and busy_seen and stopped and finished,
          f"slots={slots} busy_seen={busy_seen} stopped={stopped}")
    check("cancelled wins over the turn's late done verdict",
          row["status"] == "cancelled", str(row["status"]))
except Exception as exc:  # noqa: BLE001
    for n in ("stop reaches the running project turn",
              "cancelled wins over the turn's late done verdict"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- no ceiling
try:
    a = new_project("job a", "sa")
    b = new_project("job b", "sb")
    c = new_project("job c", "sc")
    s = run_script([("sleep", 1.2, "x. [project: continue]")])
    for pr in (a, b, c):
        eng._project_tick(store.project_get(pr["id"]))
    together = wait_for(lambda: all(eng.is_busy(pr["chat_id"])
                                    for pr in (a, b, c)), 3)
    check("three projects run at the same time: no fixed ceiling queues one",
          together, f"busy={[eng.is_busy(pr['chat_id']) for pr in (a, b, c)]}")
    wait_for(lambda: not any(eng.is_busy(pr["chat_id"]) for pr in (a, b, c)), 8)
    restore()
except Exception as exc:  # noqa: BLE001
    check("three projects run at the same time: no fixed ceiling queues one",
          False, repr(exc))

# ---------------------------------------------------------------- B3 bounded
try:
    p = new_project("long job", "keep going")
    # Measured at HEAD (probe this session): window 24000 resolves
    # budget 18880 tokens at the default 2.0 ratio -- above the
    # skeleton floor, so the fold cuts history instead of the fit
    # ladder eating instructions/tools. The ~4.3 KB tool round per
    # turn crosses that cap around turn five; from there every
    # request rides the fold (keep=2) and stays flat.
    store.settings_put(uid, {"context_window": 24000})
    lens = []
    s = Scripted([("big",), ("ok", "progress. [project: continue]")])
    client.chat = s.chat
    for _ in range(22):
        row = store.project_get(p["id"])
        row = dict(row)
        row["next_check_at"] = time.time() - 1  # due now, no sleeping
        eng._project_tick(row)
        wait_for(lambda: not eng.is_busy(p["chat_id"]), 10)
        lens.append(max(c["len"] for c in s.calls))
    restore()
    row = store.project_get(p["id"])
    # Bounded means capped by the window, not flat: the fold lets a
    # request ride to its aim (budget 18880 tokens x 2.0 ratio =
    # 37760 chars, measured in the probe) and cuts it back, so the
    # sawtooth lives under 40000. Unbounded growth is 22 turns x
    # 4.3 KB + skeleton, north of 110 KB.
    check("B3: 22 project turns keep every request bounded",
          len(lens) == 22 and max(lens) <= 40000,
          f"max={max(lens)} first={lens[3]} last={lens[-1]}")
    types = [e["type"] for e in store.events_after(p["chat_id"], 0)]
    check("B3: project turns really compact (summary row)",
          "summary" in types, str(sorted(set(types))))
except Exception as exc:  # noqa: BLE001
    for n in ("B3: 22 project turns keep every request bounded",
              "B3: project turns really compact (summary row)"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- note resume
try:
    p = new_project()
    store.project_set(p["id"], {"status": "waiting", "next_check_at": 0})
    cfg = dict(store.settings_get(uid))
    cfg["_engine"] = eng
    # The module ships with project.* schemas stripped; the note
    # check drives the shipped handler path, so flip the runtime
    # flag and use the real execute wrapper for this call.
    tools.execute = _orig_execute
    tools.SUBAGENT_ENABLED = True
    okc, out = tools.execute(uid, "project.note",
                             {"project_id": p["id"],
                              "note": "stop, the user changed the spec"},
                             store, Manager(), cfg, 0)
    row = store.project_get(p["id"])
    evs = store.events_after(p["chat_id"], 0)
    note_rows = [e for e in evs if e["type"] == "user_message"
                 and (e["payload"] or {}).get("source") == "engine"
                 and "changed the spec" in str(e["payload"].get("text"))]
    check("project.note writes the instruction into the project chat",
          okc and len(note_rows) == 1, str(out))
    check("project.note resumes a waiting project",
          row["status"] == "queued"
          and p["id"] in [r["id"] for r in store.project_due(time.time())],
          str(row["status"]))
    tools.SUBAGENT_ENABLED = False
except Exception as exc:  # noqa: BLE001
    for n in ("project.note writes the instruction into the project chat",
              "project.note resumes a waiting project"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- manager tools
def seed_manager_turn(pid, cmd="cat report.md", chat=None):
    """The manager's own turn, as the log holds it: the Project report that
    woke it, then a check it ran. (project.submit verifies against this.)"""
    chat = chat or store.assistant_chat(uid)
    store.events_append(chat, "user_message", {
        "text": f'Project {pid} "x" is waiting for your decision',
        "source": "engine", "label": "Project report"})
    store.events_append(chat, "tool_call", {"call_id": f"e{pid}", "name": "shell",
                                            "args": {"cmd": cmd}})
    store.events_append(chat, "tool_result", {"call_id": f"e{pid}", "ok": True,
                                              "output": "200 words, 2 sections"})
    return chat


def accept(pid, summary="report.md exists, 200 words, checked", chat=None, **kw):
    """project.submit as a manager that did its checking."""
    chat = seed_manager_turn(pid, chat=chat)
    args = dict(project_id=pid, summary=summary, evidence=["cat report.md"],
                not_done="Nothing else was asked for; no tests exist for it.")
    args.update(kw)
    return manager_call("project.submit", chat_id=chat, **args)


def manager_call(name, chat_id=0, **args):
    """Drive a project tool exactly as the manager's turn would."""
    tools.execute = _orig_execute
    tools.SUBAGENT_ENABLED = True
    try:
        cfg = dict(store.settings_get(uid))
        cfg["_engine"] = eng
        run_script([("ok", "unused")])      # the independent reader's endpoint
        return tools.execute(uid, name, args, store, Manager(), cfg, chat_id)
    finally:
        restore()
        tools.SUBAGENT_ENABLED = False
        tools.execute = fake_execute


try:
    p = new_project()
    store.project_set(p["id"], {"status": "review", "review_reason": "needs-input",
                                "next_check_at": 0, "stint_checks": 3,
                                "stint_chars": 4000, "checks": 3,
                                "last_report": "halfway there",
                                "notified_at": time.time()})
    ok, out = manager_call("project.note", project_id=p["id"],
                           note="keep going on part two")
    row = store.project_get(p["id"])
    check("a note on a project in review starts a fresh stint",
          ok and row["status"] == "queued" and row["stint"] == 2
          and row["stint_checks"] == 0 and row["stint_chars"] == 0
          and row["review_reason"] is None and not row["notified_at"],
          json.dumps({k: row[k] for k in ("status", "stint",
                                          "stint_checks", "stint_chars")}))
    check("the next review can compare against the previous stint's report",
          row["prev_report"] == "halfway there", str(row["prev_report"]))
    kept = [e for e in store.events_after(p["chat_id"], 0)
            if (e["payload"] or {}).get("keep")
            and "part two" in str(e["payload"].get("text"))]
    check("the note is stored as a kept row in the worker's transcript",
          len(kept) == 1)
    check("lifetime checks are only a count: a new stint starts its own at zero",
          row["checks"] == 3 and row["stint_checks"] == 0)
except Exception as exc:  # noqa: BLE001
    for n in ("a note on a project in review starts a fresh stint",
              "the next review can compare against the previous stint's "
              "report",
              "the note is stored as a kept row in the worker's transcript",
              "lifetime checks are only a count: a new stint starts its own "
              "at zero"):
        check(n, False, repr(exc))

try:
    p = new_project()
    store.project_set(p["id"], {"status": "review",
                                "review_reason": "done-claimed",
                                "next_check_at": 0,
                                "last_report": "claims it is done"})
    asks0 = len([k for k, _ in feed_rows() if k == "needs_you"])
    ok, out = accept(p["id"])
    row = store.project_get(p["id"])
    check("project.submit puts it with the stakeholder: not done, no finish time, summary kept",
          ok and row["status"] == "stakeholder_review" and not row["finished_at"]
          and "200 words" in row["last_report"], str(out))
    check("submitting posts the 'ready for your review' Feed row",
          len([k for k, _ in feed_rows() if k == "needs_you"]) == asks0 + 1)
    oks, outs = manager_call("project.stop", project_id=p["id"])
    check("the manager cannot stop a project that is with the stakeholder",
          not oks and store.project_get(p["id"])["status"] == "stakeholder_review", str(outs))
    ok2, out2 = accept(p["id"], summary="again")
    check("a submitted project cannot be submitted twice", not ok2, str(out2))
    fin = eng.project_decide(uid, p["id"], "accept")
    check("only the stakeholder's accept makes it done",
          fin and fin["status"] == "done" and fin["finished_at"], str(fin and fin["status"]))
    ok3, out3 = manager_call("project.stop", project_id=p["id"])
    check("stop cannot turn a done project into cancelled",
          not ok3 and store.project_get(p["id"])["status"] == "done",
          str(out3))
    ok4, out4 = manager_call("project.note", project_id=p["id"],
                             note="the owner wants multiplayer too",
                             ask="Also add multiplayer",
                             criteria=[{"text": "two players can join", "origin": "owner"}])
    row4 = store.project_get(p["id"])
    check("new work for a done project picks it up again (the game is the project, not a new one)",
          ok4 and row4["status"] == "queued" and row4["stint"] == 2 and not row4["finished_at"]
          and "Also add multiplayer" in row4["ask"] and "two players can join" in row4["criteria"],
          f"{out4} {row4['status']} stint={row4['stint']}")
except Exception as exc:  # noqa: BLE001
    for n in ("project.submit puts it with the stakeholder: not done, no finish time, summary kept",
              "submitting posts the 'ready for your review' Feed row",
              "the manager cannot stop a project that is with the stakeholder",
              "a submitted project cannot be submitted twice",
              "only the stakeholder's accept makes it done",
              "stop cannot turn a done project into cancelled",
              "new work for a done project picks it up again (the game is the project, not a new one)"):
        check(n, False, repr(exc))

try:
    p = new_project()
    slots = wait_for(lambda: not eng._project_live, 10)
    s = run_script([("sleep", 1.0, "late. [project: continue]")])
    eng._project_tick(store.project_get(p["id"]))
    inflight = wait_for(lambda: s.n >= 1, 10)
    okd, outd = accept(p["id"], summary="accepted mid-turn")
    finished = wait_for(lambda: not eng.is_busy(p["chat_id"]), 6)
    restore()
    row = store.project_get(p["id"])
    check("a submission outvotes the running turn's late continue verdict",
          slots and inflight and okd and finished
          and row["status"] == "stakeholder_review",
          f"status={row['status']} ok={okd} {outd}")
except Exception as exc:  # noqa: BLE001
    check("a submission outvotes the running turn's late continue verdict",
          False, repr(exc))

try:
    mgr = store.chat_create(uid, "the manager", "side")["id"]
    p = store.project_add(uid, "owned", "spec", time.time(), manager_chat_id=mgr)
    check("the project remembers the chat that created it as its manager",
          p["manager_chat_id"] == mgr, str(p["manager_chat_id"]))
    hidden = store.chat_create(uid, "a worker chat", "agent")["id"]
    q = store.project_add(uid, "nested", "spec", time.time(), manager_chat_id=hidden)
    check("a hidden worker chat never manages: the main chat does",
          q["manager_chat_id"] == store.assistant_chat(uid),
          str(q["manager_chat_id"]))
    seq_m = store.events_last_seq(mgr)
    seq_a = store.events_last_seq(store.assistant_chat(uid))
    store.project_set(p["id"], {"status": "review",
                                "review_reason": "needs-input",
                                "next_check_at": 0, "notified_at": 0,
                                "last_report": "which file?"})
    store.settings_put(uid, {"paused": True})
    eng._project_notify(p["id"])
    pending = [r["id"] for r in store.project_review_pending()]
    check("a paused account is told nothing; the notice stays pending",
          p["id"] in pending
          and store.events_last_seq(mgr) == seq_m, str(pending))
    store.settings_put(uid, {"paused": False})
    s = run_script([("ok", "I will look into it.")])
    eng._project_notify(p["id"])
    await_report_turn(mgr, seq_m)
    restore()
    reports = [e for e in store.events_after(mgr, seq_m)
               if (e["payload"] or {}).get("label") == "Project report"]
    check("after resume the report goes to the manager chat, not the main",
          len(reports) == 1 and "which file?" in
          reports[0]["payload"]["text"]
          and store.events_last_seq(store.assistant_chat(uid)) == seq_a,
          str(len(reports)))
    check("a delivered notice leaves the pending list",
          p["id"] not in [r["id"] for r in store.project_review_pending()])
except Exception as exc:  # noqa: BLE001
    store.settings_put(uid, {"paused": False})
    for n in ("the project remembers the chat that created it as its "
              "manager",
              "a hidden worker chat never manages: the main chat does",
              "a paused account is told nothing; the notice stays pending",
              "after resume the report goes to the manager chat, not the "
              "main",
              "a delivered notice leaves the pending list"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- schemas
try:
    names = {s["function"]["name"] for s in tools.TOOL_SCHEMAS}
    check("project.* schemas are absent when subagents are off",
          "project.add" not in names, str(sorted(n for n in names
                                                 if n.startswith("project"))))
    r = subprocess.run(
        [sys.executable, "-c",
         "import os; os.environ['TROUBADOUR_SUBAGENT_ENABLED']='true';"
         "import sys; sys.path.insert(0,'');"
         "import agentcore.tools as t;"
         "n={s['function']['name'] for s in t.TOOL_SCHEMAS};"
         "print(sorted(x for x in n if x.startswith('project')))"],
        cwd=str(Path(__file__).resolve().parent.parent),
        capture_output=True, text=True, timeout=30)
    got = r.stdout.strip()
    check("project.* schemas ship when SUBAGENT_ENABLED=true",
          all(k in got for k in ("project.add", "project.status",
                                 "project.note", "project.submit",
                                 "project.stop")),
          f"rc={r.returncode} out={got[:120]} err={r.stderr[:120]}")
    cls_ok = (tools.TOOL_CLASS.get("project.status") == "read"
              and tools.TOOL_CLASS.get("project.add") == "write"
              and tools.TOOL_CLASS.get("project.note") == "write"
              and tools.TOOL_CLASS.get("project.submit") == "write"
              and tools.TOOL_CLASS.get("project.stop") == "write")
    check("TOOL_CLASS names every project tool (no default-to-write)",
          cls_ok, json.dumps({k: v for k, v in tools.TOOL_CLASS.items()
                              if k.startswith("project")}))
except Exception as exc:  # noqa: BLE001
    for n in ("project.* schemas are absent when subagents are off",
              "project.* schemas ship when SUBAGENT_ENABLED=true",
              "TOOL_CLASS names every project tool (no default-to-write)"):
        check(n, False, repr(exc))

restore()
fails = [n for n, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(fails)}/{len(RESULTS)} checks passed")
sys.exit(1 if fails else 0)
