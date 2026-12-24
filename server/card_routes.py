"""Interactive declarative card submission endpoint (#35).

Keeps card action validation and turn submission out of ``server/routes.py``
(which is near the 1000-line ceiling). Validates every submitted field strictly
against the stored card event before persisting a non-terminal ``card_action``
event and starting the follow-up model turn.

Single-submit (#101): a ``validate_only`` preflight claims a short-lived,
``card_seq``-scoped reservation and returns its token; a secret-bearing
final call must present the live token, and the settle itself is
conditional (``emit_card_action_once``). Without the reservation a
second concurrent submission could pass preflight while the first
settled and rotate the vault entry via PUT before its final call
learned the card was settled (409).
"""
from __future__ import annotations

import hashlib
import secrets

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from agentcore import cards, rewind

from .auth import user_from_request
from .db import WriteFencedError
from .deps import engine, store, vault
from .storage.cards import CARD_RESERVATION_TTL_S

router = APIRouter()


def _token_hash(token: str) -> str:
    """sha256 of a submission token (stored hashed, like session tokens)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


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
    if rewind.withdrawn(raw_seq, rewind.spans(events)):
        # #258: the model no longer sees this card; an answer to it
        # would arrive with no question
        return JSONResponse({"detail": "that card was withdrawn by a rewind"}, status_code=409)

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
        # #101: claim the card's single-flight reservation. A second
        # concurrent submission fails here — before its vault PUT —
        # instead of passing preflight, rotating the credential, and
        # only then learning the card was settled. The reservation
        # expires (CARD_RESERVATION_TTL_S), so an abandoned preflight
        # frees the card for a retry; the token is returned so the
        # browser's final call can prove it holds the reservation.
        token = secrets.token_urlsafe(24)
        if not store.card_reservation_claim(
                chat_id, raw_seq, _token_hash(token),
                ttl_s=CARD_RESERVATION_TTL_S):
            return JSONResponse({"detail": "card is already being submitted"},
                                status_code=409)
        return {"ok": True, "validated": True, "card_seq": raw_seq,
                "label": resolved_label, "values": clean_values,
                "stored_secrets": stored, "submission_token": token}

    # #101: a secret-bearing submission must present the live
    # reservation token its preflight claimed. Without it a caller
    # that skipped the preflight could vault-then-409 exactly like
    # the race this reservation closes; the browser always preflights
    # secret cards, so it always holds one. Non-secret cards never
    # preflight and need no token.
    def _release_reservation():
        # Best-effort: the reservation expires on its own, so a
        # release refused by the update fence must never mask the
        # response this call is about to return (least of all a
        # successful settle) with a 503.
        if stored:
            try:
                store.card_reservation_release(chat_id, raw_seq)
            except WriteFencedError:
                pass

    if stored:
        token = body.get("submission_token")
        if (not isinstance(token, str) or not token
                or not store.card_reservation_check(
                    chat_id, raw_seq, _token_hash(token))):
            return JSONResponse(
                {"detail": "card submission expired or already in "
                           "progress — please submit again"},
                status_code=409)

    # #55: a secret_input is settled by the browser POSTing the value to
    # /api/vault before this call; the card_action itself never carries it.
    # Fail closed when the vault has no such name — the model must not be
    # told a secret was stored when it was not.
    for secret_name in stored:
        if not vault.has(user["id"], secret_name):
            # #101: this attempt is dead; free the reservation so the
            # retry can preflight again at once instead of waiting
            # out the TTL.
            _release_reservation()
            return JSONResponse(
                {"detail": f"secret '{secret_name}' was not stored"}, status_code=400)

    if store.paused(user["id"]):
        _release_reservation()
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
    # #101: settle conditionally — the already-settled check and the
    # append are one atomic store operation, so two concurrent final
    # calls cannot both persist a card_action event. The loser gets
    # the same 409 the read check above would have given it.
    row = engine.emit_card_action_once(chat_id, raw_seq, action_payload)
    if row is None:
        _release_reservation()
        return JSONResponse({"detail": "card has already been submitted"},
                            status_code=409)
    _release_reservation()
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
