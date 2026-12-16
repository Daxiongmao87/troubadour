"""Exercise approval, isolation and rollback with the real account store."""
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_extension_runtime import MANIFEST
from agentcore import client, loop, tools
from server.db import Store
from server.extension_broker import Broker


def files(version):
    return {"extension.toml": MANIFEST.replace("1.0.0", version),
            "main.py": "def main(value): return value.upper()", "README.md": "Uppercase"}


class Upper:
    def run(self, files, meta, value):
        return value.upper()


factory = Upper
if len(sys.argv) == 3 and sys.argv[1] == "--live-image":
    from server.extension_worker import DockerWorker

    def factory():
        return DockerWorker(sys.argv[2], 1024)


with tempfile.TemporaryDirectory() as tmp:
    store = Store(str(Path(tmp) / "state.db"))
    uid = store.create_user("a@example.test", "fixture")
    cid = store.chat_create(uid, "lifecycle")["id"]
    store.events_append(cid, "user_message", {"text": "build uppercase"})
    broker = Broker(store, factory)
    gate = Mock(return_value="allow_once")
    cfg = dict(store.settings_get(uid), _extension_broker=broker, _extension_manage=True,
               _extension_uid=uid, _gate=gate, context_window=32768)

    def call(action, **args):
        offered(cfg)
        return tools.execute(uid, "extension." + action, args, store, None, cfg, cid)

    def offered(config):
        return [s["function"]["name"] for s in tools.schemas_for(config)]

    assert "extension.install" in offered(cfg)
    assert "extension.install" not in offered(dict(cfg, _depth=1))
    assert "extension.install" not in offered(dict(cfg, _extension_manage=False))
    print("PASS management confined to interactive top-level requests")
    one = files("1.0.0")
    ok, preview = call("create", files=one)
    assert ok, preview
    digest = json.loads(preview)["digest"]
    probe = dict(value="test", expected="TEST")
    assert json.loads(call("list")[1])["packages"] == []
    assert call("test", files=one, **probe)[0]
    assert not broker.inventory(uid)["packages"]
    print("PASS preview and isolated validation do not install")
    gate.return_value = "always"
    assert not call("install", files=one, **probe)[0]
    assert not broker.available(uid)
    gate.return_value = "allow_once"
    store.grant_add(uid, "extension.install")
    gate.reset_mock()
    seen = []

    def chat(cfg, messages, schemas, **kwargs):
        names = [s["function"]["name"] for s in schemas]
        seen.append(names)
        if len(seen) == 1:
            name, args = "extension.install", dict(files=one, **probe)
        elif len(seen) == 2:
            name = next(n for n in names if n.startswith("ext_"))
            args = {"value": "hello"}
        else:
            assert "HELLO" in messages[-1]["content"]
            return {"content": "Done"}
        return {"content": "", "tool_calls": [{"id": str(len(seen)), "name": name,
                                               "arguments": json.dumps(args)}]}

    with patch.object(client, "chat", chat):
        loop.run_turn(uid, cid, "build uppercase", store=store,
                      sandbox=Mock(get_takeover=lambda _: False), cfg=cfg,
                      emit=lambda t, p: store.events_append(cid, t, p), gate=gate)
    assert len(seen) == 3 and store.extension_grants(uid) == {digest}
    assert gate.call_count == 1 and digest in str(gate.call_args)
    print("PASS one-time approval despite old grant, installation and use in one turn")
    capped = Broker(store, factory, {"cpu_millis": 500, "memory_bytes": 64 * 1024 * 1024,
                                     "processes": 4, "seconds": 5})
    capped_gate = Mock(return_value="allow_once")
    over_cap = dict(files=one, **probe)
    over_cap["files"] = dict(one, **{"extension.toml": MANIFEST.replace("134217728", "999999999999")})
    capped_cfg = dict(cfg, _extension_broker=capped, _gate=capped_gate)
    assigned_gen = capped.status(uid)["generation"]
    ok, error = capped.manage(uid, "extension.install", over_cap, assigned_gen, capped_gate)
    assert not ok and capped_gate.call_count == 0, (ok, error, capped_gate.call_count)
    print("PASS over-cap package is refused before the approval gate")
    two = files("1.1.0")
    assert not call("install", files=two, value="test", expected="wrong")[0]
    assert store.extension_grants(uid) == {digest}
    assert len(store.extension_versions(uid)) == 1
    assert call("install", files=two, **probe)[0]
    assert store.extension_grants(uid) != {digest}
    assert call("rollback", digest=digest, **probe)[0]
    assert store.extension_grants(uid) == {digest}
    print("PASS unhealthy build never staged, exact digest rollback")
    project = store.project_add(uid, "Uppercase", "Build a tool", 1)
    pid = project["id"]
    managed = dict(files=two, project_id=pid, **probe)
    assert not call("install", **managed)[0]
    categories = ("local", "holistic", "scope", "security", "journey_map")
    checks = [dict(category=k, condition="Uppercase safe", method="Test in isolation",
                   required_evidence="Saved worker output", threshold="Exact match",
                   journey_refs=["J03-E29"]) for k in categories]
    cycle = store.cycle_create(pid, stakeholder_request="Build uppercase", scope="Extension",
                               todos=[dict(key="T1", title="Uppercase", assignment="Test v2",
                                           acceptance_criteria=[dict(origin="owner", text="Exact result")],
                                           validation_plan=checks)])
    td = cycle["todos"][0]["id"]
    store.todo_transition(td, "in_progress")
    approved = json.loads(call("create", files=two)[1])["digest"]
    identity = "sha256:" + approved
    for item in categories:
        store.todo_record_validation(td, item, "passed", evidence_refs=["worker:" + item],
                                     deliverable_state=identity, checked_by="worker")
    store.todo_transition(td, "manager_review", review_entry={"actor": "worker", "summary": "Exact match"})
    store.todo_transition(td, "accepted", review_entry={"actor": "manager", "feedback": "Reviewed"})
    store.cycle_set_final_review(cycle["id"], {"status": "passed", "deliverable_state": identity},
                                 "submitted")
    assert not call("install", **managed)[0]
    store.cycle_mark_stakeholder_decision(pid, "accept")
    assert not call("install", files=one, project_id=pid, **probe)[0]
    assert call("install", **managed)[0]
    assert store.extension_grants(uid) == {approved}
    assert call("rollback", digest=digest, **probe)[0]
    print("PASS managed installation requires stakeholder acceptance and reviewed digest")
    gate.side_effect = lambda *args: (broker.set_safe(uid, True), "allow_once")[1]
    assert not call("install", files=two, **probe)[0]
    assert store.extension_grants(uid) == {digest}
    assert "extension.install" not in offered(cfg)
    print("PASS suspension during approval blocks installation")
