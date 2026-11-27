"""OpenAI-compatible chat client. Plain requests, streaming optional."""
import json
import threading
import time

import requests


class LLMError(RuntimeError):
    """Raised for non-200 responses; carries a body excerpt."""


# gh #58: memories shared by every turn of the process.
# _usage_rejected: base_urls whose server 400/422s on the
# stream_options field (older OpenAI-compatible servers reject
# unknown fields; a working endpoint must not be turned red).
# _windows: /models context-window discovery cache, (base_url,
# model) -> (window_or_None, expires_at). Successes live an hour,
# misses five minutes so a blip retries; a cached None is the
# "unknown" verdict, never an exception.
_USAGE_LOCK = threading.Lock()
_usage_rejected: set = set()
_WINDOW_LOCK = threading.Lock()
_windows: dict = {}
_WINDOW_TTL, _MISS_TTL = 3600.0, 300.0
#: Window fields sniffed, in priority order, first in "meta" then
# top level: gateways (LiteLLM-style routers) nest n_ctx, vLLM answers
# max_model_len, llama.cpp historically carries no metadata at all.
_WINDOW_FIELDS = ("n_ctx", "max_model_len", "max_context_length")


def reset_usage_rejections():
    """Forget every cached stream_options rejection (tests)."""
    with _USAGE_LOCK:
        _usage_rejected.clear()


def reset_window_cache():
    """Forget every cached /models window verdict (tests)."""
    with _WINDOW_LOCK:
        _windows.clear()


def _bkey(cfg):
    return str(cfg.get("base_url", "")).rstrip("/")


def _usage_wanted(cfg, stream):
    """True when this request should ask for a usage frame."""
    if not stream:
        return False
    with _USAGE_LOCK:
        return _bkey(cfg) not in _usage_rejected


def _payload(cfg, messages, tools, stream, want_usage=True,
             max_tokens=None):
    body = {"model": cfg.get("model", ""), "messages": messages,
            "stream": stream}
    if tools:
        body["tools"] = tools
    # gh #62: a caller that must bound what comes BACK (the compaction
    # summariser) says so here. Absent everywhere else, so no existing
    # request changes shape.
    if max_tokens:
        body["max_tokens"] = int(max_tokens)
    # gh #58: stream_options makes the final SSE chunk carry the real
    # usage (prompt_tokens is the true request size the compaction
    # trigger calibrates on). The rejection cache keeps endpoints that
    # do not know the field answering exactly as before.
    if _usage_wanted(cfg, stream) and want_usage:
        body["stream_options"] = {"include_usage": True}
    return body


def _headers(cfg):
    return {"Authorization": f"Bearer {cfg.get('api_key', '')}"}


def _post(cfg, messages, tools, stream, want_usage=True, max_tokens=None):
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    timeout = cfg.get("timeout", 300)
    last = None
    for _ in range(2):
        try:
            return requests.post(
                url,
                json=_payload(cfg, messages, tools, stream, want_usage,
                              max_tokens),
                headers=_headers(cfg), timeout=timeout, stream=stream)
        except requests.RequestException as exc:
            last = exc
    raise LLMError(f"network error: {last}")


def _excerpt(resp, limit=400):
    """Body excerpt for an error, tolerant of a dead connection."""
    try:
        return resp.text[:limit]
    except requests.RequestException:
        return ""


def _probe_window(cfg, timeout):
    """One GET /models probe -> the window int for cfg's model, or None.

    Sniffs, never assumes: the value may sit in entry["meta"] (some
    gateways) or at the entry's top level (vLLM), under any of the
    three known field names. Malformed JSON, timeouts, 401s and
    missing entries are all the same None: discovery is best-effort
    and must never break a turn.
    """
    try:
        resp = requests.get(cfg["base_url"].rstrip("/") + "/models",
                            headers=_headers(cfg), timeout=timeout)
        if resp.status_code != 200:
            return None
        entries = (resp.json() or {}).get("data") or []
    except Exception:  # noqa: BLE001 -- best-effort by contract
        return None
    for entry in entries:
        if not isinstance(entry, dict) or \
                entry.get("id") != cfg.get("model"):
            continue
        meta = entry.get("meta")
        meta = meta if isinstance(meta, dict) else {}
        for src in (meta, entry):
            for field in _WINDOW_FIELDS:
                v = src.get(field)
                if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                    return v
        return None
    return None


def discover_window(cfg, timeout=5):
    """Best-effort context window (tokens) for cfg's model, or None.

    Resolved from the endpoint's model listing, cached per
    (base_url, model): hits for an hour, misses for five minutes so
    a blip retries. Never raises -- None is also the answer for a
    timeout, a 401, or malformed JSON, and the caller degrades to
    the built-in default.
    """
    base, model = _bkey(cfg), str(cfg.get("model", ""))
    if not base or not model:
        return None
    key = (base, model)
    now = time.time()
    with _WINDOW_LOCK:
        hit = _windows.get(key)
        if hit is not None and hit[1] > now:
            return hit[0]
    window = _probe_window(cfg, timeout)
    with _WINDOW_LOCK:
        _windows[key] = (window, now + (_WINDOW_TTL if window
                                        else _MISS_TTL))
    return window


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


def chat(cfg, messages, tools=None, on_delta=None, max_tokens=None):
    """One chat completion. Returns {content, reasoning, tool_calls:
    [{id,name,arguments}]}: reasoning is the model's thinking channel,
    None when the endpoint has none (#38). Streams SSE when on_delta is
    given; the callback takes (text, channel) with channel in
    {"content", "reasoning"}. ``max_tokens`` (gh #62) bounds the
    completion: the compaction summariser uses it, because a summary
    with no ceiling can come back bigger than the history it replaced
    and the fold stops being a fold."""
    stream = on_delta is not None
    asked_usage = _usage_wanted(cfg, stream)
    resp = _post(cfg, messages, tools, stream=stream,
                 max_tokens=max_tokens)
    # gh #58: an older server that 400/422s on stream_options gets the
    # request resent once WITHOUT the field, and the rejection is
    # cached per base_url so the endpoint never pays for the probe
    # again. Any other failure falls through to the error below.
    if (stream and asked_usage and resp.status_code in (400, 422)
            and "stream_options" in _excerpt(resp).lower()):
        with _USAGE_LOCK:
            _usage_rejected.add(_bkey(cfg))
        resp = _post(cfg, messages, tools, stream=stream,
                     want_usage=False, max_tokens=max_tokens)
    if resp.status_code != 200:
        raise LLMError(f"LLM HTTP {resp.status_code}: {_excerpt(resp)}")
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
