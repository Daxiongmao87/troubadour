"""No-progress steering for repeated identical tool calls (#248).

Kept out of agentcore/loop.py so the turn loop stays within the repository's
1000-line file rule. The guard is advisory: it adds one kept engine note that
asks the model to change approach and never ends the turn.
"""
import hashlib
import json

#: After this many identical tool calls return the same result, steer once.
#: A progress notice, not a turn ceiling: only the user's stop ends a turn.
REPEAT_STEER_AT = 3


def tool_signature(name, args, raw, ok, output):
    """Stable identity of one tool call + its result for no-progress steering."""
    try:
        canon = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        canon = str(raw)
    digest = hashlib.sha256(str(output).encode("utf-8", "replace")).hexdigest()[:16]
    return (str(name), canon, bool(ok), digest)


def record_tool_signature(seen, sig, threshold=REPEAT_STEER_AT):
    """Count one call/result signature; True exactly when it crosses threshold."""
    seen[sig] = seen.get(sig, 0) + 1
    return seen[sig] == threshold


def steer_repeats(tool_seen, round_sigs, messages, emit):
    """Append one kept engine note when a call/result pair repeats identically."""
    steered = []
    for sig_name, sig in round_sigs:
        if record_tool_signature(tool_seen, sig):
            steered.append(sig_name)
    if not steered:
        return
    names = ", ".join(dict.fromkeys(steered))
    note = (
        "[harness note] The same tool call returned the same result "
        f"{REPEAT_STEER_AT} times ({names}); it is making no progress. "
        "Do not repeat it — change your approach, rephrase, or answer "
        "with what you have so far.")
    messages.append({"role": "user", "content": note})
    emit("user_message", {
        "text": note, "source": "engine", "keep": True,
        "row": f"{names} returned the same result "
               f"{REPEAT_STEER_AT} times with no progress; asked it "
               "to change its approach."})
