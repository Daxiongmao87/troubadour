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

Plus the shipped surface: verdict classification (done/continue/
needs-input), backoff strictly increasing through the ladder then
capped, max_turns and budget_chars landing in failed + needs_you
(never done), stop wins over classification, subagent_max queuing a
third project, project.note resuming a waiting project, the main
chat gaining zero events across a lifecycle, and project.* schemas
rebuilt away - not refused - when SUBAGENT_ENABLED=false.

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
import threading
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

    def count(self, chat_id):
        return 0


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
config.SUBAGENT_MAX = 2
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
    """One action per call to client.chat, in call order; repeats the
    last action forever when the list runs out.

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

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        self.n += 1
        self.calls.append({"len": len(json.dumps(messages, default=str)),
                           "model": cfg["model"]})
        if not tools:
            # The fold's summariser rides this same client with no
            # tool schemas (client.chat(cfg, messages, None, ...)).
            # It always gets a text answer, so a fold that decides
            # to land mid-B3 can persist its summary row.
            return {"content": "folded: earlier supervision work",
                    "reasoning": None, "tool_calls": [], "usage": {}}
        act = self.actions[(len(self.calls) - 1) % len(self.actions)]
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



def new_project(title="ship the report", spec="write the 200-word report",
                max_turns=40, budget=200000):
    return store.project_add(uid, title, spec, time.time(),
                             max_turns=max_turns, budget_chars=budget)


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
    later = store.project_add(uid, "later", "s", time.time() + 900,
                              max_turns=5, budget_chars=1000)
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

# ---------------------------------------------------------------- backoff
try:
    p = new_project()
    deltas = []
    prev = p["next_check_at"]
    for i in range(4):
        row = store.project_get(p["id"])
        s = run_script([("ok", "more work. [project: continue]")])
        eng._project_tick(row)
        wait_for(lambda: not eng.is_busy(p["chat_id"]))
        restore()
        row = store.project_get(p["id"])
        deltas.append(round(row["next_check_at"] - time.time()))
    check("backoff climbs strictly through the ladder",
          deltas[0] < deltas[1] < deltas[2], str(deltas))
    check("backoff is capped at the top of the ladder",
          deltas[3] <= deltas[2] + 2 and deltas[3] > 0, str(deltas))
except Exception as exc:  # noqa: BLE001
    for n in ("backoff climbs strictly through the ladder",
              "backoff is capped at the top of the ladder"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- done + digest
try:
    p = new_project()
    s = run_script([("ok", "all done. [project: done]")])
    eng._project_tick(store.project_get(p["id"]))
    wait_for(lambda: store.project_get(p["id"])["status"] == "done", 6)
    restore()
    row = store.project_get(p["id"])
    check("a done verdict lands done with finished_at and a report",
          row["status"] == "done" and row["finished_at"]
          and row["last_report"], json.dumps(
              {k: row[k] for k in ("status", "checks")}))
    k2 = [k for k, _ in feed_rows() if k == "digest"]
    check("completion posts the digest Feed row like a cron summary",
          len(k2) >= 1, str(feed_rows()))
except Exception as exc:  # noqa: BLE001
    for n in ("a done verdict lands done with finished_at and a report",
              "completion posts the digest Feed row like a cron summary"):
        check(n, False, repr(exc))

# ---------------------------------------------------------------- needs-input
try:
    p = new_project()
    s = run_script([("ok", "I need the file path. [project: needs-input]")])
    eng._project_tick(store.project_get(p["id"]))
    wait_for(lambda: store.project_get(p["id"])["status"] == "waiting", 6)
    restore()
    row = store.project_get(p["id"])
    needs = [k for k, imp in feed_rows() if k == "needs_you" and imp]
    check("needs-input parks the project waiting",
          row["status"] == "waiting", str(row["status"]))
    check("needs-input surfaces as an important needs_you row",
          len(needs) >= 1)
    due_now = [r["id"] for r in store.project_due(time.time())]
    check("a waiting project is not due until it is resumed",
          p["id"] not in due_now, str(due_now))
except Exception as exc:  # noqa: BLE001
    for n in ("needs-input parks the project waiting",
              "needs-input surfaces as an important needs_you row",
              "a waiting project is not due until it is resumed"):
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

# ---------------------------------------------------------------- ceilings
try:
    p = new_project(max_turns=2)
    store.project_set(p["id"], {"checks": 2})
    needs_before = len([1 for k, i in feed_rows()
                        if k == "needs_you" and i])
    s = run_script([("ok", "sneaky. [project: done]")])
    eng._project_tick(store.project_get(p["id"]))
    wait_for(lambda: store.project_get(p["id"])["status"]
             in ("failed", "running"), 3)
    restore()
    row = store.project_get(p["id"])
    check("max_turns exhaustion lands failed, never done",
          row["status"] == "failed" and row["next_check_at"] == 0,
          json.dumps({k: row[k] for k in ("status", "error")}))
    kinds = feed_rows()
    check("the ceiling posts needs_you",
          len([1 for k, i in kinds if k == "needs_you" and i])
          > needs_before, str(kinds))
except Exception as exc:  # noqa: BLE001
    for n in ("max_turns exhaustion lands failed, never done",
              "the ceiling posts needs_you"):
        check(n, False, repr(exc))

try:
    p = new_project(budget=100)
    store.project_set(p["id"], {"spent_chars": 100})
    s = run_script([("ok", "sneaky. [project: done]")])
    eng._project_tick(store.project_get(p["id"]))
    wait_for(lambda: store.project_get(p["id"])["status"]
             in ("failed", "running"), 3)
    restore()
    row = store.project_get(p["id"])
    check("budget_chars exhaustion lands failed, never done",
          row["status"] == "failed", json.dumps(
              {k: row[k] for k in ("status", "spent_chars")}))
except Exception as exc:  # noqa: BLE001
    check("budget_chars exhaustion lands failed, never done",
          False, repr(exc))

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
    slots = wait_for(lambda: eng._project_sem._value == config.SUBAGENT_MAX,
                     10)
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

# ---------------------------------------------------------------- sem queueing
try:
    a = new_project("job a", "sa", max_turns=9)
    b = new_project("job b", "sb", max_turns=9)
    c = new_project("job c", "sc", max_turns=9)
    s = run_script([("sleep", 1.2, "x. [project: continue]")])
    eng._project_tick(store.project_get(a["id"]))
    eng._project_tick(store.project_get(b["id"]))
    wait_for(lambda: eng.is_busy(a["chat_id"]) and eng.is_busy(b["chat_id"]),
             3)
    before = store.project_get(c["id"])["next_check_at"]
    t0 = time.time()
    eng._project_tick(store.project_get(c["id"]))
    dt = time.time() - t0
    row_c = store.project_get(c["id"])
    check("the third project queues at subagent_max instead of failing",
          dt < 0.25 and row_c["status"] == "queued"
          and not eng.is_busy(c["chat_id"])
          and row_c["next_check_at"] > before,
          f"dt={dt:.3f} status={row_c['status']}")
    wait_for(lambda: not eng.is_busy(a["chat_id"])
             and not eng.is_busy(b["chat_id"]), 6)
    restore()
except Exception as exc:  # noqa: BLE001
    check("the third project queues at subagent_max instead of failing",
          False, repr(exc))

# ---------------------------------------------------------------- B3 bounded
try:
    p = new_project("long job", "keep going", max_turns=40)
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
                                 "project.note", "project.stop")),
          f"rc={r.returncode} out={got[:120]} err={r.stderr[:120]}")
    cls_ok = (tools.TOOL_CLASS.get("project.status") == "read"
              and tools.TOOL_CLASS.get("project.add") == "write"
              and tools.TOOL_CLASS.get("project.note") == "write"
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
