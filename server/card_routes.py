"""Interactive declarative card submission endpoint (#35).

Keeps card action validation and turn submission out of ``server/routes.py``
(which is near the 1000-line ceiling). Validates every submitted field strictly
against the stored card event before persisting a non-terminal ``card_action``
event and starting the follow-up model turn.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from agentcore import cards

from .auth import user_from_request
from .deps import engine, store, vault

router = APIRouter()


@router.post("/api/chats/{chat_id}/card_action")
def card_action(chat_id: int, body: dict, request: Request):
    """Validate and settle a user interaction on a stored chat card (#35)."""
    user = user_from_request(request)
    chat = store.chat_get(user["id"], chat_id)
    if chat is None:
        return JSONResponse({"detail": "chat not found"}, status_code=404)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "request body must be a JSON object"}, status_code=400)

    raw_seq = body.get("card_seq")
    if isinstance(raw_seq, bool) or not isinstance(raw_seq, int) or raw_seq < 1:
        return JSONResponse({"detail": "card_seq must be a positive integer"}, status_code=400)

    events = store.events_after(chat_id, 0)
    card_ev = next((e for e in events if e["seq"] == raw_seq and e["type"] == "card"), None)
    if card_ev is None:
        return JSONResponse({"detail": "card not found"}, status_code=404)

    # Single-submit settlement: prevent duplicate submission on the same card.
    already = next(
        (e for e in events
         if e["type"] == "card_action" and (e.get("payload") or {}).get("card_seq") == raw_seq),
        None,
    )
    if already is not None:
        return JSONResponse({"detail": "card has already been submitted"}, status_code=409)

    spec = (card_ev.get("payload") or {}).get("spec")
    try:
        display_text, model_note, clean_values, resolved_label, scope_form, stored = (
            cards.validate_card_action(spec, body)
        )
    except cards.CardError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    if body.get("validate_only"):
        # #55 review (P2): preflight only — validate the submission
        # without persisting anything and without requiring the secrets
        # to be stored yet. The browser calls this before its vault
        # writes so a rejected submission cannot rotate a working
        # credential; the vault-has check below is skipped here because
        # the secrets are stored only after this passes.
        if store.paused(user["id"]):
            return JSONResponse({"detail": "agent paused"}, status_code=409)
        return {"ok": True, "validated": True, "card_seq": raw_seq,
                "label": resolved_label, "values": clean_values,
                "stored_secrets": stored}

    # #55: a secret_input is settled by the browser POSTing the value to
    # /api/vault before this call; the card_action itself never carries it.
    # Fail closed when the vault has no such name — the model must not be
    # told a secret was stored when it was not.
    for secret_name in stored:
        if not vault.has(user["id"], secret_name):
            return JSONResponse(
                {"detail": f"secret '{secret_name}' was not stored"}, status_code=400)

    if store.paused(user["id"]):
        return JSONResponse({"detail": "agent paused"}, status_code=409)

    action_payload = {
        "card_seq": raw_seq,
        "label": resolved_label,
        "values": clean_values,
    }
    if scope_form:
        action_payload["form_id"] = scope_form
    if stored:
        # Names and outcome only: a value has no path into this event.
        action_payload["stored_secrets"] = stored
    # card_action is intentionally NOT in TERMINAL_EVENT_TYPES so it never
    # corrupts unfinished-turn recovery on restart.
    engine.emit(chat_id, "card_action", action_payload)
    engine.submit_user_message(user["id"], chat_id, display_text, note=model_note)
    response = {
        "ok": True,
        "card_seq": raw_seq,
        "label": resolved_label,
        "values": clean_values,
    }
    if stored:
        response["stored_secrets"] = stored
    return response
