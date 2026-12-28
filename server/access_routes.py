"""Server access policy, invite links, and opt-in shared owner endpoint routes.

Owner-only controls govern who can register (``open``, ``invite-owner``,
``invite-user``, ``closed``) and whether invited members may use the owner's
configured LLM endpoint as an opaque read-only default (never exposing the
owner's URL, API key, or model name).
"""
from __future__ import annotations

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import JSONResponse

from . import uploads
from .auth import user_from_request
from .db import StoreError
from .deps import store

router = APIRouter(prefix="/api")


def _err(status: int, detail: str):
    return JSONResponse({"detail": detail}, status_code=status)


def _is_owner(user: dict) -> bool:
    return (user or {}).get("role") == "owner"


def _can_create_invite(user: dict, mode: str) -> bool:
    if mode == "closed":
        return False
    if mode == "invite-owner":
        return _is_owner(user)
    if mode in ("invite-user", "open"):
        return True
    return False


@router.get("/auth/registration")
def auth_registration(invite: str = ""):
    """Public sign-up policy check for the sign-in/create-account screen."""
    mode = store.registration_mode()
    out = {"mode": mode}
    if store.server_config_get("owner_setup") and not store.owner_user():
        out["setup"] = True
    if invite:
        info = store.invite_inspect(
            invite, require_owner_creator=(mode == "invite-owner")
        )
        out["invite_valid"] = bool(info["valid"])
        out["invite_label"] = info["label"]
        if not info["valid"]:
            out["invite_reason"] = info["reason"]
    return out


@router.get("/access/config")
def access_config_get(request: Request):
    user = user_from_request(request)
    mode = store.registration_mode()
    owner = _is_owner(user)
    out = {
        "registration_mode": mode,
        "is_owner": owner,
        "can_invite": _can_create_invite(user, mode),
        "share_owner_endpoint": store.share_owner_endpoint(),
    }
    if owner:
        s = store.settings_get(user["id"])
        out["owner_endpoint_configured"] = bool(s.get("base_url") and s.get("model"))
    return out


@router.put("/access/config")
def access_config_put(body: dict, request: Request):
    user = user_from_request(request)
    if not _is_owner(user):
        return _err(403, "only the server owner can change access settings")
    body = body or {}
    try:
        if "registration_mode" in body:
            store.set_registration_mode(body["registration_mode"])
        if "share_owner_endpoint" in body:
            store.set_share_owner_endpoint(body["share_owner_endpoint"])
    except StoreError as exc:
        return _err(400, str(exc))
    return access_config_get(request)


@router.get("/invites")
def invites_list(request: Request):
    user = user_from_request(request)
    mode = store.registration_mode()
    owner = _is_owner(user)
    if not owner and not _can_create_invite(user, mode):
        return {"items": [], "can_invite": False}
    rows = store.invite_list(created_by=None if owner else user["id"])
    return {"items": rows, "can_invite": _can_create_invite(user, mode)}


@router.post("/invites", status_code=201)
def invites_create(body: dict, request: Request):
    user = user_from_request(request)
    mode = store.registration_mode()
    if not _can_create_invite(user, mode):
        if mode == "closed":
            return _err(403, "registration is closed on this server")
        return _err(403, "only the server owner can create invite links")
    body = body or {}
    try:
        token, row = store.invite_create(
            user["id"],
            label=body.get("label", ""),
            max_uses=body.get("max_uses", 1),
            expires_in_days=body.get("expires_in_days", 7),
        )
    except StoreError as exc:
        return _err(400, str(exc))
    return {"invite": row, "token": token, "path": f"/#invite={token}"}


@router.delete("/invites/{invite_id}")
def invites_revoke(invite_id: int, request: Request):
    user = user_from_request(request)
    if not store.invite_revoke(invite_id, actor_id=user["id"], is_owner=_is_owner(user)):
        return _err(404, "invite not found")
    return {"ok": True}


@router.post("/agent/avatar")
def agent_avatar_upload(request: Request, file: UploadFile = File(...)):
    """Upload an image file and set it as the signed-in account's agent avatar."""
    user = user_from_request(request)
    try:
        saved = uploads.save_upload(user["id"], file.filename or "avatar",
                                    file.file)
    except uploads.UploadError as exc:
        return _err(400, str(exc))
    if not str(saved.get("mime") or "").startswith("image/"):
        try:
            (store.attachment_abs_path({"path": saved["path"]})).unlink(missing_ok=True)
        except OSError:
            pass
        return _err(400, "avatar must be an image file (png, jpg, gif, webp, or svg)")
    chat_id = store.assistant_chat(user["id"])
    row = store.attachment_add(
        user["id"], chat_id, saved["name"], saved["mime"],
        saved["size"], saved["path"], direction="user",
    )
    store.set_agent_avatar(user["id"], row["id"])
    return {"ok": True, "agent_avatar": row["id"], "url": f"/api/attachments/{row['id']}/raw?inline=1"}


@router.get("/card-templates")
def card_templates_list(request: Request):
    """List saved reusable card templates for the signed-in account."""
    user = user_from_request(request)
    return {"items": store.card_template_list(user["id"])}


@router.put("/card-templates/{name}")
def card_templates_put(name: str, body: dict, request: Request):
    """Create or update a saved card template owned by the signed-in account."""
    user = user_from_request(request)
    body = body or {}
    spec = body.get("spec")
    if not isinstance(spec, dict):
        return _err(400, "spec must be a JSON object")
    try:
        row = store.card_template_save(
            user["id"], name, spec, description=str(body.get("description") or "")
        )
    except StoreError as exc:
        return _err(400, str(exc))
    return {"template": row}


@router.delete("/card-templates/{name}")
def card_templates_delete(name: str, request: Request):
    """Delete one saved card template owned by the signed-in account."""
    user = user_from_request(request)
    if not store.card_template_delete(user["id"], name):
        return _err(404, "card template not found")
    return {"ok": True}
