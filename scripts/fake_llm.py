"""Fake OpenAI-compatible endpoint for Troubadour E2E verification.

Serves POST /v1/chat/completions from a scripted list of assistant message
objects so the agent loop, approval gate, and WS events can be exercised
without a real API. Requests are answered in order; after the script runs
out, replies a canned final message.

Usage:
    FAKE_STEPS='[{"content":null,"tool_calls":[...]}, ...]' \
        uvicorn scripts.fake_llm:app --port 8099
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI()
_lock = threading.Lock()
_step = 0


def _steps() -> list[dict[str, Any]]:
    raw = os.environ.get("FAKE_STEPS", "[]")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def _reply(message: dict[str, Any]) -> JSONResponse:
    """Wrap one assistant message object in a chat.completions body."""
    return JSONResponse(
        {
            "id": "fake",
            "object": "chat.completion",
            "model": "fake",
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "tool_calls"
                    if message.get("tool_calls")
                    else "stop",
                }
            ],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0},
        }
    )


@app.post("/v1/chat/completions")
async def completions(request: Request) -> JSONResponse:
    """Return the next scripted assistant message, in call order."""
    global _step
    await request.json()
    steps = _steps()
    with _lock:
        idx = _step
        _step += 1
    if idx < len(steps):
        return _reply(steps[idx])
    return _reply({"role": "assistant", "content": "All scripted steps done."})


@app.post("/v1/chat/completions/reset")
async def reset() -> dict[str, int]:
    """Rewind the script to the first step."""
    global _step
    with _lock:
        _step = 0
    return {"ok": 1}
