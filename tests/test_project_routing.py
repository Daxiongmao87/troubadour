"""Project worker routing uses real slot accounting with a scripted transport."""
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client, llm_gate, loop_subagent  # noqa: E402
from server.db import Store, StoreError  # noqa: E402


def check(name, value):
    print("PASS" if value else "FAIL", name)
    assert value, name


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
