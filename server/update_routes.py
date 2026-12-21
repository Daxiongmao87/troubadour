"""HTTP routes for server update indicators and owner-only System updates (#43)."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import updater
from .auth import user_from_request

router = APIRouter(prefix="/api")

_MAX_VERSION_LEN = 64


def _is_owner(user: dict) -> bool:
    return (user or {}).get("role") == "owner"


@router.get("/updates/indicators")
def update_indicators(request: Request):
    """Lightweight conditional navbar indicator status.

    Non-owners NEVER receive a server update indicator or release details.
    """
    user = user_from_request(request)
    owner = _is_owner(user)
    if not owner:
        return {
            "is_owner": False,
            "server_update_available": False,
            "server_update_supported": False,
            "installed_version": updater.installed_version(),
            "available_version": None,
        }
    info = updater.check_latest_release(force=False)
    rel = info.get("release") or {}
    compat = updater.detect_install_method()
    return {
        "is_owner": True,
        "server_update_available": bool(info.get("update_available")),
        "server_update_supported": bool(compat.get("supported")),
        "installed_version": info.get("installed_version"),
        "available_version": rel.get("version") if info.get("update_available") else None,
        "job_status": updater.read_state().get("status", "idle"),
    }


@router.get("/system/updates")
def system_updates_get(request: Request):
    """Owner-only server update metadata, release notes, compatibility, and progress."""
    user = user_from_request(request)
    if not _is_owner(user):
        return JSONResponse({"detail": "owner access required"}, status_code=403)
    return updater.system_status(force_check=False)


@router.post("/system/updates/check")
def system_updates_check(request: Request):
    """Owner-only forced check against canonical GitHub Releases."""
    user = user_from_request(request)
    if not _is_owner(user):
        return JSONResponse({"detail": "owner access required"}, status_code=403)
    return updater.system_status(force_check=True)


@router.post("/system/updates/apply")
def system_updates_apply(body: dict, request: Request):
    """Owner-only initiation of the out-of-process durable server update."""
    user = user_from_request(request)
    if not _is_owner(user):
        return JSONResponse({"detail": "owner access required"}, status_code=403)
    raw = (body or {}).get("version")
    # A stable X.Y.Z tag is a handful of characters; refuse anything longer at
    # the boundary instead of stripping and parsing an arbitrarily large body
    # field (#52 review).
    if raw is not None and (not isinstance(raw, str) or len(raw) > _MAX_VERSION_LEN):
        return JSONResponse(
            {"detail": updater.public_error_message("version_mismatch")},
            status_code=400,
        )
    target = (raw or "").strip() or None
    try:
        job = updater.start_update(target_version=target)
    except updater.UpdateConflictError:
        return JSONResponse(
            {"detail": updater.public_error_message("conflict")},
            status_code=409,
        )
    except updater.UpdateError as exc:
        return JSONResponse(
            {"detail": updater.public_error_message(getattr(exc, "code", None))},
            status_code=400,
        )
    return JSONResponse({"ok": True, "job": job}, status_code=202)
