"""Project tools: briefing, status, worker evidence, notes, submission, stop, archive."""
from __future__ import annotations

import json
import time

from server import project_brief

from . import work_cycle_tools

_EVIDENCE_LIMIT = 20
_EVIDENCE_MAX_LIMIT = 50
_EVIDENCE_CAP = 12000

_WRITE = {"type": "function", "function": {
    "name": "project.brief.write",
    "description": "Save your project's initial briefing. Set proposal=true when "
                   "asked to refresh the existing file. This never replaces a brief.",
    "parameters": {"type": "object", "properties": {
        "text": {"type": "string"}, "proposal": {"type": "boolean"}},
        "required": ["text"]}}}
_INIT = {"type": "function", "function": {
    "name": "project.init",
    "description": "Ask a project's worker to refresh its briefing as a separate proposal.",
    "parameters": {"type": "object", "properties": {"project_id": {"type": "integer"}},
                   "required": ["project_id"]}}}
_ASK = {"type": "function", "function": {
    "name": "project.ask_manager",
    "description": "Ask your project manager about scope, blockers or verification. "
                   "Use wait=true as a standalone call if you need the reply before proceeding. "
                   "Never include secrets. Replies arrive as internal guidance, not owner approval.",
    "parameters": {"type": "object", "properties": {"question": {"type": "string"},
                   "wait": {"type": "boolean"}}, "required": ["question", "wait"],
                   "additionalProperties": False}}}
NAMES = {"project.ask_manager", "project.brief.write", "project.init"} | work_cycle_tools.NAMES


def safe_question_call(call, cfg):
    """Only persist and replay schema fields from a manager question."""
    from server.project_periodic import _safe
    try:
        args = json.loads(call["arguments"])
    except (ValueError, TypeError, RecursionError):
        args = None
    if not isinstance(args, dict):
        return {**call, "arguments": "null"}
    clean = {}
    if isinstance(args.get("question"), str):
        clean["question"] = _safe(args["question"], cfg)
    if type(args.get("wait")) is bool:
        clean["wait"] = args["wait"]
    return {**call, "arguments": json.dumps(clean)}


def schemas(cfg, projects_enabled):
    """Offer brief & TODO report tools to workers; refresh & cycle tools to managers."""
    if cfg.get("_project"):
        return [_WRITE, work_cycle_tools.WORKER_SCHEMA] + ([] if cfg.get("_depth") else [_ASK])
    return [_INIT, work_cycle_tools.MANAGER_SCHEMA] if projects_enabled else []


def execute(name, user_id, args, store, cfg, chat_id):
    """Route worker/manager brief and work-cycle tools."""
    if name == "project.ask_manager":
        pid = cfg.get("_project")
        question, wait = args.get("question"), args.get("wait")
        if not pid or cfg.get("_depth") or not isinstance(question, str) or not question.strip() or type(wait) is not bool:
            return False, "an active worker must supply a question and boolean wait"
        from server.project_periodic import _safe
        request_id = store.project_ask(user_id, pid, chat_id, _safe(question, cfg), wait)
        if not request_id:
            return False, "only the active project worker can ask its manager"
        return True, f"manager request #{request_id} queued"
    if name in work_cycle_tools.NAMES:
        return work_cycle_tools.execute(name, user_id, args, store, cfg, chat_id)
    if name == "project.brief.write":
        project = cfg.get("_project")
        row = store.project_get_for(user_id, project) if project else None
        if not row or row["chat_id"] != chat_id or row["status"] != "running":
            return False, "only an active project worker can save its brief"
        proposal = args.get("proposal") is True
        project_brief.create(user_id, project, args.get("text"), proposal=proposal)
        return True, f"saved {project_brief.sandbox_path(project, proposal=proposal)}"
    row = store.project_get_for(user_id, args.get("project_id"))
    engine = cfg.get("_engine")
    if not row or engine is None or chat_id != engine._manager_chat(row):
        return False, "this project can be refreshed only from its manager chat"
    if row["status"] in ("done", "cancelled", "stakeholder_review") or row["archived"]:
        return False, "refresh the brief while the project is active"
    return engine.project_note(row, project_brief.refresh_note(row["id"]))


def project_public(row):
    """Contract shape a project row shows the model and the UI."""
    brief = project_brief.read(row["user_id"], row["id"], metadata=True)
    return {**{"brief_bytes": brief["bytes"],
               "ref": f"#Project_{row['id']}",
               "chat_ref": f"#Chat_{row['chat_id']}"},
            **{k: row.get(k) for k in
               ("id", "title", "status", "review_reason", "chat_id",
                "manager_chat_id", "stint", "stint_checks",
                "stint_chars", "checks", "spent_chars",
                "last_report", "error", "ask", "stall_count", "archived",
                "review_rounds", "stakeholder_note", "criteria")}}


def _pos(value):
    """A positive int from tool input, else None (absent or unusable)."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _project_id(a):
    try:
        return int(a["project_id"])
    except (KeyError, TypeError, ValueError):
        return None


def _project_evidence(user_id, a, store, cfg):
    """Read the worker's tool calls and outputs in order, paginated by seq."""
    if not cfg.get("cross_chat_reads", 1):
        return False, "chat reads are off (Settings -> Agent)"
    pid = _project_id(a)
    row = store.project_get_for(user_id, pid) if pid is not None else None
    if row is None:
        return False, "project not found"
    raw_after = a.get("after_seq") if a.get("after_seq") is not None else a.get("after")
    try:
        after_seq = max(int(raw_after or 0), 0)
    except (TypeError, ValueError):
        after_seq = 0
    try:
        limit = min(max(int(a.get("limit") or _EVIDENCE_LIMIT), 1), _EVIDENCE_MAX_LIMIT)
    except (TypeError, ValueError):
        limit = _EVIDENCE_LIMIT
    from server import acceptance
    events = store.events_after(row["chat_id"], after_seq)
    checks = acceptance.checks_run(events)
    page, used = [], 0
    for c in checks[:limit]:
        item = {"seq": c["seq"], "name": c["name"], "args": c["args"],
                "ok": c["ok"], "output": c["output"],
                "truncated": bool(c["truncated"])}
        if c.get("output_chars") is not None:
            item["output_chars"] = c["output_chars"]
        if c["truncated"]:
            if c.get("output_chars") and c["output_chars"] > len(c["output"]):
                item["truncation_notice"] = (
                    f"[stored output truncated to {len(c['output'])} of "
                    f"{c['output_chars']} chars at write time]")
            else:
                item["truncation_notice"] = (
                    "[stored output truncated to 4000 chars at write time]")
        size = len(json.dumps(item))
        if page and used + size > _EVIDENCE_CAP:
            break
        page.append(item)
        used += size
    more = len(checks) > len(page)
    next_after = page[-1]["seq"] if page else after_seq
    return True, json.dumps({
        "project_id": row["id"], "chat_id": row["chat_id"],
        "checks": page, "next_after": next_after, "more": more,
        "remaining": len(checks) - len(page)})


def project_tool(name, user_id, a, store, cfg, chat_id):
    """The project lifecycle and inspection tools, one home (gh #72, #24)."""
    engine = cfg.get("_engine")
    if name == "project.add":
        from server import acceptance   # pure; lazy like the config imports
        others = [r for r in store.project_list(user_id)
                  if r["status"] not in ("cancelled", "failed")]
        if others and not a.get("separate"):
            lst = "; ".join(f"{r['id']} \"{r['title']}\" ({r['status']})"
                            for r in others[:12])
            return False, ("a project is a whole body of work (the game "
                           "itself, not one feature of it), and the user "
                           f"already has: {lst}. If this belongs to one of "
                           "them, project.note it there (a done one picks "
                           "up again). If it really is its own body of "
                           "work, call project.add again with "
                           "separate=true")
        row = store.project_add(
            user_id, str(a["title"])[:120], str(a["spec"]),
            time.time(),
            manager_chat_id=chat_id, ask=a.get("ask"),
            criteria=acceptance.parse_criteria(a.get("criteria")))
        return True, (f"project {row['id']} (#Project_{row['id']}) queued: a worker runs it "
                      "and you manage it. When a "
                      "stint ends you get a Project report in this "
                      "chat; decide with project.submit, project.note "
                      "or project.stop. Watch the Projects tab or ask "
                      "project.status")
    if name == "project.status":
        if a.get("project_id") is not None:
            pid = _project_id(a)
            row = store.project_get_for(user_id, pid) if pid is not None else None
            if row is None:
                return False, "project not found"
            return True, json.dumps(project_public(row))
        rows = [project_public(r) for r in store.project_list(user_id)][:50]
        return True, json.dumps(rows)
    if name == "project.evidence":
        return _project_evidence(user_id, a, store, cfg)
    if name in ("project.note", "project.submit"):
        pid = _project_id(a)
        row = store.project_get_for(user_id, pid) if pid is not None else None
        if row is None:
            return False, "project not found"
        if engine is None:
            return False, "engine not available"
        if name == "project.submit":
            return engine.project_submit(
                row, a.get("summary") or "", a.get("evidence"),
                a.get("not_done") or "", chat_id, a.get("verdicts"))
        from server import acceptance
        return engine.project_note(row, a["note"],
                                   ask_more=a.get("ask"),
                                   criteria=acceptance.parse_criteria(
                                       a.get("criteria")))
    if name == "project.stop":
        pid = _project_id(a)
        row = store.project_get_for(user_id, pid) if pid is not None else None
        if row is None:
            return False, "project not found"
        if engine is None:
            return False, "engine not available"
        return engine.project_stop(row, by="manager",
                                   reason=str(a.get("reason") or ""))
    if name == "project.archive":
        pid = _project_id(a)
        row = (store.project_archive(user_id, pid, restore=bool(a.get("restore")))
               if pid is not None else None)
        if row is None:
            return False, ("project not found, or it is still live (stop it "
                           "first; only finished projects are archived)")
        return True, (f"project {row['id']} "
                      f"{'restored' if a.get('restore') else 'archived'}")
    return False, f"unknown project tool {name}"
