"""Scheduled-task (cron) loop for the agent engine (#12, #39, #53, #69, #90).

Split out of :mod:`server.engine` (CONTRIBUTING.md: no tracked file
over 1000 lines): the Engine class owns turns, the approval gate and
supervision; this mixin owns firing due crons, watching their runs
and recording outcomes, plus the nightly loop entry point. It runs on
an Engine instance, so it reaches ``store``, ``manager`` and the
turn/notify helpers through ``self``.
"""
from __future__ import annotations

import logging
import threading
import time

from . import config
from .notify_verdict import NOTE, parse as _parse_notify

log = logging.getLogger("troubadour.engine")


def _verification_note(run_id):
    return f"\nScheduled verification run #{run_id}." + NOTE


class EngineCronMixin:
    """Fire due crons and record their outcomes (see module docstring)."""

    # -- cron loop ---------------------------------------------------------------------

    def fire_cron(self, uid, cron, triggered_by="scheduler"):
        """Fire one cron occurrence: recorded, engine-sourced, watched.

        gh #69 run history: the cron_runs row opens 'running' and
        the watcher thread closes it with what actually happened.
        Returns the internal chat ID, or None on a conflicting claim.
        """
        chat_id = (self.store.internal_channel(uid, "Scheduled tasks")
                   if hasattr(self.store, "internal_channel")
                   else self.store.assistant_chat(uid))
        # gh #53: the digest may only carry what this cron turn
        # stores - capture the tip before submitting.
        seq0 = self.store.events_last_seq(chat_id)
        phase = cron.get("recovery")
        trigger = phase if phase in ("retry", "recovery") and triggered_by == "scheduler" else triggered_by
        prompt = cron["prompt"]
        if phase == "recovery":
            previous = self.store.cron_recovery_source(uid, cron)
            if not previous:
                return None
            prompt = (
                f"Background recovery for task #{cron['id']}, run #{previous['id']}. "
                f"Outcome {previous['status']}, one retry. Started {previous['started_at']}, "
                f"finished {previous['finished_at']}. The turn failed before any tool or approval. "
                "Diagnose the failed turn. Correct only a transient problem within the original "
                "permissions. Verify by completing the original task once. Never edit the schedule "
                "or expand permission. Only after successful verification end with [verified]. "
                "If unsafe or an owner decision is needed, respond with "
                "[needs-owner] instead of acting. Original task:\n" + prompt)
        run_id = self.store.cron_claim(uid, cron, trigger)
        if run_id is None:
            return None
        settings = self.store.settings_get(uid)
        if not settings.get("base_url") or not settings.get("model"):
            # gh #12: no model, no turn. Submitting anyway wrote the same
            # error into the chat every hour for days; this is one outcome.
            self._finish_cron(uid, cron, run_id, "misconfigured")
            return chat_id
        try:
            kwargs = {"note": _verification_note(run_id)} if phase == "recovery" else {}
            self.submit_user_message(uid, chat_id, prompt,
                                     source="engine",
                                     label="Scheduled task", **kwargs)
        except Exception:  # noqa: BLE001 - gh #90: a submit that raises
            # must not leave the run row 'running' forever (no watcher
            # was started); the turn never ran, so this is a task error.
            log.exception("cron submit failed")
            try:
                self._finish_cron(uid, cron, run_id, "error")
            except Exception:  # noqa: BLE001 - never mask the submit failure
                log.exception("could not close failed cron run")
            return chat_id
        threading.Thread(target=self._watch_cron_run,
                         args=(uid, chat_id, seq0, run_id, cron),
                         daemon=True).start()
        return chat_id

    def _finish_cron(self, uid, cron, run_id, status, unsafe=False):
        message = self.store.cron_complete(cron, run_id, status, config.CRON_TICK_S, unsafe)
        if message:
            self.notify_human(uid, "Scheduled task failed",
                              f"Scheduled task #{cron['id']}, run #{run_id}. {message}")

    def _watch_cron_run(self, uid, chat_id, seq0, run_id, cron=None):
        """Close one cron run row when its turn ends (gh #69).

        Waits for the turn however long it takes (gh #53: no digest is
        harvested from a half-finished turn). The status is the honest
        outcome: error, silent (the turn said nothing, gh #43), or ok —
        which alone also posts the quiet digest.
        """
        while self.is_busy(chat_id):
            time.sleep(0.2)
        evs = self.store.events_after(chat_id, seq0)
        errs = [e for e in evs if e.get("type") == "error"]
        unsafe = any(e.get("type") in ("tool_call", "tool_result", "approval_request") for e in evs)
        if errs:
            # gh #90: an endpoint-down turn is 'unreachable', not a task
            # failure. Never replay a possible external effect.
            from agentcore import errtext
            text = str((errs[0].get("payload") or {}).get("text") or "")
            if errtext.is_endpoint_down(text) and not unsafe:
                self._finish_cron(uid, cron, run_id, "unreachable")
                return
            self._finish_cron(uid, cron, run_id, "error", unsafe)
            return
        from .nightly import _digest_text
        if cron and cron.get("recovery") == "recovery":
            # The sequence snapshot precedes submission. Ignore any earlier
            # answer and reject a second turn sharing this channel.
            starts = [i for i, e in enumerate(evs) if e["type"] == "user_message"]
            text = ""
            if len(starts) == 1:
                start = starts[0]
                origin = evs[start]["payload"]
                if (origin.get("source") == "engine" and origin.get("label") == "Scheduled task"
                        and origin.get("note") == _verification_note(run_id)):
                    _, text = _parse_notify(_digest_text(evs[start + 1:]))
            # A manual Run now can also claim a pending verification.
            # Never let a model verdict override a recorded denial or failure.
            failed = any(
                e["type"] == "interrupted"
                or (e["type"] == "tool_result" and not e["payload"].get("ok"))
                or (e["type"] == "approval_resolved" and e["payload"].get("decision") == "deny")
                for e in evs)
            verified = (not failed and text.rstrip().lower().endswith("[verified]")
                        and "[needs-owner]" not in text.lower())
            status = "ok" if verified else "error"
            self._finish_cron(uid, cron, run_id, status, unsafe and status == "error")
            return
        verdict, text = _parse_notify(_digest_text(evs))
        self._finish_cron(uid, cron, run_id, "ok" if text else "silent")
        if not text:
            return
        if verdict not in ("feed", "urgent"):
            return                     # #38: routine cron stays silent unless explicitly escalated
        # via self.feed_post (the Engine pass-through): it resolves the
        # module-level feed_post in server.engine, which tests patch;
        # a direct import here would bypass that seam.
        self.feed_post(uid, "digest", "Cron summary", text,
                       chat_id=chat_id, important=verdict == "urgent")

    def cron_loop(self, stop: threading.Event) -> None:
        # gh #90: no watcher of this process exists yet, so every run
        # still 'running' belongs to a process that died. Duck-typed
        # like internal_channel: minimal stores (the scripted fake in
        # tests/test_cron_audit.py) need not implement the sweep.
        sweep = getattr(self.store, "cron_runs_close_orphans", None)
        if sweep is not None:
            try:
                interrupted = []
                sweep(interrupted)
                for uid, cid in interrupted:
                    self.notify_human(uid, "Scheduled task failed",
                                      f"Recovery for task #{cid} was interrupted. Check for previous "
                                      "effects in Settings before restarting the task.")
            except Exception:  # noqa: BLE001 - loop must not die
                log.exception("cron orphan sweep failed")
        while not stop.wait(config.CRON_TICK_S):
            if not config.CRON_ENABLED:
                continue
            try:
                for cron in self.store.crons_due(time.time()):
                    # gh #39: a paused user's due occurrence is skipped
                    # (next_run still advances, so unpausing does not
                    # replay a backlog of missed runs at once).
                    if not self.store.paused(cron["user_id"]):
                        self.fire_cron(cron["user_id"], cron)
                        continue
                    if cron.get("recovery"):
                        continue  # keep the pending retry due until the owner resumes
                    self.store.cron_mark_run(cron["id"], cron["cron"])
                    if cron.get("once"):
                        # gh #11: a one-off fires this once (also when it
                        # came due while the server was down), then is off
                        self.store.cron_update(cron["user_id"], cron["id"],
                                               active=False)
            except Exception:  # noqa: BLE001 - loop must not die
                log.exception("cron pass failed")

    def nightly_loop(self, stop: threading.Event) -> None:
        from . import nightly as _nightly
        _nightly.nightly_loop(stop)
