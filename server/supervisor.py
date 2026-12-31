"""Project supervision: an uncapped worker, and a manager who decides.

A project is long work with a spec. Two agents are involved:

* The **worker** is the project's own hidden chat. The engine wakes it for
  one supervision check after another, with no turn, output or time cap: it
  works until it claims the spec is met or needs something it does not
  have.
* The **manager** is the chat that created the project (the main agent). It
  is woken when a stint ends -- the worker claims done or asks for input --
  and it decides: submit the project
  to the stakeholder (``project.submit``), send the worker out again with a
  note and, if it wants, more room (``project.note``), or stop it. The
  manager never declares a project done: the owner, the stakeholder, does.
  A submission waits in ``stakeholder_review``; they accept it (``done``) or
  send it back with their own words, and the manager picks it up again.
  ``cancelled`` (somebody stopped it) and ``failed`` (the infrastructure
  could not run it) also end one.

The worker's own ``[project: done]`` is therefore a claim, not a result: it
parks the project in ``review`` and the manager checks it against the spec.

This is a mixin of :class:`server.engine.Engine`; it reaches the store, the
event log and the turn machinery through ``self``.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import time

from agentcore import client, llm_gate
from . import acceptance, account_jobs, config, project_attention, project_brief, quiet, work_cycle_engine
from .feed import feed_post
from .project_periodic import PeriodicReviewer, _safe as _safe_project_error

log = logging.getLogger("troubadour.engine")


def _stop_notice(reason: str) -> str:
    """Manager-stopped project notice with exactly one terminal period."""
    why = str(reason or "").strip()[:600].rstrip(".").rstrip()
    return ("Your agent stopped this project"
            + (f": {why}" if why else " (it gave no reason)") + ".")


#: gh #72: the machine verdict line a project supervision turn ends on.
_VERDICT = re.compile(r"\[project:\s*(done|needs-input|continue)\]")

#: How a worker's stint ended, as the manager is told. ``{..}`` fields come
#: from the project row.
_REASON = {
    "done-claimed": (
        "The worker says the spec is satisfied. That is a claim, not a "
        "result: check the work yourself against the spec (read the "
        "files, run the checks in the sandbox) before you accept it."),
    "changes-requested": (
        "The stakeholder (the owner) reviewed what you submitted and "
        "asked for changes. In their words: {stakeholder_note}\n"
        "This is their decision, not a defect report to argue with: "
        "work out what it means for the spec and the checklist, send the "
        "worker out with project.note, and submit again with fresh "
        "evidence when it is met. If their words are unclear, ask them "
        "here."),
    "needs-input": (
        "The worker cannot go further without something it does not "
        "have. Answer it yourself if you can; ask the user here if the "
        "decision is theirs."),
}


class _LeaveMissing(dict):
    """A mapping for ``str.format_map`` that leaves unknown fields literal.

    ``_REASON`` templates are formatted with project rows; a future
    reason whose template names a field the row lacks must not turn a
    notification into an unhandled ``KeyError`` inside the announce
    path. Unknown fields stay as ``{name}`` in the text instead.
    """

    def __missing__(self, key):
        return "{" + key + "}"

#: A status card about the same project is not posted again within this many
#: seconds: a stint that ends the same way every time is one fact, not a ticker.
_CARD_REPEAT_S = 6 * 3600
_TRUNC_RE = re.compile(r"\n?\[truncated:[^\]]*\]\s*$")


def _norm(report: str) -> str:
    """A report with its verdict line, truncation note, case and spacing removed."""
    text = _TRUNC_RE.sub("", report or "")
    text = _VERDICT.sub("", text).lower()
    return " ".join(text.split())


def same_report(a: str, b: str) -> bool:
    """True when two stint reports say the same thing (>= 90% alike)."""
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.9


def _event_chars(kind: str, payload: dict) -> int:
    """What one stored event adds to a project's output counters
    (``spent_chars``, ``stint_chars``): assistant text, plus tool calls and
    results as stored. A measure for the ledger, never a limit.
    """
    if kind == "assistant_message":
        return len(str((payload or {}).get("text") or ""))
    if kind in ("tool_call", "tool_result", "card"):
        return len(json.dumps(payload or {}, default=str))
    return 0


def _worker_retry_delay(streak: int) -> int:
    """Space repeated failed checks using existing background pacing (#627).

    Never delay a successful check or impose a retry count. Bound the shift
    before exponentiating, even if a project has failed for years.
    """
    first = max(1, config.PROJECT_TICK_S, config.BACKGROUND_BACKOFF_S)
    ceiling = max(first, config.BACKGROUND_BACKOFF_MAX_S)
    return min(ceiling, first * 2 ** min(streak - 1, ceiling.bit_length()))


class ProjectSupervisor:
    """The supervision loop, the worker's turn, the manager's review."""

    # -- the loop ---------------------------------------------------------------

    def project_loop(self, stop: threading.Event) -> None:
        """Wake every PROJECT_TICK_S and launch due supervision checks.

        The loop never runs a turn itself: a due project gets one
        tick, and a tick launches and returns (blocker B1 -- one
        long project cannot starve the scheduler or the other
        projects). It also retries any manager notice that could not
        be delivered when the stint ended (the account was paused).
        """
        reviewer = PeriodicReviewer(self)
        while not stop.wait(config.PROJECT_TICK_S):
            if not config.PROJECT_ENABLED:
                continue
            try:
                broker = getattr(self.manager, "desktop_broker", None)
                if broker is not None:
                    broker.reclaim_idle(self.manager)
                reviewer.tick(stop)
                for row in self.store.project_due(time.time()):
                    self._project_tick(row)
            except Exception:  # noqa: BLE001 - loop must not die
                log.exception("project supervision pass failed")
            try:
                for row in self.store.project_review_pending():
                    self._project_notify(row["id"])
            except Exception:  # noqa: BLE001 - loop must not die
                log.exception("project review notices failed")

    def _project_tick(self, row: dict) -> None:
        """Launch one supervision check for a due project, return.

        The chat's turn slot is claimed synchronously here, so "the
        tick submitted" is a fact the instant the tick returns, not a
        race against the thread scheduler.
        """
        pid = row["id"]
        if self.store.paused(row["user_id"]):
            # gh #39: a paused account's due check is deferred a tick.
            self.store.project_set(
                pid, {"next_check_at": time.time() + config.PROJECT_TICK_S})
            return
        with self._project_lock:
            if pid in self._project_live:
                return
            self._project_live.add(pid)
        chat_id = row["chat_id"]
        with self._lock:
            self._busy.add(chat_id)
            self._stops[chat_id] = threading.Event()
        seq0 = self.store.events_last_seq(chat_id)
        threading.Thread(target=self._project_turn,
                         args=(row, seq0, threading.Event()),
                         daemon=True).start()

    # -- the worker's turn ------------------------------------------------------

    def _project_prompt(self, p: dict, brief=None) -> str:
        """The persisted worker instruction. Current brief content rides separately."""
        if brief is None:
            brief = project_brief.read(p["user_id"], p["id"])
        briefing = "" if brief["text"] else project_brief.bootstrap(p["id"])
        cycle_ctx = work_cycle_engine.worker_cycle_context(self.store, p)
        return (
            f"Supervision check {p['stint_checks'] + 1} in stint "
            f"{p['stint']} of your project (id {p['id']}).\n"
            f"Title: {p['title']}\nSpec: {p['spec']}\n"
            f"{briefing}{cycle_ctx}\n"
            "Your manager is told when your stint ends and decides what "
            "happens next.\n"
            "Continue the work toward the spec with your tools. If a "
            "step needs an approval nobody can give right now, say "
            "what you need instead of retrying it.\n"
            "End your reply with exactly one line, chosen from:\n"
            "[project: done] you believe the spec is fully satisfied; "
            "say what you made and how it can be checked (paths, "
            "commands), because your manager verifies it and may send "
            "you back\n"
            "[project: continue] keep supervising later\n"
            "[project: needs-input] you cannot proceed without your "
            "manager or the user")

    def _project_gate(self, user_id, chat_id, tool, class_, args,
                      purpose, blocked: threading.Event) -> str:
        """Unattended approval: record, tell, deny (blocker B4).

        Nobody watches a project transcript at 3am. The request is
        stored as an approval and pushed to the Feed exactly like the
        attended gate, but the turn is never parked on an event no
        one will resolve: the model is denied, and the supervision
        instruction has told it to ask instead of retrying.
        """
        blocked.set()
        approval_id = self.store.approvals_create(
            user_id, chat_id, tool, class_, args, purpose)
        feed_post(user_id, "needs_you", f"Approval needed: {tool}",
                  purpose, chat_id=chat_id, important=True,
                  ref_id=approval_id)
        self.emit(chat_id, "approval_request",
                  {"approval_id": approval_id, "tool": tool,
                   "class": class_, "args": args, "purpose": purpose})
        return "deny"

    def _project_turn(self, row: dict, seq0: int,
                      blocked: threading.Event) -> None:
        """Run one supervision turn for one project, then classify it.

        A late verdict cannot overwrite a cancelled, accepted or reviewed
        ledger.
        """
        pid, uid, chat_id = row["id"], row["user_id"], row["chat_id"]
        preempted = False
        completed = False
        failure = None
        main, cfg = {}, {}
        try:
            p = self.store.project_get(pid)
            if p is None or p["status"] in ("cancelled", "done",
                                            "review", "stakeholder_review"):
                return
            from agentcore.project_model import worker_route, refresh_worker_route
            try:
                main = self._cfg(uid)
                cfg = worker_route(main, p, self.store)
            except ValueError as exc:
                # A routing setting that lacks its endpoint is a
                # configuration problem, not a broken project: defer the
                # check with a visible reason so fixing Settings resumes it.
                message = str(exc) or "Project worker routing is unavailable"
                self._note_project_config_failure(pid, chat_id, message)
                failure = _safe_project_error(message, main)
                return
            if not cfg["base_url"] or not cfg["model"]:
                self._project_fail(p, "set the LLM base URL and model "
                                      "in Settings")
                return
            try:
                self.manager.ensure(uid)
            except Exception as ensure_exc:  # noqa: BLE001
                self._project_fail(
                    p, f"The sandbox could not start: {ensure_exc}"[:300])
                return
            if not self.store.project_begin_turn(
                    pid, p["checks"] + 1, p["started_at"] or time.time()):
                # gh #72: the stop landed between the tick and this
                # launch; cancelled wins and the turn never starts.
                return
            from .specialists import prepare
            cfg["_stop"] = self._stops.get(chat_id)
            try:
                failures = prepare(self.store, p, cfg)
            except llm_gate.Preempted:
                preempted = True
                return
            if failures:
                self._note_specialist_failures(pid, chat_id, failures)
            if cfg["_stop"] and cfg["_stop"].is_set():
                return
            brief = project_brief.read(uid, pid)
            prompt = self._project_prompt(p, brief)
            cfg["_project_brief"] = project_brief.context(brief)
            self.emit(chat_id, "user_message",
                      {"text": prompt, "source": "engine",
                       "label": "Project supervision",
                       # gh #72: this row is the project chat's turn
                       # boundary -- the fold cuts its supervision
                       # arcs here, the one machine turn that owns
                       # its chat.
                       "turn_boundary": True})
            from agentcore.loop import run_turn
            # The turn's own Stop signal: without it Stop, project.stop and
            # project.submit could never interrupt a running worker.
            stop_ev = self._stops.get(chat_id)
            cfg["_stop"] = stop_ev
            cfg["_project"] = pid
            cfg["_project_model_refresh"] = lambda: refresh_worker_route(main, p, self.store)
            cfg["_awaiting_answer"] = lambda: self.store.project_awaiting_answer(pid)
            cfg["_completed_round"] = lambda: self.store.project_supervision_finish_round(
                uid, pid, chat_id)
            cfg["_project_guidance"] = lambda: self.store.project_supervision_guidance(
                uid, pid, chat_id)
            cfg["_priority"] = "background"
            cfg["_desktop_role"] = "worker"
            cfg["_desktop_holder"] = f"project:{pid}:worker"

            def emit(t, pl):
                nonlocal failure
                if t == "error":
                    # run_turn also reports terminal refusals by event and
                    # return rather than raising. Specialist errors above
                    # this wrapper are advisory; they must not count.
                    failure = _safe_project_error(pl.get("text"),
                                                  dict(cfg, _redact_main_key=main.get("api_key")))
                    pl = dict(pl, text=failure)
                self.emit(chat_id, t, pl)

            try:
                run_turn(uid, chat_id, prompt, store=self.store,
                         sandbox=self.manager, cfg=cfg, emit=emit,
                         gate=lambda tool, cls, args, purpose:
                         "allow_once" if tool in ("project.brief.write", "project.todo_report") else
                         self._project_gate(uid, chat_id, tool, cls, args,
                                            purpose, blocked))
                completed = not (stop_ev and stop_ev.is_set())
            except llm_gate.Preempted:
                # gh #99: a live user request took the slot. Not a
                # failure and not a Stop: no error event, and the
                # turn is requeued at the front of the queue below.
                # Completed tool results stay stored; the re-run
                # resumes from them.
                preempted = True
                log.info("project %s turn preempted for a live user "
                         "request", pid)
        except Exception as exc:  # noqa: BLE001 - report every failure
            failure = _safe_project_error(repr(exc),
                                          dict(cfg, _redact_main_key=main.get("api_key")))[:400]
            if isinstance(exc, client.LLMError):
                log.warning("project turn failed: %s", failure)
            else:
                log.exception("project turn failed")
            try:
                self.emit(chat_id, "error", {"text": failure})
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                self._finish_project(row, seq0, blocked,
                                     failure=failure, completed=completed)
                if preempted:
                    self._requeue_preempted(row)
            finally:
                broker = getattr(self.manager, "desktop_broker", None)
                if broker is not None:
                    broker.release_holder(uid, f"project:{pid}:worker")
                self._release(chat_id)
                with self._project_lock:
                    self._project_live.discard(pid)
            try:
                # Only a turn that parked the project in review has
                # anything to say; the claim makes this exactly-once.
                self._project_notify(pid)
            except Exception:  # noqa: BLE001 - the loop retries
                log.exception("project review notice failed")

    def _note_project_config_failure(self, pid: int, chat_id: int,
                                     message: str) -> None:
        """Show one visible note per distinct routing configuration error."""
        with self._project_lock:
            warned = getattr(self, "_project_config_warned", None)
            if warned is None:
                warned = set()
                self._project_config_warned = warned
            key = (pid, message)
            if key in warned:
                return
            warned.add(key)
        self.emit(chat_id, "error", {
            "text": f"Project worker routing unavailable: {message}. "
                    "Fix Settings; the project will retry.",
            "action": "settings",
        })

    def _note_specialist_failures(self, pid: int, chat_id: int,
                                  failures: list[dict]) -> None:
        """Tell the project transcript that a draft was skipped.

        The turn still runs with no draft for that task. A repeated
        failure for the same task revision is not re-announced, so a
        persistent provider problem leaves one visible note instead of
        an error on every supervision check.
        """
        fresh = []
        with self._project_lock:
            warned = getattr(self, "_specialist_warned", None)
            if warned is None:
                warned = set()
                self._specialist_warned = warned
            for failure in failures:
                key = (pid, failure["task"], failure.get("version"), failure["error"])
                if key not in warned:
                    warned.add(key)
                    fresh.append(failure)
        if not fresh:
            return
        text = "; ".join(
            f"{f['task']}: {f['error'][:160]}" for f in fresh[:5]
        )[:500]
        self.emit(chat_id, "error",
                  {"text": f"Specialist draft unavailable ({text}); "
                           "continuing without it."})

    def _requeue_preempted(self, row: dict) -> None:
        """gh #99: a preempted turn goes back to the front of the queue.

        The turn produced no verdict, so it does not count as a check;
        its next check is due now. Completed tool results stay stored, so the re-run
        resumes from them. The settle is conditional on the project
        still running: a stop, accept or review that landed meanwhile
        wins, and a late requeue never revives it.
        """
        pid = row["id"]
        cur = self.store.project_get(pid)
        if cur is None or cur["status"] not in ("queued", "running"):
            return
        self.store.project_settle(pid, {
            "checks": max(0, (cur["checks"] or 0) - 1),
            "stint_checks": max(0, (cur["stint_checks"] or 0) - 1),
            "next_check_at": 0,
        })

    def _project_fail(self, p: dict, error: str) -> None:
        """The infrastructure could not run the project (gh #72).

        ``failed`` is for what nobody inside the project can
        fix -- no model endpoint, no sandbox -- and it tells the user.
        A manager's note after the fix starts the project again.
        """
        self.store.project_set(
            p["id"], {"status": "failed", "error": error,
                      "next_check_at": 0, "finished_at": time.time()})
        self._announce_transition(p, "failed", error)
        log.info("project %s failed: %s", p["id"], error)

    def _finish_project(self, p0: dict, seq0: int, blocked: threading.Event,
                        *, failure=None, completed=True) -> None:
        """Classify one supervision turn into the ledger.

        The verdict line says what the worker believes; it never ends
        the project. ``done`` and ``needs-input`` park it in review for
        the manager. A blocked approval parks it ``waiting``: the user
        has something to decide, and ticking again cannot decide it.
        Failed turns retain their error and defer the next check; a
        successful continue makes the next check due at once.
        Spent is measured from what the turn stored (assistant
        text plus tool frames). Every write is conditional on the project still
        being live: a stop or a submission outvotes any late verdict.
        """
        pid = p0["id"]
        cur = self.store.project_get(pid)
        if cur is None or cur["status"] in ("cancelled", "failed",
                                            "done", "review",
                                            "stakeholder_review"):
            return
        spent, final, saw_final = 0, "", False
        for ev in self.store.events_after(p0["chat_id"], seq0):
            pl = ev["payload"] or {}
            spent += _event_chars(ev["type"], pl)
            if ev["type"] == "assistant_message":
                txt = str(pl.get("text") or "")
                if txt:
                    # Any assistant text (including a harness note such as
                    # "Waiting for the project manager.") means the turn
                    # produced output; only worker text sets the verdict.
                    saw_final = True
                    if not pl.get("harness"):
                        final = txt
        m = _VERDICT.search(final)
        verdict = m.group(1) if m else "continue"
        report = final or (cur["last_report"] or "")
        fields: dict = {"spent_chars": cur["spent_chars"] + spent,
                        "stint_chars": cur["stint_chars"] + spent,
                        "last_report": report}
        review = None
        if completed and not failure:
            fields.update({"failure_streak": 0, "error": None})
        if blocked.is_set():
            fields.update({"status": "waiting", "next_check_at": 0})
        elif failure:
            streak = cur["failure_streak"] + 1
            fields.update({"status": "running", "failure_streak": streak,
                           "error": failure,
                           "next_check_at": time.time() + _worker_retry_delay(streak)})
        elif verdict == "done":
            review = "done-claimed"
        elif verdict == "needs-input":
            review = "needs-input"
        else:
            # A turn that produced no assistant text failed (endpoint down,
            # cooling off, no content): re-checking on the next tick would
            # re-emit the same error every PROJECT_TICK_S. Defer instead.
            fields.update({"status": "running",
                           "next_check_at": time.time()
                           + (0 if saw_final
                              else config.BACKGROUND_BACKOFF_MAX_S)})
        if review:
            # "same report" is about the worker's own words: a stint where it
            # said nothing new (or nothing at all) is not evidence either way
            same = bool(final) and same_report(final,
                                               cur.get("prev_report") or "")
            stall = (cur["stall_count"] + 1 if same
                     else cur["stall_count"] if not final else 0)
            fields.update({"status": "review", "review_reason": review,
                           "next_check_at": 0, "notified_at": 0,
                           "stall_count": stall})
        if self.store.project_settle(pid, fields) and review:
            self._announce_transition(self.store.project_get(pid), "review")

    # -- telling the human ------------------------------------------------------

    def _announce_transition(self, p: dict, transition: str, text: str = "") -> None:
        """Route the owner's notice from the transition that produced it."""
        if transition == "review":
            self._announce_review(p)
            return
        chat = self._manager_chat(p)
        if transition == "accepted" and (self.hub.count(chat) or self.hub.count(p["chat_id"])):
            return
        title, kind = {
            "failed": ("Project failed", "needs_you"),
            "stopped": ("Project stopped", "needs_you"),
            "submitted": ("Ready for your review", "needs_you"),
            "accepted": ("Project accepted", "digest"),
        }[transition]
        self.notify_human(p["user_id"], f"{title}: {p['title']}", text, chat_id=chat, kind=kind)

    def notify_human(self, user_id: int, title: str, body: str,
                     chat_id: int | None = None, important: bool = True,
                     kind: str = "needs_you", ref_id=None,
                     once_per_s: float = 0, deliver_at=None):
        """The one door from background work to a person.

        It is a notification, not Feed content: it is stored (the phone's
        notification check reads it, and a card composed inside the quiet
        window is held until it ends, gh #67) and it appears as a notice in
        the chat it concerns -- the project's manager chat, else the main
        one -- never in the Feed tab, which holds researched posts only.
        The proactive dial still decides whether it exists (``important``
        is what survives "only important").
        """
        now = time.time()
        if once_per_s and self.store.feed_title_since(user_id, title,
                                                      now - once_per_s):
            return None          # said already; a status is not a ticker
        if deliver_at is None:
            settings = self.store.settings_get(user_id)
            deliver_at = (quiet.window_end(settings, now)
                          if quiet.within(settings, now) else None)
        row = feed_post(user_id, kind, title, str(body),
                        chat_id=chat_id, important=important,
                        ref_id=ref_id, deliver_at=deliver_at)
        if row:
            target = chat_id or self.store.assistant_chat(user_id)
            self.emit(target, "notice", {"feed_id": row["id"], "kind": kind,
                                         "title": title,
                                         "text": str(body),
                                         "important": bool(important)})
        return row

    def _announce_review(self, p: dict) -> None:
        """The deterministic floor beneath the manager's judgement.

        A project entering review always wakes the manager (that is its
        job). These three also reach the person, because nobody should
        have to ask a model whether they qualify: the worker needs
        something the manager may not have, or stint after stint ends on
        the same report.
        And any transition while nobody is looking at the manager's chat or
        the project's own always reaches the person (under their dial):
        someone away should learn the stint ended without having to ask.
        When only the worker's chat is being viewed, a short independent
        decision can surface a milestone to the unwatched originating chat.
        """
        chat = self._manager_chat(p)
        told = 0
        if p["review_reason"] == "needs-input":
            told += 1
            self.notify_human(p["user_id"], f"Project needs you: {p['title']}",
                              (p["last_report"] or p["spec"])[:300], chat_id=chat)
        if p["stall_count"] >= 1:
            told += 1
            self.notify_human(
                p["user_id"], f"Project stalled: {p['title']}",
                f"{p['stall_count'] + 1} stints in a row ended with the worker "
                "saying the same thing, so it may not be getting anywhere. "
                f"Its words: {(p['last_report'] or '')[:200]!r}",
                chat_id=chat, once_per_s=_CARD_REPEAT_S)
        if told or self.hub.count(chat):
            return
        if self.hub.count(p["chat_id"]):
            account_jobs.spawn(f"project-attention:{p['id']}", p["user_id"],
                               self._consider_project_update, p, chat)
            return
        # gh #8 rule 3: with nobody watching either chat, the stint
        # ending is itself worth one card -- someone away should learn
        # it ended without having to ask. The deterministic floor above
        # already covered needs-input and stall, so this is
        # only the routine remainder (a done claim), told with
        # the reason's own first sentence and the worker's words.
        # #38's "invisible by default" still holds wherever someone is
        # watching: this branch is reached only when nobody is.
        if p.get("review_reason") == "changes-requested":
            self.notify_human(
                p["user_id"], f"Project update: {p['title']}",
                f"Stint {p['stint']} ended after requested changes. "
                f"{(p['last_report'] or '')[:200]}".strip(),
                chat_id=chat, kind="digest")
            return
        # The generic branch formats the reason's template with the
        # project row. format_map with _LeaveMissing keeps a future
        # template naming a field the row lacks from raising KeyError
        # here (the changes-requested guard above already returns, but
        # this branch must not depend on that ordering alone).
        why = _REASON.get(p.get("review_reason") or "done-claimed",
                          _REASON["done-claimed"]).format_map(_LeaveMissing(p))
        # First sentence only. A template with no ". " separator is one
        # sentence already, so do not append a second period.
        why = why.split(". ", 1)[0]
        if not why.endswith("."):
            why += "."
        self.notify_human(
            p["user_id"], f"Project update: {p['title']}",
            f"Stint {p['stint']} ended: {why} "
            f"{(p['last_report'] or '')[:200]}".strip(),
            chat_id=chat, kind="digest")

    def _consider_project_update(self, p: dict, chat: int) -> None:
        verdict = project_attention.decide(self._cfg(p["user_id"]), p)
        if verdict is None or self.hub.count(chat) or self.store.paused(p["user_id"]):
            return
        current = self.store.project_get(p["id"])
        if not current or current["stint"] != p["stint"] or current["status"] != "review":
            return
        text, important = verdict
        self.notify_human(p["user_id"], f"Project update: {p['title']}", text,
                          chat_id=chat, kind="digest", important=important)

    # -- the manager ------------------------------------------------------------

    def _manager_chat(self, p: dict) -> int:
        """The chat that manages this project, else the account's main one."""
        chat = p.get("manager_chat_id")
        if chat and self.store.chat_get(p["user_id"], chat) is not None:
            return int(chat)
        return self.store.assistant_chat(p["user_id"])

    def _project_notify(self, pid: int) -> None:
        """Wake the manager with the report of a stint that just ended.

        The notice is claimed first, atomically, so the worker thread
        and the loop's retry pass can never deliver it twice. A paused
        account is told nothing and keeps its pending notice: the loop
        delivers it after the account resumes.
        """
        p = self.store.project_get(pid)
        if p is None or p["status"] != "review" or p["notified_at"]:
            return
        if self.store.paused(p["user_id"]):
            return
        if not self.store.project_claim_notice(pid, time.time()):
            return
        try:
            self.submit_user_message(
                p["user_id"], self._manager_chat(p),
                self._review_message(p), source="engine",
                label="Project report")
        except Exception:
            self.store.project_set(pid, {"notified_at": 0})
            raise

    def _review_message(self, p: dict) -> str:
        """What the manager is told when a stint ends."""
        why = _REASON.get(p["review_reason"] or "done-claimed",
                          _REASON["done-claimed"])
        lines = [
            f"Project {p['id']} \"{p['title']}\" is waiting for your "
            f"decision (stint {p['stint']}).",
            why.format(**p), "",
            f"The owner's ask, in their words: {p['ask'] or '(not recorded)'}",
            f"Spec: {p['spec']}",
            f"Worker's report this stint: {p['last_report'] or '(none)'}"]
        if p.get("prev_report"):
            lines.append("Worker's report from the previous stint: "
                         f"{p['prev_report']}\n(If the two say the same "
                         "thing, nothing is moving.)")
        if p["stall_count"]:
            lines.append(f"STALLED: {p['stall_count'] + 1} stints in a row "
                         "ended on the same report.")
        cs = acceptance.parse_criteria(p.get("criteria"))
        if cs:
            lines.append("The checklist you committed to (origin in brackets):\n"
                         + "\n".join(f"{i}. [{c['origin']}] {c['text']}"
                                     for i, c in enumerate(cs, 1)))
        can_read_worker = bool(
            self.store.settings_get(p["user_id"]).get("cross_chat_reads", 1))
        if can_read_worker:
            inspect_line = (
                f"Inspect what the worker ran with project.evidence {p['id']} "
                f"(worker chat {p['chat_id']}; use chat.read_at for full "
                "messages when a report is truncated).")
        else:
            inspect_line = (
                "Blind spot: cross_chat_reads is off in Settings, so you "
                "cannot read the worker's transcript or call project.evidence "
                "to see what it ran. Do not rely on the worker's report alone "
                "— inspect the workspace files and re-run the checks/tests "
                "yourself in the sandbox before deciding or calling "
                "project.submit.")
        lines += [
            f"Work so far: {p['checks']} checks over {p['stint']} "
            f"stint(s), {p['spent_chars']} characters of worker output.",
            inspect_line,
            "",
            "Decide, with the project tools:",
            f"- project.submit {p['id']}: hands it to the stakeholder to accept "
            "or send back (you never declare it done). Needs summary, evidence (the checks "
            "YOU ran in this turn, named as the commands or files you "
            "ran them on) and not_done (what remains, measured against the "
            "owner's ask, not only the spec)"
            + (" and verdicts (one {n, verdict: met|unmet, how} per "
               "checklist item)" if cs else "")
            + ". An independent reader checks the evidence against the "
            "ask and the spec before it lands.",
            f"- project.note {p['id']}: tell the worker what is missing "
            "or what to do differently. It starts a fresh stint.",
            f"- project.stop {p['id']}: abandon it.",
            "If the decision is the user's, ask them here. The project "
            "stays in review until you act."]
        return "\n".join(lines)

    def project_note(self, row: dict, text: str, ask_more=None,
                     criteria=None) -> tuple[bool, str]:
        """The manager speaks to the worker (the project.note tool).

        The note is stored in the worker's transcript flagged ``keep``,
        so it stays in the worker's context. A parked project (waiting,
        in review, or failed) starts a fresh stint; a live one just hears
        it. New work for the same body of work also lands
        here: a project that is done, or with the stakeholder, picks up
        again, with the owner's further words (``ask_more``) and new
        checklist entries added so that work is held to what they said.
        """
        if row["status"] == "cancelled":
            return False, (f"project {row['id']} is cancelled; "
                           "it takes no more notes")
        if ask_more or criteria:
            self.store.project_extend(row["id"], ask_more, criteria)
        self.emit(row["chat_id"], "user_message",
                  {"text": str(text), "source": "engine",
                   "label": "Project note", "keep": True})
        if row["status"] in ("waiting", "review", "failed", "done",
                             "stakeholder_review"):
            self.store.project_new_stint(row["id"], time.time())
            return True, (f"note delivered; project {row['id']} starts "
                          "a fresh stint")
        return True, f"note delivered to project {row['id']}"

    def project_submit(self, row: dict, summary: str, evidence=None,
                       not_done: str = "", chat_id: int | None = None,
                       verdicts=None) -> tuple[bool, str]:
        """The manager submits the project for the stakeholder's review.

        The manager never declares a project done: the owner does. What it
        can do is propose, and the proposal has to be earned (see
        :mod:`server.acceptance`): evidence the manager produced in its own
        turn, an independent reader that finds nothing the evidence fails to
        show (one objection refuses once), and a ``not_done`` statement that
        travels to the owner. The project then waits in ``stakeholder_review``
        and the owner is told; a worker turn still running is stopped, and
        its late verdict cannot undo the submission.
        """
        pid, uid = row["id"], row["user_id"]
        if row["status"] in ("done", "cancelled", "failed",
                             "stakeholder_review"):
            return False, (f"project {pid} is {row['status']}; there is "
                           "nothing to submit")
        ok_cycle, why_cycle = work_cycle_engine.verify_ready_for_submit(self.store, row)
        if not ok_cycle:
            return False, why_cycle
        not_done = str(not_done or "").strip()
        if len(not_done) < 8:
            return False, ("not_done is required: say what remains undone, "
                           "measured against the owner's ask and not only the "
                           "spec (if truly nothing, say why nothing remains)")
        criteria = acceptance.parse_criteria(row.get("criteria"))
        graded: list[dict] = []
        if criteria:
            graded, why = acceptance.check_verdicts(criteria, verdicts)
            if graded is None:
                return False, why
        cited = acceptance.as_list(evidence)
        if not cited:
            return False, ("evidence is required: name the checks you ran "
                           "yourself in this turn (the commands or the files "
                           "you inspected). A worker's report is not evidence")
        checks = acceptance.checks_run(
            acceptance.turn_events(self.store, chat_id or self._manager_chat(row)))
        matched, missing = acceptance.match(cited, checks)
        if missing:
            return False, ("these cited checks do not appear as tool calls in "
                           "your current turn: " + "; ".join(missing)
                           + ". Run them now, then call project.submit again")
        from agentcore import client
        from agentcore.loop import subagent_cfg
        detail = acceptance.evidence_detail(matched)
        objection = acceptance.read(
            client.chat, subagent_cfg(self._cfg(uid),
                                      allow_main_fallback=False),
            row, detail)
        prior = row.get("audit_objection") or ""
        cyc_open = self.store.cycle_latest(pid)
        if objection and cyc_open is not None:
            self.store.project_set(pid, {"audit_objection": objection})
            return False, (
                "an independent reader found a substantive unmet objection: "
                f"{objection} — managed work cycles cannot bypass unresolved "
                "objections via repeated submission; address it with fresh "
                "evidence and pass final_review first."
            )
        if objection and not prior:
            self.store.project_set(pid, {"audit_objection": objection})
            return False, ("an independent reader, given only the ask, the "
                           "spec and what your checks printed, found this "
                           f"unmet: {objection} Address it (run the check or "
                           "do the work), then call project.submit again; a "
                           "second attempt is submitted with the objection "
                           "recorded.")
        note = ""
        if objection:
            note = f"Open objection from the independent reader: {objection}"
        elif objection is None:
            note = "The independent check could not run (model unreachable)."
        summary = str(summary or "").strip()
        lines = acceptance.provenance_lines(row, graded) if criteria else (
            ["No checklist was recorded for this project, so there is "
             "nothing to hold this proposal to but your agent's own word."]
            if row.get("ask") else [])
        if note:
            lines.append(note)
        proposal = {"summary": summary or row["last_report"] or "",
                    "not_done": not_done, "evidence": cited, "notes": lines,
                    "verdicts": graded, "evidence_detail": detail,
                    "submitted_at": time.time()}
        sub_row = self.store.project_submit(pid, proposal, time.time())
        if sub_row is None:
            return False, (f"project {pid} is {row['status']}; there is "
                           "nothing to submit")
        cyc = self.store.cycle_latest(pid)
        if cyc is not None:
            self.store.cycle_set_status(cyc["id"], "submitted")
        if summary:
            self.store.project_set(pid, {"last_report": summary})
        self.stop(uid, row["chat_id"])
        body = [proposal["summary"], f"Not done: {not_done}", *lines,
                "Evidence: " + "; ".join(cited)]
        self._announce_transition(
            row, "submitted", "Your agent says this is ready. It is yours to "
            "accept or send back.\n" + "\n".join(b for b in body if b))
        return True, (f"project {pid} submitted for stakeholder review: the "
                      "owner decides whether it is done, and may send it "
                      "back with changes")

    def project_decide(self, user_id: int, pid: int, decision: str,
                       note: str = ""):
        """The stakeholder's decision; asking for changes wakes the manager.

        Returns the row, or None when it is not the owner's project in a
        state that takes the decision.
        """
        row = self.store.project_decide(user_id, pid, decision, note,
                                        time.time())
        if row is not None:
            self.store.cycle_mark_stakeholder_decision(pid, decision, note)
            if decision == "changes":
                self._project_notify(pid)
            else:
                broker = getattr(self.manager, "desktop_broker", None)
                if broker is not None:
                    broker.release_project(user_id, pid, sandbox=self.manager)
                self._announce_transition(row, "accepted", (row["last_report"] or "")[:300])
        return row


    def project_stop(self, row: dict, by: str = "user",
                     reason: str = "") -> tuple[bool, str]:
        """Stop a live project for good; say so when the manager did it.

        A person stopping their own project needs no card; the manager
        stopping one does, because nobody else knows it happened, and the
        card says why in the agent's own words.
        """
        if row["status"] in ("done", "cancelled"):
            return False, f"project {row['id']} is already {row['status']}"
        if by != "user" and row["status"] == "stakeholder_review":
            return False, (f"project {row['id']} is with the stakeholder for "
                           "review; only they can stop it")
        self.store.project_set(row["id"], {"status": "cancelled",
                                           "next_check_at": 0,
                                           "finished_at": time.time()})
        cyc = self.store.cycle_latest(row["id"])
        if cyc is not None and cyc["status"] not in ("accepted", "cancelled"):
            self.store.cycle_set_status(cyc["id"], "cancelled")
        broker = getattr(self.manager, "desktop_broker", None)
        if broker is not None:
            broker.release_project(row["user_id"], row["id"], sandbox=self.manager)
        self.stop(row["user_id"], row["chat_id"])
        if by != "user":
            self._announce_transition(
                row, "stopped",
                _stop_notice(reason))
        return True, f"project {row['id']} stopped"

    def _tell_project(self, proj: dict, row: dict, decision: str) -> None:
        """Put a person's answer where the parked project will read it.

        The unattended gate denied the call and parked the project; the
        decision arrives later with nobody waiting. It lands in the
        project's own transcript as an engine note (the project.note
        shape, kept in context) and a waiting project is queued to
        check again.
        """
        tool = row["tool"]
        if decision == "deny":
            text = (f"The user denied {tool} (approval #{row['id']}). Do "
                    "not retry it: choose another approach, or report "
                    "[project: needs-input].")
        else:
            text = (f"The user approved {tool} (approval #{row['id']}) as "
                    "a standing permission. Retry it now.")
        self.emit(proj["chat_id"], "user_message",
                  {"text": text, "source": "engine",
                   "label": "Approval decision", "keep": True})
        if proj["status"] == "waiting":
            self.store.project_set(proj["id"], {"status": "queued",
                                                "next_check_at":
                                                time.time()})
