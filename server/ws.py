"""WS /ws/chat/{id}: replay then live events; client sends user_message
and approval decisions. Handler takes (hub, engine) from app wiring.

Refusals are application close codes, not HTTP 403 (audit W-1): a close
sent before ``accept`` is answered as a bare 403 by the server, one
status for "signed out", "no such chat" and "not yours", so a client
could only retry for ever. The socket is accepted and then closed with
a code the client can act on -- :data:`CLOSE_SIGNED_OUT` or
:data:`CLOSE_NO_SUCH_CHAT` (foreign and missing share the second: no
existence oracle). Junk frames are ignored, never fatal (audit W-2).
"""
import asyncio
import json
import logging

from fastapi import WebSocket, WebSocketDisconnect

from .auth import user_from_headers

log = logging.getLogger("troubadour.ws")

#: Close code: no valid session -- sign in again.
CLOSE_SIGNED_OUT = 4401
#: Close code: the chat does not exist for this account (also: foreign).
CLOSE_NO_SUCH_CHAT = 4404


async def _refuse(ws: WebSocket, code: int) -> None:
    """Complete the handshake, then close with an actionable code."""
    await ws.accept()
    await ws.close(code=code)


def _after(ws: WebSocket) -> int:
    """The ``?after=`` replay cursor; anything unusable means 0."""
    try:
        return max(0, int(ws.query_params.get("after", 0) or 0))
    except (TypeError, ValueError):
        return 0


async def ws_chat(ws: WebSocket, chat_id: int, hub, engine) -> None:
    user = user_from_headers(ws.headers)
    if user is None:
        await _refuse(ws, CLOSE_SIGNED_OUT)
        return
    if engine.store.chat_get(user["id"], chat_id) is None:
        await _refuse(ws, CLOSE_NO_SUCH_CHAT)
        return
    await ws.accept()
    q = hub.subscribe(chat_id)
    try:
        for row in engine.events_after(user["id"], chat_id, _after(ws)):
            await ws.send_text(json.dumps(row))
        if hasattr(engine, "streams"):
            await ws.send_text(json.dumps({
                "chat_id": chat_id, "type": "stream_snapshot", "seq": None,
                "payload": engine.streams.snapshot(chat_id),
            }))
        pump = asyncio.create_task(_pump(ws, q))
        try:
            while True:
                _handle(engine, user["id"], chat_id,
                        await ws.receive_text())
        except WebSocketDisconnect:
            pass
        finally:
            pump.cancel()
    finally:
        hub.unsubscribe(chat_id, q)


def _handle(engine, user_id: int, chat_id: int, raw: str) -> None:
    """Apply one client frame. A frame that is not a JSON object, or
    whose action fails, is logged and dropped: one bad frame must not
    cost the user their live connection."""
    try:
        msg = json.loads(raw)
    except ValueError:
        return
    if not isinstance(msg, dict):
        return
    kind = msg.get("type")
    try:
        if kind == "user_message":
            # gh #74: the client's optimistic-row id rides the frame;
            # submit_user_message validates it.
            engine.submit_user_message(user_id, chat_id,
                                       msg.get("text", ""),
                                       attachments=msg.get("attachments"),
                                       qid=msg.get("qid"))
        elif kind == "approval":
            engine.resolve_approval(user_id, msg.get("approval_id"),
                                    msg.get("decision", "deny"))
    except Exception:  # noqa: BLE001 - a bad frame is not fatal
        log.warning("ws frame %r failed", kind, exc_info=True)


async def _pump(ws: WebSocket, q: asyncio.Queue) -> None:
    """Forward hub rows to the socket until it goes away."""
    try:
        while True:
            row = await q.get()
            await ws.send_text(json.dumps(row))
    except Exception:  # noqa: BLE001 - the client left; nothing to report
        return
