"""The manager runs a project that outlives every worker cap.

The shape this pins, end to end through the real engine, tools and loop:

  * the worker is capped per STINT (here one check), and a cap hands the
    project back to its manager -- it neither fails nor finishes it;
  * the manager is the chat that created the project, it SEES the report
    (the Project report is in its model request), and it is never capped:
    it sends the worker out again with ``project.note`` and ends the
    project with ``project.submit`` after the worker claims it is finished;
  * the note it sends is part of the worker's next request;
  * the project's lifetime checks exceed the per-stint cap and the project
    still ends ``done`` -- only its state ended it.

Expected values, written before running: the worker is asked 2 times
(stint 1: continue -> cap; stint 2: done claim), the manager decides twice,
the project ends ``done`` with checks=2 against max_turns=1, the manager chat
holds exactly two Project reports, the main chat none, and one digest Feed row
is posted (by the accept, not the claim).

Script-style: PASS/FAIL per check, exit non-zero on any FAIL. No network, no
browser, no server: a request-aware scripted model plays both agents.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, tools  # noqa: E402
from server import config  # noqa: E402
from server import deps as _deps  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


class Hub:
    def publish(self, chat_id, ev):
        pass

    def count(self, chat_id):
        return 1            # someone is watching: this suite is about the accept, not "away" cards


class Sandbox:
    def ensure(self, uid):
        return {"mode": "stub"}

    def run(self, uid, cmd, stdin=None):
        return {"rc": 0, "out": "report.md: 2 sections, 214 words", "err": ""}

    def get_takeover(self, uid):
        return False


tmp = Path(tempfile.mkdtemp(prefix="tbmgr-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
config.SUBAGENT_MAX = 2
store = Store(str(tmp / "d.db"))
_deps.store = store
uid = store.create_user("mgr@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k",
                         "model": "m", "proactive": "all",
                         "context_window": 32768})
eng = Engine(store, Sandbox(), Hub())
tools.SUBAGENT_ENABLED = True

WORKER_SAYS = ["step one is written. [project: continue]",
               "report.md is written at /work/report.md. [project: done]"]
#: What the manager does in each of its two turns, as (tool, args) steps. In
#: the second it runs a check of its own first: project.submit refuses evidence
#: that is not among its own tool calls in the turn.
MANAGER_DOES = [[("project.note", lambda pid: {
                    "project_id": pid,
                    "note": "Good start. Now finish part two.",
                    "max_turns": 1})],
                [("shell", lambda pid: {"cmd": "cat /work/report.md"}),
                 ("project.submit", lambda pid: {
                    "project_id": pid,
                    "summary": "report.md exists and covers both parts; "
                               "checked.",
                    "evidence": ["cat /work/report.md"],
                    "not_done": "Nothing beyond the spec; no review by a "
                                "second person was asked for."})]]
WORKER_REQ: list[list[dict]] = []
MANAGER_REQ: list[list[dict]] = []
PID: list[int] = []


def user_text(messages) -> str:
    return "\n".join(str(m.get("content")) for m in messages
                     if m.get("role") == "user")


def fake_chat(cfg, messages, tools=None, on_delta=None, **kw):
    if not tools:
        independent = "independent reviewer" in str(messages[0].get("content"))
        return {"content": "NONE" if independent else "summary",
                "reasoning": None, "tool_calls": [], "usage": {}}
    last_user = [m for m in messages if m.get("role") == "user"][-1]
    if "Supervision check" in str(last_user.get("content")):
        WORKER_REQ.append(messages)
        return {"content": WORKER_SAYS[len(WORKER_REQ) - 1],
                "reasoning": None, "tool_calls": [], "usage": {}}
    if "waiting for your decision" in str(last_user.get("content")):
        steps_done = 0
        for m in reversed(messages):
            if m.get("role") == "user":
                break
            steps_done += m.get("role") == "tool"
        which = 1 if "says the spec is satisfied" in str(last_user["content"]) else 0
        script = MANAGER_DOES[which]
        if steps_done == 0:
            MANAGER_REQ.append(messages)
        if steps_done >= len(script):
            return {"content": "Decided.", "reasoning": None,
                    "tool_calls": [], "usage": {}}
        name, build = script[steps_done]
        return {"content": None, "reasoning": None, "usage": {},
                "tool_calls": [{"id": f"m{which}{steps_done}", "name": name,
                                "arguments": json.dumps(build(PID[0]))}]}
    return {"content": "ok", "reasoning": None, "tool_calls": [],
            "usage": {}}


client.chat = fake_chat


def wait_for(fn, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return fn()


def reports(chat_id):
    return [e for e in store.events_after(chat_id, 0)
            if (e["payload"] or {}).get("label") == "Project report"]


manager_chat = store.chat_create(uid, "planning", "side")["id"]
main_chat = store.assistant_chat(uid)

# 1. the manager hands the work off through the real tool
cfg = eng._cfg(uid)
ok, out = tools.execute(uid, "project.add",
                        {"title": "write the report",
                         "spec": "report.md covering parts one and two",
                         "max_turns": 1}, store, Sandbox(), cfg,
                        manager_chat)
row = store.project_list(uid)[0]
PID.append(row["id"])
check("project.add from a chat makes that chat the manager",
      ok and row["manager_chat_id"] == manager_chat and row["max_turns"] == 1,
      str(out)[:120])

# 2. stint 1: the worker takes its one check, hits the cap, the manager wakes
eng._project_tick(store.project_get(PID[0]))
check("stint 1 ends at the worker's cap and the manager is woken for it",
      wait_for(lambda: len(MANAGER_REQ) >= 1)
      and store.project_get(PID[0])["status"] not in ("failed", "done", "stakeholder_review"),
      str(store.project_get(PID[0])["status"]))

# 3. the manager decides (note + more room); a fresh stint begins
check("the manager's turn ran and sent the worker out again",
      wait_for(lambda: store.project_get(PID[0])["stint"] == 2
               and store.project_get(PID[0])["status"] == "queued"),
      str(store.project_get(PID[0])["status"]))
check("the manager SAW the worker's report and the reason in its request",
      len(MANAGER_REQ) >= 1
      and "step one is written" in user_text(MANAGER_REQ[0])
      and "stint cap" in user_text(MANAGER_REQ[0]),
      user_text(MANAGER_REQ[0])[-160:] if MANAGER_REQ else "no request")
wait_for(lambda: not eng.is_busy(manager_chat))

# 4. stint 2: the worker, told the note, claims it is finished
eng._project_tick(store.project_get(PID[0]))
check("stint 2 ends in a done CLAIM and the manager is woken to verify it",
      wait_for(lambda: len(MANAGER_REQ) >= 2)
      and "says the spec is satisfied" in user_text(MANAGER_REQ[1])
      and "claim" in user_text(MANAGER_REQ[1]),
      user_text(MANAGER_REQ[1])[:200] if len(MANAGER_REQ) > 1 else "")
check("the manager's note reached the worker's next request",
      len(WORKER_REQ) == 2
      and "finish part two" in user_text(WORKER_REQ[1]),
      user_text(WORKER_REQ[1])[-200:] if len(WORKER_REQ) > 1 else "")

# 5. the manager verifies and SUBMITS; only the stakeholder's accept makes it done
check("the manager submits: the project waits for the stakeholder, it is not done",
      wait_for(lambda: store.project_get(PID[0])["status"] == "stakeholder_review"),
      str(store.project_get(PID[0])["status"]))
wait_for(lambda: not eng.is_busy(manager_chat))
check("the stakeholder's accept makes it done",
      (eng.project_decide(uid, PID[0], "accept") or {}).get("status") == "done")
final = store.project_get(PID[0])
check("only state ended it: 2 lifetime checks against a cap of 1 per stint",
      final["checks"] == 2 and final["max_turns"] == 1
      and final["error"] is None and final["finished_at"],
      json.dumps({k: final[k] for k in ("checks", "max_turns", "stint")}))
check("the submission's summary is the project's final report",
      "checked" in (final["last_report"] or ""), final["last_report"])
check("the manager chat holds two Project reports, the main chat none",
      len(reports(manager_chat)) == 2 and len(reports(main_chat)) == 0,
      f"manager={len(reports(manager_chat))} main={len(reports(main_chat))}")
digests = store._conn.execute(
    "SELECT COUNT(*) FROM feed_items WHERE user_id = ? AND kind = 'needs_you' "
    "AND title LIKE 'Ready for your review%'", (uid,)).fetchone()[0]
check("one 'ready for your review' Feed row, from the submission", digests == 1, str(digests))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
