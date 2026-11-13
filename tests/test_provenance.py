"""Regression test for gh #19: auto-attached desktop frames must carry
provenance framing so the model never credits the user with an action
the harness performed.

Script-style like the other tests/: plain checks, one PASS/FAIL line
per check, exit non-zero on any FAIL. No server, no docker: a
FakeSandbox returns canned base64. Pinned contract:
- the text part of every vision message appended by loop._attach_shot
  states the frame is harness-attached and NOT user input;
- the label still carries its context (tool name / latest marker);
- the superseded-frame placeholder keeps provenance too (a bare
  "[prior screenshot]" re-opens the misattribution).
"""
from __future__ import annotations

import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import loop  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class FakeSandbox:
    def run(self, user_id, cmd, stdin=None):
        return {"rc": 0, "out": base64.b64encode(b"png").decode()}


msgs: list = []
idx = loop._attach_shot(msgs, FakeSandbox(), 1, "/tmp/a.png", "desktop.click")
text = msgs[idx]["content"][0]["text"]
low = text.lower()
check("attach_states_not_user_input", "not user input" in low, repr(text[:120]))
check("attach_states_harness", "harness" in low, repr(text[:120]))
check("attach_keeps_context", "desktop.click" in text, repr(text[:120]))

idx2 = loop._attach_shot(msgs, FakeSandbox(), 1, "/tmp/b.png", "desktop.key", idx)
old = msgs[idx]["content"]
old_text = old if isinstance(old, str) else str(old)
check("placeholder_keeps_provenance",
      "harness" in old_text.lower() and "screenshot" not in old_text.lower(),
      repr(old_text[:120]))
new_text = msgs[idx2]["content"][0]["text"].lower()
check("second_attach_same_framing",
      "not user input" in new_text and "harness" in new_text,
      repr(new_text[:120]))

fails = sum(1 for _, ok in RESULTS if not ok)
print(f"TOTAL {len(RESULTS)} FAIL {fails}")
sys.exit(1 if fails else 0)
