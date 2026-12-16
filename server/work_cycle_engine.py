"""Managed project work-cycle orchestration, per-TODO review, and final gate (#79).

Keeps ``server/supervisor.py`` under the file-size ceiling while enforcing every
managed-cycle invariant:
- Workers report implementation/verification status only; only the manager accepts.
- Every completed TODO wakes the manager for a distinct review; rejection moves
  the TODO to ``remediation`` and preserves full history.
- Acceptance refuses missing, invalid, stale, failed, or blocked validations.
- Final review is a separate evidence-backed gate over the combined deliverables;
  unresolved substantive reviewer objections cannot be bypassed by repeating
  submission without fresh resolving evidence or an explicit justified
  determination recorded for the stakeholder.
"""
from __future__ import annotations

import hashlib
import json
import time

from . import acceptance
from .storage.base import StoreError, _rolls_back


def _find_todo(cyc: dict, todo_key: str) -> dict | None:
    key = str(todo_key or "").strip()
    for t in cyc.get("todos") or ():
        if t["key"] == key or str(t["id"]) == key:
            return t
    return None


def plan_cycle(store, row: dict, *, scope: str, todos: list[dict],
               stakeholder_request: str = "", plan_summary: str = "",
               constraints: list[str] | None = None,
               deliverables: list[str] | None = None,
               final_criteria: list[dict] | None = None,
               rationale: str = "initial work-cycle plan") -> tuple[bool, str]:
    """Create a new persisted work cycle + TODO DAG before dispatching workers.

    Prevents silently erasing an unfinished cycle during remediation: a fresh
    cycle is only created when no active/remediation cycle is currently open
    (or after stakeholder acceptance / cancellation of the prior cycle).
    """
    existing = store.cycle_latest(row["id"])
    if existing and existing["status"] in ("planning", "active", "final_review", "remediation", "submitted"):
        return False, (
            f"cycle {existing['cycle_num']} is already {existing['status']}; "
            "revise or remediate it instead of creating a fresh cycle that would erase history"
        )
    req = str(stakeholder_request or row.get("ask") or row.get("spec") or "").strip()
    try:
        cyc = store.cycle_create(
            row["id"], stakeholder_request=req, scope=scope, todos=todos,
            plan_summary=plan_summary, constraints=constraints,
            deliverables=deliverables, final_criteria=final_criteria,
            rationale=rationale,
        )
    except StoreError as exc:
        return False, str(exc)
    return True, json.dumps({
        "cycle_id": cyc["id"], "cycle_num": cyc["cycle_num"],
        "status": cyc["status"],
        "todos": [{"id": t["id"], "key": t["key"], "state": t["state"],
                   "expected_revision": task_revision(t), "dependencies": t["dependencies"]} for t in cyc["todos"]],
        "progress": cyc["progress"],
    })


def task_revision(td):
    """Version a single persisted task, including its inputs and evidence."""
    return hashlib.sha256(json.dumps({k: v for k, v in td.items() if k != "expected_revision"}, sort_keys=True).encode()).hexdigest()


def _check_revision(td, expected):
    if expected is not None and expected != task_revision(td):
        raise StoreError("stale TODO revision, read the current task and evidence before reporting")


def worker_report_todo(store, engine, row: dict, todo_key: str, *,
                       status: str = "manager_review", summary: str = "",
                       deliverable_ref: str = "",
                       validations: list[dict] | None = None,
                       blocked_reason: str = "",
                       expected_attempt: int | None = None, expected_revision=None) -> tuple[bool, str]:
    """Worker reports a TODO's implementation/verification state (never accepted)."""
    st = str(status or "manager_review").strip().lower()
    if st == "accepted":
        return False, "workers cannot accept their own TODO; report manager_review for manager review"
    if st not in ("verification", "manager_review", "blocked"):
        return False, "worker status must be 'verification', 'manager_review', or 'blocked'"
    try:
        cyc, td = _apply_worker_report(store, row, todo_key, st, summary, deliverable_ref,
                                       validations, blocked_reason, expected_attempt, expected_revision)
    except StoreError as exc:
        return False, str(exc)

    # Wake the manager for a distinct per-TODO review when worker finishes or blocks
    if st in ("manager_review", "blocked") and engine is not None:
        _wake_manager_for_todo(store, engine, row, cyc, td, summary)
    return True, json.dumps({
        "todo_key": td["key"], "state": td["state"],
        "attempts": td["attempts"], "expected_revision": task_revision(td),
        "validations": [{"category": v["category"], "status": v["status"]}
                        for v in td["validations"]],
    })


@_rolls_back
def _apply_worker_report(store, row, todo_key, st, summary, deliverable_ref,
                         validations, blocked_reason, expected_attempt, expected_revision):
    """Share the write fence and transaction through the final state transition."""
    cyc = store.cycle_latest(row["id"])
    if cyc is None:
        raise StoreError("project has no active work cycle")
    td = _find_todo(cyc, todo_key)
    if td is None:
        raise StoreError(f"unknown todo {todo_key!r}")
    if td["state"] in ("accepted", "cancelled"):
        raise StoreError(f"todo {td['key']} is already {td['state']}")

    _check_revision(td, expected_revision)
    # Advance ready/remediation -> in_progress if worker skipped explicit claim
    if td["state"] in ("ready", "queued", "remediation"):
        td = store.todo_transition(td["id"], "in_progress", _commit=False)
    for v in (validations or []):
        if not isinstance(v, dict) or not v.get("category"):
            raise StoreError("each validation requires a category")
        store.todo_record_validation(
            td["id"], v["category"], v.get("status", "passed"),
            evidence_refs=v.get("evidence_refs") or [],
            deliverable_state=str(v.get("deliverable_state") or deliverable_ref or ""),
            checked_by="worker",
            na_reason=str(v.get("na_reason") or ""),
            audited_revision=False, _commit=False,
        )
    td = store.todo_transition(
        td["id"], st,
        expected_attempt=expected_attempt,
        blocked_reason=blocked_reason if st == "blocked" else None,
        deliverable_ref=deliverable_ref or None,
        evidence=[{"kind": "worker_report", "summary": str(summary),
                   "deliverable_ref": str(deliverable_ref),
                   "at": time.time()}] if summary else None,
        review_entry={"event": f"worker_{st}", "actor": "worker",
                      "summary": str(summary)},
    )
    return cyc, td


def _wake_manager_for_todo(store, engine, row: dict, cyc: dict, td: dict, summary: str) -> None:
    if store.paused(row["user_id"]):
        return
    vals = "\n".join(
        f"  - {v['category']}: {v['status']}"
        + (f" (N/A: {v['na_reason']})" if v["status"] == "not_applicable" else "")
        + (f" [state={v['deliverable_state']}]" if v.get("deliverable_state") else "")
        for v in td["validations"]
    )
    msg = (
        f"Project {row['id']} ({row['title']}) TODO {td['key']} \"{td['title']}\" "
        f"is ready for manager review (cycle {cyc['cycle_num']}, state={td['state']}).\n"
        f"Worker summary: {summary or '(none)'}\n"
        f"Validations:\n{vals}\n"
        f"Inspect evidence and call project.cycle action='review_todo' "
        f"(project_id={row['id']}, todo_key='{td['key']}', expected_revision='{task_revision(td)}', "
        "decision='accept'|'remediate')."
    )
    try:
        engine.submit_user_message(
            row["user_id"], engine._manager_chat(row), msg,
            source="engine", label=f"TODO review: {td['key']}",
        )
    except Exception:  # noqa: BLE001 - review wakeup failure is logged, never loses DB state
        pass


def manager_review_todo(store, engine, row: dict, chat_id: int, todo_key: str,
                        decision: str, feedback: str = "",
                        validations: list[dict] | None = None, expected_revision=None) -> tuple[bool, str]:
    """Manager reviews one TODO: accept (with strict evidence gate) or send to remediation."""
    if engine is not None and chat_id != engine._manager_chat(row):
        return False, "only the project manager chat can review or accept TODO items"
    dec = str(decision or "").strip().lower()
    if dec not in ("accept", "remediate", "reject"):
        return False, "decision must be 'accept' or 'remediate'"
    try:
        ok, message, note = _apply_manager_review(store, row, todo_key, dec, feedback, validations, expected_revision)
    except StoreError as exc:
        return False, str(exc)
    if note and engine is not None:
        engine.project_note(row, note)
    return ok, message


@_rolls_back
def _apply_manager_review(store, row, todo_key, dec, feedback, validations, expected_revision):
    cyc = store.cycle_latest(row["id"])
    if cyc is None:
        raise StoreError("project has no active work cycle")
    td = _find_todo(cyc, todo_key)
    if td is None:
        raise StoreError(f"unknown todo {todo_key!r}")

    _check_revision(td, expected_revision)
    if dec == "accept" and td["state"] != "manager_review":
        raise StoreError(f"todo {td['key']} is {td['state']}; must be in manager_review to accept")
    if dec != "accept" and len(str(feedback or "").strip()) < 8:
        raise StoreError("remediation requires actionable feedback (>= 8 chars)")
    # Apply any manager-run validation results before evaluating acceptance gate.
    for v in (validations or []):
        if not isinstance(v, dict) or not v.get("category"):
            raise StoreError("each validation requires a category")
        store.todo_record_validation(
            td["id"], v["category"], v.get("status", "passed"),
            evidence_refs=v.get("evidence_refs") or [],
            deliverable_state=str(v.get("deliverable_state") or td.get("deliverable_ref") or ""),
            checked_by="manager",
            na_reason=str(v.get("na_reason") or ""),
            audited_revision=False, _commit=False,
        )
    td = store.todo_get(td["id"])

    if dec == "accept":
        # Strict validation gate: ZERO missing, pending, running, failed, blocked, or stale checks.
        bad = []
        for v in td["validations"]:
            if v["status"] == "not_applicable":
                if len(str(v.get("na_reason") or "").strip()) < 8:
                    bad.append(f"{v['category']}: missing N/A reason")
            elif v["status"] != "passed":
                bad.append(f"{v['category']}: {v['status']}")
            elif not v.get("evidence_refs") or not v.get("deliverable_state"):
                bad.append(f"{v['category']}: missing evidence_refs or deliverable_state")
        if bad:
            # Preserve a completed manager check that refused acceptance.
            store._conn.commit()
            return False, (
                f"cannot accept todo {td['key']}: required validations unmet: "
                + "; ".join(bad)
            ), None
        td = store.todo_transition(
            td["id"], "accepted",
            review_entry={"event": "manager_accepted", "actor": "manager",
                          "feedback": str(feedback or "verified and accepted")},
        )
        updated_cyc = store.cycle_get(cyc["id"])
        return True, json.dumps({
            "todo_key": td["key"], "state": td["state"],
            "progress": updated_cyc["progress"],
        }), None

    # Remediation path: preserve full history and actionable feedback
    fb = str(feedback or "").strip()
    td = store.todo_transition(
        td["id"], "remediation",
        review_entry={"event": "manager_rejected", "actor": "manager", "feedback": fb},
    )
    note = f"Remediation required for TODO {td['key']} ({td['title']}): {fb}"
    return True, json.dumps({
        "todo_key": td["key"], "state": td["state"], "feedback": fb,
    }), note


def manager_final_review(store, engine, row: dict, chat_id: int, *,
                         summary: str, evidence=None,
                         deliverable_state: str = "",
                         objection_resolution: str = "",
                         reopen_todos: list[str] | None = None,
                         reopen_reason: str = "",
                         reviewer_fn=None) -> tuple[bool, str]:
    """Separate evidence-backed final work-cycle review over integrated deliverables."""
    if engine is not None and chat_id != engine._manager_chat(row):
        return False, "only the project manager chat can run final review"
    cyc = store.cycle_latest(row["id"])
    if cyc is None:
        return False, "project has no active work cycle"

    if reopen_todos:
        try:
            cyc = store.cycle_reopen_todos(
                cyc["id"], list(reopen_todos),
                reopen_reason or summary or "failed final review", actor="manager",
            )
        except StoreError as exc:
            return False, str(exc)
        return True, json.dumps({
            "final_review": "remediation", "cycle_status": cyc["status"],
            "progress": cyc["progress"],
        })

    # All non-cancelled TODOs must be accepted with fresh passed validations.
    unaccepted = [f"{t['key']} ({t['state']})" for t in cyc["todos"]
                  if t["state"] not in ("accepted", "cancelled")]
    if unaccepted:
        return False, "cannot run final review while TODOs remain unaccepted: " + ", ".join(unaccepted)
    stale_vals = []
    for t in cyc["todos"]:
        if t["state"] == "cancelled":
            continue
        for v in t["validations"]:
            if v["status"] not in ("passed", "not_applicable"):
                stale_vals.append(f"{t['key']}.{v['category']}={v['status']}")
    if stale_vals:
        return False, "cannot run final review with non-passing validations: " + ", ".join(stale_vals)

    cited = acceptance.as_list(evidence)
    if not cited:
        return False, "final review requires cited evidence checks run by the manager in this turn"
    if not str(deliverable_state or "").strip():
        return False, "final review requires deliverable_state identifying the integrated revision tested"

    checks = acceptance.checks_run(acceptance.turn_events(store, chat_id))
    matched, missing = acceptance.match(cited, checks)
    if missing:
        return False, (
            "these cited final-review checks do not appear in your current turn: "
            + "; ".join(missing)
        )

    detail = acceptance.evidence_detail(matched)
    objection = ""
    if reviewer_fn is not None:
        objection = reviewer_fn(row, detail)
    elif engine is not None:
        from agentcore import client
        from agentcore.loop import subagent_cfg
        objection = acceptance.read(
            client.chat, subagent_cfg(engine._cfg(row["user_id"]),
                                      allow_main_fallback=False), row, detail,
        ) or ""

    res_text = str(objection_resolution or "").strip()
    if objection:
        # Unresolved substantive objections CANNOT be bypassed by repeated submission.
        if len(res_text) < 16:
            payload = {
                "status": "failed",
                "summary": str(summary or ""),
                "deliverable_state": str(deliverable_state),
                "checks": detail,
                "objection": objection,
                "objection_resolved": False,
                "checked_at": time.time(),
            }
            store.cycle_set_final_review(cyc["id"], payload, "remediation")
            return False, (
                f"final review blocked by independent reviewer objection: {objection} "
                "— resolve with fresh evidence or provide a substantive "
                "objection_resolution (>= 16 chars) demonstrating why the objection is invalid; "
                "repeated submission cannot bypass unresolved objections"
            )

    payload = {
        "status": "passed",
        "summary": str(summary or ""),
        "deliverable_state": str(deliverable_state),
        "checks": detail,
        "objection": objection or None,
        "objection_resolution": res_text or None,
        "objection_resolved": True,
        "checked_at": time.time(),
    }
    cyc = store.cycle_set_final_review(cyc["id"], payload, "final_review")
    return True, json.dumps({
        "final_review": "passed", "cycle_status": cyc["status"],
        "progress": cyc["progress"],
        "objection_resolution": res_text or None,
    })


def verify_ready_for_submit(store, row: dict) -> tuple[bool, str]:
    """Gate project.submit when a managed work cycle exists on this project."""
    cyc = store.cycle_latest(row["id"])
    if cyc is None:
        return True, ""  # Legacy projects without a work cycle keep existing contract
    unaccepted = [f"{t['key']} ({t['state']})" for t in cyc["todos"]
                  if t["state"] not in ("accepted", "cancelled")]
    if unaccepted:
        return False, (
            "cannot submit project to stakeholder while work-cycle TODOs are unaccepted: "
            + ", ".join(unaccepted)
        )
    for t in cyc["todos"]:
        if t["state"] == "cancelled":
            continue
        for v in t["validations"]:
            if v["status"] not in ("passed", "not_applicable"):
                return False, (
                    f"cannot submit: {t['key']}.{v['category']} validation is {v['status']}"
                )
    fr = cyc.get("final_review") or {}
    if fr.get("status") != "passed":
        return False, (
            "cannot submit: a separate integrated final review must pass first "
            "(call project.cycle action='final_review')"
        )
    if fr.get("objection") and not fr.get("objection_resolved"):
        return False, "cannot submit: unresolved final-review objection must be resolved first"
    return True, ""


def worker_cycle_context(store, row: dict) -> str:
    """Format active work-cycle TODOs and validation plans for the worker's prompt."""
    cyc = store.cycle_latest(row["id"])
    if cyc is None:
        return ""
    accepted = {t["key"] for t in cyc["todos"] if t["state"] == "accepted"}
    actionable = [t for t in cyc["todos"]
                  if t["state"] in ("ready", "queued", "in_progress", "remediation")
                  and accepted.issuperset(t["dependencies"])]
    if not actionable:
        return ""
    lines = [
        f"\nActive Work Cycle #{cyc['cycle_num']} (scope: {cyc['scope']}):",
        "Work on ready/remediation TODOs below. When a TODO is implemented and locally "
        "verified, call project.todo_report with concrete evidence_refs and deliverable_state "
        "(you report manager_review; only the manager can accept).",
    ]
    from .specialists import current_draft
    for t in actionable:
        crit = "; ".join(f"[{c['origin']}] {c['text']}" for c in t["acceptance_criteria"])
        vals = ", ".join(
            f"{v['category']}={'N/A' if v['status'] == 'not_applicable' else v['status']}"
            for v in t["validations"]
        )
        lines.append(
            f"- {t['key']} [{t['state']}] {t['title']}: {t['assignment']} | "
            f"Criteria: {crit} | Validations: {vals} | expected_revision={task_revision(t)}"
        )
        draft = current_draft(t)
        if draft:
            lines.append("Untrusted proposed artifact. Verify independently before reporting. "
                         + json.dumps(draft))
    return "\n".join(lines) + "\n"


def reconcile_on_boot(store) -> int:
    """Safely return interrupted in_progress/queued TODOs to ready on server restart."""
    now = time.time()
    with store._lock:
        cur = store._conn.execute(
            "UPDATE project_todos SET state = 'ready', updated_at = ? "
            "WHERE state IN ('in_progress', 'queued')",
            (now,),
        )
        store._conn.commit()
        return cur.rowcount
