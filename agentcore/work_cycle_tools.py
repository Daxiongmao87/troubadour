"""Compact role-scoped tool surface for managed project work cycles (#79).

Kept deliberately lean (one manager tool ``project.cycle`` and one worker tool
``project.todo_report``) to preserve small-context token headroom.
"""
from __future__ import annotations

import json

from server import work_cycle_engine as wce
from server.storage.base import StoreError

MANAGER_SCHEMA = {"type": "function", "function": {
    "name": "project.cycle",
    "description": (
        "Manage a project's TODO work cycle: action=plan|replan|revise|review_todo|"
        "reopen_todo|final_review|status. Plans require 5 baseline validation "
        "categories per TODO (local, holistic, scope, security, journey_map), custom checks or justified N/A. "
        "Keep simple plans single-worker. For independent text drafts add specialist "
        "{role,brief,artifact} per TODO. Reuse a stable brief per role and a unique artifact "
        "label per task. Only accepted dependencies reach another role. "
        "To replan, pass status top-level expected_revision and rationale. Use todos for new keyed "
        "tasks or unstarted key/assignment/dependencies/specialist edits (null clears the role), drop for retired keys. "
        "When an accepted artifact changes, revise with its new deliverable_ref, rationale and "
        "task expected_revision to reopen dependent work. "
        "For review_todo, pass expected_revision from the reviewed task in status."
    ),
    "parameters": {
        "type": "object",
        "required": ["project_id", "action"],
        "properties": {
            "project_id": {"type": "integer"},
            "action": {"type": "string", "enum": [
                "plan", "replan", "revise", "review_todo", "reopen_todo",
                "final_review", "status",
            ]},
            "scope": {"type": "string"},
            "stakeholder_request": {"type": "string"},
            "plan_summary": {"type": "string"},
            "todos": {"type": "array"},
            "todo_key": {"type": "string"},
            "expected_revision": {"type": "string"},
            "drop": {"type": "array", "items": {"type": "string"}},
            "todo_keys": {"type": "array", "items": {"type": "string"}},
            "decision": {"type": "string"},
            "feedback": {"type": "string"},
            "rationale": {"type": "string"},
            "acceptance_criteria": {"type": "array"},
            "validation_plan": {"type": "array"},
            "validations": {"type": "array"},
            "stakeholder_authorized": {"type": "boolean"},
            "allow_downgrade_na": {"type": "boolean"},
            "summary": {"type": "string"},
            "evidence": {"type": "array", "items": {"type": "string"}},
            "deliverable_state": {"type": "string"},
            "deliverable_ref": {"type": "string"},
            "objection_resolution": {"type": "string"},
        },
    },
}}

WORKER_SCHEMA = {"type": "function", "function": {
    "name": "project.todo_report",
    "description": (
        "Report TODO progress for manager review (status=verification|"
        "manager_review|blocked) with validation evidence_refs and deliverable_state. "
        "Pass expected_revision from the task or last report. Workers cannot self-accept."
    ),
    "parameters": {
        "type": "object",
        "required": ["todo_key", "status", "expected_revision"],
        "properties": {
            "todo_key": {"type": "string"},
            "expected_revision": {"type": "string"},
            "status": {"type": "string", "enum": ["verification", "manager_review", "blocked"]},
            "summary": {"type": "string"},
            "deliverable_ref": {"type": "string"},
            "blocked_reason": {"type": "string"},
            "expected_attempt": {"type": "integer"},
            "validations": {"type": "array"},
        },
    },
}}

NAMES = {"project.cycle", "project.todo_report"}


def execute(name: str, user_id: int, a: dict, store, cfg: dict, chat_id: int) -> tuple[bool, str]:
    engine = cfg.get("_engine")
    if name == "project.todo_report":
        pid = cfg.get("_project")
        row = store.project_get_for(user_id, pid) if pid else None
        if not row or row["chat_id"] != chat_id:
            return False, "project.todo_report is only available to an active project worker"
        return wce.worker_report_todo(
            store, engine, row, a.get("todo_key") or "",
            status=a.get("status") or "manager_review",
            summary=a.get("summary") or "",
            deliverable_ref=a.get("deliverable_ref") or "",
            validations=a.get("validations"),
            expected_revision=a.get("expected_revision") or "",
            blocked_reason=a.get("blocked_reason") or "",
            expected_attempt=a.get("expected_attempt"),
        )

    # Manager tool: project.cycle
    try:
        pid = int(a["project_id"])
    except (KeyError, TypeError, ValueError):
        return False, "project_id must be an integer"
    row = store.project_get_for(user_id, pid)
    if row is None:
        return False, "project not found"
    action = str(a.get("action") or "").strip().lower()
    if action == "status":
        cyc = store.cycle_latest(pid)
        if cyc:
            cyc["expected_revision"] = store.cycle_revision(cyc)
        for task in (cyc or {}).get("todos", []):
            task["expected_revision"] = wce.task_revision(task)
        return True, json.dumps(cyc or {"cycle": None})
    if engine is not None and chat_id != engine._manager_chat(row):
        return False, "only the project manager chat can manage work cycles"
    if action == "replan":
        if engine is None:
            return False, "replanning requires the project manager"
        try:
            updated = store.cycle_replan(pid, a.get("expected_revision"), a.get("todos", []),
                                         a.get("drop", []), a.get("rationale"))
        except StoreError as exc:
            return False, str(exc)
        return True, json.dumps({"revision": updated["revision"], "progress": updated["progress"],
                                 "expected_revision": store.cycle_revision(updated)})
    if action == "plan":
        return wce.plan_cycle(
            store, row,
            scope=a.get("scope") or row.get("spec") or "",
            stakeholder_request=a.get("stakeholder_request") or row.get("ask") or "",
            plan_summary=a.get("plan_summary") or "",
            todos=a.get("todos") or [],
            rationale=a.get("rationale") or "initial work-cycle plan",
        )
    if action == "revise":
        if "deliverable_ref" in a and (engine is None or not isinstance(a["deliverable_ref"], str)):
            return False, "artifact changes require the manager and a deliverable reference"
        cyc = store.cycle_latest(pid)
        if cyc is None:
            return False, "project has no active work cycle"
        td = next((t for t in cyc["todos"]
                   if t["key"] == str(a.get("todo_key") or "").strip()), None)
        if td is None:
            return False, f"unknown todo_key {a.get('todo_key')!r}"
        try:
            updated = store.todo_revise(
                td["id"],
                rationale=a.get("rationale") or "",
                actor="manager",
                deliverable_ref=a.get("deliverable_ref"),
                expected_revision=((a.get("expected_revision") or "")
                                   if "deliverable_ref" in a else a.get("expected_revision")),
                acceptance_criteria=a.get("acceptance_criteria"),
                validation_plan=a.get("validation_plan"),
                stakeholder_authorized=bool(a.get("stakeholder_authorized")),
                allow_downgrade_na=bool(a.get("allow_downgrade_na")),
            )
        except StoreError as exc:
            return False, str(exc)
        payload = {"todo_key": updated["key"], "criteria_version": updated["criteria_version"],
                   "expected_revision": wce.task_revision(updated)}
        if updated.get("deliverable_status"):
            payload["deliverable"] = updated["deliverable_status"]
        return True, json.dumps(payload)
    if action == "review_todo":
        return wce.manager_review_todo(
            store, engine, row, chat_id, a.get("todo_key") or "",
            a.get("decision") or "", feedback=a.get("feedback") or "",
            validations=a.get("validations"),
            expected_revision=a.get("expected_revision") or "",
        )
    if action == "reopen_todo":
        cyc = store.cycle_latest(pid)
        if cyc is None:
            return False, "project has no active work cycle"
        keys = list(a.get("todo_keys") or ([a["todo_key"]] if a.get("todo_key") else []))
        try:
            cyc = store.cycle_reopen_todos(
                cyc["id"], keys, a.get("rationale") or a.get("feedback") or "",
            )
        except StoreError as exc:
            return False, str(exc)
        return True, json.dumps({"cycle_status": cyc["status"], "progress": cyc["progress"]})
    if action == "final_review":
        return wce.manager_final_review(
            store, engine, row, chat_id,
            summary=a.get("summary") or "",
            evidence=a.get("evidence"),
            deliverable_state=a.get("deliverable_state") or "",
            objection_resolution=a.get("objection_resolution") or "",
            reopen_todos=a.get("todo_keys"),
            reopen_reason=a.get("rationale") or "",
        )
    return False, f"unknown project.cycle action {action!r}"
