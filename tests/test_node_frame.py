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


_local_png = io.BytesIO()
Image.new("RGB", (24, 24), (255, 0, 0)).save(_local_png, "PNG")
LOCAL_B64 = base64.b64encode(_local_png.getvalue()).decode()


class Sandbox:
    def get_takeover(self, uid):
        return False

    def run(self, uid, cmd, **kw):
        if cmd.startswith("test -f "):
            return {"rc": 0, "out": ""}
        if cmd.startswith("base64 -w0 "):
            return {"rc": 0, "out": LOCAL_B64}
        return {"rc": 0, "out": ""}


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

screen = dict(display="main", generation=1, origin=[-1280, 0], scale=1, frame_id="a"*32)


def observe(holder):
    def respond(ws, message):
        broker.on_frame(nid, {"type": "rpc_result", "ok": True, "id": message["id"],
                              "result": dict(valid, screen=screen)})
    broker._send_ws_async = respond
    return broker.call(uid, nid, "desktop.screenshot", {"display": "main"}, holder=holder)


for method in ("desktop.input", "desktop.screenshot"):
    db.node_update(uid, nid, {"permissions": {"desktop": True, "desktop_control": True}})
    broker.reserve_node(uid, nid, "chat:1", desktop=True)
    params = {}
    if method == "desktop.input":
        params = observe("chat:1").command(nid, dict(action="click", x=0, y=0, frame_id="a"*32))
    sent = []

    def withdraw(ws, message):
        sent.append(message)
        if message["type"] == "rpc_call":
            row = db.node_update(uid, nid, {"permissions": {"desktop": False}})
            assert not row["permissions"]["desktop_control"]
            broker.push_permissions(nid, row["permissions"], False)

    broker._send_ws_async = withdraw
    try:
        broker.call(uid, nid, method, params, holder="chat:1")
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

db.node_update(uid, nid, {"permissions": {"desktop": True, "desktop_control": True}})
for change in ("different chat", "interrupt", "disconnect", "policy"):
    broker.reserve_node(uid, nid, "chat:1", desktop=True)
    params = observe("chat:1").command(nid, dict(action="type", text="abc", frame_id="a"*32))
    broker.release_node(nid, "chat:1")
    if change == "different chat":
        broker.reserve_node(uid, nid, "chat:2", desktop=True)
        broker.release_node(nid, "chat:2")
    elif change == "interrupt":
        broker.handle_user_interrupt(nid)
        broker.clear_user_interrupt(nid)
    elif change == "disconnect":
        broker.unregister(nid)
        broker.register(nid, uid, ws=object())
    else:
        broker._send_ws_async = lambda *args: None
        broker.push_permissions(nid, db.node_get(uid, nid)["permissions"], False)
    broker.reserve_node(uid, nid, "chat:1", desktop=True)
    try:
        broker.call(uid, nid, "desktop.input", params, holder="chat:1")
    except NodeError as exc:
        assert "changed" in str(exc)
    else:
        raise AssertionError("stale input")
    finally:
        broker.release_node(nid, "chat:1")
    print("PASS frame invalidated by", change)


def next_action(cfg, messages, tools=None, **kw):
    response = fake(cfg, messages, tools, **kw)
    if len(requests) == 2:
        args = dict(node_id=nid, op="desktop.input", params=dict(action="click", x=512, y=288,
                                                                  frame_id=screen["frame_id"]))
        response.update(content=None, tool_calls=[dict(id="click", name="node.exec", arguments=json.dumps(args))])
    return response


client.chat = next_action
for scenario in ("ok", "deny", "stale", "wrong display"):
    requests.clear()
    prompts.clear()
    calls.clear()

    def rpc(ws, message):
        calls.append(message["method"])
        current = screen
        if message["method"] == "desktop.input":
            assert message["params"] == dict(screen=screen, action="click", x=-640, y=360)
            if scenario != "stale":
                current = dict(screen, frame_id="b"*32)
            if scenario == "wrong display":
                current["display"] = "other"
        broker.on_frame(nid, {"type": "rpc_result", "ok": True, "id": message["id"],
                              "result": dict(valid, screen=current)})

    def approve(*args):
        prompts.append(args)
        return "deny" if scenario == "deny" and len(prompts) == 2 else "allow_once"

    broker._send_ws_async = rpc
    chat = db.chat_create(uid, "test action", "side")["id"]
    cfg = dict(db.settings_get(uid), _node_broker=broker, vision="on", _priority="user")
    loop.run_turn(uid, chat, "Inspect and click", store=db, sandbox=Sandbox(), cfg=cfg,
                  emit=lambda t, p: db.events_append(chat, t, p), gate=approve)
    history = db.events_after(chat, 0)
    outcomes = [e["payload"] for e in history if e["type"] == "tool_result"]
    assert [r["ok"] for r in outcomes] == [True, scenario == "ok"], outcomes
    assert len(prompts) == 2 and "provider" in prompts[-1][-1]
    assert calls == ["desktop.screenshot"] + ([] if scenario == "deny" else ["desktop.input"])
    assert "data:image" not in json.dumps(history) and png[:100] not in json.dumps(history)
    assert ("b"*32 in json.dumps(requests[-1])) == (scenario == "ok")
    assert broker.node_status(db.node_get(uid, nid))["desktop_lease"] is None
    print("PASS approval, action and verification", scenario)


# A mixed round: image read then node screenshot. The node frame replaces the
# image slot; only the surviving node frame counts, with no standalone notice.
mixed_requests, mixed_events = [], []


def mixed_fake(cfg, messages, tools=None, **kw):
    mixed_requests.append(json.loads(json.dumps(messages, default=str)))
    if len(mixed_requests) == 1:
        return {"content": None, "reasoning": None, "usage": {},
                "tool_calls": [
                    {"id": "img", "name": "fs.read_image",
                     "arguments": json.dumps({"path": "/home/guest/workspace/local.png"})},
                    {"id": "frame", "name": "node.exec",
                     "arguments": json.dumps({"node_id": nid, "op": "desktop.screenshot"})},
                ]}
    return {"content": "done", "reasoning": None, "tool_calls": [], "usage": {}}


db.node_update(uid, nid, {"permissions": {"desktop": True}})
orig_chat = client.chat
client.chat = mixed_fake
try:
    def mixed_respond(ws, message):
        if message["type"] == "rpc_call":
            calls.append(message["method"])
            broker.on_frame(nid, {"type": "rpc_result", "ok": True, "id": message["id"],
                                  "result": valid})

    broker._send_ws_async = mixed_respond
    chat = db.chat_create(uid, "mixed frame", "side")["id"]
    db.events_append(chat, "user_message", {"text": "Look at both"})
    cfg = dict(db.settings_get(uid), _node_broker=broker, vision="on", _priority="user")
    loop.run_turn(uid, chat, "Look at both", store=db, sandbox=Sandbox(), cfg=cfg,
                  emit=lambda kind, payload: db.events_append(chat, kind, payload),
                  gate=lambda *args: "allow_once")
    mixed_events = db.events_after(chat, 0)
finally:
    client.chat = orig_chat

final_parts = [m["content"] for m in mixed_requests[-1] if isinstance(m["content"], list)]
assert len(final_parts) == 1 and "Node 1 desktop" in final_parts[0][0]["text"], (
    len(mixed_requests), final_parts,
    [(e["type"], str(e["payload"])[:120]) for e in mixed_events if e["type"] in ("error", "status", "tool_result")])
actions = [e["payload"] for e in mixed_events
           if e["type"] == "status" and e["payload"].get("visual_action")]
assert [(a["text"], a["call_id"]) for a in actions] == [("Node screenshot", "frame")], actions
assert not any("Attached a screen from node" in str(e["payload"]) for e in mixed_events)
print("PASS mixed round counts only the surviving node screenshot")
