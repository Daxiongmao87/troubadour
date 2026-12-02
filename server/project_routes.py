"""Projects: the list, stop, archive and the transcript viewer.

Split from routes.py (the file-size rule); same prefix, same auth.
"""
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from agentcore import llm_gate

from . import acceptance, project_brief
from .auth import user_from_request
from .deps import engine, store

router = APIRouter(prefix="/api")


def _err(status: int, detail: str):
    return JSONResponse({"detail": detail}, status_code=status)


def _json(raw):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


@router.get("/projects")
def projects_list(request: Request, archived: int = 0):
    """The signed-in account's projects and their supervision ledger.

    A bare array, the same listing shape as ideas and artifacts:
    app.js consumes /api/projects with rows.length/rows.map, and a
    wrapper object here made the Projects tab draw "No projects
    yet." over live rows (gh #72, caught by the pixel suite).
    Archived projects are off the list; ``?archived=1`` lists only them.
    """
    user = user_from_request(request)
    waiting = {w["chat_id"]: w["why"] for w in llm_gate.snapshot()["waiting"]}
    return [{**r, "criteria": acceptance.parse_criteria(r.get("criteria")),
             "proposal": _json(r.get("proposal")),
             # why this project's worker is waiting for the model, if it is
             "llm_wait": waiting.get(r["chat_id"])}
            for r in store.project_list(user["id"], archived=bool(archived))]


@router.get("/projects/ledger")
def projects_ledger(request: Request):
    """How the manager's submissions have fared with the stakeholder."""
    user = user_from_request(request)
    return store.project_ledger(user["id"])


@router.post("/projects/{project_id}/decision")
async def project_decision(project_id: int, request: Request):
    """The stakeholder's decision on a project the manager submitted.

    ``accept`` makes it done; ``changes`` (with a note, their own words)
    sends it back to the manager, from a submission under review or from a
    project already done: they may change their mind, or want more.
    """
    user = user_from_request(request)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    decision = str((body or {}).get("decision") or "")
    note = str((body or {}).get("note") or "").strip()
    if decision not in store.DECISIONS:
        return _err(400, f"decision must be one of {list(store.DECISIONS)}")
    if decision == "changes" and not note:
        return _err(400, "say what you want changed")
    row = engine.project_decide(user["id"], project_id, decision, note)
    if row is None:
        return _err(409, "that project is not waiting for your decision")
    return {"ok": True, "status": row["status"]}


@router.post("/projects/{project_id}/stop")
def project_stop(project_id: int, request: Request):
    """Stop a project; cancelled wins over any late verdict."""
    user = user_from_request(request)
    row = store.project_get_for(user["id"], project_id)
    if row is None:
        return _err(404, "project not found")
    engine.project_stop(row, by="user")     # final already: a no-op
    return {"ok": True}


@router.post("/projects/{project_id}/archive")
def project_archive(project_id: int, request: Request):
    """Archive a finished project (it keeps its verdict and transcript)."""
    user = user_from_request(request)
    row = store.project_archive(user["id"], project_id)
    if row is None:
        return _err(409, "only a finished project can be archived")
    return {"ok": True}


@router.post("/projects/{project_id}/restore")
def project_restore(project_id: int, request: Request):
    """Bring an archived project back onto the list."""
    user = user_from_request(request)
    row = store.project_archive(user["id"], project_id, restore=True)
    if row is None:
        return _err(404, "project not found")
    return {"ok": True}


@router.get("/projects/{project_id}/brief")
def read_project_brief(project_id: int, request: Request):
    """Return the owner's project brief and any separate refresh proposal."""
    user = user_from_request(request)
    if store.project_get_for(user["id"], project_id) is None:
        return _err(404, "project not found")
    return {"brief": project_brief.read(user["id"], project_id),
            "proposal": project_brief.read(user["id"], project_id, proposal=True)}


@router.get("/projects/{project_id}/events")
def project_events(project_id: int, request: Request):
    """A project's transcript, for the Projects tab's viewer."""
    user = user_from_request(request)
    row = store.project_get_for(user["id"], project_id)
    if row is None:
        return _err(404, "project not found")
    return {"title": row["title"], "status": row["status"],
            "events": [{"type": e["type"], "payload": e["payload"],
                        "ts": e["created_at"]}
                       for e in store.events_after(row["chat_id"], 0)]}


@router.get("/projects/{project_id}/checks")
def project_checks(project_id: int, request: Request):
    """The cited checks captured from the manager's submitting turn only."""
    user = user_from_request(request)
    row = store.project_get_for(user["id"], project_id)
    if row is None:
        return _err(404, "project not found")
    proposal = _json(row.get("proposal")) or {}
    ts = proposal.get("submitted_at")
    events = []
    for check in proposal.get("evidence_detail") or []:
        name, _, arguments = check["cmd"].partition(" ")
        events.append({"type": "tool_call", "ts": ts,
                       "payload": {"name": name, "args": _json(arguments)}})
        output = check["out"]
        if check.get("truncated"):
            output += "\n[Output excerpt reached its limit.]"
        if check.get("ok") is not None:
            events.append({"type": "tool_result", "ts": ts,
                           "payload": {"ok": check["ok"], "output": output}})
        else:
            events.append({"type": "status", "ts": ts,
                           "payload": {"text": output or "No output was recorded."}})
    return JSONResponse({"title": f"Manager's checks for {row['title']}", "events": events,
                         "empty": "No manager checks were recorded for this submission."},
                        headers={"Cache-Control": "no-store"})
