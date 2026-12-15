"""Sandbox lifecycle and desktop-viewer password routes.

Kept out of ``server/routes.py`` so both modules stay below the 1000-line
ceiling while preserving the exact ``/api/sandbox*`` and
``/api/desktop/password`` contracts.
"""
import logging
import threading

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import config
from .auth import user_from_request
from .deps import manager, store

router = APIRouter(prefix="/api")
log = logging.getLogger("troubadour.routes")


def _err(status: int, detail: str):
    return JSONResponse({"detail": detail}, status_code=status)


@router.get("/sandbox")
def sandbox_status(request: Request):
    user = user_from_request(request)
    return {"status": manager.status(user["id"]),
            "takeover": manager.get_takeover(user["id"]),
            "last_active": manager.last_active(user["id"]),
            "paused": store.paused(user["id"]),
            "mode": config.SANDBOX_MODE,
            "limits": manager.limits_dict()}


@router.post("/sandbox/start")
async def sandbox_start(request: Request):
    user = user_from_request(request)
    if store.paused(user["id"]):
        return _err(409, "agent paused")
    info = await run_in_threadpool(manager.ensure, user["id"])
    return {"status": info.status, "vnc_url": info.vnc_url}


# --- VM admin (gh #39) --------------------------------------------------------
# Responses carry status words only - never host paths or docker output.


def _confirmed(body: dict) -> bool:
    """Destructive routes need the literal JSON ``{"confirm": true}``."""
    return isinstance(body, dict) and body.get("confirm") is True


def _admin_fail(exc: Exception):
    log.warning("sandbox admin action failed: %r", exc)
    return _err(500, "sandbox action failed")


@router.post("/sandbox/restart")
async def sandbox_restart(request: Request):
    """Stop then ensure the user's sandbox (refused while paused)."""
    user = user_from_request(request)
    uid = user["id"]
    if store.paused(uid):
        return _err(409, "agent paused")
    try:
        await run_in_threadpool(manager.stop, uid)
        info = await run_in_threadpool(manager.ensure, uid)
    except Exception as exc:  # noqa: BLE001 - status only, no paths
        return _admin_fail(exc)
    return {"ok": True, "status": info.status}


@router.post("/sandbox/reset")
async def sandbox_reset(request: Request):
    """DESTROY the sandbox volume, then rebuild it fresh (unless paused)."""
    user = user_from_request(request)
    uid = user["id"]
    body = await _json_body(request)
    if not _confirmed(body):
        return _err(400, 'reset erases the sandbox; send {"confirm": true}')
    try:
        await run_in_threadpool(manager.destroy, uid, False)
        if store.paused(uid):
            return {"ok": True, "status": "stopped"}
        info = await run_in_threadpool(manager.ensure, uid)
    except Exception as exc:  # noqa: BLE001 - status only, no paths
        return _admin_fail(exc)
    return {"ok": True, "status": info.status}


@router.post("/sandbox/delete")
async def sandbox_delete(request: Request):
    """Stop, remove the container and DESTROY all sandbox files."""
    user = user_from_request(request)
    body = await _json_body(request)
    if not _confirmed(body):
        return _err(400, 'delete erases the sandbox; send {"confirm": true}')
    try:
        await run_in_threadpool(manager.destroy, user["id"], True)
    except Exception as exc:  # noqa: BLE001 - status only, no paths
        return _admin_fail(exc)
    return {"ok": True, "status": "deleted"}


async def _json_body(request: Request):
    """Parse a JSON body leniently: absent/invalid -> {} (then 400)."""
    try:
        return await request.json()
    except Exception:  # noqa: BLE001 - malformed body is just unconfirmed
        return {}


@router.post("/sandbox/stop")
def sandbox_stop(request: Request):
    user = user_from_request(request)
    # gh #20: docker stop takes seconds; keep it off the request path
    threading.Thread(target=manager.stop, args=(user["id"],),
                     daemon=True).start()
    return {"ok": True}


@router.post("/sandbox/takeover")
def sandbox_takeover(body: dict, request: Request):
    user = user_from_request(request)
    manager.set_takeover(user["id"], bool(body.get("on")))
    return {"takeover": manager.get_takeover(user["id"])}


@router.get("/desktop/password")
def desktop_password(request: Request):
    """Per-sandbox x11vnc password for the desktop viewer iframe (gh #1).

    The published loopback port now rejects unauthenticated RFB; only
    this authenticated, owner-scoped route hands the value to the pane.
    """
    user = user_from_request(request)
    return {"password": manager.vnc_password(user["id"])}
