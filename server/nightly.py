"""Nightly proactive pass: per-user batch turn + digest feed row."""
import json
import logging
import threading
import time

from . import config
from . import deps, feed_posts, interests, tidy

log = logging.getLogger(__name__)


def _parse_quiet_hours(settings):
    raw = settings.get("quiet_hours", '{"on":false,"start":"01:00","end":"05:00"}')
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {"on": False, "start": "01:00", "end": "05:00"}
    if not isinstance(raw, dict):
        raw = {"on": False, "start": "01:00", "end": "05:00"}
    return raw


def _to_minutes(hhmm):
    try:
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return None


def _quiet_ok(settings, now):
    qh = _parse_quiet_hours(settings)
    if not qh.get("on"):
        return True
    end = _to_minutes(qh.get("end", "05:00"))
    if end is None:
        return True
    cur = time.localtime(now).tm_hour * 60 + time.localtime(now).tm_min
    return cur >= end


def _open_ideas(store, user_id):
    out = []
    for idea in store.idea_list(user_id):
        state = idea.get("state", "open")
        if state in ("open", "snoozed"):
            out.append(idea)
    return out


def _in_progress_goals(store, user_id):
    return [g for g in store.goal_list(user_id) if not g.get("done")]


def _build_prompt(store, user_id):
    ideas = _open_ideas(store, user_id)
    goals = _in_progress_goals(store, user_id)
    lines = ["Nightly review. Open ideas (including snoozed):"]
    if ideas:
        for i in ideas:
            lines.append(f"- #{i['id']}: {i['title']} "
                         f"({i.get('body','')})")
    else:
        lines.append("(none)")
    lines.append("In-progress goals:")
    if goals:
        for g in goals:
            lines.append(f"- #{g['id']}: {g['title']} "
                         f"[{g.get('subtitle','')}]")
    else:
        lines.append("(none)")
    lines.append("For what led here, call chat.read on this chat "
                 "instead of guessing at the history.")
    lines.append(
        "Write a short digest of what's worth doing next, and use "
        "idea.add to save 0-3 genuinely useful new ideas (source is "
        "marked automatically). Use goal_update to nudge subtitles where "
        "helpful.")
    return "\n".join(lines)


def _digest_text(evs):
    """Last assistant message text, stripped (gh #43). Blank means the
    turn surfaced nothing a feed row should repeat."""
    text = ""
    for ev in reversed(evs):
        if ev.get("type") == "assistant_message":
            text = (ev.get("payload") or {}).get("text", "") or ""
            break
    return text.strip()


def _jobs(store, engine, user_id, settings, now):
    """One night's pre-digest work, in order. gh #68: memory tidy
    joined the list - MEMORY.md is only ever appended to and every
    conversation trusts it, so the curation pass runs here."""
    return (
        ("Interest distillation", lambda: interests.distill(store, user_id, settings, int(now))),
        ("Public watch checks", lambda: interests.check_external(
            store, engine, user_id, settings, int(now))),
        ("Browser watch checks", lambda: interests.check_browser(
            store, engine, user_id, settings, int(now))),
        ("Open thread checks", lambda: interests.check_in(
            store, engine, user_id, settings, int(now))),
        ("Memory tidy", lambda: tidy.tidy(store, user_id, settings,
                                          int(now))),
        ("Feed generation", lambda: feed_posts.generate(store, user_id, settings)),
    )


def _fire(user_id):
    store = deps.store
    engine = deps.engine
    settings = store.settings_get(user_id)
    # paused check (defensive)
    if settings.get("paused"):
        return
    if not settings.get("base_url") or not settings.get("model"):
        return
    now = time.time()
    nightly_last = settings.get("nightly_last") or 0
    if now - float(nightly_last) < 86400:
        return
    if not _quiet_ok(settings, now):
        return
    if engine.user_busy(user_id):
        return
    for job in _jobs(store, engine, user_id, settings, now):
        if engine.user_busy(user_id) or store.paused(user_id):
            return
        label, run = job
        try:
            run()
        except Exception as exc:
            log.warning("%s failed for account %s (%s)", label, user_id, type(exc).__name__)
    if engine.user_busy(user_id) or store.paused(user_id):
        return
    chat_id = store.assistant_chat(user_id)
    prompt = _build_prompt(store, user_id)
    # gh #53: everything stored before this tip belongs to previous
    # turns or compaction windows - the digest may carry only what
    # this turn stores after it.
    seq0 = store.events_last_seq(chat_id)
    engine.submit_user_message(user_id, chat_id, prompt, source="engine",
                               label="Nightly review")
    # wait for completion
    deadline = time.time() + config.NIGHTLY_WAIT_S
    while engine.is_busy(chat_id) and time.time() < deadline:
        time.sleep(0.5)
    # gh #53: a turn still running at the deadline earns no digest row
    # - harvesting now would post some older turn's text as this
    # turn's summary. Cadence still advances so the loop does not
    # retry all day.
    if engine.is_busy(chat_id):
        store.settings_set_nightly_last(user_id, time.time())
        return
    # gh #43: blank assistant text posts nothing - an empty digest is
    # noise; cadence still advances so the loop does not retry all day.
    text = _digest_text(store.events_after(chat_id, seq0))
    if not text:
        store.settings_set_nightly_last(user_id, time.time())
        return
    from .feed import feed_post
    feed_post(user_id, "digest", "Nightly digest", text[:200],
              chat_id=chat_id, important=True)
    store.settings_set_nightly_last(user_id, time.time())


def nightly_loop(stop):
    while not stop.wait(config.CRON_TICK_S):
        if not config.NIGHTLY_ENABLED:
            continue
        try:
            for uid in deps.store.users_list():
                try:
                    _fire(uid)
                except Exception:
                    pass
        except Exception:
            pass
