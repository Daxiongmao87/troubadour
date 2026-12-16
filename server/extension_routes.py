"""Core-owned account recovery. No extension can register or dispatch these routes."""
from fastapi import APIRouter, HTTPException, Request

from .auth import user_from_request
from .deps import store
from .extension_runtime import Runtime, Suspended


def _no_worker():
    raise Suspended("No worker configured")


# No tool grants until an explicit approval broker is connected.
runtime = Runtime(store, _no_worker, lambda lease, capability: False)
router = APIRouter(prefix="/api/extensions")


@router.get("/safe")
def status(request: Request):
    return runtime.status(user_from_request(request)["id"])


@router.post("/safe")
def change(request: Request, body: dict):
    uid = user_from_request(request)["id"]
    if body == {"safe": True} and body["safe"] is True:
        enabled = True
    elif (set(body) == {"safe", "generation"} and body["safe"] is False
          and type(body["generation"]) is int):
        enabled = False
    else:
        raise HTTPException(400, "Specify pause or the current generation to resume.")
    try:
        return runtime.set_safe(uid, enabled, expected=body.get("generation"))
    except Suspended as exc:
        raise HTTPException(409, str(exc)) from exc
