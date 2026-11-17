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
    reason = ""
    calls = {}
    # chunk_size=1: the default 512 makes urllib3's read(512) block for
    # 512 bytes on the unknown-length body, and SSE frames are far
    # smaller than 512 B — the default silently delivers the whole
    # stream in one burst at close (measured: 5 frames spaced 50 ms
    # apart all arriving at t=266 ms). One byte is the smallest read
    # urllib3 serves from its buffer as soon as anything arrives.
    for raw in resp.iter_lines(chunk_size=1):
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
        rtext = delta.get("reasoning_content") or delta.get("reasoning")
        # gh #38: deltas arrive on two channels. Reasoning (llama.cpp/
        # vLLM/Ollama reasoning_content, OpenRouter-style reasoning)
        # accumulates separately and reaches the caller tagged; the
        # back-compatible payload rule (absent channel = content) is
        # applied by the caller when it publishes frames.
        if rtext:
            reason += rtext
            if on_delta:
                on_delta(rtext, "reasoning")
        piece = delta.get("content")
        if piece:
            content += piece
            if on_delta:
                on_delta(piece, "content")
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
    return {"content": content or None,
            "reasoning": reason or None,
            "tool_calls": tool_calls,
            # the SSE collector does not parse usage frames; the plain
            # path carries it (gh #49 compaction status) and the
            # stream path says so instead of lying with {}.
            "usage": None}


def chat(cfg, messages, tools=None, on_delta=None):
    """One chat completion. Returns {content, reasoning, tool_calls:
    [{id,name,arguments}]}: reasoning is the model's thinking channel,
    None when the endpoint has none (#38). Streams SSE when on_delta is
    given; the callback takes (text, channel) with channel in
    {"content", "reasoning"}."""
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
    return {"content": msg.get("content"),
            "reasoning": msg.get("reasoning_content"),
            "tool_calls": calls,
            # gh #49: prompt_tokens from the endpoint is the real
            # window size; the compaction status reports it when the
            # server sends usage (OpenAI-compatible servers may not).
            "usage": body.get("usage") or {}}
