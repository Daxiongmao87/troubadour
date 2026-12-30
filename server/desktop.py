"""/desktop/* reverse proxy (HTTP + WS) and owner-scoped session API (#79).

Routes both the persistent primary desktop (``/desktop/...``) and lazily
provisioned isolated project desktop sessions inside the SAME account container
(``/desktop/sessions/{session_id}/...``) without exposing any new host ports.
"""
import asyncio
import logging

import requests
import websockets
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import JSONResponse, Response, StreamingResponse

from sandboxctl.desktop_sessions import PRIMARY_SESSION_ID

from .auth import user_from_headers, user_from_request
from .deps import desktop_broker, manager, store

router = APIRouter(prefix="/desktop")
api_router = APIRouter(prefix="/api")

_HOPS = {"connection", "keep-alive", "transfer-encoding", "content-length",
         "content-encoding", "date", "server"}


def _base(user_id: int) -> str:
    port = manager.port_map(user_id).get("6080", "")
    if not port:
        raise LookupError("sandbox not running")
    return f"http://127.0.0.1:{port}"


def _session_http_base(user_id: int, session_id: str) -> str:
    if session_id == PRIMARY_SESSION_ID:
        return _base(user_id)
    sess = desktop_broker.get_session(user_id, session_id)
    if sess is None:
        raise KeyError("session not found")
    ip = manager.container_ip(user_id)
    if not ip:
        raise LookupError("sandbox not running")
    return f"http://{ip}:{sess.novnc_port}"


def _session_ws_url(user_id: int, session_id: str) -> str:
    if session_id == PRIMARY_SESSION_ID:
        port = manager.port_map(user_id).get("6080", "")
        if not port:
            raise LookupError("sandbox not running")
        return f"ws://127.0.0.1:{port}/websockify"
    sess = desktop_broker.get_session(user_id, session_id)
    if sess is None:
        raise KeyError("session not found")
    ip = manager.container_ip(user_id)
    if not ip:
        raise LookupError("sandbox not running")
    return f"ws://{ip}:{sess.novnc_port}/websockify"


def _proxy_upstream(base: str, path: str, request: Request):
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


async def _proxy_ws_url(ws: WebSocket, upstream_url: str) -> None:
    subprotocols = [p.strip() for p in
                    ws.headers.get("sec-websocket-protocol", "").split(",")
                    if p.strip()] or None
    try:
        async with websockets.connect(
                upstream_url,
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


# -- Owner-scoped Desktop Session API -----------------------------------------

@api_router.get("/desktop/sessions")
def list_desktop_sessions(request: Request):
    """Owner-scoped list of primary + isolated project desktop sessions and queue."""
    user = user_from_request(request)
    return desktop_broker.snapshot(user["id"])


def _project_id_for_owner(user_id: int, session_id: str) -> int | None:
    if not session_id.startswith("project-"):
        return None
    try:
        pid = int(session_id.split("-", 1)[1])
    except ValueError:
        return None
    row = store.project_get_for(user_id, pid)
    return int(row["id"]) if row is not None else None


@api_router.post("/desktop/sessions/{session_id}/takeover")
def takeover_desktop_session(session_id: str, request: Request):
    """Owner takes immediate top-priority control of a desktop session."""
    user = user_from_request(request)
    pid = None
    if session_id != PRIMARY_SESSION_ID:
        if desktop_broker.get_session(user["id"], session_id) is None:
            pid = _project_id_for_owner(user["id"], session_id)
            if pid is None:
                return JSONResponse({"detail": "desktop session not found"}, status_code=404)
    sess = desktop_broker.acquire(
        user["id"], manager, session_id=session_id, project_id=pid,
        holder_id=f"user:{user['id']}", role="user_takeover",
    )
    if session_id == PRIMARY_SESSION_ID:
        manager.set_takeover(user["id"], True)
    return {"ok": True, "session": sess.to_public()}


@api_router.delete("/desktop/sessions/{session_id}")
def close_desktop_session(session_id: str, request: Request):
    """Owner tears down an isolated project desktop session (never primary)."""
    user = user_from_request(request)
    pid = _project_id_for_owner(user["id"], session_id)
    if pid is None or desktop_broker.get_session(user["id"], session_id) is None:
        return JSONResponse({"detail": "desktop session not found"}, status_code=404)
    desktop_broker.release_project(user["id"], pid, sandbox=manager)
    return {"ok": True}


@api_router.post("/desktop/sessions/{session_id}/release")
def release_desktop_session(session_id: str, request: Request):
    """Owner releases takeover control of a desktop session."""
    user = user_from_request(request)
    if session_id != PRIMARY_SESSION_ID and desktop_broker.get_session(user["id"], session_id) is None:
        return JSONResponse({"detail": "desktop session not found"}, status_code=404)
    desktop_broker.user_release(user["id"], session_id)
    if session_id == PRIMARY_SESSION_ID:
        manager.set_takeover(user["id"], False)
    sess = desktop_broker.get_session(user["id"], session_id)
    return {"ok": True, "session": sess.to_public() if sess else None}


def _upstream_available(base: str) -> bool:
    """Server-side check that the noVNC upstream answers for ``vnc.html``.

    The browser must not discover a dead upstream by fetching the viewer
    itself: a 502 there is logged as a console error even though the pane
    handles it. This probe keeps that failure server-side and always
    answers 200 JSON, so the client can show the hint without a bad fetch.
    """
    try:
        with requests.get(f"{base}/vnc.html", stream=True, timeout=3) as resp:
            return resp.status_code < 400
    except requests.RequestException:
        return False


@api_router.get("/desktop/available")
def desktop_available(session_id: str = "primary", request: Request = None):
    """Whether the desktop viewer upstream answers for ``session_id``.

    Always 200 JSON (``{"available": bool}``): a sandbox that is reported
    running but has no mapped noVNC port, or an unreachable upstream, is
    ``available: false``, not an error response.
    """
    user = user_from_request(request)
    try:
        base = (_base(user["id"]) if session_id == PRIMARY_SESSION_ID
                else _session_http_base(user["id"], session_id))
    except (KeyError, LookupError):
        return {"available": False}
    return {"available": _upstream_available(base)}


@router.websocket("/sessions/{session_id}/websockify")
async def proxy_session_ws(ws: WebSocket, session_id: str):
    user = user_from_headers(ws.headers)
    if user is None:
        await ws.close(code=4401)
        return
    try:
        upstream_url = _session_ws_url(user["id"], session_id)
    except KeyError:
        await ws.close(code=4404)
        return
    except LookupError:
        await ws.close(code=4402)
        return
    await _proxy_ws_url(ws, upstream_url)


@router.api_route("/sessions/{session_id}/{path:path}", methods=["GET", "HEAD"])
def proxy_session_http(session_id: str, path: str, request: Request):
    user = user_from_request(request)
    try:
        base = _session_http_base(user["id"], session_id)
    except KeyError:
        return Response("desktop session not found", status_code=404)
    except LookupError:
        return Response("sandbox not running", status_code=502)
    return _proxy_upstream(base, path, request)


@router.websocket("/websockify")
async def proxy_ws(ws: WebSocket):
    user = user_from_headers(ws.headers)
    if user is None:
        await ws.close(code=4401)
        return
    try:
        upstream_url = _session_ws_url(user["id"], PRIMARY_SESSION_ID)
    except LookupError:
        await ws.close(code=4402)
        return
    await _proxy_ws_url(ws, upstream_url)


@router.api_route("/{path:path}", methods=["GET", "HEAD"])
def proxy_http(path: str, request: Request):
    user = user_from_request(request)
    try:
        base = _base(user["id"])
    except LookupError:
        return Response("sandbox not running", status_code=502)
    return _proxy_upstream(base, path, request)
