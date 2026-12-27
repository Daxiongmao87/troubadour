"""OpenAI-compatible chat client. Plain requests, streaming optional."""
import json
import logging
import re
import socket
import threading
import time

import requests

from . import llm_gate

log = logging.getLogger("troubadour.client")


class LLMError(RuntimeError):
    """Raised for non-200 responses; carries a body excerpt."""


# gh #58: memories shared by every turn of the process.
# _usage_rejected: base_urls whose server 400/422s on the
# stream_options field (older OpenAI-compatible servers reject
# unknown fields; a working endpoint must not be turned red).
# _windows: /models capability discovery cache, (base_url, model,
# api_key) -> (caps, expires_at). Successes live an hour,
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
_WINDOW_FIELDS = ("n_ctx", "max_model_len", "max_context_length",
                  "context_length")
#: Output-token ceiling fields sniffed from /models metadata (#42).
_OUTPUT_FIELDS = ("max_output_tokens", "max_completion_tokens",
                  "max_tokens")
#: gh #6: endpoints that refused image input outright, per account:
# (base_url, model, account) -> expires_at. Per account because one
# account's route or key to a gateway may differ from another's. A learned
# "no" lives as long as a discovered window: the model behind a name can
# change.
_VISION_LOCK = threading.Lock()
_vision_rejected: dict = {}


def reset_usage_rejections():
    """Forget every cached stream_options rejection (tests)."""
    with _USAGE_LOCK:
        _usage_rejected.clear()


def reset_window_cache():
    """Forget every cached /models window verdict (tests)."""
    with _WINDOW_LOCK:
        _windows.clear()
    with _VISION_LOCK:
        _vision_rejected.clear()


def _sniff_vision(sources):
    """gh #6: True/False when /models metadata says whether the model takes
    image input, None when it says nothing. Sniffs, never assumes: the
    OpenRouter ``architecture`` block (``input_modalities`` list, or the
    ``modality`` string "text+image->text"), a top-level
    ``input_modalities``, LiteLLM's ``supports_vision``, and a
    ``capabilities`` list or dict naming vision."""
    for src in sources:
        if not isinstance(src, dict):
            continue
        arch = src.get("architecture")
        for holder in (arch, src):
            if not isinstance(holder, dict):
                continue
            mods = holder.get("input_modalities")
            if isinstance(mods, list) and mods:
                return any(str(m).lower() == "image" for m in mods)
            mod = holder.get("modality")
            if isinstance(mod, str) and "->" in mod:
                return "image" in mod.split("->", 1)[0].lower()
        sv = src.get("supports_vision")
        if isinstance(sv, bool):
            return sv
        caps = src.get("capabilities")
        if isinstance(caps, list) and caps:
            return any(str(c).lower() == "vision" for c in caps)
        if isinstance(caps, dict) and isinstance(caps.get("vision"), bool):
            return caps["vision"]
    return None


def _cred(cfg) -> str:
    """The credential part of a discovery cache key: discovery is cached per
    API key, because one gateway alias can route different keys to different
    models (gh #6 review). In-process only, like the cfg it comes from; never
    logged or persisted."""
    return str(cfg.get("api_key", ""))


def _vision_key(cfg):
    # Per account and per credential: a gateway alias can route one key to a
    # text-only model and another (a subagent's key, a replaced key) to a
    # vision model, so one key's refusal must not blind the other.
    return (_bkey(cfg), str(cfg.get("model", "")), str(cfg.get("_user_id", "")),
            _cred(cfg))


def vision_rejected(cfg) -> None:
    """gh #6: remember that this endpoint refused image input for this
    account (``cfg["_user_id"]``), so its later requests and turns stop
    sending images (and stop telling the model they arrive) instead of
    failing once more per turn."""
    key = _vision_key(cfg)
    with _VISION_LOCK:
        _vision_rejected[key] = time.time() + _WINDOW_TTL


def vision_known(cfg):
    """gh #6: what is known, without any network call, about whether cfg's
    model takes images: False if it refused them for this account or
    /models says it does not, True if /models says it does, None when nothing is known."""
    now = time.time()
    # Two locks, read in turn: a refusal recorded between the reads can be
    # missed by this one call (it then sees /models' verdict). The turn that
    # recorded it also sets its turn-local flag, and the next call sees it.
    with _VISION_LOCK:
        until = _vision_rejected.get(_vision_key(cfg))
        if until is not None and until > now:
            return False
    with _WINDOW_LOCK:
        hit = _windows.get((_bkey(cfg), str(cfg.get("model", "")), _cred(cfg)))
        if hit is not None and hit[1] > now:
            return hit[0].get("vision")
    return None


def _bkey(cfg):
    return str(cfg.get("_origin") or cfg.get("base_url", "")).rstrip("/")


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


def _guard_url(cfg, url):
    if cfg.get("_block_private_llm"):
        from . import account_settings
        try:
            account_settings.check_public_endpoint(url, resolve_required=True)
        except Exception as exc:  # noqa: BLE001 - StoreError -> LLMError
            raise LLMError(str(exc)) from exc


def _post(cfg, messages, tools, stream, want_usage=True, max_tokens=None,
          http_stream=True):
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    _guard_url(cfg, url)
    # 0 / unset: wait for the model as long as it takes (the Stop button ends
    # the call); background callers pass their own idle bound.
    timeout = cfg.get("timeout") or None
    last = None
    for _ in range(1 if cfg.get("_single_attempt") else 2):
        try:
            # gh #99: a call that can be preempted is always streamed at
            # the HTTP level, whatever the caller asked the server for,
            # so the response object exists before the body arrives and a
            # preemption can end the connection mid-body -- and so is a
            # call whose caller asked for a stream, so its deltas arrive
            # live (gh #119 r1). The payload's own "stream" flag is
            # untouched: a non-streaming caller still gets one JSON body,
            # read below. A non-streaming call nobody can preempt keeps
            # the old buffered read, so a mid-body failure still raises
            # inside requests.post and this retry loop still covers it
            # (gh #119 r1).
            return cfg.get("_http", requests).post(
                url,
                json=_payload(cfg, messages, tools, stream, want_usage,
                              max_tokens),
                headers=_headers(cfg), timeout=timeout, stream=http_stream,
                allow_redirects=False)
        except requests.RequestException as exc:
            last = exc
    raise LLMError(f"network error: {last}")


def _excerpt(resp, limit=400):
    """Body excerpt for an error, tolerant of a dead connection."""
    try:
        return resp.text[:limit]
    except requests.RequestException:
        return ""


def _first_pos_int(sources, fields):
    for src in sources:
        if not isinstance(src, dict):
            continue
        for field in fields:
            v = src.get(field)
            if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                return v
    return None


def model_catalog(cfg, timeout):
    """Fetch the model list for capability discovery or first-run selection."""
    url = cfg["base_url"].rstrip("/") + "/models"
    _guard_url(cfg, url)
    return cfg.get("_http", requests).get(url, headers=_headers(cfg), timeout=timeout,
                        allow_redirects=False)


def _probe_capabilities(cfg, timeout):
    """One GET /models probe -> {"context_window", "max_output_tokens",
    "vision"}.

    Sniffs, never assumes or fabricates: checks ``meta``, ``top_provider``
    and the top-level entry for known capability fields. Malformed JSON,
    timeouts, 401s and missing entries return None values: discovery is
    best-effort and must never break a turn (#58, #42).
    """
    empty = {"context_window": None, "max_output_tokens": None,
             "vision": None}
    try:
        resp = model_catalog(cfg, timeout)
        if resp.status_code != 200:
            return empty
        entries = (resp.json() or {}).get("data") or []
    except Exception:  # noqa: BLE001 -- best-effort by contract
        return empty
    for entry in entries:
        if not isinstance(entry, dict) or \
                entry.get("id") != cfg.get("model"):
            continue
        meta = entry.get("meta")
        top_provider = entry.get("top_provider")
        win = _first_pos_int((meta, top_provider, entry), _WINDOW_FIELDS)
        out = _first_pos_int((meta, top_provider, entry), _OUTPUT_FIELDS)
        return {"context_window": win, "max_output_tokens": out,
                "vision": _sniff_vision((meta, entry))}
    return empty


def discover_capabilities(cfg, timeout=5):
    """Best-effort model capabilities (``context_window``, ``max_output_tokens``,
    ``vision``).

    Cached per (base_url, model, API key): hits for an hour, misses
    for five minutes.
    Unknown capabilities stay ``None`` rather than being fabricated (#42).
    """
    base, model = _bkey(cfg), str(cfg.get("model", ""))
    if not base or not model:
        return {"context_window": None, "max_output_tokens": None,
                "vision": None}
    key = (base, model, _cred(cfg))
    now = time.time()
    with _WINDOW_LOCK:
        hit = _windows.get(key)
        if hit is not None and hit[1] > now:
            return dict(hit[0])
    caps = _probe_capabilities(cfg, timeout)
    found = bool(caps.get("context_window") or caps.get("max_output_tokens")
                 or caps.get("vision") is not None)
    with _WINDOW_LOCK:
        _windows[key] = (caps, now + (_WINDOW_TTL if found else _MISS_TTL))
    return dict(caps)


def discover_window(cfg, timeout=5):
    """Best-effort context window (tokens) for cfg's model, or None."""
    return discover_capabilities(cfg, timeout=timeout).get("context_window")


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
                tool_delta = getattr(on_delta, "tool_delta", None)
                if tool_delta and (fn.get("name") or fn.get("arguments")):
                    tool_delta(tc.get("index", 0), slot["name"], fn.get("arguments") or "")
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
    """One chat completion, through the gate (see :mod:`agentcore.llm_gate`):
    it may wait for the person's own turn or for a free slot first, and holds
    its slot until the whole reply (stream included) has been read.

    A request the person is waiting on (``_priority`` "user") fails fast, as
    it always did: they see the error and can retry. Optional decisions
    can also request a single attempt with their caller's timeout. Other
    background work is held to a different rule
    (:func:`_chat_background`): no wall-clock cap, and a transient failure is
    retried with exponential backoff instead of ending the job.

    A background call can be preempted (gh #99): when a live user request
    needs its slot, the gate ends this call's connection and the call raises
    :class:`llm_gate.Preempted` -- not a Stop, not a failure -- so the job
    requeues instead of failing. The slot's call id rides on the cfg so the
    transport can register its cancel handle without changing the call shape
    monkeypatched fakes rely on.
    """
    if cfg.get("_priority") == "user" or cfg.get("_single_attempt"):
        with llm_gate.slot(cfg) as call_id:
            cfg["_gate_call_id"] = call_id
            return _chat_request(cfg, messages, tools, on_delta, max_tokens)
    return _chat_background(cfg, messages, tools, on_delta, max_tokens)


def _background_policy():
    """(idle seconds, retries, first delay, delay ceiling, cool-down first,
    cool-down ceiling) from the server's config when it is there, else the
    same defaults."""
    try:
        from server import config as c
        return (c.BACKGROUND_IDLE_S, c.BACKGROUND_RETRIES,
                c.BACKGROUND_BACKOFF_S, c.BACKGROUND_BACKOFF_MAX_S,
                c.ENDPOINT_COOLDOWN_S, c.ENDPOINT_COOLDOWN_MAX_S)
    except Exception:  # noqa: BLE001 - agentcore used on its own
        return 1800, 4, 15, 120, 60, 1800


# Endpoints that background work found down: base url -> (failures, until).
# While cooling off, a background call fails at once (its job ends and the
# loop tries again later) instead of a thread sleeping in backoff for each of
# them: live, 264 accounts pointed at endpoints that no longer exist, and
# in-thread backoff held every job slot.
_down: dict = {}
_down_lock = threading.Lock()


def _unreachable(exc) -> bool:
    """Nothing answered at all (refused, no such host, no connection)."""
    s = str(exc)
    return any(k in s for k in ("Connection refused", "NewConnectionError",
                                "NameResolutionError", "Failed to resolve",
                                "Name or service not known", "ConnectTimeout",
                                "No route to host"))


def endpoint_cooling(url) -> float:
    """Seconds until a background call may try this endpoint again (0 = now)."""
    with _down_lock:
        entry = _down.get(_bkey({"base_url": url}))
    return max(0.0, entry[1] - time.time()) if entry else 0.0


# Overflow selection in the gate checks the same cool-down state: a cooling
# endpoint is unavailable and the other endpoint is tried instead.
llm_gate.set_cooling_check(lambda url: endpoint_cooling(url) > 0)


def _mark_down(cfg, first, ceiling):
    k = _bkey(cfg)
    with _down_lock:
        fails = (_down.get(k) or (0, 0))[0] + 1
        wait = min(first * (2 ** (fails - 1)), ceiling)
        _down[k] = (fails, time.time() + wait)
    return wait


def _mark_up(cfg):
    with _down_lock:
        _down.pop(_bkey(cfg), None)


def transient(exc) -> bool:
    """True for a failure another attempt may not meet: the network, a
    timeout, a cut-off stream, the server busy or failing (408, 409, 425,
    429, 5xx). A refusal of the request itself (other 4xx: bad request,
    context too long, bad key) is the same on every attempt."""
    s = str(exc)
    if s.startswith("network error") or "timed out" in s.lower():
        return True
    m = re.search(r"LLM HTTP (\d{3})", s)
    return bool(m) and (m.group(1) in ("408", "409", "425", "429")
                        or m.group(1).startswith("5"))


def _chat_background(cfg, messages, tools, on_delta, max_tokens):
    """A background request: streamed, so the only time limit is SILENCE
    (no byte for ``idle`` seconds; every streamed token resets it), whatever
    timeout the caller passed.

    Failures back off at two levels. A server that answers but struggles
    (timeout, 429, 5xx) is retried within the call: first delay, doubling, to
    the ceiling (minutes, not an hour). An endpoint where nothing answers, or
    one still failing after those retries, is marked down for a cool-down that
    doubles each time (a minute, up to 30): until it ends, background calls to
    it fail at once, their jobs end, and the loops try again later. Backoff,
    without parking a thread per job on a dead endpoint. Stop, when the caller
    has one, ends a wait between attempts."""
    idle, retries, first, ceiling, cool, cool_max = _background_policy()
    left = 0 if cfg.get("_overflow") else endpoint_cooling(cfg.get("base_url"))
    if left > 0:
        raise LLMError(f"network error: endpoint down, cooling off ({left:.0f}s left)")
    sink = on_delta or (lambda *_: None)
    stop = cfg.get("_stop")
    for attempt in range(retries + 1):
        c = dict(cfg, timeout=idle)
        try:
            with llm_gate.slot(c) as call_id:
                if cfg.get("_overflow"):
                    left = endpoint_cooling(c.get("base_url"))
                    if left > 0:
                        raise LLMError(f"endpoint down, cooling off ({left:.0f}s left)")
                c["_gate_call_id"] = call_id
                out = _chat_request(c, messages, tools, sink, max_tokens)
            _mark_up(c)
            return out
        except (LLMError, requests.RequestException, ValueError) as exc:
            err = exc if isinstance(exc, LLMError) else \
                LLMError(f"network error: {exc}")
            if transient(err) and (_unreachable(err) or attempt >= retries):
                wait = _mark_down(c, cool, cool_max)
                log.warning("background model endpoint %s down (%s); background "
                            "calls to it pause %ds", c.get("base_url"),
                            str(err)[:120], wait)
                raise err from exc
            if attempt >= retries or not transient(err):
                raise err from exc
            delay = min(first * (2 ** attempt), ceiling)
            log.warning("background model call failed (%s); retry %d of %d "
                        "in %ds", str(err)[:160], attempt + 1, retries, delay)
            if stop is not None:
                if stop.wait(delay):
                    raise llm_gate.Stopped() from exc
            else:
                time.sleep(delay)
    raise LLMError("unreachable")  # the loop returns or raises


def _socket_of(resp):
    """The live socket under a streamed response, or None.

    Transport-specific by nature: this reaches through requests ->
    urllib3 -> http.client private attributes. urllib3 >= 1.26 exposes
    the underlying response as ``_original_response`` (on 2.x it is the
    same object ``_fp`` used to be); the ``_fp`` chain is kept as a
    fallback for older transports. Anything else (proxied adapters,
    mocked transports, a future urllib3) simply has no socket here --
    that is an expected miss, not a bug, so only AttributeError is
    caught and anything stranger still surfaces.
    """
    raw = getattr(resp, "raw", None)
    if raw is None:
        return None
    for holder in (getattr(raw, "_original_response", None),
                   getattr(raw, "_fp", None)):
        if holder is None:
            continue
        try:
            sock = holder.fp.raw._sock
        except AttributeError:
            continue
        if isinstance(sock, socket.socket):
            return sock
    return None


def _abort_response(resp) -> bool:
    """End a response's connection now, so the provider frees the slot.

    Returns True when the socket was actually shut down, False when no
    socket handle could be found and the close ran off-thread instead:
    the caller (the gate) must know the difference, because a degraded
    close does not unblock a thread parked in a socket read and a slot
    still held afterwards proves nothing about the provider.

    ``resp.close()`` alone does not unblock a thread parked in a socket
    read (measured: it waited out the server's 30 s silence); shutting
    the socket down does. The reader thread still owns the close, so no
    close races with its read. When no socket handle can be found (other
    transports), the close runs off-thread so a blocking close can never
    stall the request that preempted.
    """
    sock = _socket_of(resp)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:  # already closed: nothing to end
            pass
        return True
    threading.Thread(target=_close_quietly, args=(resp,), daemon=True).start()
    return False


def _close_quietly(resp) -> None:
    try:
        resp.close()
    except Exception:  # noqa: BLE001 - best effort only
        pass


def _chat_request(cfg, messages, tools=None, on_delta=None, max_tokens=None):
    """One chat completion. Returns {content, reasoning, tool_calls:
    [{id,name,arguments}]}: reasoning is the model's thinking channel,
    None when the endpoint has none (#38). Streams SSE when on_delta is
    given; the callback takes (text, channel) with channel in
    {"content", "reasoning"}. ``max_tokens`` (gh #62) bounds the
    completion: the compaction summariser uses it, because a summary
    with no ceiling can come back bigger than the history it replaced
    and the fold stops being a fold.

    Gh #99: a background call can be preempted while its body is still
    arriving -- the gate ends the connection (see :func:`_abort_response`)
    and the call raises :class:`llm_gate.Preempted`, never a partial
    answer. A Stop set in the same instant wins over the preemption: the
    user stopped the job, so it must not requeue.
    """
    stream = on_delta is not None
    asked_usage = _usage_wanted(cfg, stream)
    call_id = cfg.get("_gate_call_id")
    # gh #119 r1: HTTP streaming serves two different needs; either
    # one suffices. A caller that asked for a stream (on_delta set) needs
    # it for live deltas: buffering the body first would deliver every
    # delta at one instant, killing the live turn and the thinking
    # window (test_thinking caught the preemptible-only version). A
    # non-streaming call needs it only when the call can be preempted --
    # a background call with a registered cancel handle -- so the
    # response object exists before the body arrives and a preemption
    # can end the connection mid-body. A non-streaming call nobody can
    # preempt (the person's own one-shot request) keeps the buffered
    # read, so a mid-body failure still raises inside requests.post
    # and _post's retry loop still covers it.
    http_stream = stream or (call_id is not None
                             and cfg.get("_priority") != "user")
    resp = _post(cfg, messages, tools, stream=stream,
                 max_tokens=max_tokens, http_stream=http_stream)
    # gh #58: an older server that 400/422s on stream_options gets the
    # request resent once WITHOUT the field, and the rejection is
    # cached per base_url so the endpoint never pays for the probe
    # again. Any other failure falls through to the error below.
    if (stream and asked_usage and resp.status_code in (400, 422)
            and "stream_options" in _excerpt(resp).lower()):
        with _USAGE_LOCK:
            _usage_rejected.add(_bkey(cfg))
        resp = _post(cfg, messages, tools, stream=stream,
                     want_usage=False, max_tokens=max_tokens,
                     http_stream=http_stream)
    if resp.status_code != 200:
        error = LLMError(f"LLM HTTP {resp.status_code}: {_excerpt(resp)}")
        error.model = cfg.get("model")  # the selected transport, not the parent route
        raise error
    cancelled = threading.Event()
    resp_box: list = [resp]

    def _cancel():
        cancelled.set()
        # gh #119 r1: a cancel that could not reach the socket is a
        # degraded cancel -- tell the gate, so a slot still held
        # afterwards does not mark the endpoint non-preemptible.
        if not _abort_response(resp_box[0]):
            llm_gate.note_cancel_degraded(call_id)

    def _preempted() -> bool:
        if not cancelled.is_set():
            return False
        stop = cfg.get("_stop")
        return not (stop is not None and stop.is_set())

    def _raise_preempted():
        raise llm_gate.Preempted(
            "background inference preempted for a live user request")

    def _raise_stopped():
        # A Stop landed in the same instant as the preemption (or the
        # transport failed while the job was stopping): the user stopped
        # the job, so it ends as Stopped and must not requeue.
        stop = cfg.get("_stop")
        if stop is not None and stop.is_set():
            raise llm_gate.Stopped()
        return False

    if call_id is not None:
        llm_gate.register_cancel(call_id, _cancel)
    try:
        if on_delta is not None and \
                "event-stream" in (resp.headers.get("content-type") or ""):
            try:
                out = _collect_stream(resp, on_delta)
            except Exception:
                if _preempted():
                    _raise_preempted()
                _raise_stopped()
                raise
            finally:
                resp.close()  # gh #23: Stop aborts mid-stream; free the conn
            if _preempted():
                _raise_preempted()
            return out
        # Endpoint ignored stream=true and answered plain JSON (or gave no
        # callback): parse normally. SSE-parsing a JSON body truncates the
        # turn to empty content and zero tool_calls.
        try:
            body = resp.json()
        except Exception as exc:  # noqa: BLE001 - a mid-body failure used to surface inside _post
            if _preempted():
                _raise_preempted()
            _raise_stopped()
            if isinstance(exc, requests.RequestException):
                raise LLMError(f"network error: {exc}") from exc
            raise
        finally:
            resp.close()
        if _preempted():
            _raise_preempted()
    finally:
        if call_id is not None:
            llm_gate.clear_cancel(call_id)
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
