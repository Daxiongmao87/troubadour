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
        sets.extend(["revision = revision + 1", "recovery = NULL", "recovery_run = NULL"])
        if active or prompt is not None or cron is not None:
            sets.extend(["failures = 0", "last_status = NULL"])
            if new_next is None:
                old = self._conn.execute("SELECT cron FROM crons WHERE user_id=? AND id=?",
                                         (user_id, cron_id)).fetchone()
                if old:
                    sets.append("next_run = ?")
                    vals.append(self._next_run(old["cron"]))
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
            "active, failures, last_status, once, revision, recovery, recovery_run FROM crons WHERE user_id = ? "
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
            "SELECT id, user_id, prompt, cron, next_run, expires, once, revision, recovery, recovery_run "
            "FROM crons WHERE next_run <= ? AND active = 1 AND "
            "(expires IS NULL OR expires > ?) ORDER BY next_run, id",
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
    def cron_claim(self, user_id, cron, trigger):
        """Claim the shared scheduled-task channel before starting any turn."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO cron_runs (cron_id,user_id,triggered_by,started_at,status) "
                "SELECT id,user_id,?,?,'running' FROM crons "
                "WHERE id=? AND user_id=? AND revision=? AND recovery IS ? "
                "AND ((active=1 AND (expires IS NULL OR expires > ?)) OR ?='manual') "
                "AND NOT EXISTS (SELECT 1 FROM cron_runs WHERE user_id=? AND status='running')",
                (trigger, self._now(), cron["id"], user_id, cron["revision"],
                 cron.get("recovery"), time.time(), trigger, user_id))
            if cur.rowcount and trigger == "scheduler":
                self._conn.execute(
                    "UPDATE crons SET next_run=?,active=CASE WHEN once THEN 0 ELSE active END WHERE id=?",
                    (self._next_run(cron["cron"]), cron["id"]))
            self._conn.commit()
            return cur.lastrowid if cur.rowcount else None

    @_rolls_back
    def cron_complete(self, cron, run_id, status, tick, unsafe=False):
        """Close history and replace the pending retry atomically (#108).

        A task owns one due timestamp. During recovery it names the next
        background attempt instead of a regular occurrence. An edit cancels
        that attempt and invalidates the previous watcher.
        """
        with self._lock:
            now = time.time()
            run = self._conn.execute(
                "UPDATE cron_runs SET status=?, finished_at=? "
                "WHERE id=? AND cron_id=? AND status='running' RETURNING triggered_by",
                (status, int(now), run_id, cron["id"])).fetchone()
            row = self._conn.execute(
                "SELECT * FROM crons WHERE id=? AND revision=?",
                (cron["id"], cron["revision"])).fetchone()
            if not run or not row:
                self._conn.commit()
                return None
            attempts = row["failures"]
            active, due = row["active"], row["next_run"]
            phase, previous_run = row["recovery"], row["recovery_run"]
            message = None
            if status in ("ok", "silent"):
                if phase:
                    due = self._next_run(row["cron"])
                attempts, phase, previous_run = 0, None, None
            elif status == "unreachable":
                if phase:
                    due = now + tick * (2 if phase == "recovery" else 1)
            else:
                attempts += 1
                if status == "misconfigured":
                    if row["last_status"] != status:
                        message = "No model is configured. Set the model in Settings."
                    if phase:
                        due = self._next_run(row["cron"])
                    phase, previous_run = None, None
                elif unsafe or phase == "recovery" or row["once"] or not active:
                    active, phase, previous_run = 0, None, None
                    reason = ("A tool or approval may already have taken effect. No replay was attempted."
                              if unsafe else "The verification run failed." if run[0] == "recovery"
                              else "The run failed and cannot be repeated automatically.")
                    message = reason + " Inspect the run in Settings before restarting the task."
                else:
                    phase = "recovery" if phase == "retry" else "retry"
                    previous_run = run_id
                    due = now + tick * (2 if phase == "recovery" else 1)
            self._conn.execute(
                "UPDATE crons SET last_status=?, failures=?, active=?, next_run=?, "
                "recovery=?, recovery_run=?, revision=revision+1 WHERE id=?",
                (status, attempts, active, due, phase, previous_run, cron["id"]))
            self._conn.commit()
            return message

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
    def cron_runs_close_orphans(self, interrupted=None):
        """gh #90: close run rows whose watcher died with the old process.

        A watcher is a daemon thread, so a run opened before a restart
        stays 'running' forever. Called once at startup, before any
        watcher of this process exists: every 'running' row is an orphan.
        Closed as 'interrupted', without touching the task's failure
        count (the outcome was never recorded). Returns how many rows
        were closed.
        """
        with self._lock:
            stopped = self._conn.execute(
                "UPDATE crons SET active=0, recovery=NULL, recovery_run=NULL, "
                "last_status='interrupted', revision=revision+1 "
                "WHERE recovery IS NOT NULL AND id IN "
                "(SELECT cron_id FROM cron_runs WHERE status='running') RETURNING user_id, id"
            ).fetchall()
            if interrupted is not None:
                interrupted.extend(stopped)
            cur = self._conn.execute(
                "UPDATE cron_runs SET status = 'interrupted', finished_at = ? "
                "WHERE status = 'running'", (self._now(),))
            self._conn.commit()
            return cur.rowcount

    def cron_recovery_source(self, uid, cron):
        return self._conn.execute(
            "SELECT id, started_at, finished_at, status FROM cron_runs "
            "WHERE user_id=? AND cron_id=? AND id=? AND status='error'",
            (uid, cron["id"], cron["recovery_run"])).fetchone()

    def cron_runs(self, user_id, cron_id, limit=20):
        """Run history for one cron, newest first (gh #69)."""
        rows = self._conn.execute(
            "SELECT id, cron_id, triggered_by, started_at, finished_at, "
            "status FROM cron_runs WHERE user_id = ? AND cron_id = ? "
            "ORDER BY started_at DESC, id DESC LIMIT ?",
            (user_id, cron_id, limit)).fetchall()
        return [dict(r) for r in rows]
