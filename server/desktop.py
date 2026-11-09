"""/desktop/* reverse proxy to the account's noVNC port (HTTP + WS)."""
import asyncio
import logging

import requests
import websockets
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import Response, StreamingResponse

from .auth import user_from_headers, user_from_request
from .deps import manager

router = APIRouter(prefix="/desktop")

_HOPS = {"connection", "keep-alive", "transfer-encoding", "content-length",
         "content-encoding", "date", "server"}


def _base(user_id: int) -> str:
    port = manager.port_map(user_id).get("6080", "")
    if not port:
        raise LookupError("sandbox not running")
    return f"http://127.0.0.1:{port}"


@router.api_route("/{path:path}", methods=["GET", "HEAD"])
def proxy_http(path: str, request: Request):
    user = user_from_request(request)
    try:
        base = _base(user["id"])
    except LookupError:
        return Response("sandbox not running", status_code=502)
    try:
        upstream = requests.request(
            request.method, f"{base}/{path}",
            params=dict(request.query_params),
            headers={"Host": "127.0.0.1"}, stream=True, timeout=30)
    except requests.RequestException:
        return Response("sandbox not reachable", status_code=502)
    headers = {k: v for k, v in upstream.headers.items()
               if k.lower() not in _HOPS}
    return StreamingResponse(upstream.iter_content(65536),
                             status_code=upstream.status_code,
                             headers=headers)


@router.websocket("/websockify")
async def proxy_ws(ws: WebSocket):
    user = user_from_headers(ws.headers)
    if user is None:
        await ws.close(code=4401)
        return
    port = manager.port_map(user["id"]).get("6080", "")
    if not port:
        await ws.close(code=4402)
        return
    subprotocols = [p.strip() for p in
                    ws.headers.get("sec-websocket-protocol", "").split(",")
                    if p.strip()] or None
    try:
        async with websockets.connect(
                f"ws://127.0.0.1:{port}/websockify",
                subprotocols=subprotocols,
                max_size=2**24, compression=None) as up:
            await ws.accept(subprotocol=up.subprotocol)

            async def upump():
                while True:
                    msg = await ws.receive()
                    if msg["type"] == "websocket.disconnect":
                        break
                    data = msg.get("bytes") or msg.get("text") or b""
                    await up.send(data)

            async def dpump():
                async for data in up:
                    await ws.send_bytes(data)

            done = asyncio.wait([asyncio.create_task(upump()),
                                 asyncio.create_task(dpump())],
                                return_when=asyncio.FIRST_COMPLETED)
            await done
    except Exception:  # noqa: BLE001 - log, then close either side
        logging.getLogger("troubadour.desktop").exception("desktop ws proxy")
    finally:
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass
