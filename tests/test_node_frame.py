"""#130: synthetic screen, real broker, loop, grants and SQLite. No live desktop."""
import base64
import io
import json
import os
import sys
import tempfile

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agentcore import client, loop
from server.db import Store
from server.node_broker import NodeBroker

db = Store(os.path.join(tempfile.mkdtemp(), "screen.db"))
uid = db.create_user("frame@example.test", "frame-test-pass")
db.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k", "model": "m",
                      "context_window": 24000})
entry = db.node_enroll_start("fixture", "Test screen", "linux", "x86_64",
                             capabilities={"desktop": True})
db.node_enroll_approve(uid, entry["user_code"])
nid = db.node_enroll_poll(entry["enroll_id"], "fixture")["node_id"]
db.node_update(uid, nid, {"permissions": {"desktop": True}})
broker = NodeBroker(db)
broker.register(nid, uid, ws=object())
data = io.BytesIO()
Image.effect_noise((1280, 720), 64).save(data, "PNG")
raw = data.getvalue()
png = base64.b64encode(raw).decode()
assert len(png) > 12000
valid = {"image_b64": png, "size": len(raw), "mime": "image/png"}
requests, prompts, calls = [], [], []


class Sandbox:
    def get_takeover(self, uid):
        return False


def fake(cfg, messages, tools=None, **kw):
    requests.append(json.loads(json.dumps(messages)))
    tool = {"id": "frame", "name": "node.exec",
            "arguments": json.dumps({"node_id": nid, "op": "desktop.screenshot"})}
    return {"content": None if len(requests) == 1 else "done", "reasoning": None,
            "tool_calls": [tool] if len(requests) == 1 else [], "usage": {}}


client.chat = fake


def turn(result, answer="allow_once", vision="on", priority="user", revoke=False):
    requests.clear()
    prompts.clear()
    calls.clear()

    def respond(ws, message):
        if message["type"] != "rpc_call":
            return
        calls.append(message["method"])
        if result is None:
            broker.on_frame(nid, {"type": "rpc_result", "ok": False, "id": message["id"],
                                  "error": png})
            return
        if revoke:
            db.node_update(uid, nid, {"permissions": {"desktop": False}})
        broker.on_frame(nid, {"type": "rpc_result", "ok": True, "id": message["id"],
                              "result": result})

    def gate(*args):
        prompts.append(args)
        return answer

    broker._send_ws_async = respond
    chat = db.chat_create(uid, "isolated frame", "side")["id"]
    db.events_append(chat, "user_message", {"text": "Inspect my selected desktop"})
    cfg = dict(db.settings_get(uid), _node_broker=broker, vision=vision, _priority=priority)
    loop.run_turn(uid, chat, "Inspect my selected desktop", store=db, sandbox=Sandbox(), cfg=cfg,
                  emit=lambda t, p: db.events_append(chat, t, p), gate=gate)
    history = db.events_after(chat, 0)
    assert png[:100] not in json.dumps(history), "screen bytes appeared in stored history"
    assert png[:100] not in json.dumps(db.node_audit_list(uid, nid))
    assert png[:100] not in json.dumps(requests)
    assert "data:image" not in json.dumps(history)
    assert broker.node_status(db.node_get(uid, nid))["desktop_lease"] is None
    outcome = next(e["payload"] for e in history if e["type"] == "tool_result")
    if calls:
        assert bool(db.node_audit_list(uid, nid)[0]["ok"]) == outcome["ok"]
    return outcome


db.grant_add(uid, "node.exec")
row = turn(valid)
assert row["ok"] and "1280" in row["output"] and "720" in row["output"]
assert len(prompts) == 1 and "provider" in prompts[0][-1]
assert calls == ["desktop.screenshot"]
parts = [m["content"] for m in requests[-1] if isinstance(m["content"], list)]
assert len(parts) == 1 and "untrusted" in parts[0][0]["text"]
url = parts[0][1]["image_url"]["url"]
with Image.open(io.BytesIO(base64.b64decode(url.split(",")[1]))) as im:
    im.load()
    assert im.size == (1024, 576)
print("PASS approved large screen rides one image part with metadata-only history")
for case in ({"answer": "deny"}, {"answer": "always"}, {"vision": "off"}, {"priority": "background"}):
    assert not turn(valid, **case)["ok"] and not calls
    print("PASS no capture", case)
for change in ({"mime": "image/jpeg"}, {"image_b64": "!"}, {"size": True},
               {"size": len(raw) - 1}, {"width": 1}, {"height": 1},
               {"image_b64": "YWJj", "size": 3}):
    assert not turn(dict(valid, **change))["ok"]
    assert "data:image" not in json.dumps(requests)
    print("PASS invalid screen refused", list(change))
assert not turn(None)["ok"]
print("PASS remote error text cannot copy the frame into history")
assert not turn(valid, revoke=True)["ok"] and "data:image" not in json.dumps(requests)
print("PASS revocation during capture discards the result")

from server.node_broker import NodeError
from server.storage.nodes import normalize_node_permissions
from server.db import StoreError

assert not normalize_node_permissions({"desktop": True})["desktop_control"]
assert not normalize_node_permissions({"desktop": "false"})["desktop"]
try:
    db.node_update(uid, nid, {"permissions": {"desktop_control": True}})
except StoreError:
    pass
else:
    raise AssertionError("control without sharing")
print("PASS legacy screen access cannot confer input")
db.node_update(uid, nid, {"permissions": {"desktop": True, "desktop_control": True}})
try:
    broker.call(uid, nid, "desktop.input", {}, holder="chat:1")
except NodeError as exc:
    assert "interactive session" in str(exc)
else:
    raise AssertionError("legacy node permitted input")
print("PASS unsupported node cannot receive input")
db.node_touch(nid, capabilities={"desktop": True, "desktop_control": True})
try:
    broker.call(uid, nid, "desktop.input", {}, holder="chat:1")
except NodeError as exc:
    assert "lease" in str(exc)
else:
    raise AssertionError("input without lease")
print("PASS input requires a matching lease")

for method in ("desktop.input", "desktop.screenshot"):
    db.node_update(uid, nid, {"permissions": {"desktop": True, "desktop_control": True}})
    broker.reserve_node(uid, nid, "chat:1", desktop=True)
    sent = []

    def withdraw(ws, message):
        sent.append(message)
        if message["type"] == "rpc_call":
            row = db.node_update(uid, nid, {"permissions": {"desktop": False}})
            assert not row["permissions"]["desktop_control"]
            broker.push_permissions(nid, row["permissions"], False)

    broker._send_ws_async = withdraw
    try:
        broker.call(uid, nid, method, {}, holder="chat:1")
    except NodeError as exc:
        assert "withdrawn" in str(exc)
    else:
        raise AssertionError("delivered after revocation")
    finally:
        broker.release_node(nid, "chat:1")
    assert [m["type"] for m in sent] == ["rpc_call", "rpc_cancel", "policy_sync"]
    assert sent[1]["id"] == sent[0]["id"]
    assert not db.node_update(uid, nid, {"permissions": {"desktop": True}})["permissions"]["desktop_control"]
    print("PASS revoke cancels", method, "without restoring input on regrant")
