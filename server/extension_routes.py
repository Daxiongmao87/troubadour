"""Core-owned account recovery. No extension can register or dispatch these routes."""
from fastapi import APIRouter, HTTPException, Request

from .auth import user_from_request
from .deps import extension_broker as runtime
from .extension_runtime import Denied, Suspended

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


@router.get("/packages")
def packages(request: Request):
    return runtime.inventory(user_from_request(request)["id"])


@router.post("/grant")
def grant(request: Request, body: dict):
    uid = user_from_request(request)["id"]
    if (set(body) != {"digest", "enabled", "generation"} or not isinstance(body["digest"], str)
            or type(body["enabled"]) is not bool or type(body["generation"]) is not int):
        raise HTTPException(400, "Specify the package digest, enabled flag and generation.")
    try:
        return runtime.grant(uid, body["digest"], body["enabled"], body["generation"])
    except Suspended as exc:
        raise HTTPException(409, str(exc)) from exc
    except Denied as exc:
        raise HTTPException(400, str(exc)) from exc
