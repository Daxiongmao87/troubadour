"""Projects: long-running, unattended agent work.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import json
import time

from .base import (
    StoreError,
    _rolls_back,
)


class ProjectsMixin:
    """Project rows and their turn bookkeeping."""

    # -- projects (gh #72) ------------------------------------------------------

    @_rolls_back
    def project_add(self, user_id, title, spec, now, max_turns,
                    budget_chars, manager_chat_id=None, ask=None,
                    criteria=None):
        """Queue a long-running project with its own agent-kind chat.

        gh #72: a project is a title plus a spec plus a supervision
        ledger. The transcript lives in a hidden ``agent`` chat, so
        worker turns never appear in the main conversation. The
        worker is capped per *stint*: ``max_turns`` checks and
        ``budget_chars`` of output. The project is managed from
        ``manager_chat_id``, the chat that created it (a hidden agent
        chat never manages: the account's main chat does). When a
        stint ends the manager is told; the caps are the worker's,
        never the manager's. The ceilings have one owner (config);
        the caller passes them through.
        """
        now = float(now)
        manager = None
        if manager_chat_id:
            row = self.chat_get(user_id, int(manager_chat_id))
            if row is not None and row["kind"] != "agent":
                manager = row["id"]
        if manager is None:
            # #110 review, round 8 (Codex P1): _commit=False composes
            # the anchor insert into this method's transaction -- a
            # missing anchor must not commit on its own (see below).
            manager = self.assistant_chat(user_id, _commit=False)
        # #110 review, round 8 (Codex P1): one transaction for the
        # whole composition. chat_create used to commit the agent chat
        # on its own, releasing the SQLite write lock; a fence set
        # after that commit let the updater drain and snapshot between
        # the chat and the project insert, so the insert committed
        # after the snapshot and a rollback reverted the acknowledged
        # project. With _commit=False the single commit below settles
        # the chat and the project together, inside the write
        # transaction _fenced_call opened -- the drain waits on it, so
        # the snapshot cannot land between them. Same compose pattern
        # as create_user / create_user_with_invite (round 5).
        chat = self.chat_create(user_id, (title or "project")[:60],
                                "agent", _commit=False)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO projects (user_id, chat_id, title, spec, "
                "status, next_check_at, checks, max_turns, spent_chars, "
                "budget_chars, created_at, manager_chat_id, ask, criteria) "
                "VALUES (?, ?, ?, ?, 'queued', ?, 0, ?, 0, ?, ?, ?, ?, ?)",
                (user_id, chat["id"], title, spec, now, int(max_turns),
                 int(budget_chars), now, manager,
                 (str(ask).strip()[:4000] or None) if ask else None,
                 json.dumps(criteria) if criteria else None))
            self._conn.commit()
            return self.project_get(cur.lastrowid)

    def project_get(self, pid):
        row = self._conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (int(pid),)).fetchone()
        return dict(row) if row else None

    def project_get_for(self, user_id, pid):
        row = self._conn.execute(
            "SELECT * FROM projects WHERE id = ? AND user_id = ?",
            (int(pid), user_id)).fetchone()
        return dict(row) if row else None

    def project_list(self, user_id, archived=False):
        """One account's projects, newest first.

        Archived ones are off the list by default and reachable on request
        (``archived=True`` lists only them): a finished project's verdict
        and evidence are the record an acceptance is audited against, so
        they are kept, not deleted.
        """
        sql = ("SELECT * FROM projects WHERE user_id = ? AND archived > 0 ORDER BY id DESC"
               if archived else
               "SELECT * FROM projects WHERE user_id = ? AND archived = 0 ORDER BY id DESC")
        rows = self._conn.execute(sql, (user_id,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def project_archive(self, user_id, pid, now=None, restore=False):
        """Archive (or restore) a finished project; live ones refuse.

        Returns the row, or None when it is not this account's, or is still
        live (a live project is stopped, not archived).
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE projects SET archived = ? WHERE id = ? AND "
                "user_id = ? AND status IN ('done', 'cancelled', 'failed')",
                (0 if restore else float(now or time.time()), int(pid),
                 int(user_id)))
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            return self.project_get(pid)

    def project_due(self, now=None):
        """Live projects whose next supervision check has arrived.

        ``waiting`` and ``review`` are deliberately not due: they
        resume only when a note or an approval reaches them, never on
        a timer.
        """
        now = now or time.time()
        rows = self._conn.execute(
            "SELECT * FROM projects WHERE next_check_at <= ? AND "
            "status IN ('queued', 'running') ORDER BY next_check_at",
            (now,)).fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def project_set(self, pid, fields):
        """Update the supervision ledger; this field set is the contract."""
        return self._project_update(pid, fields, None)

    @_rolls_back
    def project_settle(self, pid, fields):
        """Write what a worker turn concluded, unless the project moved on.

        The turn's classification is a read-then-write across a long
        model call. Only a project still ``queued`` or ``running`` takes
        it: a stop, an accept or a manager's note that landed meanwhile
        is never overwritten by a late verdict. Returns whether the
        write happened.
        """
        return self._project_update(
            pid, fields, ("queued", "running")) is not None

    @_rolls_back
    def _project_update(self, pid, fields, only_in):
        cols = {"status", "next_check_at", "checks", "max_turns",
                "spent_chars", "budget_chars", "last_report", "error",
                "started_at", "finished_at", "stint", "stint_checks",
                "stint_chars", "review_reason", "notified_at",
                "prev_report", "stall_count", "audit_objection"}
        bad = set(fields) - cols
        if bad:
            raise StoreError(f"unknown project field(s): {sorted(bad)}")
        if not fields:
            return self.project_get(pid)
        sets = ", ".join(f"{k} = ?" for k in fields)
        where, tail = "id = ?", ()
        if only_in:
            where += f" AND status IN ({', '.join('?' * len(only_in))})"
            tail = tuple(only_in)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE projects SET {sets} WHERE {where}",  # keys are checked against the allow-list `cols` above  # nosec B608
                (*fields.values(), int(pid), *tail))
            self._conn.commit()
            if only_in and cur.rowcount == 0:
                return None
        return self.project_get(pid)

    @_rolls_back
    def project_begin_turn(self, pid, checks, started_at):
        """Open one supervision turn unless the project was stopped.

        gh #72: cancelled is terminal the moment a stop lands. The
        launch flips the ledger to running in the same statement, so
        a stop arriving between the tick and the launch wins -- no
        read-then-write window for a late turn to overwrite it. A
        project the manager already submitted for review is final the same way.
        The stint's check count moves with the lifetime one.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE projects SET status = 'running', checks = ?, "
                "stint_checks = stint_checks + 1, started_at = ? "
                "WHERE id = ? AND status NOT IN ('cancelled', 'done', 'stakeholder_review')",
                (int(checks), float(started_at), int(pid)))
            self._conn.commit()
            return cur.rowcount > 0

    @_rolls_back
    def project_extend(self, pid, ask_more=None, criteria=None):
        """New work for an existing project: the owner's further words are
        appended to its ask and new criteria to its checklist."""
        row = self.project_get(pid)
        if row is None:
            return None
        sets, args = [], []
        if ask_more and str(ask_more).strip():
            sets.append("ask = ?")
            args.append(((row["ask"] or "") + "\n\nLater, the owner said: "
                         + str(ask_more).strip())[:8000].strip())
        if criteria:
            have = json.loads(row["criteria"]) if row["criteria"] else []
            sets.append("criteria = ?")
            args.append(json.dumps((have + list(criteria))[:40]))
        if not sets:
            return row
        with self._lock:
            self._conn.execute(
                f"UPDATE projects SET {', '.join(sets)} WHERE id = ?",  # fixed fragments, values bound  # nosec B608
                (*args, int(pid)))
            self._conn.commit()
        return self.project_get(pid)

    @_rolls_back
    def project_new_stint(self, pid, now, max_turns=None,
                          budget_chars=None):
        """The manager sends the worker back out for another stint.

        Only a parked project resumes: ``waiting`` (it asked a person),
        ``review`` (its stint ended and the manager has decided),
        ``failed`` (an infrastructure error the manager has since
        cleared), or one that is ``done`` or with the stakeholder: new work
        for the same body of work (the game itself is the project) picks
        it up again. Cancelled is final. The stint counters
        start over, the caps are the manager's to widen, and the
        report that triggered the review becomes ``prev_report`` so
        the next review can say whether anything moved.
        """
        sets = ["status = 'queued'", "next_check_at = ?", "archived = 0",
                "stint = stint + 1", "stint_checks = 0",
                "stint_chars = 0", "review_reason = NULL",
                "notified_at = 0", "error = NULL", "finished_at = NULL",
                "prev_report = last_report"]
        args: list = [float(now)]
        if max_turns:
            sets.append("max_turns = ?")
            args.append(int(max_turns))
        if budget_chars:
            sets.append("budget_chars = ?")
            args.append(int(budget_chars))
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE projects SET {', '.join(sets)} WHERE id = ? "  # fixed fragments above, values bound  # nosec B608
                "AND status IN ('waiting', 'review', 'failed', 'done', "
                "'stakeholder_review')",
                (*args, int(pid)))
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            return self.project_get(pid)

    @_rolls_back
    def project_submit(self, pid, proposal, now):
        """The manager submits the project for the stakeholder's review.

        The manager never declares a project done: it proposes, and the
        owner (the stakeholder) accepts or asks for changes. A worker's own
        ``done`` is a claim that parks the project in ``review``; the
        manager verifies it and lands it here. Returns the row, or None
        when the project is not live (already submitted, done, cancelled
        or failed).
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE projects SET status = 'stakeholder_review', "
                "next_check_at = 0, finished_at = NULL, review_reason = "
                "NULL, proposal = ? WHERE id = ? AND status IN ('queued', "
                "'running', 'waiting', 'review')",
                (json.dumps(proposal), int(pid)))
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            return self.project_get(pid)

    #: What the stakeholder may decide about a project.
    DECISIONS = ("accept", "changes")

    @_rolls_back
    def project_decide(self, user_id, pid, decision, note, now):
        """The stakeholder's decision on a project.

        ``accept`` makes a submitted project done. ``changes`` sends it
        back to the manager with the stakeholder's own words, from a
        submission under review or from a project already done (they may
        change their mind, or want more). Only the owner's own project
        takes a decision; anything else returns None.
        """
        if decision not in self.DECISIONS:
            raise StoreError(f"decision must be one of {self.DECISIONS}")
        if decision == "accept":
            sql = ("UPDATE projects SET status = 'done', next_check_at = 0, "
                   "finished_at = ? WHERE id = ? AND user_id = ? AND "
                   "status = 'stakeholder_review'")
            args = (float(now), int(pid), int(user_id))
        else:
            sql = ("UPDATE projects SET status = 'review', review_reason = "
                   "'changes-requested', stakeholder_note = ?, "
                   "review_rounds = review_rounds + 1, notified_at = 0, "
                   "finished_at = NULL, audit_objection = NULL, "
                   "stall_count = 0, archived = 0 WHERE id = ? AND "
                   "user_id = ? AND status IN ('stakeholder_review', "
                   "'done')")
            args = (str(note or "").strip()[:4000], int(pid), int(user_id))
        with self._lock:
            cur = self._conn.execute(sql, args)
            if decision == "accept" and cur.rowcount == 1:
                self._acceptance_insert(pid, user_id, now)
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            return self.project_get(pid)

    def project_ledger(self, user_id):
        """How the manager's submissions have fared with the stakeholder.

        ``manager_review`` is waiting on the agent; ``awaiting`` is waiting
        on the owner; ``accepted`` is done;
        ``as_submitted`` is accepted without any change requested;
        ``needed_changes`` counts projects they sent back at least once.
        """
        r = self._conn.execute(
            "SELECT COALESCE(SUM(status = 'stakeholder_review'), 0), "
            "COALESCE(SUM(status = 'done'), 0), "
            "COALESCE(SUM(status = 'done' AND review_rounds = 0), 0), "
            "COALESCE(SUM(review_rounds > 0), 0), "
            "COALESCE(SUM(status = 'review'), 0) FROM projects "
            "WHERE user_id = ?", (int(user_id),)).fetchone()
        return {"awaiting": r[0], "accepted": r[1], "as_submitted": r[2],
                "needed_changes": r[3], "manager_review": r[4]}

    def _acceptance_snapshot(self, pid, user_id, now):
        """The row one acceptance writes: the evidence claimed at submit
        time, including the disclosed caveats (``not_done``, ``notes``),
        so a later submission cannot rewrite what the owner accepted.

        Returns the column values; the caller supplies the accepted_at
        (the decide time for a live accept, the retained ``finished_at``
        for a backfilled one).
        """
        row = self.project_get(pid)
        proposal = {}
        try:
            proposal = json.loads(row.get("proposal") or "{}") or {}
        except (ValueError, TypeError):
            proposal = {}
        return {
            "project_id": int(pid), "user_id": int(user_id),
            "accepted_at": float(now),
            "submitted_at": proposal.get("submitted_at"),
            "summary": str(proposal.get("summary") or "")[:1500],
            "evidence_json": json.dumps(proposal.get("evidence") or []),
            "evidence_detail_json": json.dumps(
                proposal.get("evidence_detail") or []),
            "verdicts_json": json.dumps(proposal.get("verdicts") or []),
            "not_done": str(proposal.get("not_done") or "")[:1500],
            "notes_json": json.dumps(proposal.get("notes") or []),
        }

    @_rolls_back
    def _acceptance_insert(self, pid, user_id, now):
        """Snapshot one acceptance: the evidence claimed at submit time.

        Called inside project_decide's lock, in the same transaction as
        the accept, so an acceptance is never recorded without the
        decision that made it, and the snapshot survives later
        submissions overwriting the project's live proposal (gh #93).
        A raise here rolls the accept back with it (gh #50).
        """
        snap = self._acceptance_snapshot(pid, user_id, now)
        self._conn.execute(
            "INSERT INTO project_acceptances (project_id, user_id, "
            "accepted_at, submitted_at, summary, evidence_json, "
            "evidence_detail_json, verdicts_json, not_done, notes_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (snap["project_id"], snap["user_id"], snap["accepted_at"],
             snap["submitted_at"], snap["summary"],
             snap["evidence_json"], snap["evidence_detail_json"],
             snap["verdicts_json"], snap["not_done"],
             snap["notes_json"]))

    @_rolls_back
    def _migrate_acceptance_backfill(self):
        """Backfill the ledger for acceptances that predate it (gh #93).

        A project already ``done`` when the ledger table appears has no
        acceptance row: rows were only written on a subsequent accept.
        One row per such project, snapshotted from its retained proposal
        at its retained acceptance time (``finished_at``, falling back
        to the proposal's ``submitted_at``), so the owner can audit and
        mark it without reopening and reaccepting it. Idempotent: the
        ``NOT IN`` guard skips projects that already have a row, so a
        second boot writes nothing. Runs at boot from _create_schema,
        like the other _migrate_* heals.
        """
        rows = self._conn.execute(
            "SELECT id, user_id, finished_at FROM projects "
            "WHERE status = 'done' AND id NOT IN "
            "(SELECT project_id FROM project_acceptances)").fetchall()
        for r in rows:
            snap = self._acceptance_snapshot(r["id"], r["user_id"],
                                            time.time())
            snap["accepted_at"] = float(
                r["finished_at"] or snap["submitted_at"] or time.time())
            self._conn.execute(
                "INSERT INTO project_acceptances (project_id, user_id, "
                "accepted_at, submitted_at, summary, evidence_json, "
                "evidence_detail_json, verdicts_json, not_done, "
                "notes_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (snap["project_id"], snap["user_id"],
                 snap["accepted_at"], snap["submitted_at"],
                 snap["summary"], snap["evidence_json"],
                 snap["evidence_detail_json"], snap["verdicts_json"],
                 snap["not_done"], snap["notes_json"]))
        self._conn.commit()

    #: What the owner may say about an acceptance (gh #93). Marks come
    #: from the owner, never the manager: there is no manager tool for
    #: them, only the owner's route.
    ACCEPTANCE_MARKS = ("good", "reopened", "overclaimed")

    def project_acceptance_list(self, user_id):
        """Every acceptance of one account's projects, newest first.

        Each row carries the evidence claimed at submit time and the
        owner's mark (or None), plus the project's live title and status
        so a reopened acceptance still reads against the project it
        came from.
        """
        rows = self._conn.execute(
            "SELECT a.*, p.title, p.status FROM project_acceptances a "
            "JOIN projects p ON p.id = a.project_id "
            "WHERE a.user_id = ? ORDER BY a.accepted_at DESC, a.id DESC",
            (int(user_id),)).fetchall()
        return [self._acceptance_row(dict(r)) for r in rows]

    @staticmethod
    def _acceptance_row(r):
        for key, field in (("evidence", "evidence_json"),
                           ("evidence_detail", "evidence_detail_json"),
                           ("verdicts", "verdicts_json"),
                           ("notes", "notes_json")):
            try:
                r[key] = json.loads(r.pop(field) or "[]") or []
            except (ValueError, TypeError):
                r[key] = []
        return r

    @_rolls_back
    def project_acceptance_mark(self, user_id, acceptance_id, mark, now=None):
        """Mark one acceptance. Owner-only: the row must belong to the
        caller's project. Returns the updated row, or None.

        A mark is a record, not a status transition: marking reopened
        does not move the project (the Request changes flow owns that);
        the ledger row keeps showing the project's live status.
        """
        if mark not in self.ACCEPTANCE_MARKS:
            raise StoreError(f"mark must be one of {self.ACCEPTANCE_MARKS}")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE project_acceptances SET mark = ?, marked_at = ? "
                "WHERE id = ? AND user_id = ?",
                (mark, float(now if now is not None else time.time()),
                 int(acceptance_id), int(user_id)))
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            row = self._conn.execute(
                "SELECT a.*, p.title, p.status FROM project_acceptances a "
                "JOIN projects p ON p.id = a.project_id WHERE a.id = ?",
                (int(acceptance_id),)).fetchone()
            return self._acceptance_row(dict(row)) if row else None

    def project_acceptance_counts(self, user_id):
        """Ledger totals. The overclaim rate is overclaimed over marked,
        not over accepted: an unmarked acceptance is unscored, not good.
        """
        r = self._conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(mark IS NOT NULL), 0), "
            "COALESCE(SUM(mark = 'good'), 0), "
            "COALESCE(SUM(mark = 'reopened'), 0), "
            "COALESCE(SUM(mark = 'overclaimed'), 0) "
            "FROM project_acceptances WHERE user_id = ?",
            (int(user_id),)).fetchone()
        marked = r[1]
        return {"accepted": r[0], "marked": marked, "good": r[2],
                "reopened": r[3], "overclaimed": r[4],
                "overclaim_rate": (r[4] / marked) if marked else None}

    def project_review_pending(self):
        """Projects parked in review whose manager has not been told."""
        rows = self._conn.execute(
            "SELECT * FROM projects WHERE status = 'review' AND "
            "notified_at = 0 ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    @_rolls_back
    def project_claim_notice(self, pid, now):
        """Take the one right to tell the manager about this review.

        Atomic, so the end of a worker turn and the loop's retry pass
        can race and still deliver exactly once.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE projects SET notified_at = ? WHERE id = ? AND "
                "status = 'review' AND notified_at = 0",
                (float(now), int(pid)))
            self._conn.commit()
            return cur.rowcount > 0

    def project_for_chat(self, chat_id):
        """The project whose transcript this chat is, or None (audit E-5)."""
        row = self._conn.execute(
            "SELECT * FROM projects WHERE chat_id = ?",
            (chat_id,)).fetchone()
        return dict(row) if row else None
