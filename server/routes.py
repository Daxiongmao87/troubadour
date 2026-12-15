"""REST API per contract. Auth = cookie session; 401 otherwise."""
import logging
import re
import shutil
import time
from pathlib import Path
import threading

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from agentcore import prompts, skills as skills_mod
from . import config, feed_posts, research, security, uploads
from .auth import user_from_request
from .deps import engine, manager, store, vault
from .db import StoreError, WriteFencedError

router = APIRouter(prefix="/api")
log = logging.getLogger("troubadour.routes")

KIND_TYPES = {"md": "text/markdown", "txt": "text/plain",
              "html": "text/html", "json": "application/json",
              "py": "text/x-python", "sh": "text/x-shellscript",
              "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
              "gif": "image/gif", "webp": "image/webp"}
#: Types a tab or dialog may render in place (``?inline=1``). Images only:
#: inline same-origin SVG or HTML would run script against the session, so
#: they stay downloads, as on the attachment route.
INLINE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}


def _err(status: int, detail: str):
    return JSONResponse({"detail": detail}, status_code=status)


def _err_or_raise(exc: Exception, status: int):
    """Answer ``status`` for ``exc`` -- unless it is a fence refusal (#97).

    A WriteFencedError must reach the app-level handler that answers
    503 with Retry-After; the routes that catch bare Exception around
    their Store write would otherwise swallow it into a 404/400.
    """
    if isinstance(exc, WriteFencedError):
        raise exc
    return _err(status, str(exc))


@router.post("/greeting")
def greeting(request: Request):
    """First-login greeting (gh #48), claimed exactly once. An
    unconfigured LLM refuses WITHOUT burning the claim, so the offer
    survives the user finishing their Settings setup."""
    user = user_from_request(request)
    s = store.settings_get(user["id"])
    has_own = bool(s["base_url"] and s["model"])
    has_shared = user.get("role") != "owner" and store.owner_shared_llm() is not None
    if not (has_own or has_shared):
        return {"started": False, "reason": "not configured"}
    if not store.claim_greeting(user["id"]):
        return {"started": False, "reason": "already greeted"}
    engine.submit_user_message(user["id"],
                               store.assistant_chat(user["id"]),
                               prompts.GREETING, source="engine",
                               label="First meeting")
    return {"started": True}


@router.post("/persona/interview")
def persona_interview(request: Request):
    """Settings re-entry into the persona interview (gh #48). The
    turn only asks questions; every write stays behind the gated
    persona.write tool."""
    user = user_from_request(request)
    engine.submit_user_message(user["id"],
                               store.assistant_chat(user["id"]),
                               prompts.REINTERVIEW, source="engine",
                               label="Persona update")
    return {"ok": True}

@router.get("/settings")
def settings_get(request: Request):
    user = user_from_request(request)
    s = dict(store.settings_get(user["id"]))
    key = s.pop("api_key", "")
    s["api_key"] = "****" + key[-4:] if key else ""
    s["api_key_set"] = bool(key)
    # gh #75: the subagent key is a secret like the main one --
    # masked outbound; the **** form coming back means "keep it"
    # (db.settings_put drops it for both keys).
    skey = s.pop("subagent_api_key", "")
    s["subagent_api_key"] = "****" + skey[-4:] if skey else ""
    s["subagent_api_key_set"] = bool(skey)
    # parse quiet_hours JSON string into object
    qh = s.get("quiet_hours")
    import json as _j
    if isinstance(qh, str):
        try:
            s["quiet_hours"] = _j.loads(qh)
        except Exception:
            s["quiet_hours"] = {"on": False, "start": "01:00",
                                "end": "05:00"}
    # gh #58: the Settings field shows the measured ratio for the
    # account's current model (null until a turn calibrates one);
    # the raw map never crosses the wire.
    raw = s.pop("token_ratio", "{}")
    try:
        ratio_map = _j.loads(raw or "{}")
    except Exception:
        ratio_map = {}
    ratio = ratio_map.get(s.get("model")) if isinstance(ratio_map, dict) \
        else None
    s["token_ratio"] = float(ratio) if isinstance(
        ratio, (int, float)) and not isinstance(ratio, bool) else None
    # gh #76: the client mirrors the send window so a picture chip that
    # no longer rides the request can say so (fold.py:_img_window owns
    # the rule; this only publishes the bound).
    s["image_turns"] = int(config.IMAGE_TURNS)
    # gh #67: the heartbeat cadence is server-owned -- the UI mirrors
    # it and never hardcodes a schedule. Read-only: the PUT whitelist
    # above does not list these keys, so a settings PUT cannot move
    # the schedule.
    s["heartbeat_tick_s"] = int(config.HEARTBEAT_TICK_S)
    s["heartbeat_enabled"] = bool(config.HEARTBEAT_ENABLED)
    from agentcore import account_settings as _acct
    is_owner = user.get("role") == "owner"
    shared_avail = (not is_owner) and (store.owner_shared_llm() is not None)
    own_ready = bool(s.get("base_url") and s.get("model"))
    s["is_owner"] = is_owner
    s["allow_private_endpoints"] = _acct.can_use_private_endpoints(user.get("role"))
    s["shared_endpoint_available"] = shared_avail
    s["using_shared_endpoint"] = bool(shared_avail and not own_ready)
    return s


@router.get("/interests")
def interests_list(request: Request):
    """Return the signed-in account's inferred interests and evidence.

    Each evidence item names the message it came from: a short ``excerpt``
    of what the person wrote and the ``chat_title``, both null when that
    chat has since been deleted (the item stays, so the count is honest).
    """
    user = user_from_request(request)
    rows = store.interest_list(user["id"], int(time.time()))
    found = store.evidence_excerpts(user["id"], {
        (e["chat_id"], e["seq"]) for row in rows for e in row["evidence"]})
    blank = {"excerpt": None, "chat_title": None}
    for row in rows:
        row["evidence"] = [dict(e, **found.get((e["chat_id"], e["seq"]), blank))
                           for e in row["evidence"]]
    return rows


@router.post("/interests")
def interest_add(body: dict, request: Request):
    """The owner says what they want to hear about; the Feed researches it."""
    user = user_from_request(request)
    try:
        rid = store.interest_state(user["id"], (body or {}).get("topic"),
                                   int(time.time()))
    except StoreError as exc:
        return _err(400, str(exc))
    return {"ok": True, "id": rid}


@router.delete("/interests/{interest_id}")
def interest_delete(interest_id: int, request: Request):
    """Remove an inferred interest from future scheduled work."""
    user = user_from_request(request)
    if not store.interest_retire(user["id"], interest_id):
        return _err(404, "interest not found")
    return {"ok": True}


@router.put("/settings")
def settings_put(body: dict, request: Request):
    user = user_from_request(request)
    from agentcore import account_settings as _acct
    if not _acct.can_use_private_endpoints(user.get("role")):
        for key in ("base_url", "subagent_base_url"):
            val = (body or {}).get(key)
            if val:
                try:
                    _acct.check_public_endpoint(val, resolve_required=False)
                except StoreError as exc:
                    return _err(400, str(exc))
    # An invalid enum (policy, show_reasoning) is a 400 with the
    # store's message, not a 500: the save is user input, and the
    # Settings UI shows the detail. gh #38 added show_reasoning to
    # this validation path.
    try:
        store.settings_put(user["id"], {k: body[k] for k in
                           ("base_url", "api_key", "model", "policy",
                            "show_reasoning", "vision", "paused",
                            "proactive", "quiet_hours", "compact_chars",
                            "cross_chat_reads", "context_window",
                            # gh #75: the optional subagent endpoint.
                            "subagent_base_url", "subagent_api_key",
                            "subagent_model",
                            # who gets the model first; requests at once
                            "user_first", "llm_concurrency",
                            "subagent_concurrency", "scrolling_headlines",
                            "scrolling_headlines_chars", "scrolling_headlines_days",
                            "show_feed_count",
                            "agent_name", "agent_avatar")
                           if k in body})
    except StoreError as exc:
        return _err(400, str(exc))
    if body.get("paused") is True:
        # gh #39: pausing stops the sandbox in both modes. Unpausing
        # does NOT start it; the next action re-ensures. docker stop
        # takes seconds, so it stays off the request path (gh #20).
        threading.Thread(target=manager.stop, args=(user["id"],),
                         daemon=True).start()
    return {"ok": True}


# --- Secret vault (gh #1) ----------------------------------------------------
# Names and metadata only: no response here ever carries a secret value.
# Per account (audit S-1): every call is keyed by the signed-in user id.


_VAULT_NAME = re.compile(r"^[a-z0-9_-]{1,40}$")


def _vault_body(body):
    """Validate a vault write body; return (name, value) or an error."""
    name = body.get("name")
    value = body.get("value")
    if not isinstance(name, str) or not _VAULT_NAME.match(name):
        return None, _err(400, "name must match [a-z0-9_-]{1,40}")
    if not isinstance(value, str) or value == "":
        return None, _err(400, "value must be a non-empty string")
    return (name, value), None


@router.get("/vault")
def vault_list(request: Request):
    user = user_from_request(request)
    return {"names": vault.list_meta(user["id"])}


@router.post("/vault", status_code=201)
def vault_add(body: dict, request: Request):
    user = user_from_request(request)
    pair, err = _vault_body(body)
    if err:
        return err
    name, value = pair
    if vault.has(user["id"], name):
        return _err(409, "secret exists; rotate it instead")
    vault.add(user["id"], name, value)
    return {"name": name, "created_at": int(time.time())}


@router.put("/vault/{name}")
def vault_rotate(name: str, body: dict, request: Request):
    user = user_from_request(request)
    value = body.get("value")
    if not isinstance(value, str) or value == "":
        return _err(400, "value must be a non-empty string")
    if not vault.has(user["id"], name):
        return _err(404, "unknown secret")
    vault.add(user["id"], name, value)
    return {"ok": True}


@router.delete("/vault/{name}")
def vault_delete(name: str, request: Request):
    user = user_from_request(request)
    if not vault.delete(user["id"], name):
        return _err(404, "unknown secret")
    return {"ok": True}


@router.get("/chats")
def chats_list(request: Request, include_internal: int = 0):
    user = user_from_request(request)
    chats = store.chats_list(user["id"], include_internal=bool(include_internal))
    for c in chats:
        c["busy"] = engine.is_busy(c["id"])
    return chats


@router.post("/chats/{chat_id}/read")
def chat_mark_read(chat_id: int, request: Request, through: int | None = None):
    user = user_from_request(request)
    if through is not None and not 0 < through <= 2**63 - 1:
        return _err(400, "expected a positive SQLite event sequence")
    ts = store.chat_mark_read(user["id"], chat_id, through=through)
    if ts is None:
        return _err(404, "chat not found")
    return {"ok": True, "last_read_at": ts}


@router.post("/chats")
def chats_create(body: dict, request: Request):
    """Create a chat the caller owns; the anchor is not obtainable here.

    gh #64: ``main`` was a stamp for rows that predate the #48 anchor,
    not a category a user could ask for, so a legacy caller sending it
    lands in ``side``. gh #63: asking for the ``assistant`` row is a
    400 -- that thread is minted once by the store, never by a POST.
    """
    user = user_from_request(request)
    kind = body.get("kind") or "side"
    if kind == "main":
        kind = "side"
    try:
        return store.chat_create(user["id"], body.get("title") or "New chat",
                                 kind)
    except StoreError as exc:
        return _err(400, str(exc))


@router.get("/chats/{chat_id}/events")
def chat_events(chat_id: int, request: Request, after: int = 0):
    user = user_from_request(request)
    if store.chat_get(user["id"], chat_id) is None:
        return _err(404, "chat not found")
    return store.events_after(chat_id, after)


@router.delete("/chats/{chat_id}")
def chat_delete(chat_id: int, request: Request):
    user = user_from_request(request)
    try:
        store.chat_delete(user["id"], chat_id)
    except Exception as exc:
        return _err_or_raise(exc, 404)
    return {"ok": True}


@router.patch("/chats/{chat_id}")
def chat_rename(chat_id: int, body: dict, request: Request):
    user = user_from_request(request)
    title = str(body.get("title") or "").strip()
    if not title or len(title) > 80:
        return _err(400, "title must be 1..80 chars")
    try:
        return store.chat_rename(user["id"], chat_id, title)
    except Exception as exc:
        return _err_or_raise(exc, 404)


@router.post("/chats/{chat_id}/stop")
def chat_stop(chat_id: int, request: Request):
    user = user_from_request(request)
    if store.chat_get(user["id"], chat_id) is None:
        return _err(404, "chat not found")
    return {"stopped": engine.stop(user["id"], chat_id)}


@router.get("/chats/{chat_id}/queued")
def chat_queued(chat_id: int, request: Request):
    """Pending mid-turn messages (gh #24) — live session state."""
    user = user_from_request(request)
    if store.chat_get(user["id"], chat_id) is None:
        return _err(404, "chat not found")
    return engine.queued(user["id"], chat_id)


@router.delete("/chats/{chat_id}/queue/{qid}")
def chat_queue_delete(chat_id: int, qid: int, request: Request):
    user = user_from_request(request)
    if store.chat_get(user["id"], chat_id) is None:
        return _err(404, "chat not found")
    if not engine.queue_cancel(user["id"], chat_id, qid):
        return _err(404, "not queued")
    return {"cancelled": qid}


@router.post("/chats/{chat_id}/queue/{qid}/force")
def chat_queue_force(chat_id: int, qid: int, request: Request):
    user = user_from_request(request)
    if store.chat_get(user["id"], chat_id) is None:
        return _err(404, "chat not found")
    if not engine.queue_force(user["id"], chat_id, qid):
        return _err(404, "not queued")
    return {"forced": qid}


@router.get("/goals")
def goals_list(request: Request):
    user = user_from_request(request)
    return store.goal_list(user["id"])


@router.post("/goals")
def goal_add(body: dict, request: Request):
    user = user_from_request(request)
    return {"id": store.goal_add(user["id"], body.get("title", ""),
                                 body.get("subtitle", ""),
                                 body.get("section", "goal"))}


@router.post("/goals/{goal_id}")
def goal_patch_post(goal_id: int, body: dict, request: Request):
    return goal_patch(goal_id, body, request)


@router.patch("/goals/{goal_id}")
def goal_patch(goal_id: int, body: dict, request: Request):
    user = user_from_request(request)
    try:
        store.goal_update(user["id"], goal_id, done=body.get("done"),
                          subtitle=body.get("subtitle"),
                          title=body.get("title") if "title" in body
                          else None)
    except Exception as exc:
        return _err_or_raise(exc, 404)
    return {"ok": True}


@router.delete("/goals/{goal_id}")
def goal_delete(goal_id: int, request: Request):
    user = user_from_request(request)
    try:
        store.goal_delete(user["id"], goal_id)
    except Exception as exc:
        return _err_or_raise(exc, 404)
    return {"ok": True}


@router.get("/ideas")
def ideas_list(request: Request):
    user = user_from_request(request)
    return store.idea_list(user["id"])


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


@router.post("/ideas")
def idea_add(body: dict, request: Request):
    user = user_from_request(request)
    return {"id": store.idea_add(user["id"], body.get("title", ""),
                                 body.get("body", ""))}


@router.post("/ideas/{idea_id}/graduate")
def idea_graduate(idea_id: int, body: dict, request: Request):
    """Promote an idea into the object it describes (gh #69).

    The commitment must outlive the chat bubble: a cron the user can
    edit, a goal in their list, a page the nightly pass reads. 'chat'
    graduates with no object — the user only wanted to talk. Every
    kind ends accepted; the link records where the idea went.
    """
    user = user_from_request(request)
    body = body or {}
    kind = body.get("kind", "chat")
    if kind not in ("cron", "goal", "watch", "chat"):
        return _err(400, "kind must be cron, goal, watch or chat")
    idea = next((x for x in store.idea_list(user["id"])
                 if x["id"] == idea_id), None)
    if idea is None:
        return _err(404, "idea not found")
    obj_id = None
    try:
        if kind == "cron":
            obj_id = store.cron_add(
                user["id"],
                f"Let's do this: {idea['title']}. {idea['body']}".strip(),
                body.get("every") or "86400")
        elif kind == "goal":
            obj_id = store.goal_add(user["id"], idea["title"],
                                    idea["body"])
        elif kind == "watch":
            url = str(body.get("url") or "").strip()
            if not url.startswith("https://"):
                return _err(400, "watch needs an https:// URL")
            obj_id = store.interest_watch(user["id"], idea["title"], url,
                                          int(time.time()),
                                          config.WATCH_TTL_S)
    except StoreError as exc:
        return _err(400, str(exc))
    try:
        store.idea_promote(user["id"], idea_id,
                           kind if kind != "chat" else None, obj_id)
    except StoreError as exc:
        return _err(404, str(exc))
    return {"ok": True, "kind": kind, "id": obj_id}


@router.delete("/ideas/{idea_id}")
def idea_delete(idea_id: int, request: Request):
    user = user_from_request(request)
    try:
        store.idea_delete(user["id"], idea_id)
    except Exception as exc:
        return _err_or_raise(exc, 404)
    return {"ok": True}


@router.post("/ideas/{idea_id}")
def idea_patch(idea_id: int, body: dict, request: Request):
    user = user_from_request(request)
    body = body or {}
    try:
        if "title" in body or "body" in body:
            store.idea_update(
                user["id"], idea_id,
                title=body.get("title") if "title" in body else None,
                body=body.get("body") if "body" in body else None)
        if "state" in body:
            store.set_state(user["id"], idea_id, body.get("state"))
    except StoreError as exc:
        msg = str(exc)
        if "not found" in msg:
            return _err(404, msg)
        return _err(400, msg)
    except Exception as exc:
        return _err_or_raise(exc, 404 if "not found" in str(exc) else 400)
    return {"ok": True}


@router.get("/crons")
def crons_list(request: Request):
    user = user_from_request(request)
    return store.cron_list(user["id"])


@router.post("/crons")
def cron_add(body: dict, request: Request):
    user = user_from_request(request)
    try:
        return {"id": store.cron_add(user["id"], body.get("prompt", ""),
                                     body.get("cron", ""),
                                     expires=body.get("expires"),
                                     active=body.get("active", True),
                                     once=bool(body.get("once")))}
    except Exception as exc:
        return _err_or_raise(exc, 400)


@router.delete("/crons/{cron_id}")
def cron_delete(cron_id: int, request: Request):
    user = user_from_request(request)
    try:
        store.cron_delete(user["id"], cron_id)
    except Exception as exc:
        return _err_or_raise(exc, 404)
    return {"ok": True}


@router.put("/crons/{cron_id}")
def cron_patch_put(cron_id: int, body: dict, request: Request):
    return _cron_patch(cron_id, body or {}, request)

@router.patch("/crons/{cron_id}")
def cron_patch_patch(cron_id: int, body: dict, request: Request):
    return _cron_patch(cron_id, body or {}, request)

def _cron_patch(cron_id: int, body: dict, request: Request):
    user = user_from_request(request)
    try:
        store.cron_update(user["id"], cron_id,
                          prompt=body.get("prompt") if "prompt" in body else None,
                          cron=body.get("cron") if "cron" in body else None,
                          active=body.get("active") if "active" in body else None)
    except Exception as exc:
        return _err_or_raise(exc, 404 if "not found" in str(exc) else 400)
    # gh #74: answer with the stored row so the settings list patches
    # in place (next_run is server truth) instead of refetching.
    return next((c for c in store.cron_list(user["id"])
                 if c["id"] == cron_id), {"ok": True})

@router.post("/crons/{cron_id}/run")
def cron_run(cron_id: int, request: Request):
    user = user_from_request(request)
    row = next((c for c in store.cron_list(user["id"])
                if c["id"] == cron_id), None)
    if row is None:
        return _err(404, "cron not found")
    chat_id = engine.fire_cron(user["id"], row, "manual")
    if chat_id is None:
        return _err(409, "A scheduled turn is running or the task changed. Refresh and try again.")
    return {"ok": True, "chat_id": chat_id}


@router.get("/crons/{cron_id}/runs")
def cron_runs_route(cron_id: int, request: Request, limit: int = 20):
    """Run history for one cron, newest first (gh #69)."""
    user = user_from_request(request)
    return {"items": store.cron_runs(user["id"], cron_id,
                                    limit=max(1, min(limit, 200)))}


@router.get("/artifacts")
def artifacts_list(request: Request):
    user = user_from_request(request)
    return store.artifacts_list(user["id"])


@router.get("/artifacts/{artifact_id}/raw")
def artifact_raw(artifact_id: int, request: Request, inline: int = 0):
    user = user_from_request(request)
    row = store.artifact_get(artifact_id)
    if row is None or row["user_id"] != user["id"]:
        return _err(404, "artifact not found")
    path = store.artifact_abs_path(row)
    if not path.is_file():
        return _err(404, "file missing")
    kind = (row["kind"] or "").lstrip(".").lower()
    media = KIND_TYPES.get(kind, "application/octet-stream")
    return FileResponse(path, media_type=media, filename=row["title"],
        content_disposition_type=("inline" if inline and media in INLINE_TYPES
                                  else "attachment"),
        headers={"X-Content-Type-Options": "nosniff",
                 "Content-Security-Policy": security.RAW_CSP})



@router.post("/uploads")
def uploads_create(request: Request, file: UploadFile = File(...),
                   chat_id: int = Form(0)):
    """Stream one composer upload to disk and store its row (#45).

    The extension allow-list and the streaming size cap live in
    server.uploads; rejections return 400 with a message safe to toast.
    """
    user = user_from_request(request)
    if chat_id and not store.chat_get(user["id"], chat_id):
        return _err(404, "chat not found")
    try:
        return uploads.save_attachment(store, user["id"], chat_id or None,
                                       file.filename, file.file)
    except uploads.UploadError as exc:
        return _err(400, str(exc))


@router.get("/attachments/{attachment_id}/raw")
def attachment_raw(attachment_id: int, request: Request, inline: int = 0):
    """Serve a stored upload (#45): owner-only, pinned mime, nosniff.

    Default disposition downloads with the original filename; inline=1
    lets a chat bubble or tab render the bytes directly.
    """
    user = user_from_request(request)
    row = store.attachment_get(attachment_id)
    if row is None or row["user_id"] != user["id"]:
        return _err(404, "attachment not found")
    path = store.attachment_abs_path(row)
    if not Path(str(path)).is_file():
        return _err(404, "file missing")
    csp = ("default-src 'self'; object-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'self'"
           if inline and row["mime"] == "application/pdf"
           else security.RAW_CSP)
    return FileResponse(
        str(path), media_type=row["mime"], filename=row["name"],
        content_disposition_type="inline" if inline else "attachment",
        headers={"X-Content-Type-Options": "nosniff",
                 "Content-Security-Policy": csp})


@router.get("/memory/{name}")
def memory_get(name: str, request: Request):
    user = user_from_request(request)
    try:
        # gh #68: the stamp rides along so the Memory tab can date
        # the file the user edits by hand - "which file, when".
        nm = name.upper()
        return {"text": store.memory_read(user["id"], nm),
                "mtime": store.memory_mtime(user["id"], nm)}
    except Exception as exc:
        return _err(400, str(exc))


@router.put("/memory/{name}")
def memory_put(name: str, body: dict, request: Request):
    user = user_from_request(request)
    try:
        store.memory_write(user["id"], name.upper(), body.get("text", ""))
    except Exception as exc:
        return _err_or_raise(exc, 400)
    return {"ok": True}


@router.get("/skills")
def skills_list(request: Request):
    user = user_from_request(request)
    return skills_mod.list_for_api(store, config.SANDBOX_ROOT, user["id"])


@router.get("/skills/{skill_id}")
def skill_get(skill_id: str, request: Request):
    user = user_from_request(request)
    row = skills_mod.get_for_api(store, config.SANDBOX_ROOT, user["id"], skill_id)
    if row is None:
        return _err(404, "skill not found")
    return row


@router.post("/skills")
def skill_add(body: dict, request: Request):
    user = user_from_request(request)
    # the same writer the agent's skill.write uses (agentcore/skills.py):
    # a folder-name id, the description flattened to one line (gh #46: a
    # newline in front matter would smuggle keys)
    try:
        skills_mod.write_skill(config.SANDBOX_ROOT, user["id"],
                               (body.get("skill_id") or "").strip(),
                               body.get("description"), body.get("body"))
    except ValueError as exc:
        return _err(400, f"invalid skill: {exc}")
    skills_mod.sync(store, config.SANDBOX_ROOT, user["id"])
    return {"ok": True}


@router.put("/skills/{skill_id}")
def skill_set(skill_id: str, body: dict, request: Request):
    user = user_from_request(request)
    try:
        store.skills_set_enabled(user["id"], skill_id,
                                 body.get("enabled"))
    except StoreError as exc:
        msg = str(exc)
        return _err(400 if "true or false" in msg else 404, msg)
    return {"ok": True}


@router.delete("/skills/{skill_id}")
def skill_delete(skill_id: str, request: Request):
    user = user_from_request(request)
    try:
        store.skills_delete(user["id"], skill_id)
    except Exception as exc:
        return _err_or_raise(exc, 404)
    # gh #46: the filesystem is the truth -- without the unlink the
    # very next sync resurrects the deleted skill.
    safe = re.sub(r"[^A-Za-z0-9._-]", "", skill_id or "")
    if safe and set(safe) != {"."}:
        shutil.rmtree(Path(config.SANDBOX_ROOT) / str(user["id"])
                      / "config" / ".troubadour" / "skills" / safe,
                      ignore_errors=True)
    return {"ok": True}


@router.get("/chats/{chat_id}/streaming")
def chat_streaming(chat_id: int, request: Request):
    """Return the signed-in chat's current provisional blocks."""
    user = user_from_request(request)
    if store.chat_get(user["id"], chat_id) is None:
        return _err(404, "chat not found")
    return JSONResponse(engine.streams.snapshot(chat_id),
                        headers={"Cache-Control": "no-store"})


@router.get("/approvals")
def approvals_list(request: Request):
    user = user_from_request(request)
    return store.approvals_list(user["id"])


@router.post("/approvals/{approval_id}")
def approval_resolve(approval_id: int, body: dict, request: Request):
    user = user_from_request(request)
    try:
        decision = body.get("decision", "deny")
        if "secret" in body:
            engine.resolve_approval(user["id"], approval_id, decision, secret=body["secret"])
        else:
            engine.resolve_approval(user["id"], approval_id, decision)
    except LookupError:
        return _err(404, "approval not found")
    except Exception as exc:
        return _err_or_raise(exc, 400)
    return {"ok": True}


@router.get("/sandbox")
def sandbox_status(request: Request):
    user = user_from_request(request)
    return {"status": manager.status(user["id"]),
            "takeover": manager.get_takeover(user["id"]),
            "last_active": manager.last_active(user["id"]),
            "paused": store.paused(user["id"]),
            "mode": config.SANDBOX_MODE,
            "limits": manager.limits_dict()}


@router.post("/sandbox/start")
async def sandbox_start(request: Request):
    user = user_from_request(request)
    if store.paused(user["id"]):
        return _err(409, "agent paused")
    info = await run_in_threadpool(manager.ensure, user["id"])
    return {"status": info.status, "vnc_url": info.vnc_url}


# --- VM admin (gh #39) --------------------------------------------------------
# Responses carry status words only - never host paths or docker output.


def _confirmed(body: dict) -> bool:
    """Destructive routes need the literal JSON ``{"confirm": true}``."""
    return isinstance(body, dict) and body.get("confirm") is True


def _admin_fail(exc: Exception):
    log.warning("sandbox admin action failed: %r", exc)
    return _err(500, "sandbox action failed")


@router.post("/sandbox/restart")
async def sandbox_restart(request: Request):
    """Stop then ensure the user's sandbox (refused while paused)."""
    user = user_from_request(request)
    uid = user["id"]
    if store.paused(uid):
        return _err(409, "agent paused")
    try:
        await run_in_threadpool(manager.stop, uid)
        info = await run_in_threadpool(manager.ensure, uid)
    except Exception as exc:  # noqa: BLE001 - status only, no paths
        return _admin_fail(exc)
    return {"ok": True, "status": info.status}


@router.post("/sandbox/reset")
async def sandbox_reset(request: Request):
    """DESTROY the sandbox volume, then rebuild it fresh (unless paused)."""
    user = user_from_request(request)
    uid = user["id"]
    body = await _json_body(request)
    if not _confirmed(body):
        return _err(400, 'reset erases the sandbox; send {"confirm": true}')
    try:
        await run_in_threadpool(manager.destroy, uid, False)
        if store.paused(uid):
            return {"ok": True, "status": "stopped"}
        info = await run_in_threadpool(manager.ensure, uid)
    except Exception as exc:  # noqa: BLE001 - status only, no paths
        return _admin_fail(exc)
    return {"ok": True, "status": info.status}


@router.post("/sandbox/delete")
async def sandbox_delete(request: Request):
    """Stop, remove the container and DESTROY all sandbox files."""
    user = user_from_request(request)
    body = await _json_body(request)
    if not _confirmed(body):
        return _err(400, 'delete erases the sandbox; send {"confirm": true}')
    try:
        await run_in_threadpool(manager.destroy, user["id"], True)
    except Exception as exc:  # noqa: BLE001 - status only, no paths
        return _admin_fail(exc)
    return {"ok": True, "status": "deleted"}


async def _json_body(request: Request):
    """Parse a JSON body leniently: absent/invalid -> {} (then 400)."""
    try:
        return await request.json()
    except Exception:  # noqa: BLE001 - malformed body is just unconfirmed
        return {}


@router.post("/sandbox/stop")
def sandbox_stop(request: Request):
    user = user_from_request(request)
    # gh #20: docker stop takes seconds; keep it off the request path
    threading.Thread(target=manager.stop, args=(user["id"],),
                     daemon=True).start()
    return {"ok": True}


@router.post("/sandbox/takeover")
def sandbox_takeover(body: dict, request: Request):
    user = user_from_request(request)
    manager.set_takeover(user["id"], bool(body.get("on")))
    return {"takeover": manager.get_takeover(user["id"])}


@router.get("/desktop/password")
def desktop_password(request: Request):
    """Per-sandbox x11vnc password for the desktop viewer iframe (gh #1).

    The published loopback port now rejects unauthenticated RFB; only
    this authenticated, owner-scoped route hands the value to the pane.
    """
    user = user_from_request(request)
    return {"password": manager.vnc_password(user["id"])}
