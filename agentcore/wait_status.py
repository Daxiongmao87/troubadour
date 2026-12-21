"""Per-turn wait-status dedupe for the agent loop (#252).

Kept out of agentcore/loop.py so the turn loop stays within the repository's
1000-line file rule.
"""


def once_wait_note(emit, seen):
    """Return a wait-note callback that emits each reason once per turn."""
    def note(why):
        if why in seen:
            return
        seen.add(why)
        emit("status", {"text": why})
    return note
