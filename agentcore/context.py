"""What this request costs and what the window allows.

Owns the token/char arithmetic behind every fit decision: the bounds
and reserves of a window, the config-chain reads, the char/token
estimator and budget, the request size, the context-error classifier,
and the image charge. No dependency on the other agentcore modules.
"""
import json
import re

# gh #62: the fit's own bounds.
#: What one attached image is charged when nothing is configured.
#: vision.data_url caps every attachment at 1024px JPEG q85
#: (agentcore/vision.py:14-16), so a frame is a bounded cost and this
#: number only has to be in the right ballpark for the endpoint.
_IMAGE_TOKENS_FALLBACK = 1024


#: What fraction of an endpoint-measured ceiling the reactive path
#: adopts as this turn's chars-per-token bound. One rejection says the
#: true ratio is at most chars/budget; the margin keeps the resend on
#: the safe side of a measurement that is itself an estimate.
_RECALIBRATE = 0.8


#: What fraction of the history budget a retry aims at (gh #62). A
#: rejection bounds the true chars-per-token from above and nothing
#: else: aim at that ceiling alone and the resend is still over by
#: whatever the estimate missed. Aiming below the budget shrinks the
#: body in real tokens however wrong the estimate turned out to be.
_RETRY_SLACK = 0.75


# gh #58: token-based compaction. The ratio is the one honest size
# signal a server without a counting endpoint can give: its own
# prompt_tokens against a request whose char count we computed. Until
# the first sample lands the pessimistic default over-counts, which
# compacts early instead of dying mid-turn; measured traffic with
# tools and code sits near 3.2 chars/token, not prose's 4.9.
PESSIMISTIC_RATIO = 2.0


_DEFAULT_WINDOW = 32768
_DEFAULT_MAX_OUTPUT = 4096
_DEFAULT_MARGIN = 1024


try:
    from server import config as _config
except Exception:  # noqa: BLE001 -- agentcore standalone fallback
    _config = None


# gh #58: the endpoint refused a window for this base_url+model, so
# the built-in default is in play. Named inside the compaction status
# rather than as its own turn-start event: the transcript is the
# conversation, and a guess only deserves airtime when it is actually
# steering a fold. The resting state is visible in Settings, where the
# Context window field shows what was and was not detected.


# gh #58: the context-length 400 family. Wordings seen in the wild
# across OpenAI-compatible servers; the reactive fold keys on this.
_CONTEXT_ERR = re.compile(
    r"context[_ -]?length|context window|too many tokens|"
    r"maximum context|prompt is too long|exceeds the (?:model|context)|"
    r"exceeds the available context size|exceed_context_size_error",
    re.IGNORECASE)


def _looks_like_context_error(text) -> bool:
    """True when an LLMError text is the window blowing up (gh #58)."""
    return bool(_CONTEXT_ERR.search(str(text)))


_LLAMA_CONTEXT_COUNTS = re.compile(
    r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)",
    re.IGNORECASE)


def _observe_context_error(store, user_id, cfg, messages, error, schema_chars):
    """A numeric llama.cpp rejection supplies an actual request token count.

    Generic context errors supply only an upper bound; never enter those
    into the persisted EMA as though they were measurements. Attribute a
    measured error to the model that answered, including overflow routing.
    """
    match = _LLAMA_CONTEXT_COUNTS.search(str(error))
    if match is None:
        return None
    requested, available = map(int, match.groups())
    if not 0 < available < requested:
        return None
    actual_model = getattr(error, "model", None)
    if actual_model is not None or not cfg.get("_overflow"):
        measured_cfg = dict(cfg, model=actual_model or cfg.get("model"))
        _observe_ratio(store, user_id, measured_cfg, messages,
                       {"prompt_tokens": requested}, schema_chars)
    return requested, available


def _context_retry_bound(cfg, messages, schema_chars, counts):
    """Tighten only this turn; use measured request/slot sizes when known."""
    if counts:
        requested, available = counts
        cfg["context_window"] = min(_window(cfg) or available, available)
    else:
        requested = _window(cfg)
    if requested and _budget(cfg)[0]:
        ceiling = _request_chars(cfg, messages, schema_chars) / requested
        cfg["token_ratio"] = max(min(_ratio(cfg), ceiling * _RECALIBRATE), 1.0)


def _window(cfg) -> int:
    """The token window this request is budgeted against (gh #58).

    Engine resolves the full override chain into cfg and it never
    lands on 0 (the built-in default closes the chain). A cfg with no
    window -- a unit harness or a direct caller outside the engine --
    gets 0, which means "no token trigger": that caller has no
    resolved endpoint and must not inherit a guess, so it keeps the
    gh #49 character cap semantics instead."""
    try:
        w = int(cfg.get("context_window") or 0)
    except (TypeError, ValueError):
        w = 0
    return w if w > 0 else 0


def _cfg_tokens(cfg, key, fallback) -> int:
    """A positive token count from cfg, else the host config, else
    the built-in fallback (gh #58)."""
    try:
        v = int(cfg.get(key) or 0)
        if v > 0:
            return v
    except (TypeError, ValueError):
        pass
    if _config is not None:
        try:
            v = int(getattr(_config, key.upper(), 0) or 0)
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
    return fallback


def _ratio(cfg) -> float:
    """Measured chars/token for this account+model (gh #58).

    cfg carries the persisted EMA when one exists; with no samples
    yet the pessimistic default stands, so an uncalibrated account
    compacts early rather than trusting a prose-era constant."""
    try:
        r = float(cfg.get("token_ratio") or 0)
    except (TypeError, ValueError):
        r = 0.0
    return r if r > 0 else PESSIMISTIC_RATIO


def _image_tokens(cfg) -> int:
    """Tokens charged for one attached image part (gh #62).

    An image used to be charged nothing at all: ``_context_chars`` sums
    the text of a parts array and an image part has none, so a request
    carrying a screenshot measured as if the screenshot were not there.
    ``vision.data_url`` re-encodes every attachment to a <=1024px JPEG
    q85 (agentcore/vision.py:14-16), so the cost is bounded and roughly
    model-independent; the value is configuration because which endpoint
    is being talked to decides it."""
    try:
        v = int(cfg.get("compact_image_tokens") or 0)
        if v > 0:
            return v
    except (TypeError, ValueError):
        pass
    if _config is not None:
        try:
            v = int(getattr(_config, "COMPACT_IMAGE_TOKENS", 0) or 0)
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
    return _IMAGE_TOKENS_FALLBACK


def _row_text_chars(m) -> int:
    """The text one row carries: a string counts whole, a parts array
    counts its text parts. An image part carries no text, so it measures
    zero here and is charged by ``_row_chars`` instead -- gh #62's
    accounting hole was that nothing charged it anywhere."""
    c = m.get("content")
    if isinstance(c, str):
        return len(c)
    if isinstance(c, list):
        return sum(len(str(p.get("text", ""))) for p in c
                   if isinstance(p, dict))
    return 0


def _row_call_chars(m) -> int:
    """A row's tool-call payload, serialized: truncating it would hand
    the endpoint invalid JSON, so the fit treats it as uncuttable."""
    return len(json.dumps(m.get("tool_calls") or ""))


def _row_images(m) -> int:
    """How many image parts a row attaches."""
    c = m.get("content")
    if isinstance(c, list):
        return sum(1 for p in c if isinstance(p, dict)
                   and p.get("type") == "image_url")
    return 0


def _row_chars(cfg, m) -> float:
    """What one row costs the outgoing request: its text, its tool-call
    payload, and the image charge for its attachments -- that charge
    expressed in chars at this account's ratio, so ``_estimate`` lands on
    exactly ``_image_tokens`` tokens per image however the ratio is
    calibrated.

    The single owner of per-row cost. ``_request_chars`` is its sum and
    the fit accounts cuts through it, so a total can never disagree with
    the rows it is made of: gh #62's spin re-serialized the whole array
    to answer "how big is it now" once per trim pass."""
    return (_row_text_chars(m) + _row_call_chars(m)
            + _row_images(m) * _image_tokens(cfg) * _ratio(cfg))


def _request_chars(cfg, messages, schema_chars=0) -> float:
    """The one size of an array about to be sent: every row's cost plus
    the tool schemas ``client.chat`` appends. gh #58 added the schemas at
    two call sites by hand and missed the images at both; this is the
    single owner."""
    return sum(_row_chars(cfg, m) for m in messages) + schema_chars


def _estimate(cfg, messages, schema_chars=0):
    """(chars, est_tokens) of the array about to be sent (gh #58)."""
    chars = _request_chars(cfg, messages, schema_chars)
    return chars, chars / _ratio(cfg)


def _budget(cfg):
    """(budget_tokens, ratio): the history a request may carry (gh #58).

    window - max_output - margin, with the advanced compact_chars
    floor applied when set (gh #58: 0 means "no extra cap", not
    "off"). A window smaller than the reserve bottoms out at 0, which
    compacts every call -- honest for a misconfigured endpoint.

    budget_tokens is None when no window is resolved: the trigger
    then falls back to the gh #49 character cap, because inventing a
    window for a caller outside the engine's override chain is
    exactly the guess #58 exists to stop.
    """
    window = _window(cfg)
    ratio = _ratio(cfg)
    if not window:
        return None, ratio
    budget = window - _cfg_tokens(cfg, "max_output_tokens",
                                  _DEFAULT_MAX_OUTPUT) \
        - _cfg_tokens(cfg, "compact_margin_tokens", _DEFAULT_MARGIN)
    cc = _cap_chars(cfg)
    if cc > 0:
        budget = min(budget, cc / ratio)
    return max(budget, 0.0), ratio


def _cap_chars(cfg) -> int:
    """The advanced compact_chars floor (0 = no extra cap)."""
    try:
        return max(int(cfg.get("compact_chars") or 0), 0)
    except (TypeError, ValueError):
        return 0


def _observe_ratio(store, user_id, cfg, messages, usage, schema_chars):
    """Fold this call's real prompt_tokens into the calibration EMA.

    gh #58: the trigger gets calibrated on the account's own traffic
    instead of an inherited constant. Advisory by contract: a store
    that cannot write or a usage frame with no prompt_tokens simply
    leaves yesterday's ratio standing."""
    try:
        pt = int((usage or {}).get("prompt_tokens") or 0)
    except (TypeError, ValueError):
        return
    if pt <= 0:
        return
    chars = _request_chars(cfg, messages, schema_chars)
    if chars <= 0:
        return
    try:
        store.settings_record_ratio(user_id, cfg.get("model") or "",
                                    chars / pt)
    except Exception:  # noqa: BLE001 -- calibration never kills a turn
        pass


def _context_chars(messages):
    """Ratio-free character estimate of an assembled request: text parts
    count full length, tool-call payloads count serialized. No image
    charge and no calibration -- the summariser bounds its own prompt
    with this, where no account ratio exists. ``_request_chars`` is the
    owner that charges images and adds the schemas -- gh #49.
    """
    return sum(_row_text_chars(m) + _row_call_chars(m) for m in messages)
