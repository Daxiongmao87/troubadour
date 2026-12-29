"""#635: actual authenticated owner policy, approval gate, loop and fake node transport."""
import base64
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

with tempfile.TemporaryDirectory(prefix="tb-screen-policy-") as tmp:
    os.environ.update(TROUBADOUR_DB_PATH=tmp + "/db", TROUBADOUR_SANDBOX_ROOT=tmp + "/sand",
                      TROUBADOUR_ENV_FILE="")
    from agentcore import client as model, loop, tools
    from server import config, deps, node_routes, routes
    from server.db import Store
    from server.engine import Engine

    app = FastAPI()
    app.include_router(node_routes.router)
    app.include_router(routes.router)
    owner = TestClient(app)
    other = TestClient(app)
    db = deps.store
    uid = db.create_user("screen@example.test", "fixture-password")
    oid = db.create_user("other@example.test", "fixture-password")
    for c, u in ((owner, uid), (other, oid)):
        c.cookies.set(config.COOKIE_NAME, db.new_session(u))
        db.settings_put(u, dict(base_url="https://model.example.test/v1", model="screen",
                                api_key="synthetic-fixture", vision="on", context_window=24000))
    url = "/api/nodes/screen-policy"
    assert owner.get(url).json() == {"standing": False}, "new account must have an explicit off policy"
    assert other.get(url).json() == {"standing": False}
    assert TestClient(app).get(url).status_code == 401
    for body in ({"standing": "true"}, {"standing": 1}, {"standing": True, "user_id": oid}, {}):
        assert owner.put(url, json=body).status_code == 400
    assert not tools.execute(uid, "settings.set", {"fields": {"standing": True}}, db, None, {}, None)[0]
    assert owner.get(url).json() == {"standing": False}
    print("PASS default off, authenticated owner-only policy, strict boolean, no agent setting")

    def node(u, name):
        entry = db.node_enroll_start(name, name, "linux", "x86_64",
                                    capabilities={"desktop": True, "desktop_control": True})
        db.node_enroll_approve(u, entry["user_code"])
        nid = db.node_enroll_poll(entry["enroll_id"], name)["node_id"]
        db.node_update(u, nid, {"permissions": {"desktop": True, "desktop_control": True}})
        deps.node_broker.register(nid, u, ws=object())
        return nid

    nid, second, foreign = node(uid, "first"), node(uid, "second"), node(oid, "foreign")
    broker = deps.node_broker
    image = io.BytesIO()
    Image.new("RGB", (1280, 720), (12, 83, 140)).save(image, "PNG")
    raw = image.getvalue()
    frame = {"image_b64": base64.b64encode(raw).decode(), "size": len(raw), "mime": "image/png"}
    screen = dict(display="main", generation=1, origin=[0, 0], scale=1, frame_id="a"*32)

    class Sandbox:
        def get_takeover(self, user_id):
            return False

    class Hub:
        def publish(self, chat_id, event):
            pass

    engine = Engine(db, Sandbox(), Hub())
    routes.engine = engine

    def action(op, which=nid):
        args = dict(node_id=which, op=op)
        if op == "desktop.input":
            args["params"] = dict(action="click", x=512, y=288, frame_id=screen["frame_id"])
        return args

    view = action("desktop.screenshot")
    click = action("desktop.input")
    db.grant_add(uid, "node.exec")  # legacy general grant never substitutes for frame consent

    def turn(actions, decisions, *, priority="user", vision="on", withdraw=False,
             during=None, cfg_override=None):
        chat = db.chat_create(uid, "screen fixture", "side")["id"]
        db.events_append(chat, "user_message", {"text": "Inspect selected node"})
        req, calls, pending, errors = [], [], [], []
        def scripted(cfg, messages, schemas=None, **kw):
            if not schemas:
                return {"content": "Summary", "tool_calls": []}
            req.append(messages)
            i = len(req)-1
            return dict(content=None if i < len(actions) else "done", reasoning=None,
                        tool_calls=[dict(id=f"step{i}", name="node.exec",
                                         arguments=json.dumps(actions[i]))] if i < len(actions) else [], usage={})
        def rpc(ws, message):
            if message["type"] != "rpc_call":
                return
            calls.append(message["method"])
            idx = next(k for k,v in broker._conns.items() if v["ws"] is ws)
            if withdraw:
                assert owner.put(url, json={"standing": False}).is_success
            current = dict(screen, frame_id="b"*32) if message["method"] == "desktop.input" else screen
            broker.on_frame(idx, dict(type="rpc_result", ok=True, id=message["id"],
                                      result=dict(frame, screen=current)))
        broker._send_ws_async = rpc
        def run():
            try:
                loop.run_turn(uid, chat, "Inspect selected node", store=db, sandbox=Sandbox(),
                              cfg=dict(db.settings_get(uid), _node_broker=broker, vision=vision,
                                       _priority=priority, **(cfg_override or {})),
                              emit=lambda t,p: db.events_append(chat,t,p),
                              gate=lambda tool,cls,args,purpose: engine.gate(uid,chat,tool,cls,args,purpose))
            except BaseException as e:
                errors.append(e)
        with patch.object(model, "chat", side_effect=scripted):
            t = threading.Thread(target=run, daemon=True)
            t.start()
            until = time.monotonic() + 8
            while t.is_alive() and time.monotonic() < until:
                for row in owner.get("/api/approvals").json():
                    if row["chat_id"] != chat or row["status"] != "pending" or row["id"] in pending:
                        continue
                    pending.append(row["id"])
                    assert len(pending) <= len(decisions), (actions, calls, row)
                    assert other.post(f'/api/approvals/{row["id"]}', json={"decision":"always"}).status_code == 404
                    if during:
                        during(row)
                    decision, status, offered = decisions[len(pending)-1]
                    assert row["allow_always"] == offered, row
                    response = owner.post(f'/api/approvals/{row["id"]}', json={"decision": decision})
                    assert response.status_code == status, response.text
                    if status != 200:
                        assert owner.post(f'/api/approvals/{row["id"]}', json={"decision":"deny"}).is_success
                t.join(.04)
            assert not t.is_alive() and not errors and len(pending) == len(decisions), (errors,pending,calls)
        history = db.events_after(chat, 0)
        assert "data:image" not in json.dumps(history) and frame["image_b64"][:100] not in json.dumps(history)
        assert broker.node_status(db.node_get(uid,nid))["desktop_lease"] is None
        return [e["payload"]["ok"] for e in history if e["type"] == "tool_result"], calls

    assert turn([view], [("always",400,False)]) == ([False],[])
    assert turn([view], [("allow_once",200,False)]) == ([True],["desktop.screenshot"])
    print("PASS actual default gate denies always even with generic node.exec grant")
    assert owner.put(url,json={"standing":True}).json() == {"standing": True}
    assert other.get(url).json() == {"standing": False}
    assert turn([view], [("always",200,True)]) == ([True],["desktop.screenshot"])
    assert turn([view], []) == ([True],["desktop.screenshot"])
    reopened = Store(tmp+"/db", migrate_only=True)
    assert reopened.screen_grant_check(uid, view, db.settings_get(uid))
    print("PASS owner-approved standing view persists and later actual loop skips only that gate")
    assert turn([action("desktop.screenshot", second)], [("deny",200,True)]) == ([False],[])
    assert turn([action("desktop.screenshot", foreign)], [("deny",200,False)]) == ([False],[])
    assert turn([view], [], priority="background") == ([False],[])
    assert turn([view], [], vision="off") == ([False],[])
    assert turn([click], []) == ([False],[])
    assert turn([view,click], [("deny",200,True)]) == ([True,False],["desktop.screenshot"])
    assert turn([view,click], [("always",200,True)]) == ([True,True],["desktop.screenshot","desktop.input"])
    assert turn([view,click], []) == ([True,True],["desktop.screenshot","desktop.input"])
    print("PASS distinct node/input scope, account, live vision, observation, local lease retained")
    db.node_update(uid,nid,{"permissions":{"desktop_control":False}})
    db.node_update(uid,nid,{"permissions":{"desktop_control":True}})
    assert turn([view,click], [("deny",200,True)]) == ([True,False],["desktop.screenshot"])
    print("PASS disabling control erases only input grant")
    db.settings_put(uid, {"model":"changed"})
    assert turn([view], [("always",400,True)], during=lambda r: db.settings_put(uid,{"model":"changed-again"})) == ([False],[])
    assert turn([view], [("always",200,True)]) == ([True],["desktop.screenshot"])
    assert turn([view], [], withdraw=True) == ([False],["desktop.screenshot"])
    assert not owner.get(url).json()["standing"]
    assert owner.put(url, json={"standing":True}).is_success
    assert turn([view], [("deny",200,True)]) == ([False],[])
    print("PASS provider changes require fresh grant; mid-capture opt-out discards frame; re-enable never restores grants")
    # An account policy withdrawn and re-enabled before a pending card is
    # resolved cannot silently revive that card's old standing authority.
    def toggle(row):
        owner.put(url,json={"standing":False})
        owner.put(url,json={"standing":True})
    assert turn([view], [("always",400,True)], during=toggle) == ([False],[])
    assert turn([view], [("always",200,True)]) == ([True],["desktop.screenshot"])
    db.node_update(uid,nid,{"permissions":{"desktop":False}})
    db.node_update(uid,nid,{"permissions":{"desktop":True}})
    assert turn([view], [("deny",200,True)]) == ([False],[])
    print("PASS pending consent invalidated by opt-out; node view permission withdrawal clears scope")

    # A member using the opt-in shared endpoint has its own node scope;
    # the server computes the effective provider, never returning its secret.
    db.settings_put(oid, {"base_url": "", "model": ""})
    db.set_share_owner_endpoint(True)
    assert other.put(url,json={"standing":True}).is_success
    args = action("desktop.screenshot", foreign)
    foreign_chat = db.assistant_chat(oid)
    aid = db.approvals_create(oid, foreign_chat, "node.exec", "sensitive-write", args, "Screen")
    assert db.screen_standing_available(oid, aid, args)
    db.approvals_resolve(oid, aid, "always")
    shared = db.owner_shared_llm()
    assert db.screen_grant_check(oid, args, shared)
    assert not db.screen_grant_check(uid, args, shared)
    assert not db.grant_check(oid, "node.exec")
    db.set_share_owner_endpoint(False)
    assert not db.screen_grant_check(oid, args, shared)
    print("PASS shared model uses effective provider, never shares account grants, revocation enforced")
