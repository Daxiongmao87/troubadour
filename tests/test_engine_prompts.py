"""An engine-sourced instruction reaches the model for the turn it starts.

gh #42 stopped engine prompts (cron, nightly review, check-ins, project
supervision) from posing as the user's own turns, and did it by dropping
every ``source="engine"`` row from the replay. That also dropped the prompt
of the very turn it started: the request the model received held only the
system message, so a cron or a project worker was never told its task.

Expected values, written before the fix:

1. started  - the engine prompt that starts a turn is in that turn's request
              as a user message (control: the same chat's real request).
2. forgotten - once answered, the prompt is NOT replayed into a later human
              turn (the gh #42 pin: a cron prompt is not human context).
3. kept     - a row flagged ``keep`` (a project note, an approval decision)
              is part of the chat's working context: it is still in the
              request after the turn that read it, and after a later one.
4. failed   - a prompt whose turn ended in an error is not replayed on the
              next attempt (the retry carries its own prompt).

Script-style: PASS/FAIL per check, exit non-zero on any FAIL. Pure store +
loop + a capturing client; no network, no browser, no server.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, loop  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


class Sandbox:
    def get_takeover(self, uid):
        return False

    def ensure(self, uid):
        return {}


store = Store(os.path.join(tempfile.mkdtemp(prefix="tbeng-"), "d.db"))
uid = store.create_user("eng@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k",
                         "model": "m", "context_window": 16384})
SEEN: list[list[dict]] = []


def fake_chat(cfg, messages, tools=None, on_delta=None, **kw):
    SEEN.append(json.loads(json.dumps(messages, default=str)))
    return {"content": "done", "reasoning": None, "tool_calls": [],
            "usage": {}}


client.chat = fake_chat


def turn(chat_id: int, text: str, source: str = "user", **extra) -> str:
    """Store the prompt row the way the engine does, run one turn, and
    return every user-role text the model was sent for it."""
    payload = {"text": text, **extra}
    if source != "user":
        payload["source"] = source
    store.events_append(chat_id, "user_message", payload)
    SEEN.clear()
    loop.run_turn(uid, chat_id, text, store=store, sandbox=Sandbox(),
                  cfg=dict(store.settings_get(uid)),
                  emit=lambda t, p: store.events_append(chat_id, t, p),
                  gate=lambda *a: "allow")
    return "\n".join(str(m.get("content")) for m in SEEN[0]
                     if m.get("role") == "user")


chat = store.chat_create(uid, "work", "agent")["id"]

seen = turn(chat, "PROMPT-ONE do the scheduled thing", "engine")
check("started: the engine prompt is in its own turn's request",
      "PROMPT-ONE" in seen, repr(seen[:80]))

seen = turn(chat, "real human question", "user")
check("forgotten: an answered engine prompt is not replayed to a human turn",
      "PROMPT-ONE" not in seen and "real human question" in seen,
      repr(seen[:120]))

seen = turn(chat, "NOTE-A the user changed the spec", "engine", keep=True)
check("kept: a keep row reaches the turn it arrives in", "NOTE-A" in seen)
seen = turn(chat, "PROMPT-TWO next check", "engine")
check("kept: and is still there two turns later, with the new prompt",
      "NOTE-A" in seen and "PROMPT-TWO" in seen, repr(seen[:160]))
seen = turn(chat, "another human turn", "user")
check("kept: and survives a human turn; the plain prompt does not",
      "NOTE-A" in seen and "PROMPT-TWO" not in seen, repr(seen[:160]))

chat2 = store.chat_create(uid, "retry", "agent")["id"]
store.events_append(chat2, "user_message",
                    {"text": "STALE-ATTEMPT", "source": "engine"})
store.events_append(chat2, "error", {"text": "network error"})
seen = turn(chat2, "FRESH-ATTEMPT", "engine")
check("failed: a prompt whose turn errored is not replayed on the retry",
      "STALE-ATTEMPT" not in seen and "FRESH-ATTEMPT" in seen,
      repr(seen[:120]))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
