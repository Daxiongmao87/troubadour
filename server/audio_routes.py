"""Authenticated, on-demand transcription of posted recordings."""
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from agentcore.builtin_audio import transcribe_posted
from .auth import user_from_request
from .deps import manager, store

router = APIRouter(prefix="/api")


@router.post("/chats/{chat_id}/attachments/{attachment_id}/transcribe")
def transcribe(chat_id: int, attachment_id: int, request: Request):
    user = user_from_request(request)
    status, message = transcribe_posted(store, manager, user["id"], chat_id, attachment_id, start=True)
    return JSONResponse(json.loads(message) if status == 200 else {"detail": message},
                        status_code=status, headers={"Cache-Control": "no-store"})
