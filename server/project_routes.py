"""Projects: the list, stop, archive and the transcript viewer.

Split from routes.py (the file-size rule); same prefix, same auth.
"""
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from agentcore import llm_gate

from . import acceptance, file_preview, project_brief
from .auth import user_from_request
from .deps import desktop_broker, engine, store

router = APIRouter(prefix="/api")

_MAX_PROJECT_FILES = 12
_MAX_SCAN_EVENTS = 40


def _err(status: int, detail: str):
    return JSONResponse({"detail": detail}, status_code=status)


def _json(raw):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _collect_strings(obj, out: list[str]) -> None:
    if isinstance(obj, str):
        if obj:
            out.append(obj)
    elif isinstance(obj, list):
        for item in obj:
            _collect_strings(item, out)
    elif isinstance(obj, dict):
        for val in obj.values():
            _collect_strings(val, out)


def _project_files(user_id: int, row: dict, proposal: dict | None,
                   artifacts_by_chat: dict[int, list[dict]]) -> list[dict]:
    """Return verified deliverables and workspace files referenced by a project."""
    items: list[dict] = []
    seen: set[str] = set()

    def _add(item: dict | None) -> None:
        if not item or len(items) >= _MAX_PROJECT_FILES:
            return
        key = item.get("rel_path") or item.get("preview_url") or ""
        if not key or key in seen:
            return
        seen.add(key)
        items.append(item)

    chat_id = row.get("chat_id")
    for art in artifacts_by_chat.get(chat_id, ()):
        _add(file_preview.describe_artifact_row(user_id, art))

    chunks: list[str] = []
    if proposal:
        _collect_strings(proposal, chunks)
    if row.get("last_report"):
        chunks.append(str(row["last_report"]))
    if chat_id:
        evs = store.events_after(chat_id, 0)
        for ev in evs[-_MAX_SCAN_EVENTS:]:
            etype = ev.get("type")
            payload = ev.get("payload") or {}
            if etype == "assistant_message":
                chunks.append(str(payload.get("text") or ""))
            elif etype == "card":
                _collect_strings(payload, chunks)
            elif etype == "tool_result":
                out = payload.get("output")
                if isinstance(out, str):
                    chunks.append(out[:4000])

    if chunks and len(items) < _MAX_PROJECT_FILES:
        for raw_path in file_preview.extract_workspace_paths("\n".join(chunks), limit=24):
            _add(file_preview.describe_user_file(user_id, raw_path))
            if len(items) >= _MAX_PROJECT_FILES:
                break
    return items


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
    artifacts_by_chat: dict[int, list[dict]] = {}
    for art in store.artifacts_list(user["id"]):
        cid = art.get("chat_id")
        if cid is not None:
            artifacts_by_chat.setdefault(cid, []).append(art)
    out = []
    for r in store.project_list(user["id"], archived=bool(archived)):
        proposal = _json(r.get("proposal"))
        cycle = store.cycle_latest(r["id"])
        out.append({
            **r,
            "criteria": acceptance.parse_criteria(r.get("criteria")),
            "proposal": proposal,
            "cycle": cycle,
            "supervision": store.project_supervision_summary(r),
            "files": _project_files(user["id"], r, proposal, artifacts_by_chat),
            # why this project's worker is waiting for the model or desktop slot
            "llm_wait": waiting.get(r["chat_id"]),
            "desktop_wait": desktop_broker.project_wait_status(user["id"], r["id"]),
        })
    return out


@router.get("/projects/{project_id}/supervision")
def project_supervision(project_id: int, request: Request):
    uid = user_from_request(request)["id"]
    if not store.project_get_for(uid, project_id):
        return _err(404, "project not found")
    return {"reviews": store.project_review_history(uid, project_id),
            "questions": store.project_questions(uid, project_id),
            "model_runs": store.project_model_history(uid, project_id)}


@router.get("/projects/{project_id}/cycle")
def project_cycle(project_id: int, request: Request):
    """Owner-scoped work-cycle ledger for a project (latest cycle + history)."""
    user = user_from_request(request)
    if store.project_get_for(user["id"], project_id) is None:
        return _err(404, "project not found")
    cycles = store.cycle_list(project_id)
    return {"cycle": cycles[0] if cycles else None, "cycles": cycles}


@router.get("/projects/ledger")
def projects_ledger(request: Request):
    """How the manager's submissions have fared with the stakeholder."""
    user = user_from_request(request)
    return store.project_ledger(user["id"])


@router.get("/projects/acceptance-ledger")
def acceptance_ledger(request: Request):
    """Every acceptance with the evidence claimed, the owner's marks,
    and the overclaim rate (gh #93)."""
    user = user_from_request(request)
    counts = store.project_acceptance_counts(user["id"])
    return {**counts,
            "acceptances": store.project_acceptance_list(user["id"])}


@router.post("/projects/acceptances/{acceptance_id}/mark")
async def acceptance_mark(acceptance_id: int, request: Request):
    """The owner's mark on one acceptance: good / reopened / overclaimed.

    Marks come from the owner, not the manager: the manager has no tool
    for this, only this route, which is scoped to the caller's own
    acceptances.
    """
    user = user_from_request(request)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    mark = str((body or {}).get("mark") or "")
    if mark not in store.ACCEPTANCE_MARKS:
        return _err(400, f"mark must be one of {list(store.ACCEPTANCE_MARKS)}")
    row = store.project_acceptance_mark(user["id"], acceptance_id, mark)
    if row is None:
        return _err(404, "acceptance not found")
    return row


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


@router.post("/projects/{project_id}/routing")
async def project_routing(project_id: int, request: Request):
    from agentcore.loop_subagent import PROJECT_MODES
    user = user_from_request(request)
    if store.project_get_for(user["id"], project_id) is None:
        return _err(404, "project not found")
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get("mode") not in PROJECT_MODES:
        return _err(400, "unknown project routing mode")
    store.project_set(project_id, {"model_routing": body["mode"]})
    return {"mode": body["mode"]}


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


_MAX_REFS_PER_RESOLVE = 48


def _resolve_one_ref(user_id: int, kind: str, ref_id: int) -> dict | None:
    if ref_id <= 0:
        return None
    if kind == "project":
        row = store.project_get_for(user_id, ref_id)
        if row is None:
            return None
        return {"kind": "project", "id": row["id"], "title": row["title"], "status": row["status"]}
    if kind == "chat":
        row = store.chat_get(user_id, ref_id)
        if row is None:
            return None
        return {"kind": "chat", "id": row["id"], "title": row["title"], "chat_kind": row["kind"]}
    return None


@router.post("/refs/resolve")
def refs_resolve(body: dict, request: Request):
    """Owner-scoped batch resolution for typed #Project_N and #Chat_N refs.

    Foreign and nonexistent ids are omitted identically (zero cross-account oracle).
    """
    user = user_from_request(request)
    raw_refs = (body or {}).get("refs")
    if not isinstance(raw_refs, list):
        return _err(400, "refs must be a list")
    items: dict[str, dict] = {}
    for entry in raw_refs[:_MAX_REFS_PER_RESOLVE]:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "").strip().lower()
        try:
            ref_id = int(entry.get("id"))
        except (TypeError, ValueError):
            continue
        key = f"{kind}:{ref_id}"
        if key in items:
            continue
        found = _resolve_one_ref(user["id"], kind, ref_id)
        if found is not None:
            items[key] = found
    return {"items": items}


@router.get("/refs/{kind}/{ref_id}")
def ref_get(kind: str, ref_id: int, request: Request):
    """Owner-scoped lookup for one typed reference; foreign and missing both return 404."""
    user = user_from_request(request)
    found = _resolve_one_ref(user["id"], kind.strip().lower(), ref_id)
    if found is None:
        return _err(404, "not found")
    return found
