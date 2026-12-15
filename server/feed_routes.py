"""Feed: the page, its prompt, topics, and per-card actions.

Split from routes.py (the file-size rule); same prefix, same auth.
"""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import config, feed_posts, research
from .auth import user_from_request
from .db import StoreError
from .deps import store

router = APIRouter(prefix="/api")


def _err(status: int, detail: str):
    return JSONResponse({"detail": detail}, status_code=status)


@router.get("/feed")
def feed_list_route(request: Request, after: int = 0,
                    before: int = 0, limit: int = 0, unread: bool = False, focus: int = 0):
    """The newest page of the feed, newest-first, plus its unread count.

    gh #61: one read of the page and one COUNT off the index, where the
    route previously fetched the whole table twice per poll to count
    unseen rows in Python. ``before`` pages older than the oldest row the
    client already holds; ``limit`` 0 means the configured page size.
    """
    user = user_from_request(request)
    size = min(limit if limit > 0 else config.FEED_PAGE,
               config.FEED_MAX_PAGE)
    # One row more than the page: the extra is what proves there is an
    # older page, without a second query to ask the question.
    rows = store.feed_list(user["id"], after_id=after, limit=size + 1,
                           before_id=before or None, content_only=True,
                           unread_only=unread)
    has_more = len(rows) > size
    if has_more:
        rows = rows[1:]
    # gh #61 G2: one reaction query for the whole page, so a reader
    # sees which hearts are already filled without a read per card.
    liked = set(store.feed_liked_ids(user["id"]))
    items = [dict(r, liked=r["id"] in liked) for r in reversed(rows)]
    focused = (store.feed_list(user["id"], after_id=focus - 1, before_id=focus + 1,
                               limit=1, content_only=True) if focus > 0 else [])
    topic_items = feed_posts.research_topics_with_status(store, user["id"])
    return {"items": items,
            "focused": dict(focused[0], liked=focus in liked) if focused else None,
            "unseen": store.feed_unseen(user["id"], content_only=True),
            "prompt": store.feed_prompt_get(user["id"]),
            "has_more": has_more,
            "research": research.enabled(),
            "topics": [t["topic"] for t in topic_items],
            "topic_items": topic_items,
            "next_before_id": rows[0]["id"] if has_more and rows else None}


@router.post("/feed/topics/seen")
def feed_topics_seen(request: Request, body: dict | None = None):
    user = user_from_request(request)
    raw = (body or {}).get("topics") if isinstance(body, dict) else None
    topics = raw if isinstance(raw, list) and raw else feed_posts.research_topics(store, user["id"])
    return {"ok": True, "marked": store.feed_topics_mark_seen(user["id"], topics)}


@router.put("/feed/prompt")
def feed_prompt_put(body: dict, request: Request):
    """Save the signed-in account's Feed prompt."""
    user = user_from_request(request)
    try:
        store.feed_prompt_put(user["id"], body.get("prompt"))
    except StoreError as exc:
        return _err(400, str(exc))
    return {"ok": True}


@router.post("/feed/{item_id}/seen")
def feed_seen(item_id: int, request: Request):
    user = user_from_request(request)
    ok = store.feed_mark_seen(user["id"], item_id)
    return {"ok": bool(ok)}


@router.post("/feed/{item_id}/dismiss")
def feed_dismiss(item_id: int, request: Request):
    """Kill one feed row (gh #61).

    Until this the only way a feed row died was account deletion, while
    the model the Feed copies lets a reader delete any card. Soft, so the
    toast can offer Undo through /restore.
    """
    user = user_from_request(request)
    return {"ok": bool(store.feed_set_dismissed(user["id"], item_id, True))}


@router.post("/feed/{item_id}/report")
def feed_report(item_id: int, request: Request):
    """Report one card: it leaves the Feed and the writer avoids it.

    The ``⋯`` menu pairs Report post with Delete, as the Feed it copies
    does. Here the report has no moderator to reach, so it is the
    reader's strongest "not this": the row is dismissed (Undo goes
    through /restore, which withdraws the report) and its title joins
    the topics the nightly writer refuses (server/suppression.py).
    """
    user = user_from_request(request)
    return {"ok": bool(store.feed_report(user["id"], item_id))}


@router.post("/feed/{item_id}/restore")
def feed_restore(item_id: int, request: Request):
    """Undo a dismissal (gh #61)."""
    user = user_from_request(request)
    return {"ok": bool(store.feed_set_dismissed(user["id"], item_id, False))}


@router.post("/feed/{item_id}/react")
def feed_react(item_id: int, body: dict, request: Request):
    """Heart a feed row, or clear the heart (gh #61 G2).

    The heart is the reader's grade on the card and the cheapest
    selection signal the next Feed writer can read: what was liked
    says what to write more of. Toggle semantics on the only kind
    the Feed offers; a row that is not the account's live row
    reports not-ok, the same discipline as dismiss.
    """
    user = user_from_request(request)
    kind = (body or {}).get("kind", "like")
    if kind != "like":
        return _err(400, "the Feed has one reaction: like")
    liked = store.feed_react(user["id"], item_id, kind)
    if liked is None:
        return {"ok": False}
    return {"ok": True, "liked": liked}
