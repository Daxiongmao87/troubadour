"""Opt-in signed delivery for an event task without a sandbox listener."""
import asyncio
import hashlib
import hmac

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .auth import user_from_request
from .db import StoreError
from .deps import engine, store

router = APIRouter(prefix="/api/event-hooks")


def _runtime():
    runtime = getattr(engine, "triggers", None)
    if runtime is None:
        raise HTTPException(503, "Event delivery disabled")
    return runtime


@router.post("")
def create(body: dict, request: Request):
    user = user_from_request(request)
    _runtime()
    try:
        tid, key = store.webhook_create(user["id"], body.get("prompt"))
    except StoreError as exc:
        raise HTTPException(400, str(exc)) from None
    return JSONResponse({"id": tid, "key": key, "path": f"/api/event-hooks/{tid}/deliver"},
                        status_code=201, headers={"Cache-Control": "no-store"})


@router.delete("/{tid}")
def revoke(tid: int, request: Request):
    uid = user_from_request(request)["id"]
    try:
        store.webhook_revoke(uid, tid)
    except StoreError:
        raise HTTPException(404, "Webhook not found") from None
    return {"ok": True}


@router.post("/{tid}/deliver", status_code=202)
async def deliver(tid: int, request: Request):
    runtime = _runtime()
    policy = runtime.policy
    denied = HTTPException(401, "Invalid webhook signature")
    ids = request.headers.getlist("x-troubadour-event")
    signatures = request.headers.getlist("x-troubadour-signature")
    if (len(ids) != 1 or len(signatures) != 1 or not ids[0].isascii()
            or not ids[0].isprintable() or not ids[0].strip() or len(ids[0]) > policy.payload_bytes
            or not signatures[0].isascii() or not 0 < tid <= 2**63 - 1):
        raise denied
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > policy.payload_bytes:
            raise HTTPException(413, "Event too large")
        body.extend(chunk)
    source = await asyncio.to_thread(store.webhook_source, tid)
    if source is None:
        raise denied
    uid, key = source
    signed = f"{tid}\n{ids[0]}\n".encode() + body
    expected = "sha256=" + hmac.new(key.encode(), signed, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signatures[0], expected):
        raise denied
    try:
        receipt = await asyncio.to_thread(store.event_receive_webhook, uid, tid,
                                          ids[0], bytes(body), policy)
    except StoreError as exc:
        if str(exc).startswith("event intake busy"):
            raise HTTPException(429, "Retry with the same event ID") from None
        raise HTTPException(400, "Event refused") from None
    runtime.schedule(uid)
    return {"run_id": receipt}
