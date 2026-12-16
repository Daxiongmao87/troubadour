"""Serve operator-published releases only to the enrolled platform."""
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from . import config
from .deps import node_broker, store
from .node_packages import PLATFORMS

router = APIRouter()


@router.get("/api/nodes/release/{part}")
def release(part: str, request: Request):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    node, _ = store.node_auth_by_token(token if scheme.lower() == "bearer" else "")
    if not node:
        raise HTTPException(401, "Device credential required")
    if part == "node.zip" and node_broker.is_online(node["id"]):
        raise HTTPException(409, "Stop this node before updating")
    platform = node["os"] + "-" + node["arch"]
    if platform not in PLATFORMS or part not in {"release.json", "release.sig", "node.zip"}:
        raise HTTPException(404, "No release")
    path = Path(config.DB_PATH).resolve().parent / "node-releases" / platform / part
    if not path.is_file():
        raise HTTPException(404, "No release")
    return FileResponse(path, media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store"})
