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
from .replies import is_reply_notice, is_seen, notice_target
from .deps import store
from .storage.base import StoreError
from .storage.settings import NOTIFICATION_CATEGORIES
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
                   version_code=rec.get("version_code"),
                   app_build=rec.get("web_build"),
                   min_sdk=rec.get("min_sdk"), abis=rec.get("abis"),
                   variant=rec.get("variant"),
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


_PROJECT_TITLE_PREFIXES = (
    "Ready for your review:",
    "Project accepted:",
    "Project complete:",
    "Project completed:",
    "Project failed:",
    "Project stopped:",
    "Project needs you:",
    "Project stalled:",
    "Project overran",
    "Project update:",
)


def _match_project_id(projects: list[dict], title: str, chat_id: int | None) -> int | None:
    suffix = title.split(":", 1)[1].strip() if ":" in title else ""
    if suffix:
        for p in projects:
            if (p.get("title") or "").strip() == suffix:
                return int(p["id"])
    if chat_id is not None:
        for p in projects:
            if p.get("manager_chat_id") == chat_id or p.get("chat_id") == chat_id:
                return int(p["id"])
    return None


def _notification_route(row: dict, projects: list[dict]) -> tuple[str, str, int | None]:
    """Return ``(view, target, project_id)`` where tapping a notification lands.

    gh #70: a reply notice carries the event that closed its turn in
    ``ref_id``, and the target ends with it, which makes the target unique per
    turn. Android collapses a poll batch on ``(category, title, target)``
    (``Notify.java``), so without that element a second reply in the same chat
    is silently dropped -- the issue's "distinct turns with identical titles
    must not disappear", decided by a string built here. ``parseDeepLink``
    (``web/android.js``) reads ``chat`` and both IDs, so the
    link still opens exactly the right chat.
    """
    title = str(row.get("title") or "")
    kind = row.get("kind") or ""
    chat_id = row.get("chat_id")
    if is_reply_notice(row):
        return ("chat",
                notice_target(int(chat_id or 0), int(row["ref_id"])),
                None)
    if kind == "post" or row.get("feed_summary"):
        return "feed", "feed", None
    if kind == "needs_you" and row.get("ref_id"):
        return "approvals", "approvals", None
    if any(title.startswith(p) for p in _PROJECT_TITLE_PREFIXES):
        pid = _match_project_id(projects, title, chat_id)
        return "projects", (f"projects/{pid}" if pid else "projects"), pid
    return "chat", (f"chat/{chat_id}" if chat_id else "chat"), None


NOTIFICATION_CHANNELS = {
    "chat_reply": {
        "channel_id": "tb_chat_reply",
        "label": "Direct chat responses",
        "description": "Replies or completed work from your direct conversations while away.",
        "importance": "default",
    },
    "project_updates": {
        "channel_id": "tb_project_updates",
        "label": "Important project updates",
        "description": "Project blockers, stalls, or questions needing your input.",
        "importance": "default",
    },
    "project_complete": {
        "channel_id": "tb_project_complete",
        "label": "Project review & completion",
        "description": "Projects ready for your review, accepted, or stopped.",
        "importance": "default",
    },
    "approvals": {
        "channel_id": "tb_approvals",
        "label": "Approvals & action required",
        "description": "Tool permissions and actions waiting on your decision.",
        "importance": "high",
    },
    "failures": {
        "channel_id": "tb_failures",
        "label": "Actionable failures & blockers",
        "description": "Failed projects, broken scheduled tasks, or actionable errors.",
        "importance": "high",
    },
    "scheduled_updates": {
        "channel_id": "tb_scheduled_updates",
        "label": "Surfaced scheduled updates",
        "description": "Scheduled task and heartbeat updates explicitly flagged for your attention.",
        "importance": "default",
    },
    "feed_items": {
        "channel_id": "tb_feed_items",
        "label": "New Feed items",
        "description": "Researched Feed posts and synthesized Feed summaries.",
        "importance": "default",
    },
}


def classify_notification(row: dict) -> str:
    """Map one user-facing notification row to its canonical category (#40)."""
    title = str(row.get("title") or "")
    kind = str(row.get("kind") or "")
    low = title.lower()
    if kind == "post" or row.get("feed_summary"):
        return "feed_items"
    if kind == "needs_you" and (row.get("ref_id") or low.startswith("approval needed")):
        return "approvals"
    if (low.startswith("project failed") or low.startswith("scheduled task failed")
            or low.startswith("scheduled task turned off") or low.endswith(" failed")):
        return "failures"
    if any(title.startswith(p) for p in ("Ready for your review:", "Project accepted:",
                                         "Project complete:", "Project completed:",
                                         "Project stopped:")):
        return "project_complete"
    if any(title.startswith(p) for p in ("Project needs you:", "Project stalled:",
                                         "Project overran", "Project update:")):
        return "project_updates"
    if title.startswith("Heartbeat") or title.startswith("Cron summary") or kind in ("found", "digest"):
        return "scheduled_updates"
    return "chat_reply"


@router.get("/api/notifications/preferences")
def notification_preferences_get(request: Request):
    """Owner-scoped granular notification preferences and channel catalog (#40)."""
    user = user_from_request(request)
    prefs = store.notification_prefs_get(user["id"])
    return {
        **prefs,
        "channels": [
            {"key": k, **NOTIFICATION_CHANNELS[k]} for k in NOTIFICATION_CATEGORIES
        ],
    }


@router.put("/api/notifications/preferences")
def notification_preferences_put(body: dict, request: Request):
    """Update owner-scoped master and per-category notification preferences (#40)."""
    user = user_from_request(request)
    try:
        updated = store.notification_prefs_put(user["id"], body)
    except StoreError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    return {"ok": True, **updated}


@router.get("/api/notifications")
def notifications(request: Request, since: float = 0, limit: int = 20, after_id: int = 0):
    """Feed rows that became visible after ``since`` (the app's cursor).

    Applies the owner's master and per-category notification preferences
    BEFORE dispatch (#40), deduplicates within a batch, and tags every item
    with its canonical ``category`` and Android ``channel_id``.
    """
    user = user_from_request(request)
    now = time.time()
    if since <= 0:
        return {"now": now, "items": []}
    prefs = store.notification_prefs_get(user["id"])
    if not prefs["enabled"]:
        return {"now": now, "items": [], "muted": True}
    size = max(1, min(int(limit), config.FEED_MAX_PAGE))
    rows = store.feed_since(user["id"], since, now=now, limit=size + 1, after_id=after_id)
    # Page by input rows, including muted and already-read items. Several
    # notices may share one delivery time at the end of quiet hours.
    more = len(rows) > size
    rows = rows[:size]
    next_since, next_id = now, 0
    if more:
        last = rows[-1]
        next_since = last["deliver_at"] if last["deliver_at"] is not None else last["created_at"]
        next_id = last["id"]
    projects: list[dict] = []
    if any(any(str(r.get("title") or "").startswith(p)
               for p in _PROJECT_TITLE_PREFIXES) for r in rows):
        projects = (store.project_list(user["id"], archived=False)
                    + store.project_list(user["id"], archived=True))
    # gh #70: a reply that has been read since it was written must not alert,
    # whichever device read it. The write end applies the same test
    # (server/replies.py:is_seen via server/reply_surface.py); this is the
    # other end of the race -- the reply landed while the phone was asleep and
    # the person read it in the browser before the next poll. One batched
    # query for every chat the batch touches, and only when the batch actually
    # holds a reply notice, so a Feed-only poll pays nothing extra.
    # gh #70, the other end of the race. The write end refused to notify a
    # reply that was already read; this refuses to alert for a reply that was
    # read AFTER it was written -- the phone asleep while the person answered
    # in the browser. The notice row stores the global event id, and the read
    # cursor is per-chat seq, so the bridge is one batched query
    # (Store.event_seqs_by_id). An id that no longer resolves is treated as
    # unread: losing an alert is worse than repeating one on a deleted chat.
    reply_ids = {int(r["ref_id"]) for r in rows if is_reply_notice(r)}
    seq_by_id = store.event_seqs_by_id(user["id"], reply_ids) if reply_ids else {}
    read_seqs = store.chat_read_seqs(user["id"],
                                     [c for c, _ in seq_by_id.values()]) \
        if seq_by_id else {}
    items = []
    seen_keys: set[tuple[str, str, str]] = set()
    for r in rows:
        cat = classify_notification(r)
        # Intentional suppression (muted category or already-read reply) runs
        # before deduplication so a suppressed row never blocks an eligible
        # row, and advancing the page cursor past it is deliberate.
        if not prefs["categories"].get(cat, True):
            continue
        if is_reply_notice(r):
            where = seq_by_id.get(int(r["ref_id"]))
            if where is not None and is_seen(
                    reply_seq=where[1],
                    chat_last_read_seq=read_seqs.get(where[0], 0)):
                continue
        view, target, project_id = _notification_route(r, projects)
        # Per-page dedup collapses repeated non-unique operational/feed rows
        # without hiding distinct reply turns (whose target already includes
        # ref_id), distinct non-reply chat notices, or distinct ref_id rows.
        if is_reply_notice(r):
            dedup_key = (cat, str(r.get("title") or ""), target)
        elif r.get("ref_id") is not None:
            dedup_key = (cat, str(r.get("title") or ""), f"{target}#ref:{r['ref_id']}")
        elif cat == "chat_reply":
            dedup_key = (cat, str(r.get("title") or ""), f"{target}#row:{r['id']}")
        else:
            dedup_key = (cat, str(r.get("title") or ""), target)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        ch = NOTIFICATION_CHANNELS[cat]
        item = {
            "id": r["id"],
            "kind": r["kind"],
            "category": cat,
            "channel_id": ch["channel_id"],
            "title": r["title"] or "Troubadour",
            "body": ("Open Troubadour to read your reply." if is_reply_notice(r)
                     else (r["body"] or "")[:NOTIFY_BODY_MAX]),
            "important": bool(r["important"]),
            "chat_id": r["chat_id"],
            # gh #70: the row's own identity, so a client can dedupe retries
            # itself and, for a reply notice, name the exact event (``ref_id``
            # is the closing event's seq -- ``server/replies.py:notice_ref``).
            # For other kinds it is an approval id (gh #61) and must not be
            # read as an event seq: ``server/replies.py:is_reply_notice`` is
            # what says which namespace applies.
            "ref_id": r.get("ref_id"),
            "view": view,
            "target": target,
        }
        if project_id is not None:
            item["project_id"] = project_id
        items.append(item)
    return {"now": now, "items": items, "more": more,
            "next_since": next_since, "after_id": next_id}
