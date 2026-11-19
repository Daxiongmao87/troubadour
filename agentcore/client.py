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
    usage = None
    finish = None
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
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        # gh #55 fix 2: usage frames carry no choices; harvest them
        # before the delta parse bails on the missing choice.
        usage = chunk.get("usage") or usage
        choice = (chunk.get("choices") or [{}])[0]
        if choice.get("finish_reason"):
            # gh #55 fix 2: finish_reason rides the final chunk of a
            # stream; without it a blank completion's cause (length,
            # content_filter, router hiccup) is undiagnosable.
            finish = choice["finish_reason"]
        if choice.get("delta"):
            # gh #55: finish/usage frames reach here with an empty
            # choice; parsing a {} delta used to NameError on rtext.
            # gh #38: deltas arrive on two channels. Reasoning
            # (llama.cpp/vLLM/Ollama reasoning_content,
            # OpenRouter-style reasoning) accumulates separately and
            # reaches the caller tagged; the back-compatible payload
            # rule (absent channel = content) is applied by the
            # caller when it publishes frames.
            delta = choice["delta"]
            rtext = (delta.get("reasoning_content")
                     or delta.get("reasoning"))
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
                slot = calls.setdefault(
                    tc.get("index", 0),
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
            # gh #55 fix 2: usage frames (no choices) are harvested;
            # endpoints that send none still report None, not a lying
            # {} (gh #49 rule preserved).
            "usage": usage,
            "finish_reason": finish}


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
    choice = body["choices"][0]
    msg = choice["message"]
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        calls.append({"id": tc.get("id", ""), "name": fn.get("name", ""),
                      "arguments": fn.get("arguments", "")})
    return {"content": msg.get("content"),
            # non-standard field: some servers answer in reasoning_content
            "reasoning": (msg.get("reasoning_content")
                          or msg.get("reasoning")),
            "tool_calls": calls,
            # gh #55 fix 2: finish_reason from the plain choice; the
            # blank-completion error text names it so the cause is on
            # the record, not a guess to re-derive later.
            "finish_reason": choice.get("finish_reason"),
            # gh #49: prompt_tokens from the endpoint is the real
            # window size; the compaction status reports it when the
            # server sends usage (OpenAI-compatible servers may not).
            "usage": body.get("usage") or {}}
