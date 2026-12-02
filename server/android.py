"""The instance's own Android app: notifications, the APK, its version.

The Android app is a thin shell around this server's own ``web/`` files,
bundled into the APK (android/README.md). Three things live here:

* ``GET /api/notifications`` -- what the app's background check reads:
  Feed rows that became visible since the last look, keyed on *delivery*
  time so a row held for quiet hours still notifies when it is released.
* ``GET /api/android`` -- whether this instance offers an APK, and which
  web UI it was built from (``web_build``). The app compares the build it
  carries with the one the server is serving; when they differ it loads
  the server's copy and offers the update.
* ``GET /android/troubadour.apk`` -- the APK itself, built and signed on
  this machine by ``scripts/build_android.sh``. Nothing here reaches GitHub:
  an instance distributes its own app.

The web build id comes from :mod:`server.webbuild`, which the build script
also runs, so the id stamped into the APK is the one this module reports.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from . import config
from .auth import user_from_request
from .deps import store
from .webbuild import web_build
APK_NAME = "troubadour.apk"
APK_TYPE = "application/vnd.android.package-archive"
#: Characters of a Feed body a notification carries; the app opens the
#: Feed for the rest.
NOTIFY_BODY_MAX = 280

router = APIRouter()


def _apk_dir() -> Path:
    return Path(config.ANDROID_DIR)


def build_record() -> dict | None:
    """The record the build script wrote next to the APK, if both exist."""
    d = _apk_dir()
    rec, apk = d / "build.json", d / APK_NAME
    if not (rec.is_file() and apk.is_file()):
        return None
    try:
        return json.loads(rec.read_text())
    except (OSError, ValueError):
        return None


@router.get("/api/android")
def android_info():
    """Whether this instance offers its app, and what the app should be.

    Public on purpose: the sign-in page on a phone may offer the app, and
    the APK reveals nothing the web UI does not already serve.
    """
    rec = build_record()
    out = {"available": rec is not None, "web_build": web_build()}
    if rec:
        out.update(version=rec.get("version"),
                   app_build=rec.get("web_build"),
                   signer=rec.get("signer"),
                   size=rec.get("size"), sha256=rec.get("sha256"),
                   built_at=rec.get("built_at"),
                   url=f"/android/{APK_NAME}")
    return out


@router.get(f"/android/{APK_NAME}")
def android_apk():
    """The signed APK this instance built for itself."""
    if build_record() is None:
        return JSONResponse({"detail": "this server has not built its "
                                       "Android app"}, status_code=404)
    return FileResponse(_apk_dir() / APK_NAME, media_type=APK_TYPE,
                        filename=APK_NAME,
                        headers={"Cache-Control": "no-cache"})


@router.get("/api/notifications")
def notifications(request: Request, since: float = 0, limit: int = 20):
    """Feed rows that became visible after ``since`` (the app's cursor).

    The response's ``now`` is the next cursor. ``since`` of 0 is a first
    look: it returns no rows, only the cursor, so a freshly installed app
    does not announce the whole Feed history at once.
    """
    user = user_from_request(request)
    now = time.time()
    if since <= 0:
        return {"now": now, "items": []}
    rows = store.feed_since(user["id"], since, now=now,
                            limit=max(1, min(int(limit), 50)))
    items = [{"id": r["id"], "kind": r["kind"],
              "title": r["title"] or "Troubadour",
              "body": (r["body"] or "")[:NOTIFY_BODY_MAX],
              "important": bool(r["important"]),
              "chat_id": r["chat_id"],
              # where tapping it goes: a post is in the Feed, an approval in
              # Approvals, every other notification in the chat it concerns
              "view": ("feed" if r["kind"] == "post" or r["feed_summary"]
                       else "approvals" if r["kind"] == "needs_you" and r["ref_id"]
                       else "chat")} for r in rows]
    return {"now": now, "items": items}
