"""Real work cycles and model gate with scripted text completions."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.db import Store
from server.storage.base import StoreError
from server.work_cycle_engine import worker_cycle_context
from test_work_cycles import _software_validation_plan


def task(key, role=None, deps=()):
    td = dict(key=key, title=key, assignment="private input " + key,
              acceptance_criteria=[{"origin": "owner", "text": "must work"}],
              validation_plan=_software_validation_plan(), dependencies=list(deps))
    if role:
        td["specialist"] = {"role": role, "brief": "Prepare " + role + " only", "artifact": key + ".md"}
    return td


def check(label, result):
    print("PASS" if result else "FAIL", label)
    assert result, label


with tempfile.TemporaryDirectory() as tmp:
    db = str(Path(tmp) / "store")
    store = Store(db)
    uid = store.create_user("draft@example.test", "a-test-password")

    def plan(tasks):
        p = store.project_add(uid, "Test project", "Make a report", time.time())
        store.project_begin_turn(p["id"], 1, time.time())
        store.cycle_create(p["id"], stakeholder_request="report", scope="test", todos=tasks)
        return p

    simple = plan([task("plain")])
    p = plan([task("alpha", "author"), task("beta", "editor"), task("gamma", "author"),
              task("check", "verifier", ["alpha", "beta"])])
    tasks = store.cycle_latest(p["id"])["todos"]
    check("persists distinct roles", [t.get("specialist", {}).get("role") for t in tasks] ==
          ["author", "editor", "author", "verifier"])
    from server.specialists import prepare

    for field, value in [("artifact", "alpha.md"), ("brief", ""), ("tool", "shell")]:
        beta = task("beta", "editor")
        beta["specialist"][field] = value
        try:
            plan([task("alpha", "author"), beta])
        except StoreError:
            check("reject invalid " + field, True)
        else:
            raise AssertionError(field)
    cfg = {"base_url": "https://example.test", "model": "fixture",
           "_llm_limits": {"https://example.test": 1}, "_stop": threading.Event()}
    requests = []

    def answer(config, messages, tools, *args):
        assert not tools and config.get("_priority") != "user"
        body = json.loads(messages[-1]["content"])
        requests.append(body)
        return {"content": "draft " + body["task"]["key"], "finish_reason": "stop"}

    with patch("agentcore.client._chat_request", side_effect=answer):
        prepare(store, simple, cfg)
        check("simple project unchanged", not requests)
        prepare(store, p, cfg)
        check("one slot rotates roles", [x["task"]["key"] for x in requests] == ["alpha", "beta", "gamma"])
        check("role isolation and resume", "private input alpha" not in str(requests[1]) and
              "draft alpha" in str(requests[2]) and "draft beta" not in str(requests[2]))
        store = Store(db)
        prepare(store, p, cfg)
        check("no duplicate requests on restart", len(requests) == 3)
        text = worker_cycle_context(store, p)
        check("drafts visible for integration", "draft alpha" in text and "draft beta" in text)
        for t in tasks[:2]:
            store._conn.execute("UPDATE project_todos SET state='accepted', deliverable_ref=? WHERE id=?",
                                ("artifact:" + t["key"], t["id"]))
        store._conn.execute("UPDATE project_todos SET state='ready' WHERE id=?", (tasks[3]["id"],))
        store._conn.commit()
        prepare(store, p, cfg)
        review = requests[-1]
        check("verifier only gets accepted artifacts", review["task"]["key"] == "check" and
              "artifact:alpha" in str(review) and "draft beta" in str(review) and
              "private input alpha" not in str(review) and "draft gamma" not in str(review))

    both = threading.Barrier(2)
    cfg["_llm_limits"]["https://example.test"] = 2

    def overlap(*args):
        both.wait(timeout=10)
        return answer(*args)

    parallel = plan([task("first", "a"), task("second", "b")])
    with patch("agentcore.client._chat_request", side_effect=overlap):
        prepare(store, parallel, cfg)
    text = worker_cycle_context(store, parallel)
    check("two slots overlap isolated outputs", "draft first" in text and "draft second" in text)

    # Zero removes the endpoint cap. Three independent roles must be
    # able to rendezvous even though the preceding case had only two slots.
    roles = ("author", "editor", "illustrator")
    both = threading.Barrier(len(roles))
    cfg["_llm_limits"]["https://example.test"] = 0
    unlimited = plan([task(role, role) for role in roles])
    with patch("agentcore.client._chat_request", side_effect=overlap):
        prepare(store, unlimited, cfg)
    text = worker_cycle_context(store, unlimited)
    check("explicit zero overlaps every ready role", all("draft " + role in text for role in roles))

    stopped = plan([task("halt", "stopper")])

    def cancel(*args):
        cfg["_stop"].set()
        return answer(*args)

    with patch("agentcore.client._chat_request", side_effect=cancel):
        prepare(store, stopped, cfg)
    check("stop discards late output", "draft halt" not in worker_cycle_context(store, stopped))
    cfg["_stop"].clear()

    def revise(*args):
        latest = store.cycle_latest(stopped["id"])
        store.cycle_replan(stopped["id"], store.cycle_revision(latest),
                           [{"key": "halt", "assignment": "changed"}], [], "new request")
        return answer(*args)

    with patch("agentcore.client._chat_request", side_effect=revise):
        try:
            prepare(store, stopped, cfg)
        except StoreError as exc:
            check("changed task refuses stale draft", "stale" in str(exc))
        else:
            raise AssertionError("stale draft accepted")

    from unittest.mock import Mock
    from server.engine import Engine
    from server import config

    config.SANDBOX_ROOT = tmp
    engine = Engine(store, Mock(desktop_broker=None), Mock())
    supervised = plan([task("overview", "writer")])
    cid = supervised["chat_id"]
    engine._stops[cid] = threading.Event()
    endpoints = []

    def record(config, *args):
        endpoints.append(config["base_url"])
        return answer(config, *args)

    with patch.object(engine, "_cfg", return_value=dict(cfg, subagent_base_url="https://worker.example.test")), \
            patch("agentcore.client._chat_request", side_effect=record), \
            patch("agentcore.loop.run_turn") as turn:
        engine._project_turn(supervised, 0, threading.Event())
    check("subagent endpoint and integration prompt", endpoints == ["https://worker.example.test"] and
          turn.call_count == 1 and "draft overview" in turn.call_args.args[2])

    for invalid in ({"content": "partial", "finish_reason": "length"},
                    {"content": "run it", "tool_calls": [{"name": "shell"}]},
                    {"content": ""}):
        refused = plan([task("refusal", "reader")])
        with patch("agentcore.client._chat_request", return_value=invalid):
            try:
                prepare(store, refused, cfg)
            except ValueError:
                check("no incomplete or tool output saved", "specialist_draft" not in
                      store.cycle_latest(refused["id"])["todos"][0])
            else:
                raise AssertionError("accepted invalid output")
