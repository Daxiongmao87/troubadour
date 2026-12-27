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

import asyncio
import json
import os
import threading
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

# FastAPI 0.165 turns its OpenTelemetry middleware on whenever the API is
# installed, and opentelemetry-api 1.46.0 breaks it (same as server/app.py).
app = FastAPI(telemetry={"tracing": False, "metrics": False, "logs": False})
_lock = threading.Lock()
_step = 0
_stream_release = asyncio.Event()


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


def _chunks(text: str) -> list[str]:
    """Split content into FAKE_STREAM_CHUNK-char pieces (default: whole)."""
    n = int(os.environ.get("FAKE_STREAM_CHUNK", "0"))
    if n <= 0 or len(text) <= n:
        return [text]
    return [text[i:i + n] for i in range(0, len(text), n)]


def _tc(c: dict, i: int) -> dict:
    """One scripted tool call as an SSE delta; accepts both the flat
    {name, arguments} and the OpenAI-nested {function: {...}} shapes."""
    fn = c.get("function") or {}
    return {"index": i, "id": c.get("id") or f"call_{i}",
            "function": {"name": fn.get("name") or c.get("name", ""),
                         "arguments": fn.get("arguments")
                         or c.get("arguments", "")}}


async def _sse(message: dict[str, Any]):
    """One assistant message as an OpenAI-style SSE completion. Content
    streams in FAKE_STREAM_CHUNK pieces spaced by FAKE_STREAM_DELAY_S;
    tool_calls arrive whole in one delta (arguments not fragmented)."""
    delay = float(os.environ.get("FAKE_STREAM_DELAY_S", "0"))
    hold = bool(message.get("hold_after_first_content"))
    for channel in ("reasoning_content", "content"):
        text = message.get(channel) or ""
        for piece in (_chunks(text) if text else []):
            yield "data: " + json.dumps(
                {"choices": [{"delta": {channel: piece}}]}) + "\n\n"
            if hold and channel == "content":
                # Opt-in test barrier: the browser observes a genuine partial
                # response before it acts; the remaining chunks cannot finish
                # a turn just because the test runner was slow.
                hold = False
                await _stream_release.wait()
            if delay:
                await asyncio.sleep(delay)
    calls = message.get("tool_calls")
    if calls:
        for i, spec in enumerate(calls):
            rendered = _tc(spec, i)
            if not spec.get("fragment_arguments"):
                frames = [rendered]
            else:
                args = rendered["function"]["arguments"]
                rendered["function"]["arguments"] = ""
                frames = [rendered] + [
                    {"index": i, "function": {"arguments": part}} for part in _chunks(args)]
            for frame in frames:
                yield "data: " + json.dumps({"choices": [{"delta": {"tool_calls":
                    [frame]}}]}) + "\n\n"
                if spec.get("fragment_arguments") and delay:
                    await asyncio.sleep(delay)
    yield "data: [DONE]\n\n"


@app.post("/v1/chat/completions")
async def completions(request: Request):
    """Return the next scripted assistant message, in call order;
    stream it as SSE when the request asks for stream=true."""
    global _step
    body = await request.json()
    steps = _steps()
    log_path = os.environ.get("FAKE_LOG")
    if log_path:  # tests: one JSON line per request, the messages it carried
        with _lock, open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"n": _step, "messages": body.get("messages")}) + "\n")
    with _lock:
        idx = _step
        _step += 1
    message = (steps[idx] if idx < len(steps) else
               {"role": "assistant", "content": "All scripted steps done."})
    if body.get("stream"):
        return StreamingResponse(_sse(message),
                                 media_type="text/event-stream")
    return _reply(message)


@app.post("/v1/chat/completions/release")
async def release_stream():
    """Release an opt-in held fixture stream, never a production endpoint."""
    _stream_release.set()
    return {"ok": 1}


@app.post("/v1/chat/completions/reset")
async def reset() -> dict[str, int]:
    """Rewind the script to the first step."""
    global _step
    with _lock:
        _step = 0
    _stream_release.clear()
    return {"ok": 1}
