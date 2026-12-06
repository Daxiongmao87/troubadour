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
from .notify_verdict import parse as _parse_notify

log = logging.getLogger("troubadour.engine")


class EngineCronMixin:
    """Fire due crons and record their outcomes (see module docstring)."""

    # -- cron loop ---------------------------------------------------------------------

    def fire_cron(self, uid, cron, triggered_by="scheduler"):
        """Fire one cron occurrence: recorded, engine-sourced, watched.

        gh #69 run history: the cron_runs row opens 'running' and
        the watcher thread closes it with what actually happened.
        Returns the assistant chat the turn runs in.
        """
        chat_id = (self.store.internal_channel(uid, "Scheduled tasks")
                   if hasattr(self.store, "internal_channel")
                   else self.store.assistant_chat(uid))
        # gh #53: the digest may only carry what this cron turn
        # stores - capture the tip before submitting.
        seq0 = self.store.events_last_seq(chat_id)
        run_id = self.store.cron_run_start(cron["id"], uid, triggered_by)
        settings = self.store.settings_get(uid)
        if not settings.get("base_url") or not settings.get("model"):
            # gh #12: no model, no turn. Submitting anyway wrote the same
            # error into the chat every hour for days; this is one outcome.
            self.store.cron_run_finish(run_id, "misconfigured")
            self._cron_outcome(uid, cron, "misconfigured")
            return chat_id
        try:
            self.submit_user_message(uid, chat_id, cron["prompt"],
                                     source="engine",
                                     label="Scheduled task")
        except Exception:  # noqa: BLE001 - gh #90: a submit that raises
            # must not leave the run row 'running' forever (no watcher
            # was started); the turn never ran, so this is a task error.
            log.exception("cron submit failed")
            try:
                self.store.cron_run_finish(run_id, "error")
                self._cron_outcome(uid, cron, "error")
            except Exception:  # noqa: BLE001 - never mask the submit failure
                log.exception("could not close failed cron run")
            return chat_id
        threading.Thread(target=self._watch_cron_run,
                         args=(uid, chat_id, seq0, run_id, cron),
                         daemon=True).start()
        return chat_id

    _CRON_WHY = {"misconfigured": "this account has no model set (Settings)",
                 "timeout": "its turn was still running when its time ran out",
                 "error": "its turn ended in an error"}

    @staticmethod
    def _cron_name(cron):
        """The task's name for a notification: its prompt's first line,
        cut at a word boundary (gh #90: never truncated mid-word)."""
        prompt = " ".join(str(cron.get("prompt") or "").split())
        if len(prompt) <= 80:
            return prompt
        cut = prompt[:80].rsplit(" ", 1)[0]
        return (cut or prompt[:80]) + "…"

    def _cron_outcome(self, uid, cron, status, detail=None):
        """gh #12: record a run's outcome on the task (backoff, auto-off) and
        tell its owner once on the first failure and once when it turns off.

        gh #90: 'unreachable' is recorded and backed off but never
        notified — the endpoint is down, not the task, and there is
        nothing for the owner to fix. ``detail`` is the last error text,
        carried into the notification so the owner can see what failed.
        """
        if cron is None:
            return
        r = self.store.cron_outcome(cron["id"], status, limit=config.CRON_FAIL_LIMIT,
                                    backoff_max=config.CRON_BACKOFF_MAX_S)
        if not r:
            return
        if status == "unreachable":
            return
        if status not in self._CRON_WHY:
            return
        name = self._cron_name(cron)
        why = self._CRON_WHY[status]
        err = f" Last error: {detail[:200]}" if detail else ""
        if r["disabled"]:
            self.notify_human(uid, "Scheduled task turned off",
                              f"\u201c{name}\u201d (task #{cron['id']}) failed {r['failures']} times in a row "
                              f"({why}).{err} It is off now. Turn it back on in Settings "
                              "under Scheduled once that is fixed.")
        elif r["failures"] == 1:
            self.notify_human(uid, "Scheduled task failed",
                              f"\u201c{name}\u201d (task #{cron['id']}) failed ({why}).{err} It will try again, "
                              "waiting longer after each failure, and turns itself off "
                              f"after {config.CRON_FAIL_LIMIT} failures in a row.")

    def _watch_cron_run(self, uid, chat_id, seq0, run_id, cron=None):
        """Close one cron run row when its turn ends (gh #69).

        The status is the honest outcome: timeout (still busy when
        CRON_WAIT_S expires — gh #53, no digest is harvested from a
        half-finished turn), error, silent (the turn said nothing,
        gh #43), or ok — which alone also posts the quiet digest.
        """
        deadline = time.time() + config.CRON_WAIT_S
        while self.is_busy(chat_id) and time.time() < deadline:
            time.sleep(0.2)
        if self.is_busy(chat_id):
            self.store.cron_run_finish(run_id, "timeout")
            self._cron_outcome(uid, cron, "timeout")
            return
        evs = self.store.events_after(chat_id, seq0)
        errs = [e for e in evs if e.get("type") == "error"]
        if errs:
            # gh #90: an endpoint-down turn is 'unreachable', not a task
            # failure — it backs off without counting toward the fail
            # limit. Any other error carries its text into the notice.
            from agentcore import errtext
            text = str((errs[0].get("payload") or {}).get("text") or "")
            if errtext.is_endpoint_down(text):
                self.store.cron_run_finish(run_id, "unreachable")
                self._cron_outcome(uid, cron, "unreachable")
                return
            self.store.cron_run_finish(run_id, "error")
            self._cron_outcome(uid, cron, "error", detail=text)
            return
        from .nightly import _digest_text
        verdict, text = _parse_notify(_digest_text(evs))
        if not text:
            self.store.cron_run_finish(run_id, "silent")
            self._cron_outcome(uid, cron, "silent")
            return
        self.store.cron_run_finish(run_id, "ok")
        self._cron_outcome(uid, cron, "ok")
        if verdict not in ("feed", "urgent"):
            return                     # #38: routine cron stays silent unless explicitly escalated
        # via self.feed_post (the Engine pass-through): it resolves the
        # module-level feed_post in server.engine, which tests patch;
        # a direct import here would bypass that seam.
        self.feed_post(uid, "digest", "Cron summary", text[:200],
                       chat_id=chat_id, important=verdict == "urgent")

    def cron_loop(self, stop: threading.Event) -> None:
        while not stop.wait(config.CRON_TICK_S):
            if not config.CRON_ENABLED:
                continue
            try:
                # gh #90: close run rows whose watcher died with an old
                # process (a daemon thread cannot finish them), so no run
                # stays 'running' forever. A row is only stale once its
                # watcher would have finished: CRON_WAIT_S plus grace.
                # Duck-typed like internal_channel: minimal stores (the
                # scripted fake in tests/test_cron_audit.py) need not
                # implement the sweep.
                sweep = getattr(self.store, "cron_runs_close_stale", None)
                if sweep is not None:
                    sweep(config.CRON_WAIT_S + 300)
                for cron in self.store.crons_due(time.time()):
                    # gh #39: a paused user's due occurrence is skipped
                    # (next_run still advances, so unpausing does not
                    # replay a backlog of missed runs at once).
                    self.store.cron_mark_run(cron["id"], cron["cron"])
                    if cron.get("once"):
                        # gh #11: a one-off fires this once (also when it
                        # came due while the server was down), then is off
                        self.store.cron_update(cron["user_id"], cron["id"],
                                               active=False)
                    if self.store.paused(cron["user_id"]):
                        continue
                    self.fire_cron(cron["user_id"], cron)
            except Exception:  # noqa: BLE001 - loop must not die
                log.exception("cron pass failed")

    def nightly_loop(self, stop: threading.Event) -> None:
        from . import nightly as _nightly
        _nightly.nightly_loop(stop)
