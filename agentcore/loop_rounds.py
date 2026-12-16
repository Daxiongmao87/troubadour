"""Per-turn hooks for project supervision rounds and manager guidance (#24)."""
from __future__ import annotations


def project_hooks(emit, cfg, depth, messages):
    """Wrap emit for durable round completion and inject pending guidance."""
    round_finished = cfg.get("_completed_round") if not depth else None
    state = {"pending": None}

    def finish():
        pending = state["pending"]
        if pending is not None:
            state["pending"] = None
            pending()

    def wrapped(kind, payload):
        emit(kind, payload)
        if kind in ("assistant_message", "error"):
            finish()

    def begin():
        finish()
        if not depth and (guidance := cfg.get("_project_guidance")):
            messages.extend({"role": "system", "content": note} for note in guidance())

    def arm():
        state["pending"] = round_finished

    return wrapped, begin, arm
