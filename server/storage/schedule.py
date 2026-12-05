"""Scheduled tasks (crons) and their run history.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import re
import time

from .base import (
    MAX_TEXT,
    StoreError,
    _rolls_back,
    _text,
)


class ScheduleMixin:
    """Cron rows, due-time arithmetic and run records."""

    @_rolls_back
    def cron_update(self, user_id, cron_id, prompt=None, cron=None,
                    active=None):
        sets, vals = [], []
        new_next = None
        if prompt is not None:
            sets.append("prompt = ?"); vals.append(prompt)
        if cron is not None:
            sets.append("cron = ?"); vals.append(str(cron))
            new_next = self._next_run(cron)
        if active is not None:
            sets.append("active = ?"); vals.append(1 if active else 0)
            if active:
                # gh #12: turning a task back on is a fresh start
                sets.append("failures = 0")
            if active and new_next is None:
                # re-enable must not replay the missed backlog: an inactive
                # cron's next_run was never advanced (#39 skip-advance rule)
                row = self._conn.execute(
                    "SELECT cron FROM crons WHERE id = ? AND user_id = ?",
                    (cron_id, user_id)).fetchone()
                if row is None:
                    raise StoreError("cron not found")
                new_next = self._next_run(row["cron"])
        if new_next is not None:
            sets.append("next_run = ?"); vals.append(new_next)
        if not sets:
            return
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE crons SET {', '.join(sets)} "  # SET fragments are literals built above; values are bound  # nosec B608
                "WHERE id = ? AND user_id = ?", (*vals, cron_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("cron not found")

    # -- crons ------------------------------------------------------------------------

    @_rolls_back
    def cron_add(self, user_id, prompt, cron, expires=None, active=True, once=False):
        """``expires`` (epoch seconds) ends the task: it never fires after it.
        gh #11: the route and the agent's tool could not set it, so a one-off
        wake-up task fired forever."""
        _text(prompt, "cron prompt", MAX_TEXT, required=True)
        cron = str(cron)
        if expires is not None:
            try:
                expires = float(expires)
            except (TypeError, ValueError):
                raise StoreError("expires must be a time (epoch seconds)") from None
            if expires <= self._now():
                raise StoreError("expires must be in the future")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO crons (user_id, prompt, cron, next_run, "
                "expires, created_at, active, once) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, prompt, cron, self._next_run(cron), expires,
                 self._now(), 1 if active else 0, 1 if once else 0))
            self._conn.commit()
            return cur.lastrowid

    @staticmethod
    def _next_run(cron, after=None):
        """v1 cron formats: integer seconds, or 'HH:MM' daily."""
        now = time.time() if after is None else after
        cron = str(cron).strip()
        if cron.isdigit():
            return now + int(cron)
        if re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", cron):
            h, m = (int(x) for x in cron.split(":"))
            lt = time.localtime(now)
            candidate = time.mktime(
                (lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))
            if candidate <= now:
                candidate += 86400
            return candidate
        raise StoreError("cron must be seconds or HH:MM")

    def cron_list(self, user_id):
        rows = self._conn.execute(
            "SELECT id, prompt, cron, next_run, expires, created_at, "
            "active, failures, last_status, once FROM crons WHERE user_id = ? "
            "ORDER BY next_run",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def cron_delete(self, user_id, cron_id):
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM crons WHERE id = ? AND user_id = ?",
                (cron_id, user_id))
            # gh #69: run history belongs to the cron; deleting the
            # task erases the log of its runs too.
            self._conn.execute(
                "DELETE FROM cron_runs WHERE cron_id = ? AND user_id = ?",
                (cron_id, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("cron not found")

    def crons_due(self, now=None):
        now = now or time.time()
        rows = self._conn.execute(
            "SELECT id, user_id, prompt, cron, next_run, expires, once "
            "FROM crons WHERE next_run <= ? AND active = 1 AND "
            "(expires IS NULL OR expires > ?)",
            (now, now)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def cron_mark_run(self, cron_id, cron_spec=None):
        spec = cron_spec or self._conn.execute(
            "SELECT cron FROM crons WHERE id = ?",
            (cron_id,)).fetchone()["cron"]
        with self._lock:
            self._conn.execute(
                "UPDATE crons SET next_run = ? WHERE id = ?",
                (self._next_run(spec), cron_id))
            self._conn.commit()

    @_rolls_back
    def cron_run_start(self, cron_id, user_id, triggered_by="scheduler"):
        """Open a run-history row for a fired cron (gh #69)."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO cron_runs (cron_id, user_id, triggered_by, "
                "started_at, status) VALUES (?, ?, ?, ?, 'running')",
                (cron_id, user_id, triggered_by, self._now()))
            self._conn.commit()
            return cur.lastrowid

    @_rolls_back
    def cron_run_finish(self, run_id, status):
        """Close a run row with what actually happened.

        A missing row (the cron was deleted while its last turn was
        still streaming) is a silent False: the watcher thread must
        not die over a row nobody will ever read.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE cron_runs SET status = ?, finished_at = ? "
                "WHERE id = ?", (status, self._now(), run_id))
            self._conn.commit()
            return cur.rowcount > 0

    @_rolls_back
    def cron_runs_close_stale(self, max_age_s):
        """gh #90: close run rows whose watcher never reported back.

        A daemon watcher dies with the process, so a run opened before a
        restart stays 'running' forever. Close rows older than
        ``max_age_s`` as 'timeout' — the watcher would have finished by
        then — without touching the task's failure count: the outcome
        was never recorded, so there is nothing to count.
        Returns how many rows were closed.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE cron_runs SET status = 'timeout', finished_at = ? "
                "WHERE status = 'running' AND started_at < ?",
                (self._now(), self._now() - max_age_s))
            self._conn.commit()
            return cur.rowcount

    @_rolls_back
    def cron_outcome(self, cron_id, status, *, limit, backoff_max):
        """gh #12: record how a run ended and return what that means.

        ok/silent reset the failure count. error/timeout/misconfigured add one;
        the next run is pushed out to the interval doubled per failure (up to
        ``backoff_max``), and at ``limit`` failures in a row the task is turned
        off. gh #90: 'unreachable' (the model endpoint is down, not the task)
        neither counts nor disables — it only pushes the next run out one
        doubling step, and leaves the failure count as it was, so genuine
        failures from before the outage still stand.
        Returns {"failures", "disabled", "previous"} (previous: the last
        status before this one), or None when the cron is gone."""
        with self._lock:
            row = self._conn.execute(
                "SELECT cron, failures, last_status, active FROM crons WHERE id = ?",
                (cron_id,)).fetchone()
            if row is None:
                return None
            if status in ("ok", "silent"):
                self._conn.execute(
                    "UPDATE crons SET failures = 0, last_status = ? WHERE id = ?",
                    (status, cron_id))
                self._conn.commit()
                return {"failures": 0, "disabled": False, "previous": row["last_status"]}
            if status == "unreachable":
                spec = str(row["cron"]).strip()
                interval = int(spec) if spec.isdigit() else 86400
                delay = min(interval * 2, max(backoff_max, interval))
                self._conn.execute(
                    "UPDATE crons SET last_status = ?, next_run = "
                    "MAX(next_run, ?) WHERE id = ?",
                    (status, self._now() + delay, cron_id))
                self._conn.commit()
                return {"failures": int(row["failures"] or 0), "disabled": False,
                        "previous": row["last_status"]}
            fails = int(row["failures"] or 0) + 1
            spec = str(row["cron"]).strip()
            interval = int(spec) if spec.isdigit() else 86400
            delay = min(interval * (2 ** (fails - 1)), max(backoff_max, interval))
            disabled = fails >= limit
            self._conn.execute(
                "UPDATE crons SET failures = ?, last_status = ?, next_run = "
                "MAX(next_run, ?), active = CASE WHEN ? THEN 0 ELSE active END "
                "WHERE id = ?",
                (fails, status, self._now() + delay, 1 if disabled else 0, cron_id))
            self._conn.commit()
            return {"failures": fails, "disabled": disabled, "previous": row["last_status"]}

    def cron_runs(self, user_id, cron_id, limit=20):
        """Run history for one cron, newest first (gh #69)."""
        rows = self._conn.execute(
            "SELECT id, cron_id, triggered_by, started_at, finished_at, "
            "status FROM cron_runs WHERE user_id = ? AND cron_id = ? "
            "ORDER BY started_at DESC, id DESC LIMIT ?",
            (user_id, cron_id, limit)).fetchall()
        return [dict(r) for r in rows]
