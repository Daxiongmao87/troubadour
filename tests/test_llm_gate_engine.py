"""The person's turn really does come first, through the engine (not just the gate).

Expected values, written before running:

1. while the person's turn is in the model, a project worker's request waits,
   and starts only after that turn's request has finished
2. the worker's transcript says so once ("paused while you're chatting"), and
   /api/projects-style listing shows why it is waiting (llm_wait == "pause")
3. a scheduled/engine turn (source engine) is background too: it also waits
4. with the person's setting "your chat comes first" off, the worker does not wait
5. a subagent spawned inside the person's turn inherits its priority (it is
   part of the turn: holding it back would deadlock the turn on its own helper),
   also when it runs on its own endpoint

6. /api/projects (what the Projects tab reads) says why a worker is waiting

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
tmp = Path(tempfile.mkdtemp(prefix="tbgeng-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(tmp / "d.db"),
                  TROUBADOUR_SANDBOX_ROOT=str(tmp / "sb"), TROUBADOUR_UPLOAD_ROOT=str(tmp / "up"))

from agentcore import client, llm_gate, tools  # noqa: E402
from server import deps  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

llm_gate.GRACE_S = 0.2
RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:150]}")


class Hub:
    def publish(self, *a):
        pass

    def count(self, c):
        return 0


class Sandbox:
    def ensure(self, u):
        return {}

    def get_takeover(self, u):
        return False

    def run(self, u, cmd, stdin=None):
        return {"rc": 0, "out": "", "err": ""}


store = Store(str(tmp / "d.db"))
deps.store = store
uid = store.create_user("g@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://one/v1", "api_key": "k", "model": "m", "context_window": 24000})
eng = Engine(store, Sandbox(), Hub())
main = store.assistant_chat(uid)
tools.SUBAGENT_ENABLED = True

LOG: list[tuple[str, str, float]] = []      # (who, "start"/"end", t)
USER_HOLD = {"s": 0.9}
release_user = threading.Event()


def fake(cfg, messages, tools=None, on_delta=None, max_tokens=None):
    last = next((str(m.get("content")) for m in reversed(messages) if m.get("role") == "user"), "")
    who = "user" if "hello from the person" in last else ("worker" if "Supervision check" in last else "other")
    LOG.append((who, "start", time.monotonic()))
    if who == "user" and not release_user.is_set():
        release_user.wait(15)
    else:
        time.sleep(USER_HOLD["s"] if who == "user" else 0.05)
    LOG.append((who, "end", time.monotonic()))
    text = "done. [project: continue]" if who == "worker" else "ok. [notify: none]"
    return {"content": text, "reasoning": None, "tool_calls": [], "usage": {}}


client._chat_request = fake          # the gate stays in client.chat


def idle(*chats, t=20.0):
    end = time.time() + t
    while time.time() < end:
        if not any(eng.is_busy(c) for c in chats):
            return
        time.sleep(0.05)


def when(who, kind):
    return next((t for w, k, t in LOG if w == who and k == kind), None)


# 1 + 2: the person's turn is in the model; a worker is due
p = store.project_add(uid, "slow worker", "do it", time.time(), manager_chat_id=main)
eng.submit_user_message(uid, main, "hello from the person", source="user") if hasattr(eng, "submit_user_message") else None
t_end = time.time() + 5
while not when("user", "start") and time.time() < t_end:
    time.sleep(0.02)
eng._project_tick(store.project_get(p["id"]))
# Keep the first fake request in flight until the worker actually queues.
try:
    deadline = time.monotonic() + 10
    while True:
        snap = llm_gate.snapshot()
        waiting_why = {w["chat_id"]: w["why"] for w in snap["waiting"]}
        if waiting_why.get(p["chat_id"]) == "pause" or time.monotonic() >= deadline:
            break
        time.sleep(0.02)
finally:
    release_user.set()
idle(main, p["chat_id"])
time.sleep(0.5)
idle(main, p["chat_id"])
ws, ue = when("worker", "start"), when("user", "end")
check("1. the worker's request starts only after the person's request has finished",
      ws is not None and ue is not None and ws >= ue, f"worker start {ws} user end {ue}")
check("2a. while waiting, the listing can say why (pause)", waiting_why.get(p["chat_id"]) == "pause", str(waiting_why))
notes = [e for e in store.events_after(p["chat_id"], 0)
         if e["type"] == "status" and "chatting" in str((e["payload"] or {}).get("text"))]
check("2b. the worker's transcript says it paused, once", len(notes) == 1, str(len(notes)))

# 3: an engine turn is background too
LOG.clear()
eng.submit_user_message(uid, main, "hello from the person", source="user")
t_end = time.time() + 5
while not when("user", "start") and time.time() < t_end:
    time.sleep(0.02)
eng.submit_user_message(uid, store.chat_create(uid, "side", "agent")["id"], "scheduled thing", source="engine", label="Scheduled task")
idle(main)
time.sleep(1.5)
os_ = when("other", "start")
ue = when("user", "end")
check("3. an engine-started turn waits for the person's turn too", os_ is not None and ue is not None and os_ >= ue, f"{os_} {ue}")

# 4: setting off
store.settings_put(uid, {"user_first": "off"})
LOG.clear()
# Keep the simulated chat open while the worker starts, even on a busy host.
release_user.clear()
try:
    eng.submit_user_message(uid, main, "hello from the person", source="user")
    t_end = time.time() + 5
    while not when("user", "start") and time.time() < t_end:
        time.sleep(0.02)
    q = store.project_add(uid, "free worker", "do it", time.time(), manager_chat_id=main)
    eng._project_tick(store.project_get(q["id"]))
    deadline = time.monotonic() + 10
    while not when("worker", "start") and time.monotonic() < deadline:
        time.sleep(0.02)
    us, ws, ue = when("user", "start"), when("worker", "start"), when("user", "end")
    check("4. with 'your chat comes first' off the worker does not wait",
          us is not None and ws is not None and us <= ws and (ue is None or ws < ue),
          f"user start {us} worker start {ws} user end {ue}")
finally:
    release_user.set()
idle(main, q["chat_id"])

from agentcore.loop import subagent_cfg  # noqa: E402
from server import project_routes as pr  # noqa: E402

# 6. the listing the Projects tab reads says why a worker waits
pr.user_from_request = lambda req: {"id": uid}
pr.store = store
store.settings_put(uid, {"user_first": "pause"})
probe_proj = store.project_add(uid, "probe", "x", time.time())
llm_gate.turn_begin("probe-turn", "http://one/v1")
waiter = threading.Thread(target=lambda: llm_gate.slot(
    dict(base_url="http://one/v1", _priority="background", user_first="pause",
         _chat_id=probe_proj["chat_id"])).__enter__(), daemon=True)
waiter.start()
time.sleep(0.5)
rows = {r["id"]: r for r in pr.projects_list(None, 0)}
llm_gate.turn_end("probe-turn")
waiter.join(3)
check("6. /api/projects carries llm_wait for a waiting worker, None for the others",
      rows[probe_proj["id"]]["llm_wait"] == "pause" and rows[p["id"]]["llm_wait"] is None,
      f"{rows[probe_proj['id']]['llm_wait']} {rows[p['id']]['llm_wait']}")

cu = dict(eng._cfg(uid), _priority="user", subagent_base_url="http://two/v1", subagent_model="s")
check("5. a subagent inherits the person's priority, on its own endpoint too",
      subagent_cfg(cu)["_priority"] == "user" and subagent_cfg(cu)["base_url"] == "http://two/v1"
      and subagent_cfg(cu)["_llm_limits"] == cu["_llm_limits"])

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
