"""Remote execution nodes REST & WebSocket API (#80).

Mounted in ``server/app.py`` so ``server/routes.py`` stays under 1000 lines.
Provides:
* Authenticated platform list & instance-branded package downloads
  (``GET /api/nodes/platforms``, ``GET /api/nodes/package?platform=...``)
* Browser-based one-time enrollment exchange
  (``POST /api/nodes/enroll/start``, ``/approve``, ``/poll``)
* Owner-scoped node management
  (``GET /api/nodes``, ``PATCH /api/nodes/{id}``, ``POST .../disconnect``,
  ``POST .../revoke``, ``GET .../audit``)
* Outbound authenticated node WebSocket (``/ws/nodes``)
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response

from . import config, node_packages
from .auth import user_from_request
from .deps import node_broker, store
from .node_broker import NodeError
from .storage.base import StoreError, WriteFencedError

router = APIRouter()


def _canonical_origin(request: Request) -> str:
    env_url = os.environ.get("TROUBADOUR_PUBLIC_URL", "").strip().rstrip("/")
    if env_url.startswith("http://") or env_url.startswith("https://"):
        return env_url
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{scheme}://{host}".rstrip("/")


@router.get("/api/nodes/platforms")
def nodes_platforms(request: Request):
    user_from_request(request)
    return {
        "platforms": [
            {"id": pid, **meta} for pid, meta in node_packages.PLATFORMS.items()
        ]
    }


@router.get("/api/nodes/package")
def nodes_package(request: Request, platform: str = "linux-x86_64"):
    """Serve an instance-branded node package (NO user credentials embedded)."""
    user_from_request(request)
    origin = _canonical_origin(request)
    data_dir = Path(config.DB_PATH).resolve().parent
    bins_env = os.environ.get("TROUBADOUR_NODES_BIN_DIR", "").strip()
    bins_dir = Path(bins_env) if bins_env else None
    try:
        raw, fname, manifest = node_packages.build_package_zip(
            platform, origin, data_dir=data_dir, bins_dir=bins_dir
        )
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    return Response(
        content=raw,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
            "X-Troubadour-Node-Signature": manifest["signature"],
        },
    )


@router.post("/api/nodes/enroll/start")
def nodes_enroll_start(body: dict, request: Request):
    """Unauthenticated first step called by the node daemon to obtain a short-lived user code."""
    if not isinstance(body, dict):
        return JSONResponse({"detail": "body must be a JSON object"}, status_code=400)
    try:
        res = store.node_enroll_start(
            device_id=body.get("device_id") or "",
            name=body.get("name") or "My computer",
            os_name=body.get("os") or "unknown",
            arch=body.get("arch") or "unknown",
            version=body.get("version") or "",
            capabilities=body.get("capabilities") or {},
        )
    except StoreError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    origin = _canonical_origin(request)
    res["verification_url"] = f"{origin}/#enroll={res['user_code']}"
    return res


@router.post("/api/nodes/enroll/approve")
def nodes_enroll_approve(body: dict, request: Request):
    """Authenticated browser step: binds the single-use code to the signed-in user."""
    user = user_from_request(request)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "body must be a JSON object"}, status_code=400)
    try:
        res = store.node_enroll_approve(
            user["id"], body.get("user_code") or "", name=body.get("name")
        )
    except StoreError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    return res


@router.post("/api/nodes/enroll/poll")
def nodes_enroll_poll(body: dict):
    """Called by the node daemon to collect its unique revocable device credential once approved."""
    if not isinstance(body, dict):
        return JSONResponse({"detail": "body must be a JSON object"}, status_code=400)
    try:
        res = store.node_enroll_poll(
            body.get("enroll_id") or "", body.get("device_id") or ""
        )
    except StoreError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=404)
    if res["status"] == "consumed":
        return JSONResponse({"detail": "enrollment already consumed", **res}, status_code=410)
    if res["status"] == "expired":
        return JSONResponse({"detail": "enrollment expired", **res}, status_code=410)
    return res


@router.get("/api/nodes/screen-policy")
def screen_policy(request: Request):
    uid = user_from_request(request)["id"]
    return {"standing": store.screen_standing_enabled(uid)}


@router.put("/api/nodes/screen-policy")
def screen_policy_put(body: dict, request: Request):
    uid = user_from_request(request)["id"]
    if set(body) != {"standing"} or type(body["standing"]) is not bool:
        return JSONResponse({"detail": "standing must be true or false"}, status_code=400)
    store.screen_standing_put(uid, body["standing"])
    return {"standing": store.screen_standing_enabled(uid)}


@router.get("/api/nodes")
def nodes_list(request: Request):
    user = user_from_request(request)
    rows = store.nodes_list(user["id"])
    return {"nodes": [node_broker.node_status(r) for r in rows]}


@router.patch("/api/nodes/{node_id}/update-policy")
def update_policy(node_id: int, body: dict, request: Request):
    uid = user_from_request(request)["id"]
    enabled = body.get("automatic")
    if type(enabled) is not bool:
        return JSONResponse({"detail": "expected a boolean"}, status_code=400)
    try:
        node_broker.set_automatic(uid, node_id, enabled)
    except StoreError:
        return JSONResponse({"detail": "node not found"}, status_code=404)
    store.node_audit_add(uid, node_id, "node.policy", "admin", True, f"automatic={enabled}")
    return node_broker.node_status(store.node_get(uid, node_id))


@router.post("/api/nodes/{node_id}/release")
def install_node_release(node_id: int, body: dict, request: Request):
    uid = user_from_request(request)["id"]
    node = store.node_get(uid, node_id)
    if not node or node.get("revoked_at"):
        return JSONResponse({"detail": "node not found"}, status_code=404)
    try:
        target = body.get("target")
        if not isinstance(target, str):
            raise NodeError("Missing release digest")
        node_broker.request_release(uid, node_id, target)
    except NodeError:
        return JSONResponse({"detail": "Update unavailable. Check that the device is online, "
                                       "idle and still offering this release."}, status_code=409)
    store.node_audit_add(uid, node_id, "node.release", "admin", True, "requested")
    return node_broker.node_status(node)


@router.patch("/api/nodes/{node_id}")
def nodes_update(node_id: int, body: dict, request: Request):
    user = user_from_request(request)
    try:
        updated = store.node_update(user["id"], node_id, body)
    except StoreError as exc:
        code = 404 if "not found" in str(exc) else 400
        return JSONResponse({"detail": str(exc)}, status_code=code)
    if updated["paused"]:
        node_broker.handle_user_interrupt(node_id, "paused by owner")
    elif body.get("paused") is False:
        node_broker.clear_user_interrupt(node_id)
    node_broker.push_permissions(node_id, updated["permissions"], updated["paused"])
    store.node_audit_add(
        user["id"], node_id, "node.update", "admin", True,
        f"paused={updated['paused']} perms={json.dumps(updated['permissions'], sort_keys=True)}"[:400],
    )
    return node_broker.node_status(updated)


@router.post("/api/nodes/{node_id}/disconnect")
def nodes_disconnect(node_id: int, request: Request):
    user = user_from_request(request)
    row = store.node_get(user["id"], node_id)
    if row is None:
        return JSONResponse({"detail": "node not found"}, status_code=404)
    was_online = node_broker.disconnect(user["id"], node_id, 1000, "disconnected by owner")
    store.node_audit_add(user["id"], node_id, "node.disconnect", "admin", True, f"was_online={was_online}")
    return {"ok": True, "was_online": was_online, "node": node_broker.node_status(row)}


@router.post("/api/nodes/{node_id}/revoke")
def nodes_revoke(node_id: int, request: Request):
    user = user_from_request(request)
    try:
        revoked = store.node_revoke(user["id"], node_id)
    except StoreError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=404)
    node_broker.disconnect(user["id"], node_id, 4001, "device revoked")
    store.node_audit_add(user["id"], node_id, "node.revoke", "admin", True, "credential revoked")
    return {"ok": True, "node": node_broker.node_status(revoked)}


@router.get("/api/nodes/{node_id}/audit")
def nodes_audit(node_id: int, request: Request, limit: int = 50):
    user = user_from_request(request)
    if store.node_get(user["id"], node_id) is None:
        return JSONResponse({"detail": "node not found"}, status_code=404)
    return {"items": store.node_audit_list(user["id"], node_id, limit=limit)}


async def ws_node(ws: WebSocket):
    """Outbound authenticated WebSocket channel from a remote execution node (#80)."""
    auth_hdr = ws.headers.get("authorization") or ""
    raw_token = ""
    if auth_hdr.lower().startswith("bearer "):
        raw_token = auth_hdr[7:].strip()

    await ws.accept()
    if not raw_token:
        # Allow first-frame auth when a client cannot set custom WS headers
        try:
            hello = await ws.receive_json()
        except Exception:
            await ws.close(code=4001, reason="missing auth")
            return
        if isinstance(hello, dict) and hello.get("type") == "auth":
            raw_token = str(hello.get("device_token") or "").strip()
        else:
            await ws.close(code=4001, reason="expected auth frame")
            return

    node, reason = store.node_auth_by_token(raw_token)
    if node is None:
        code = 4003 if "expired" in reason else 4001
        await ws.send_json({"type": "auth_error", "detail": reason})
        await ws.close(code=code, reason=reason[:120])
        return

    node_id = node["id"]
    user_id = node["user_id"]
    if ws.headers.get("x-troubadour-update-probe") == "1":
        # Health probes confirm identity but must never become RPC targets.
        await ws.send_json({"type": "welcome", "node_id": node_id})
        await ws.close()
        return
    # #110 review, round 5 (Codex P2): the connection-time writes sit
    # inside the try, so a fenced node_touch (or audit) still runs the
    # finally's unregister -- registering first and touching outside
    # it left the dead socket listed as online until another
    # connection replaced it or the service restarted.
    node_broker.register(node_id, user_id, ws)
    try:
        store.node_touch(node_id)
        store.node_audit_add(user_id, node_id, "node.connect", "connection", True, "connected")
        await ws.send_json({
            "type": "welcome",
            "node_id": node_id,
            "name": node["name"],
            "permissions": node["permissions"],
            "paused": node["paused"],
        })
        while True:
            frame = await ws.receive_json()
            if isinstance(frame, dict) and frame.get("type") == "hello":
                store.node_touch(
                    node_id,
                    capabilities=frame.get("capabilities"),
                    version=frame.get("version"),
                    os_name=frame.get("os"),
                    arch=frame.get("arch"),
                )
                node_broker.confirm_release_hello(node_id, ws, frame, user_id)
                continue
            if isinstance(frame, dict) and frame.get("type") == "release_offer":
                node_broker.release_offer(node_id, ws, frame.get("offer"))
                continue
            if isinstance(frame, dict) and frame.get("type") == "release_ready":
                target = frame.get("target")
                if node_broker.release_ready(node_id, ws, target, frame.get("ready")):
                    await ws.send_json({"type": "release_commit", "target": target})
                    await ws.close()
                    return
                continue
            node_broker.on_frame(node_id, frame)
    except WebSocketDisconnect:
        pass
    except WriteFencedError as exc:
        # #97 (#110 review, round 8): a fenced node_touch/audit must
        # not drop the socket silently -- a node client reconnecting
        # during an update would retry-loop for the fence's whole
        # TTL. Mirror the chat path's transient write_fenced frame,
        # then close with 1013 (try again later) naming the pause and
        # the retry window, so the client backs off instead.
        try:
            await ws.send_json({
                "type": "write_fenced",
                "detail": ("Writes are paused while the server updates; "
                           f"retry in about {exc.retry_after_s}s."),
                "retry_after_s": exc.retry_after_s,
            })
        except Exception:
            pass
        try:
            await ws.close(
                code=1013,
                reason="writes paused for update; retry in "
                       f"{exc.retry_after_s}s")
        except Exception:
            pass
    except Exception:
        pass
    finally:
        node_broker.unregister(node_id, ws=ws)
