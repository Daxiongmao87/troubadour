"""Capability-aware generation budgets, length-exhaustion diagnostics, and loop progress.

Owns the #42 policy for both interactive and background execution paths:
- Never fabricate arbitrary fixed output limits when a model's capabilities are
  unknown; derive limits from discovered/configured model capabilities,
  remaining context window, and explicit caller policy.
- Classify ``finish_reason=length`` distinctly from empty stops, malformed tool
  calls, and transport errors using provider usage/finish telemetry without
  exposing private reasoning or secrets in user-facing text.
- Plan condition-changing recovery (lift restrictive output cap, compact tight
  context, continue partial output, steer concise completion, or reject
  incomplete tool calls without executing them or replaying prior side effects).
- Prevent runaway non-progressing failure loops via meaningful progress
  detection rather than arbitrary task-length ceilings.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass

from .context import _DEFAULT_MARGIN, _cfg_tokens, _estimate, _window

log = logging.getLogger("troubadour.agent")

#: Minimum remaining context tokens considered tight enough to warrant
#: compaction when a response terminates with finish_reason="length".
_TIGHT_REMAINING_TOKENS = 1024

#: Maximum partial-output continuation hops within a single turn when each
#: continuation makes genuine forward progress; prevents infinite loops on a
#: server that streams degenerate repetitions under finish_reason="length".
_DEFAULT_CONTINUATION_LIMIT = 8

#: Default consecutive identical non-progressing failure rounds before halting.
#: Bounds broken failure loops without capping productive multi-step tasks.
DEFAULT_STALL_LIMIT = 4

_STEER_CONCISE = (
    "[harness recovery] Your previous response hit the output length limit "
    "(finish_reason=length) before producing a final message or complete tool "
    "call. Do not repeat completed reasoning or re-run already-completed tools; "
    "emit the concise final answer or next small tool call directly."
)

_CONTINUE_PARTIAL = (
    "[harness recovery] Your previous response was cut off by the output "
    "length limit (finish_reason=length). Continue immediately from the exact "
    "point where it stopped without repeating text you already wrote."
)


def _pos_int(val) -> int | None:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def extract_usage(resp: dict | None) -> dict:
    """Safely normalize provider usage telemetry without raising."""
    usage = (resp or {}).get("usage")
    if not isinstance(usage, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    pt = _pos_int(usage.get("prompt_tokens") or usage.get("input_tokens")) or 0
    ct = _pos_int(usage.get("completion_tokens") or usage.get("output_tokens")) or 0
    rt = _pos_int(usage.get("reasoning_tokens")) or 0
    for details_key in ("completion_tokens_details", "output_tokens_details"):
        details = usage.get(details_key)
        if isinstance(details, dict) and not rt:
            rt = _pos_int(details.get("reasoning_tokens")) or 0
    return {"prompt_tokens": pt, "completion_tokens": ct, "reasoning_tokens": rt}


def discovered_output_cap(cfg: dict) -> int | None:
    """Discovered or explicitly configured model output ceiling, else None.

    Returns None when unknown so callers omit ``max_tokens`` and let the
    endpoint apply its own supported capacity instead of a fabricated cap.
    """
    for key in ("max_output_tokens_detected", "model_max_output_tokens"):
        v = _pos_int(cfg.get(key))
        if v:
            return v
    return None


def initial_max_tokens(cfg: dict) -> int | None:
    """Explicit per-call output cap requested on ``cfg``, else None.

    Ordinary interactive and background turns leave ``max_tokens`` unset unless
    explicitly requested by a caller or policy, avoiding artificial caps that
    starve reasoning models.
    """
    return _pos_int(cfg.get("max_tokens"))


def remaining_context_tokens(cfg: dict, messages: list, schema_chars: int,
                             usage: dict | None = None) -> int | None:
    """Estimated tokens left in the model's context window after the prompt."""
    window = _window(cfg)
    if not window:
        return None
    pt = (usage or {}).get("prompt_tokens") or 0
    if not pt:
        _, est = _estimate(cfg, messages, schema_chars)
        pt = int(est)
    return max(0, window - pt)


def split_tool_calls(calls: list[dict]) -> tuple[list[tuple[int, dict, dict]],
                                                 list[tuple[int, dict, str]]]:
    """Partition tool calls into (valid_calls, invalid_calls) without executing.

    Each valid entry is ``(index, call_dict, parsed_args_dict)``.
    Each invalid entry is ``(index, call_dict, raw_arguments)``.
    """
    valid: list[tuple[int, dict, dict]] = []
    invalid: list[tuple[int, dict, str]] = []
    for index, c in enumerate(calls or ()):
        name = str(c.get("name") or "").strip()
        raw = c.get("arguments")
        raw_str = "{}" if raw is None or raw == "" else str(raw)
        if not name:
            invalid.append((index, c, raw_str))
            continue
        try:
            args = json.loads(raw_str)
        except (TypeError, ValueError):
            args = None
        if isinstance(args, dict):
            valid.append((index, c, args))
        else:
            invalid.append((index, c, raw_str))
    return valid, invalid


@dataclass
class CompletionDiagnosis:
    """Structured classification of one model completion."""
    cause: str
    finish_reason: str | None
    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int
    has_reasoning: bool
    has_content: bool
    has_tool_calls: bool
    incomplete_tool_count: int
    remaining_context: int | None
    requested_max_tokens: int | None


def inspect_completion(resp: dict, cfg: dict, messages: list,
                       schema_chars: int = 0,
                       requested_max_tokens: int | None = None) -> CompletionDiagnosis:
    """Inspect finish reason, content, tool calls, and usage telemetry."""
    fr = (resp or {}).get("finish_reason")
    content = ((resp or {}).get("content") or "").strip()
    reasoning = ((resp or {}).get("reasoning") or "").strip()
    calls = (resp or {}).get("tool_calls") or []
    usage = extract_usage(resp)
    remaining = remaining_context_tokens(cfg, messages, schema_chars, usage)
    _, invalid = split_tool_calls(calls)

    if fr == "length":
        if calls and invalid:
            cause = "length_incomplete_tool_calls"
        elif content and not calls:
            cause = "length_partial_output"
        elif not content and not calls:
            if remaining is not None and remaining <= _TIGHT_REMAINING_TOKENS:
                cause = "length_context_tight"
            elif reasoning or usage["reasoning_tokens"] > 0 or usage["completion_tokens"] > 0:
                cause = "length_reasoning_exhaustion"
            else:
                cause = "length_truncated_empty"
        else:
            cause = "ok"
    elif not calls and not content:
        cause = "empty_stop"
    else:
        cause = "ok"

    return CompletionDiagnosis(
        cause=cause,
        finish_reason=fr,
        prompt_tokens=usage["prompt_tokens"],
        completion_tokens=usage["completion_tokens"],
        reasoning_tokens=usage["reasoning_tokens"],
        has_reasoning=bool(reasoning or usage["reasoning_tokens"] > 0),
        has_content=bool(content),
        has_tool_calls=bool(calls),
        incomplete_tool_count=len(invalid),
        remaining_context=remaining,
        requested_max_tokens=requested_max_tokens,
    )


def safe_length_error(diag: CompletionDiagnosis) -> str:
    """Actionable, secret-free and reasoning-free explanation for length exhaustion."""
    fr = diag.finish_reason or "length"
    if diag.cause == "length_context_tight":
        return (f"model hit context/output limit after recovery "
                f"(finish_reason={fr}); shorten the request or raise the "
                f"model's context window in Settings")
    if diag.has_reasoning:
        return (f"model exhausted its output token budget during reasoning "
                f"before emitting a response after recovery (finish_reason={fr})")
    return (f"model returned no content after recovery "
            f"(finish_reason={fr})")


def plan_empty_length_recovery(diag: CompletionDiagnosis, cfg: dict, *,
                               can_compact: bool,
                               compacted_for_length: bool,
                               budget_lifted: bool,
                               steered: bool) -> dict:
    """Choose a condition-changing recovery action for empty finish_reason=length.

    Returns ``{"action": ..., ...}`` where action is one of:
    - ``"raise_budget"``: lift or clear an unnecessarily restrictive max_tokens
    - ``"compact_context"``: force compaction to free output room in the window
    - ``"steer_concise"``: inject concise-output turn-local recovery guidance
    - ``"escalate"``: provider hard limit reached; stop cleanly without looping
    """
    req = diag.requested_max_tokens
    cap = discovered_output_cap(cfg)
    rem = diag.remaining_context

    # 1. If a restrictive caller/config max_tokens was sent, lift it within
    #    supported capacity while leaving compact_margin_tokens headroom so
    #    _fit() on the retry never trims the prompt or drops tool schemas.
    if req and not budget_lifted:
        upper = cap
        if rem is not None:
            margin = _cfg_tokens(cfg, "compact_margin_tokens", _DEFAULT_MARGIN)
            fit_headroom = max(0, rem - margin)
            upper = min(upper, fit_headroom) if upper else fit_headroom
        if upper is None:
            return {"action": "raise_budget", "next_max_tokens": None}
        if upper > req:
            return {"action": "raise_budget", "next_max_tokens": upper}

    # 2. If remaining context is tight and compaction is available, free room.
    if (can_compact and not compacted_for_length
            and rem is not None and rem <= _TIGHT_REMAINING_TOKENS):
        return {"action": "compact_context"}

    # 3. Otherwise change conditions via concise-completion guidance (once).
    if not steered:
        return {"action": "steer_concise", "guidance": _STEER_CONCISE}

    return {"action": "escalate"}


def continuation_prompt() -> str:
    """Turn-local prompt used to resume truncated partial output."""
    return _CONTINUE_PARTIAL


def incomplete_tool_feedback(name: str, finish_reason: str | None) -> str:
    """Non-executing tool result explaining argument truncation."""
    if finish_reason == "length":
        return (
            f"Tool call '{name}' was NOT executed because its arguments were "
            "truncated by the model's output length limit (finish_reason=length). "
            "Do not replay tools that already succeeded; split large writes or "
            "emit smaller valid JSON arguments."
        )
    return "Tool arguments must be a JSON object. Correct them and try again."


def stall_limit(cfg: dict | None = None) -> int:
    """Configured consecutive non-progressing failure limit."""
    if cfg:
        v = _pos_int(cfg.get("loop_stall_limit"))
        if v:
            return v
    try:
        from server import config as _cfg
        v = _pos_int(getattr(_cfg, "LOOP_STALL_LIMIT", None))
        if v:
            return v
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_STALL_LIMIT


class LoopProgressTracker:
    """Detect repeated non-progressing failure loops without capping long tasks."""

    def __init__(self, limit: int = DEFAULT_STALL_LIMIT):
        self.limit = max(2, int(limit))
        self._last_sig: str | None = None
        self._streak = 0
        self.continuations = 0
        self.max_continuations = _DEFAULT_CONTINUATION_LIMIT

    def record_progress(self) -> None:
        """Reset failure streak whenever meaningful forward work occurs."""
        self._last_sig = None
        self._streak = 0

    def record_failure_round(self, signature_parts: list[str]) -> bool:
        """Record a non-progressing failure round; True when stalled."""
        raw = "|".join(signature_parts)
        sig = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:16]
        if sig == self._last_sig:
            self._streak += 1
        else:
            self._last_sig = sig
            self._streak = 1
        return self._streak >= self.limit
