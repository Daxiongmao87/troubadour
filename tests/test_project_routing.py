"""Project worker routing uses real slot accounting with a scripted transport."""
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client, llm_gate, loop_subagent  # noqa: E402
from server.db import Store, StoreError  # noqa: E402


def check(name, value, detail=""):
    print("PASS" if value else "FAIL", name, detail)
    assert value, f"{name} {detail}"


main, sub = "http://main.test", "http://sub.test"
plain = dict(base_url=main, model="primary", api_key="", _llm_limits={main: 1, sub: 1})
both = dict(plain, subagent_base_url=sub, subagent_model="secondary")
route = loop_subagent.project_cfg
check("no settings preserve main", route(plain, "") == plain)
check("automatic keeps a separate endpoint isolated", route(both, "")["base_url"] == sub)
check("account default", route(dict(both, project_routing="main"), "")["base_url"] == main)
check("project overrides account", route(dict(both, project_routing="main"), "subagent")["base_url"] == sub)
check("no implicit fallback", "_fallback" not in route(both, "subagent"))
check("explicit fallback", route(both, "fallback")["_fallback"]["base_url"] == main)
try:
    route(plain, "subagent")
except ValueError as exc:
    check("missing endpoint is visible", "subagent" in str(exc))
else:
    raise AssertionError("silent fallback")

seen = []


def transport(c, *args):
    seen.append((c["base_url"], c["model"]))
    return {"content": "ok"}


with patch.object(client, "_chat_request", transport):
    for mode, expected in (("main", main), ("subagent", sub), ("fallback", sub)):
        client.chat(route(both, mode), [])
        check(mode, seen[-1][0] == expected)
    cfg = route(both, "overflow")
    client.chat(cfg, [])
    check("main is free", seen[-1] == (main, "primary"))
    llm_gate.turn_begin("chat", main)
    try:
        client.chat(cfg, [])
        check("main in active use", seen[-1] == (sub, "secondary"))
    finally:
        llm_gate.turn_end("chat")
    seen.clear()
    with llm_gate.slot(plain):
        client.chat(cfg, [])
        check("full main", seen[-1][0] == sub)
        with llm_gate.slot(dict(plain, base_url=sub)):
            waiting = threading.Event()
            notes = []

            def note(message):
                notes.append(message)
                waiting.set()

            t = threading.Thread(target=client.chat, args=(dict(cfg, _wait_note=note), []), daemon=True)
            t.start()
            check("both full queues", waiting.wait(5) and t.is_alive() and "busy" in notes[0])
        t.join(5)
        check("released subagent takes the call", not t.is_alive() and len(seen) == 2 and seen[-1][0] == sub)

with tempfile.TemporaryDirectory() as tmp:
    store = Store(str(Path(tmp) / "db"))
    uid = store.create_user("worker@example.test", "fixture")
    pid = store.project_add(uid, "routing", "check", time.time())["id"]
    store.settings_put(uid, {"project_routing": "main"})
    store.project_set(pid, {"model_routing": "overflow"})
    check("saved account", store.settings_get(uid)["project_routing"] == "main")
    check("saved project", store.project_get(pid)["model_routing"] == "overflow")
    for update, key, target in ((store.settings_put, "project_routing", uid),
                                (store.project_set, "model_routing", pid)):
        try:
            update(target, {key: "unknown"})
        except StoreError:
            check("reject unknown " + key, True)
        else:
            raise AssertionError(key)


# --- cooling-off is unavailable during overflow selection (vesper finding 1) ---
def cool(url, seconds=600):
    with client._down_lock:
        client._down[url.rstrip("/")] = (1, time.time() + seconds)


def clear_cool(*urls):
    with client._down_lock:
        for url in urls:
            client._down.pop(url.rstrip("/"), None)


clear_cool(main, sub)
seen.clear()
cool(main)
try:
    with patch.object(client, "_chat_request", transport):
        client.chat(route(both, "overflow"), [])
    check("cooling main routes overflow to subagent", seen[-1] == (sub, "secondary"))
finally:
    clear_cool(main, sub)

# main cooling, subagent busy: wait for subagent rather than claim cooling main
clear_cool(main, sub)
seen.clear()
cool(main)
waiting = threading.Event()
errors = []
with patch.object(client, "_chat_request", transport):
    with llm_gate.slot(dict(plain, base_url=sub)):
        cfg_wait = dict(route(both, "overflow"), _wait_note=lambda _: waiting.set())

        def call_one(c):
            try:
                client.chat(c, [])
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t = threading.Thread(target=call_one, args=(cfg_wait,), daemon=True)
        t.start()
        started = waiting.wait(5)
    t.join(5)
    check("cooling main waits for busy subagent then uses it",
          started and not t.is_alive() and not errors and seen[-1][0] == sub,
          f"errors={errors} seen={seen[-1:] if seen else []}")
clear_cool(main, sub)

# main busy, subagent cooling: wait for main rather than send to cooling subagent
clear_cool(main, sub)
seen.clear()
cool(sub)
waiting = threading.Event()
errors = []
with patch.object(client, "_chat_request", transport):
    with llm_gate.slot(plain):
        cfg_wait = dict(route(both, "overflow"), _wait_note=lambda _: waiting.set())
        t = threading.Thread(target=call_one, args=(cfg_wait,), daemon=True)
        t.start()
        started = waiting.wait(5)
    t.join(5)
    check("subagent cooling waits for busy main then uses it",
          started and not t.is_alive() and not errors and seen[-1][0] == main,
          f"errors={errors} seen={seen[-1:] if seen else []}")
clear_cool(main, sub)

# --- overflow fairness on the alternate endpoint (vesper finding 2) ---
clear_cool(main, sub)
cool(main)
held = llm_gate.slot(dict(plain, base_url=sub))
held.__enter__()
order = []


def marker_transport(c, messages, *args):
    order.append(messages[0]["content"])
    return {"content": "ok"}


first_wait, second_wait = threading.Event(), threading.Event()
errors = []
with patch.object(client, "_chat_request", marker_transport):
    c1 = dict(route(both, "overflow"), _chat_id=901, _wait_note=lambda _: first_wait.set())
    c2 = dict(route(both, "overflow"), _chat_id=902, _wait_note=lambda _: second_wait.set())
    t1 = threading.Thread(target=lambda: client.chat(c1, [{"role": "user", "content": "first"}]), daemon=True)
    t2 = threading.Thread(target=lambda: client.chat(c2, [{"role": "user", "content": "second"}]), daemon=True)
    t1.start()
    w1 = first_wait.wait(5)
    t2.start()
    w2 = second_wait.wait(5)
    snap = llm_gate.snapshot()["waiting"]
    both_visible = sum(1 for w in snap if sub in (w.get("endpoints") or {})) == 2
    held.__exit__(None, None, None)
    t1.join(5)
    t2.join(5)
check("earlier overflow waiter keeps its place on subagent",
      w1 and w2 and both_visible and order == ["first", "second"],
      f"wait={w1},{w2} visible={both_visible} order={order}")
clear_cool(main, sub)

# A wait held by a reservation on its own endpoint stays skipped by
# _first_ready, so a later job that arrived after the cancel is not blocked.
reserve = "http://reserve.test"
with llm_gate._cv:
    old_waiters = dict(llm_gate._waiters)
    old_res = dict(llm_gate._reservations)
    old_inf = dict(llm_gate._inflight)
    llm_gate._waiters.clear()
    llm_gate._reservations.clear()
    llm_gate._inflight.clear()
    llm_gate._inflight[reserve] = 1
    llm_gate._reservations[(reserve, "c")] = (10, time.monotonic() + 30, 20)
    llm_gate._waiters[15] = {"chat_id": "w", "endpoint": reserve,
                             "endpoints": {reserve: 2}, "limit": 2,
                             "prio": 1, "pause": True, "blocked": True,
                             "why": "queue", "since": time.time()}
    held_later_ready = llm_gate._first_ready(reserve, (1, 25))
    llm_gate._waiters.clear()
    llm_gate._reservations.clear()
    llm_gate._inflight.clear()
    llm_gate._waiters.update(old_waiters)
    llm_gate._reservations.update(old_res)
    llm_gate._inflight.update(old_inf)
check("held waiter on its own endpoint does not block later job",
      held_later_ready is True, str(held_later_ready))

# --- re-entry after preemption on the subagent uses that reservation ---
clear_cool(main, sub)
captured = []
with llm_gate._cv:
    llm_gate._calls[7777] = {"call_id": 7777, "endpoint": sub, "chat_id": "resv",
                             "user": False, "cancel": lambda: None,
                             "started": time.monotonic(), "cancelled": False,
                             "cancel_degraded": False}
    n, _ids = llm_gate._preempt_for_user(sub, 1)
with llm_gate._cv:
    reserved = (sub, "resv") in llm_gate._reservations
    llm_gate._calls.pop(7777, None)
with patch.object(client, "_chat_request",
                  lambda c, *a: (captured.append(c.get("_gate_call_id")), {"content": "ok"})[1]):
    client.chat(dict(route(both, "overflow"), _chat_id="resv"), [])
check("preempted subagent reservation is consumed on requeue",
      n == 1 and reserved and captured == [7777],
      f"n={n} reserved={reserved} captured={captured}")

# --- missing routing endpoint defers with a visible note (vesper finding 3) ---
with tempfile.TemporaryDirectory() as tmp:
    store = Store(str(Path(tmp) / "routing-fail.db"))
    uid = store.create_user("defer@example.test", "fixture")
    p = store.project_add(uid, "routing", "check", time.time())
    from server.engine import Engine
    engine = Engine(store, Mock(desktop_broker=None), Mock())
    engine._cfg = lambda _uid: {"base_url": main, "model": "primary",
                                "project_routing": "subagent"}
    before = time.time()
    engine._project_turn(store.project_get(p["id"]), 0, threading.Event())
    row = store.project_get(p["id"])
    events = [e for e in store.events_after(p["chat_id"], 0) if e["type"] == "error"]
    check("missing endpoint defers instead of failing project",
          row["status"] in ("queued", "running") and row["next_check_at"] > before
          and any("routing unavailable" in str(e["payload"]).lower()
                  and "subagent" in str(e["payload"]).lower() for e in events),
          f"status={row['status']} next={row['next_check_at'] - before} events={len(events)}")
    check("config failure note is emitted once", len(events) == 1, str(len(events)))
    check("project configuration error carries the Settings action",
          len(events) == 1 and events[0]["payload"].get("action") == "settings")
    store.project_set(p["id"], {"next_check_at": time.time() - 1})
    engine._project_turn(store.project_get(p["id"]), 0, threading.Event())
    events2 = [e for e in store.events_after(p["chat_id"], 0) if e["type"] == "error"]
    check("repeated config failure stays one note", len(events2) == 1, str(len(events2)))
