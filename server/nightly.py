"""Nightly proactive pass: per-user batch turn + digest feed row."""
import logging
import time

from . import config
from . import account_jobs, chat_titles, deps, feed_notifications, feed_posts, interests, quiet, research, tidy
from .db import WriteFencedError

log = logging.getLogger(__name__)


def _quiet_ok(settings, now):
    """True when the delivery half of the nightly pass may run now.

    gh #67: the quiet-window arithmetic has one home in
    ``server/quiet.py`` -- wrap-aware windows included. This keeps the
    nightly gate's name for "outside the window".
    """
    return not quiet.within(settings, now)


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


def _jobs(store, engine, user_id, settings, now, deliver_at=None):
    """One night's work, in order, each job tagged with its pass.

    gh #67: ``compose`` writes durable Feed rows and may run inside
    the quiet window -- those rows queue on ``deliver_at`` and surface
    when the window ends, so a card composed at 23:00 is deferred,
    not dropped. ``deliver`` writes straight into chat and waits for
    the window. gh #68: memory tidy joined the compose side --
    MEMORY.md is only ever appended to and every conversation trusts
    it, so the curation pass runs here.
    """
    return (
        ("Interest distillation",
         lambda: interests.distill(store, user_id, settings, int(now)),
         "compose"),
        ("Public watch checks",
         lambda: interests.check_external(
             store, engine, user_id, settings, int(now)), "deliver"),
        ("Browser watch checks",
         lambda: interests.check_browser(
             store, engine, user_id, settings, int(now)), "deliver"),
        ("Open thread checks",
         lambda: interests.check_in(
             store, engine, user_id, settings, int(now)), "deliver"),
        ("Memory tidy",
         lambda: tidy.tidy(store, user_id, settings, int(now)), "compose"),
    )


_feed_running: set = set()
_feed_lock = __import__("threading").Lock()


def feed_refresh(store, engine, user_id, now=None, wait=False):
    """The Feed's own pass: research the account's interests and write posts.

    A news feed on a nightly schedule was empty all day, so it runs every
    ``FEED_REFRESH_S`` (4 h), apart from the nightly review. It renews the
    wider-world topics it researches when they are stale, then writes. It
    never runs while the person is in a conversation or the account is paused,
    and inside quiet hours its posts are held, not dropped.

    It runs on its own thread (``wait`` runs it inline, for tests): its model
    calls have no wall-clock cap and retry with backoff, so a pass can take a
    while and must not hold the loop that serves every account. A pass counts
    as done only when it worked; one that failed is due again after
    ``FEED_RETRY_S``, not after the whole four hours. Returns True when a pass
    started.
    """
    if not research.enabled():
        return False
    # gh #99: feed research is autonomous work: it runs on the subagent
    # endpoint and never silently falls back to the interactive slot.
    from agentcore.loop import subagent_cfg
    settings = subagent_cfg(store.settings_get(user_id),
                            allow_main_fallback=False)
    if settings.get("paused") or not settings.get("base_url") or not settings.get("model"):
        return False
    now = time.time() if now is None else now
    if now - float(settings.get("feed_research_last") or 0) < config.FEED_REFRESH_S:
        return False
    if engine.user_busy_human(user_id):
        return False
    with _feed_lock:
        if user_id in _feed_running:
            return False
        _feed_running.add(user_id)
    # claimed for this pass; a failure below moves it to "due soon"
    # #110 review, round 5 (Codex P2): this settings write is fenced,
    # and a refusal here must release the claim -- work() never starts,
    # so its finally (the only other cleanup) never runs, and the
    # account's Feed research would stop until a restart. A fenced
    # pass is simply not due yet; the next refresh retries.
    try:
        store.settings_set_feed_research_last(user_id, now)
    except WriteFencedError:
        log.info("feed refresh skipped: writes fenced for account %s",
                 user_id)
        with _feed_lock:
            _feed_running.discard(user_id)
        return False
    deliver_at = (quiet.window_end(settings, now)
                  if quiet.within(settings, now) else None)

    def work():
        ok = True
        try:
            for label, job in (("World topics", lambda: feed_posts.derive_world_topics(
                                    store, user_id, settings, now)),
                               ("Feed research", lambda: feed_posts.generate(
                                    store, user_id, settings, deliver_at=deliver_at))):
                try:
                    job()
                except Exception as exc:  # noqa: BLE001 - one account must not stop the loop
                    ok = False
                    log.warning("%s failed for account %s: %s", label, user_id,
                                str(exc)[:300] or type(exc).__name__)
            if not ok:
                store.settings_set_feed_research_last(
                    user_id, time.time() - config.FEED_REFRESH_S + config.FEED_RETRY_S)
        finally:
            with _feed_lock:
                _feed_running.discard(user_id)

    if wait:
        work()
    else:
        __import__("threading").Thread(target=work, daemon=True).start()
    return True


def _fire(user_id):
    store = deps.store
    engine = deps.engine
    # gh #99: the nightly pass is autonomous work: it runs on the
    # subagent endpoint and never silently falls back to the interactive
    # slot. (The nightly turn itself is routed again inside _run_turn;
    # the swap is idempotent.)
    from agentcore.loop import subagent_cfg
    settings = subagent_cfg(store.settings_get(user_id),
                            allow_main_fallback=False)
    # paused check (defensive)
    if settings.get("paused"):
        return
    if not settings.get("base_url") or not settings.get("model"):
        return
    now = time.time()
    nightly_last = settings.get("nightly_last") or 0
    if now - float(nightly_last) < 86400:
        return
    # gh #72: a running project is idle-time work, not a human
    # conversation: it must not starve the nightly pass.
    if engine.user_busy_human(user_id):
        return
    # gh #67: composition and delivery are separate passes of one
    # schedule. Inside the quiet window the compose jobs still run --
    # their Feed rows carry deliver_at and surface when the window
    # ends -- while everything that speaks into chat (watch checks,
    # check-ins, the nightly turn, the digest) waits for it:
    # nightly_last does not advance, the loop retries, and a
    # quiet-hours message is queued or retried, never silently
    # dropped.
    quiet_now = not _quiet_ok(settings, now)
    deliver_at = quiet.window_end(settings, now) if quiet_now else None
    compose_due = (now - float(settings.get("nightly_compose_last") or 0)
                   >= 86400)
    ran_compose = interrupted = False
    for label, run, kind in _jobs(store, engine, user_id, settings, now,
                                  deliver_at):
        if (kind == "deliver" and quiet_now) or (kind == "compose"
                                                 and not compose_due):
            continue
        if engine.user_busy_human(user_id) or store.paused(user_id):
            interrupted = True
            break
        try:
            run()
        except Exception as exc:
            log.warning("%s failed for account %s (%s)", label, user_id,
                        type(exc).__name__)
        if kind == "compose":
            ran_compose = True
    if ran_compose:
        store.settings_set_nightly_compose_last(user_id, now)
    if quiet_now or interrupted:
        return
    if engine.user_busy_human(user_id) or store.paused(user_id):
        return
    chat_id = store.assistant_chat(user_id)
    prompt = _build_prompt(store, user_id)
    # gh #53: everything stored before this tip belongs to previous
    # turns or compaction windows - the digest may carry only what
    # this turn stores after it.
    seq0 = store.events_last_seq(chat_id)
    engine.submit_user_message(user_id, chat_id, prompt, source="engine",
                               label="Nightly review")
    _harvest_digest(store, engine, user_id, chat_id, seq0)


def _harvest_digest(store, engine, user_id, chat_id, seq0):
    """Wait for the nightly turn to finish, then post its digest (gh #43/#53)."""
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
    from .notify_verdict import parse
    verdict, text = parse(_digest_text(store.events_after(chat_id, seq0)))
    if not text or verdict == "none":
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
                # each account's pass on its own thread: one account's
                # failing endpoint (retrying with backoff) must not hold the rest
                try:
                    account_jobs.spawn("nightly", uid, _fire, uid)
                except Exception:
                    pass
                try:
                    feed_refresh(deps.store, deps.engine, uid)
                    if deps.store.feed_notice_due(uid, time.time(), config.FEED_NOTIFY_BATCH_S):
                        account_jobs.spawn("feed-notify", uid, feed_notifications.flush,
                                           deps.store, uid)
                    if config.AUTO_TITLE_ENABLED and not deps.engine.user_busy_human(uid):
                        account_jobs.spawn("chat-titles", uid, chat_titles.run_for_user,
                                           deps.store, deps.engine, uid)
                except Exception:
                    pass
        except Exception:
            pass
