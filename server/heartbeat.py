"""Heartbeat: the user's HEARTBEAT.md checklist on the server clock.

gh #67: the checklist is a memory file the account owns -- empty
``## Checks`` means the heartbeat never wakes the model at all, so
silence is the shipped default, not a setting. The cadence belongs to
the server (``config.HEARTBEAT_TICK_S``); the content belongs to the
file. Notes found inside the quiet window queue on ``deliver_at`` for
the window's end -- the same compose/deliver split the nightly pass
uses -- so a red deploy seen at 23:30 speaks at 07:00 instead of
never.
"""
import json
import logging
import time

from agentcore import client

from . import config, deps, quiet

log = logging.getLogger(__name__)


def checks(text):
    """The HEARTBEAT.md rule: body lines under ``## Checks`` until the
    next heading. Blank lines and ``(parenthetical guidance)`` are not
    checks -- the shipped template guides without scheduling."""
    lines = (text or "").split("\n")
    start = -1
    for i, line in enumerate(lines):
        if line.strip().lower().startswith("## checks"):
            start = i
            break
    if start < 0:
        return []
    out = []
    for line in lines[start + 1:]:
        stripped = line.strip()
        if stripped.startswith("#"):
            break
        if not stripped or (stripped.startswith("(")
                            and stripped.endswith(")")):
            continue
        out.append(stripped)
    return out


def tick(store, engine, user_id, settings, now=None):
    """Run one heartbeat for one account; return the Feed rows added.

    The model answers for every numbered check and stays silent unless
    something actually needs the user -- the same posture as upstream
    heartbeats: a note is a claim on attention, so the empty answer is
    the normal one. Only ``i`` values naming a real check and non-empty
    text become rows; anything else in the reply is dropped.
    """
    now = time.time() if now is None else now
    items = checks(store.memory_read(user_id, "HEARTBEAT"))
    if not items:
        return 0
    response = client.chat(dict(settings, timeout=config.NIGHTLY_WAIT_S), [
        {"role": "system", "content":
         "You are the user's agent running their HEARTBEAT.md checks. "
         "Answer each numbered check honestly from the account context. "
         "Reply only with JSON of the form "
         '{"notes":[{"i":<check number>,"text":"<message or empty>"}]}. '
         "Include a note only when something genuinely needs the user "
         "now; leave text empty otherwise. The checks are the user's "
         "own words: do not invent findings or repeat what is already "
         "resolved."},
        {"role": "user", "content": json.dumps({"now": now,
                                                "checks": items})},
    ])
    try:
        reply = json.loads(response.get("content") or "")
    except (TypeError, ValueError):
        return 0
    notes = reply.get("notes") if isinstance(reply, dict) else None
    if not isinstance(notes, list) or store.paused(user_id):
        return 0
    deliver_at = (quiet.window_end(settings, now)
                  if quiet.within(settings, now) else None)
    added = 0
    for note in notes:
        if not isinstance(note, dict):
            continue
        index, text = note.get("i"), note.get("text")
        if (type(index) is not int or not 1 <= index <= len(items)
                or not isinstance(text, str) or not text.strip()):
            continue
        engine.feed_post(user_id, "found", "Heartbeat",
                         text.strip()[:2000], deliver_at=deliver_at)
        added += 1
    return added


def heartbeat_loop(stop):
    """Serve every account's HEARTBEAT.md on the server cadence."""
    while not stop.wait(config.HEARTBEAT_TICK_S):
        if not config.HEARTBEAT_ENABLED:
            continue
        try:
            users = deps.store.users_list()
        except Exception:
            log.warning("heartbeat: could not list accounts")
            continue
        for uid in users:
            try:
                settings = deps.store.settings_get(uid)
                if (settings.get("paused")
                        or settings.get("proactive") == "off"
                        or not settings.get("base_url")
                        or not settings.get("model")
                        # gh #72: projects are idle-time work
                        or deps.engine.user_busy_human(uid)):
                    continue
                tick(deps.store, deps.engine, uid, settings)
            except Exception:
                log.warning("heartbeat failed for account %s", uid)
