"""The user comes first on a shared model, and the number of simultaneous requests is a setting.

Expected values, written before running:

GATE (agentcore/llm_gate.py, used by client.chat)
 1. a background request waits while a user turn is active on the same
    endpoint, and goes through when that turn ends (plus the short grace)
 2. a user request is never made to wait by background work for being
    "paused": it goes straight through
 3. the user-first setting off: background does not wait
 4. a different endpoint is not paused (nothing competes there)
 5. with a limit of 1 on the endpoint a second request queues until the first
    finishes, and a waiting USER request is served before an earlier waiting
    BACKGROUND one (priority, not arrival order)
 6. a limit of 0 never queues
 7. a turn that is waiting on the person's approval does not hold background
    work back (hold/resume)
 8. Stop while waiting ends the wait with Stopped, and the slot count is
    unchanged
 9. a waiting request says why once (paused / queued), through its callback,
    and the snapshot lists who is waiting
10. an exception inside the request releases its slot

SETTINGS
11. user_first / llm_concurrency / subagent_concurrency are saved, validated
    (user_first pause|off, counts integers >= 0) and masked nowhere
12. the engine composes per-endpoint limits into the cfg; when main and the
    subagent endpoint are the same address the stricter positive limit wins

CLIENT
13. client.chat holds a slot for the whole request: two simultaneous calls to a
    limit-1 endpoint never overlap (fake transport)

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
tmp = Path(tempfile.mkdtemp(prefix="tbgate-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(tmp / "d.db"))

from agentcore import client, llm_gate  # noqa: E402
from server.db import Store  # noqa: E402
from server.storage.base import StoreError  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:150]}")


llm_gate.GRACE_S = 0.2
A, B = "http://a/v1", "http://b/v1"


def cfg(url=A, who="background", limit=0, first="pause", **kw):
    return dict(base_url=url, _priority=who, _llm_limits={url.rstrip("/"): limit}, user_first=first, **kw)


def timed(c, hold=0.0, out=None, tag=None, log=None):
    """Run one gated request on a thread; record when it started."""
    def run():
        try:
            with llm_gate.slot(c):
                if log is not None:
                    log.append(tag)
                if out is not None:
                    out[tag] = time.monotonic()
                time.sleep(hold)
        except Exception as exc:  # noqa: BLE001
            if out is not None:
                out[tag] = exc
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


# 1. pause while a user turn is active
llm_gate.turn_begin("u1", A)
out: dict = {}
t0 = time.monotonic()
th = timed(cfg(), out=out, tag="bg")
time.sleep(0.5)
waited = "bg" not in out
llm_gate.turn_end("u1")
th.join(3)
check("1. a background request waits while a user turn is active, then goes through after it ends",
      waited and isinstance(out.get("bg"), float) and out["bg"] - t0 >= 0.5, f"waited={waited}")

# 2. a user request never waits for pause
llm_gate.turn_begin("u2", A)
out = {}
timed(cfg(who="user"), out=out, tag="u").join(2)
llm_gate.turn_end("u2")
check("2. a user request goes straight through during a user turn", isinstance(out.get("u"), float))

# 3. setting off
llm_gate.turn_begin("u3", A)
out = {}
timed(cfg(first="off"), out=out, tag="bg").join(2)
llm_gate.turn_end("u3")
check("3. with user-first off background does not wait", isinstance(out.get("bg"), float))

# 4. another endpoint
llm_gate.turn_begin("u4", A)
out = {}
timed(cfg(url=B), out=out, tag="bg").join(2)
llm_gate.turn_end("u4")
check("4. a different endpoint is not paused", isinstance(out.get("bg"), float))

# 5. limit 1: queue, user before earlier background
log: list = []
holder = timed(cfg(limit=1), hold=0.6, log=log, tag="first")
time.sleep(0.15)
bgw = timed(cfg(limit=1), hold=0.1, log=log, tag="bg-waiting")
time.sleep(0.1)
usw = timed(cfg(who="user", limit=1), hold=0.1, log=log, tag="user-later")
for t in (holder, bgw, usw):
    t.join(5)
check("5. with a limit of 1 requests queue, and a waiting user request is served before an earlier background one",
      log == ["first", "user-later", "bg-waiting"], str(log))

# 6. limit 0
out = {}
ts = [timed(cfg(limit=0), hold=0.3, out=out, tag=f"x{i}") for i in range(4)]
time.sleep(0.15)
check("6. a limit of 0 never queues", all(isinstance(out.get(f"x{i}"), float) for i in range(4)), str(out)[:80])
for t in ts:
    t.join(3)

# 7. hold during approval
llm_gate.turn_begin("u7", A)
llm_gate.turn_hold("u7")
out = {}
timed(cfg(), out=out, tag="bg").join(2)
llm_gate.turn_resume("u7")
llm_gate.turn_end("u7")
check("7. a turn waiting on the person's approval does not hold background work back", isinstance(out.get("bg"), float))

# 8. stop while waiting
stop = threading.Event()
llm_gate.turn_begin("u8", A)
out = {}
th = timed(cfg(_stop=stop), out=out, tag="bg")
time.sleep(0.3)
stop.set()
th.join(3)
llm_gate.turn_end("u8")
check("8. Stop while waiting ends the wait with Stopped",
      isinstance(out.get("bg"), llm_gate.Stopped), repr(out.get("bg")))
snap = llm_gate.snapshot()
check("8b. no slot or waiter is left behind", snap["inflight"].get(A, 0) == 0 and not snap["waiting"], str(snap))

# 9. says why once; snapshot lists waiters
told: list = []
llm_gate.turn_begin("u9", A)
th = timed(cfg(_wait_note=told.append, _chat_id=77), out={}, tag="bg")
time.sleep(0.4)
mid = llm_gate.snapshot()
llm_gate.turn_end("u9")
th.join(3)
check("9. a waiting request says why once, and the snapshot lists it",
      len(told) == 1 and "chatting" in told[0] and any(w["chat_id"] == 77 and w["why"] == "pause" for w in mid["waiting"]),
      f"{told} {mid['waiting']}")

# 10. exception releases
try:
    with llm_gate.slot(cfg(limit=1)):
        raise RuntimeError("boom")
except RuntimeError:
    pass
out = {}
timed(cfg(limit=1), out=out, tag="after").join(2)
check("10. an exception inside the request releases its slot", isinstance(out.get("after"), float))

# 11. settings
store = Store(str(tmp / "d.db"))
uid = store.create_user("g@e.dev", "pass-123")
s = store.settings_get(uid)
check("11a. defaults: pause, unlimited, unlimited",
      s["user_first"] == "pause" and s["llm_concurrency"] == 0 and s["subagent_concurrency"] == 0, str({k: s[k] for k in ("user_first", "llm_concurrency", "subagent_concurrency")}))
store.settings_put(uid, {"user_first": "off", "llm_concurrency": 2, "subagent_concurrency": "3"})
s = store.settings_get(uid)
check("11b. saved", s["user_first"] == "off" and s["llm_concurrency"] == 2 and s["subagent_concurrency"] == 3)
bad = []
for k, v in (("user_first", "maybe"), ("llm_concurrency", -1), ("subagent_concurrency", "x"), ("llm_concurrency", True)):
    try:
        store.settings_put(uid, {k: v})
        bad.append(k)
    except StoreError:
        pass
check("11c. invalid values are refused", not bad, str(bad))

# 12. limits composed by the engine
from server.engine import Engine  # noqa: E402


class Hub:
    def publish(self, *a):
        pass

    def count(self, c):
        return 0


class Sandbox:
    def ensure(self, u):
        return {}


eng = Engine(store, Sandbox(), Hub())
store.settings_put(uid, {"base_url": "http://main/v1", "api_key": "k", "model": "m", "user_first": "pause",
                         "llm_concurrency": 2, "subagent_concurrency": 1,
                         "subagent_base_url": "http://sub/v1"})
c = eng._cfg(uid)
check("12a. per-endpoint limits: main and subagent each get their own",
      c["_llm_limits"] == {"http://main/v1": 2, "http://sub/v1": 1}, str(c.get("_llm_limits")))
store.settings_put(uid, {"subagent_base_url": "http://main/v1/"})
c = eng._cfg(uid)
check("12b. the same address for both: the stricter positive limit wins",
      c["_llm_limits"] == {"http://main/v1": 1}, str(c.get("_llm_limits")))

# 13. client.chat holds the slot for the whole request
live = {"n": 0, "max": 0}
lock = threading.Lock()


def fake_inner(cfg_, messages, tools=None, on_delta=None, max_tokens=None):
    with lock:
        live["n"] += 1
        live["max"] = max(live["max"], live["n"])
    time.sleep(0.25)
    with lock:
        live["n"] -= 1
    return {"content": "ok", "reasoning": None, "tool_calls": [], "usage": {}}


client._chat_request = fake_inner
cs = [cfg(limit=1) for _ in range(3)]
ths = [threading.Thread(target=client.chat, args=(c_, [{"role": "user", "content": "x"}]), daemon=True) for c_ in cs]
for t in ths:
    t.start()
for t in ths:
    t.join(5)
check("13. client.chat holds a slot for the whole request: a limit of 1 never overlaps", live["max"] == 1, str(live))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
