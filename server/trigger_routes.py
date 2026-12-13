"""Account-scoped event status and controls. Never expose payloads or credentials."""
from fastapi import APIRouter, HTTPException, Request

from .auth import user_from_request
from .db import StoreError
from .deps import engine, store

router = APIRouter(prefix="/api/triggers")


@router.get("")
async def tasks(request: Request):
    import asyncio
    uid = (await asyncio.to_thread(user_from_request, request))["id"]
    result = await asyncio.to_thread(store.trigger_status, uid)
    runtime = getattr(engine, "triggers", None)
    server = runtime.servers.get(uid) if runtime else None
    result["listener"] = ("disabled" if not runtime else "ready" if server and server.is_serving()
                          else "unavailable")
    return result


@router.put("/{tid}")
def toggle(tid: int, body: dict, request: Request):
    uid = user_from_request(request)["id"]
    if set(body) != {"active"} or type(body["active"]) is not bool:
        raise HTTPException(400, "Supply the active state only.")
    try:
        store.trigger_update(uid, tid, active=body["active"])
    except StoreError:
        raise HTTPException(404, "Trigger not found.") from None
    runtime = getattr(engine, "triggers", None)
    if body["active"] and runtime:
        runtime.wake(uid)
    return {"ok": True}


@router.delete("/{tid}")
def delete(tid: int, request: Request):
    uid = user_from_request(request)["id"]
    try:
        store.trigger_delete(uid, tid)
    except StoreError:
        raise HTTPException(404, "Trigger not found.") from None
    return {"ok": True}
