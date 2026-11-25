"""WS /ws/chat/{id}: replay then live events; client sends user_message
and approval decisions. Handler takes (hub, engine) from app wiring."""
import asyncio
import json

from fastapi import WebSocket, WebSocketDisconnect

from .auth import user_from_headers


async def ws_chat(ws: WebSocket, chat_id: int, hub, engine) -> None:
    user = user_from_headers(ws.headers)
    if user is None:
        await ws.close(code=4401)
        return
    if engine.store.chat_get(user["id"], chat_id) is None:
        await ws.close(code=4404)
        return
    await ws.accept()
    q = hub.subscribe(chat_id)
    try:
        after = int(ws.query_params.get("after", 0) or 0)
        for row in engine.events_after(user["id"], chat_id, after):
            await ws.send_text(json.dumps(row))
        pump = asyncio.create_task(_pump(ws, q))
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                kind = msg.get("type")
                if kind == "user_message":
                    # gh #74: the client's optimistic-row id rides the
                    # frame; submit_user_message validates it.
                    engine.submit_user_message(user["id"], chat_id,
                                               msg.get("text", ""),
                                               attachments=msg.get(
                                                   "attachments"),
                                               qid=msg.get("qid"))
                elif kind == "approval":
                    engine.resolve_approval(
                        user["id"], msg.get("approval_id"),
                        msg.get("decision", "deny"))
        except WebSocketDisconnect:
            pass
        finally:
            pump.cancel()
    finally:
        hub.unsubscribe(chat_id, q)


async def _pump(ws: WebSocket, q: asyncio.Queue) -> None:
    while True:
        row = await q.get()
        await ws.send_text(json.dumps(row))
