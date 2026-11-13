"""OpenAI-compatible chat client. Plain requests, streaming optional."""
import json

import requests


class LLMError(RuntimeError):
    """Raised for non-200 responses; carries a body excerpt."""


def _payload(cfg, messages, tools, stream):
    body = {"model": cfg.get("model", ""), "messages": messages,
            "stream": stream}
    if tools:
        body["tools"] = tools
    return body


def _headers(cfg):
    return {"Authorization": f"Bearer {cfg.get('api_key', '')}"}


def _post(cfg, messages, tools, stream):
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    timeout = cfg.get("timeout", 300)
    last = None
    for _ in range(2):
        try:
            return requests.post(url, json=_payload(cfg, messages, tools,
                                                     stream),
                                 headers=_headers(cfg), timeout=timeout,
                                 stream=stream)
        except requests.RequestException as exc:
            last = exc
    raise LLMError(f"network error: {last}")


def _collect_stream(resp, on_delta):
    content = ""
    calls: dict[int, dict] = {}
    for raw in resp.iter_lines():
        if not raw:
            continue
        line = raw.decode("utf-8", "replace")
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            delta = json.loads(data)["choices"][0].get("delta", {})
        except (KeyError, IndexError, json.JSONDecodeError):
            continue
        piece = delta.get("content")
        if piece:
            content += piece
            if on_delta:
                on_delta(piece)
        for tc in delta.get("tool_calls") or []:
            slot = calls.setdefault(tc.get("index", 0),
                                    {"id": "", "name": "", "arguments": ""})
            if tc.get("id"):
                slot["id"] = tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                slot["name"] = fn["name"]
            if fn.get("arguments"):
                slot["arguments"] += fn["arguments"]
    tool_calls = [calls[k] for k in sorted(calls)]
    return {"content": content or None, "tool_calls": tool_calls}


def chat(cfg, messages, tools=None, on_delta=None):
    """One chat completion. Returns {content, tool_calls:[{id,name,
    arguments}]}. Streams SSE when on_delta is given."""
    resp = _post(cfg, messages, tools, stream=on_delta is not None)
    if resp.status_code != 200:
        excerpt = ""
        try:
            excerpt = resp.text[:400]
        except requests.RequestException:
            pass
        raise LLMError(f"LLM HTTP {resp.status_code}: {excerpt}")
    if on_delta is not None and \
            "event-stream" in (resp.headers.get("content-type") or ""):
        try:
            return _collect_stream(resp, on_delta)
        finally:
            resp.close()  # gh #23: Stop aborts mid-stream; free the conn
    # Endpoint ignored stream=true and answered plain JSON (or gave no
    # callback): parse normally. SSE-parsing a JSON body truncates the
    # turn to empty content and zero tool_calls.
    body = resp.json()
    msg = body["choices"][0]["message"]
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        calls.append({"id": tc.get("id", ""), "name": fn.get("name", ""),
                      "arguments": fn.get("arguments", "")})
    return {"content": msg.get("content"), "tool_calls": calls}
