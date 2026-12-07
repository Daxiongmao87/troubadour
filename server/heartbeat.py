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

from . import account_jobs, config, deps, quiet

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


def _user_project(p):
    """A worker's budget or ordinary review is the manager's to resolve."""
    return (p["status"] == "stakeholder_review"
            or (p["status"] in ("waiting", "review")
                and p["review_reason"] == "needs-input"))


def account_context(store, user_id, now):
    """A bounded, owner-scoped snapshot with stable reference keys."""
    projects = [{"id": p["id"], "ref": f"project:{p['id']}",
                 "title": p["title"], "status": p["status"],
                 "review_reason": p["review_reason"],
                 "review_rounds": p["review_rounds"],
                 "last_report": (p["last_report"] or "")[:200]}
                for p in store.project_list(user_id) if _user_project(p)][:10]
    crons = []
    for c in store.cron_list(user_id)[:10]:
        runs = store.cron_runs(user_id, c["id"], limit=1)
        crons.append({"ref": f"cron:{c['id']}", "task": c["prompt"][:80],
                      "last_run": runs[0]["status"] if runs else None,
                      "active": bool(c["active"])})
    pending = [{"ref": f"approval:{a['id']}", "purpose": a["purpose"][:140]}
               for a in store.approvals_list(user_id) if a["status"] == "pending"]
    return {"projects": projects, "scheduled_tasks": crons,
            "approvals_waiting": len(pending), "approvals": pending[:10],
            "recent_feed": [f["title"] for f in store.feed_list(
                user_id, limit=5, now=now)]}


def _subject_states(account):
    """Derive an identity from state, independent of wording or report text."""
    subjects = {p["ref"]: [p["status"], p["review_reason"], p["review_rounds"]]
                for p in account["projects"]}
    subjects.update({c["ref"]: [c["last_run"], c["active"]]
                     for c in account["scheduled_tasks"]})
    subjects.update({a["ref"]: ["pending"] for a in account["approvals"]})
    return subjects


def _collect_notes(items, notes, previous, subjects):
    """Group new incidents and retain already-reported active subjects."""
    current = {
        item: {key: value for key, value in previous.get(item, {}).items()
               if key in subjects and subjects[key] == value}
        for item in items
    }
    messages = []
    for note in notes:
        if not isinstance(note, dict):
            continue
        index, text = note.get("i"), note.get("text")
        if (type(index) is not int or not 1 <= index <= len(items)
                or not isinstance(text, str) or not text.strip()):
            continue
        item = items[index - 1]
        refs = note.get("subjects")
        if refs is None or refs == []:
            condition = note.get("condition", "current")
            if not isinstance(condition, str) or not condition.strip():
                continue
            # External checks may have no account subject. Keep one incident
            # per condition until a successful tick clears it.
            keys = {"external:" + condition.strip()[:120]: ["active"]}
        elif (isinstance(refs, list) and
              all(isinstance(ref, str) and ref in subjects for ref in refs)):
            keys = {ref: subjects[ref] for ref in refs}
        else:
            continue
        known = {**previous.get(item, {}), **current[item]}
        if any(known.get(ref) != state for ref, state in keys.items()):
            message = text.strip()[:500]
            if message not in messages:
                messages.append(message)
        current[item].update(keys)
    return messages, {item: states for item, states in current.items() if states}


def tick(store, engine, user_id, settings, now=None):
    """Observe open incidents and send at most one new notice per tick."""
    # gh #99: the heartbeat is autonomous work: it runs on the subagent
    # endpoint and never silently falls back to the interactive slot.
    from agentcore.loop import subagent_cfg
    settings = subagent_cfg(settings, allow_main_fallback=False)
    now = time.time() if now is None else now
    items = checks(store.memory_read(user_id, "HEARTBEAT"))
    previous = store.heartbeat_observations(user_id)
    if not items:
        if previous:
            store.heartbeat_observations_put(user_id, {})
        return 0
    account = account_context(store, user_id, now)
    response = client.chat(dict(settings), [
        {"role": "system", "content":
         "You are the user's agent running their HEARTBEAT.md checks. "
         "Report a change only when the person can act on it. "
         "The project manager handles worker budget caps and ordinary reviews. "
         "Reply with JSON of the form "
         '{"notes":[{"i":1,"text":"a new finding","subjects":["project:42"]}]}. '
         "Use exact subject refs from the account snapshot. Combine subjects "
         "that need the same action in one note. For a real finding outside "
         "the account snapshot, use a stable short condition key instead of "
         "subjects. Do not invent findings. Return an empty list when nothing "
         "needs the person. The previous incidents identify what was reported."},
        {"role": "user", "content": json.dumps({
            "now": now, "checks": items, "account": account,
            "previous_incidents": previous})},
    ])
    try:
        reply = json.loads(response.get("content") or "")
    except (TypeError, ValueError):
        return 0
    notes = reply.get("notes") if isinstance(reply, dict) else None
    if not isinstance(notes, list) or store.paused(user_id):
        return 0
    messages, observations = _collect_notes(items, notes, previous, _subject_states(account))
    if messages:
        deliver_at = (quiet.window_end(settings, now)
                      if quiet.within(settings, now) else None)
        notice = engine.notify_human(user_id, "Heartbeat", "\n\n".join(messages),
                                     important=True, kind="found",
                                     deliver_at=deliver_at)
        if not notice:
            return 0
    if observations != previous:
        store.heartbeat_observations_put(user_id, observations)
    return int(bool(messages))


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
                # on its own thread: a failing endpoint retrying with backoff
                # must not hold every other account's heartbeat
                account_jobs.spawn("heartbeat", uid, tick, deps.store, deps.engine,
                                   uid, settings)
            except Exception:
                log.warning("heartbeat failed for account %s", uid)
