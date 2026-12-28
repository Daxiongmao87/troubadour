"""Per-turn hooks for project supervision rounds and manager guidance (#24)."""
from __future__ import annotations


def project_hooks(emit, cfg, depth, messages):
    """Wrap emit for durable round completion, waiting and pending guidance."""
    round_finished = cfg.get("_completed_round") if not depth else None
    waiting = cfg.get("_awaiting_answer") if not depth else None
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
        if not depth and (refresh := cfg.get("_project_model_refresh")):
            route = refresh()
            if route and any(cfg.get(k) != route[k] for k in ("base_url", "model", "api_key")):
                cfg.update(route)
                cfg.pop("_fallback", None)
                cfg.pop("_overflow", None)
                emit("status", {"text": "Project worker promoted to the agent model"})
        if not depth and (guidance := cfg.get("_project_guidance")):
            messages.extend({"role": "system", "content": note} for note in guidance())

    def arm():
        state["pending"] = round_finished

    wrapped.finish = finish
    wrapped.waiting = waiting
    return wrapped, begin, arm
