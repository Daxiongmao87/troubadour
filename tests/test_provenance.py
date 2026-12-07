"""Regression test for gh #19: auto-attached desktop frames must carry
provenance framing so the model never credits the user with an action
the harness performed.

Script-style like the other tests/: plain checks, one PASS/FAIL line
per check, exit non-zero on any FAIL. No server, no docker: a
FakeSandbox returns canned base64. Pinned contract:
- the text part of every vision message appended by loop._attach_image
  states the frame is harness-attached and NOT user input;
- the label still carries its context (tool name / latest marker);
- the superseded-frame placeholder keeps provenance too (a bare
  "[prior screenshot]" re-opens the misattribution).
- gh #77 pins the frame's TRIGGER and payload, not only its caption: a
  frame rides only the turn that captured it (never replayed history),
  only real capture output triggers one, its bytes obey the gh #45
  <=1024px JPEG contract that uploads use, and a capture whose file is
  gone says so out loud instead of reading as "desktop unchanged".
- gh #5: the caption states whether the user sees the frame — only a
  published explicit screenshot claims UI visibility; an auto-frame
  says the model only, so the model never acts as if the user saw a
  frame that never reached their transcript.
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile

from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import loop  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


# Real PNG bytes, not the literal b"png". gh #77 routes a frame through
# agentcore.vision.data_url -- the gh #45 <=1024px JPEG q85 contract --
# which DECODES the image, so the payload this suite used to hand in
# (base64.b64encode(b"png")) only ever worked because the old code pasted
# bytes in without looking at them. That fixture encoded the no-validation
# behaviour, not the contract; the wording checks below are unchanged and
# now run against bytes a real endpoint would accept.
_BUF = io.BytesIO()
Image.new("RGB", (1600, 900), (10, 20, 30)).save(_BUF, format="PNG")
PNG_B64 = base64.b64encode(_BUF.getvalue()).decode()


class FakeSandbox:
    """A capture that produced bytes (see PNG_B64 for what they are)."""

    def run(self, user_id, cmd, stdin=None):
        return {"rc": 0, "out": PNG_B64}


msgs: list = []
idx = loop._attach_image(msgs, FakeSandbox(), 1, "/tmp/a.png", "desktop.click")
text = msgs[idx]["content"][0]["text"]
low = text.lower()
check("attach_states_not_user_input", "not user input" in low, repr(text[:120]))
check("attach_states_harness", "harness" in low, repr(text[:120]))
check("attach_keeps_context", "desktop.click" in text, repr(text[:120]))

idx2 = loop._attach_image(msgs, FakeSandbox(), 1, "/tmp/b.png", "desktop.key", idx)
old = msgs[idx]["content"]
old_text = old if isinstance(old, str) else str(old)
check("placeholder_keeps_provenance",
      "harness" in old_text.lower() and "screenshot" not in old_text.lower(),
      repr(old_text[:120]))
new_text = msgs[idx2]["content"][0]["text"].lower()
check("second_attach_same_framing",
      "not user input" in new_text and "harness" in new_text,
      repr(new_text[:120]))

# gh #5: an auto-frame (desktop.key here, user_sees defaults False)
# must not claim the user sees it; a published explicit screenshot must.
check("auto_frame_does_not_claim_ui_visibility",
      "does not see this frame" in new_text
      and "the user sees this same frame" not in new_text,
      repr(new_text[:160]))
seen_msgs: list = []
loop._attach_image(seen_msgs, FakeSandbox(), 1, "/tmp/c.png",
                  "desktop.screenshot", None, None, user_sees=True)
seen_text = seen_msgs[0]["content"][0]["text"].lower()
check("published_frame_claims_ui_visibility",
      "the user sees this same frame" in seen_text,
      repr(seen_text[:160]))


# --- gh #77: a frame rides the turn that captured it, nothing else ------
# Pinned contract, from the owner's report ("did you invoke a desktop tool
# call? if not, that's a defect"):
#   * replayed history that mentions a capture attaches NO frame;
#   * only real capture output triggers one -- a traceback or a grep
#     pattern that merely contains the path must not;
#   * the frame obeys the gh #45 downscale contract (<=1024px JPEG q85),
#     the same encoder uploads use;
#   * a capture whose file is gone degrades LOUDLY (a status event), never
#     as a silent no-op that reads to the agent as "desktop unchanged".
CAP = "/home/guest/workspace/screenshots/desktop-1795530215.png"


def safe(name: str, fn) -> None:
    """check() that turns an exception into a FAIL, never a crash."""
    try:
        ok, detail = fn()
    except Exception as exc:                      # noqa: BLE001
        ok, detail = False, repr(exc)[:160]
    check(name, ok, detail)


class DeadSandbox:
    """The path is gone: rc != 0 and no bytes (bug 3's exact shape)."""

    def run(self, user_id, cmd, stdin=None):
        return {"rc": 1, "out": ""}


def _has_frame(msgs):
    return any(isinstance(m.get("content"), list)
               and any(isinstance(p, dict) and p.get("type") == "image_url"
                       for p in m["content"])
               for m in msgs)


def _assembly_frames_history():
    """Re-assemble a stored chat whose replayed history holds a capture
    path, through the same entry point a fold uses. Returns
    ``(path_visible_in_array, frame_attached, shot_idx)``."""
    from server.db import Store          # local: needs the sys.path above
    st = Store(os.path.join(tempfile.mkdtemp(prefix="tb77-"), "t.db"))
    uid = st.create_user("frame77@x.io", "pass-1234")
    cid = st.assistant_chat(uid)
    st.events_append(cid, "user_message", {"text": "look at the screen"})
    st.events_append(cid, "tool_call", {"call_id": "c1",
                                        "name": "desktop.screenshot",
                                        "args": {}})
    st.events_append(cid, "tool_result", {"call_id": "c1", "ok": True,
                                          "output": CAP})
    msgs, shot_idx = loop._rebuild_messages(
        st, cid, {}, lambda t, p: None,
        {"role": "system", "content": "sys"}, uid)
    return CAP in json.dumps(msgs, default=str), _has_frame(msgs), shot_idx


safe("replayed_history_attaches_no_frame", lambda: (
    # The owner's defect: a capture from an EARLIER turn is re-read from
    # disk and ridden onto every later request as "desktop (latest)".
    # path_in_array is the control that makes a missing frame evidence:
    # without it the check would pass on a history that never replayed
    # the row at all.
    (lambda seen, frame, idx: (
        seen and not frame and idx is None,
        f"path_in_array={seen} frame={frame} shot_idx={idx}"))(
        *_assembly_frames_history())))

safe("capture_path_anchored_to_capture_output", lambda: (
    # A path inside TEXT is not a capture. The tool that produced one
    # returns the path as its whole output; a traceback quoting it, or a
    # grep pattern that happens to match it, is not an action worth
    # re-sending a frame for.
    loop._capture_path(CAP + "\n") == CAP
    and loop._capture_path(
        f"Traceback (most recent call last):\n  File \"x.py\", line 3\n"
        f"FileNotFoundError: {CAP}") is None
    and loop._capture_path(
        "grep -rn '(/home/guest/workspace/screenshots/\\S+\\.png)' .")
    is None, ""))

def _attach_events():
    """Attach one frame with ``emit`` wired; return ``(idx, events)``."""
    ev: list = []
    msgs: list = []
    idx = loop._attach_image(msgs, FakeSandbox(), 1, "/tmp/shot.png",
                            "desktop.screenshot", None,
                            lambda t, p: ev.append((t, p)))
    return idx, ev


safe("frame_attach_says_so", lambda: (
    # gh #77: the owner could not settle "was the frame delivered?" from
    # the transcript, because a frame existed only in the outgoing
    # request and was never a stored event. Attaching one leaves a row
    # that says so, which is the record both sides were arguing over.
    (lambda idx, ev: (idx is not None
                      and any(t == "status"
                              and "attach" in str(p).lower()
                              for t, p in ev), str(ev)[:140]))(
        *_attach_events())))

safe("frame_uses_the_downscale_contract", lambda: (
    (lambda m, i: (m[i]["content"][1]["image_url"]["url"]
                   .startswith("data:image/jpeg;base64,"),
                   m[i]["content"][1]["image_url"]["url"][:30]))(
        *(lambda ms: (ms, loop._attach_image(ms, FakeSandbox(), 1,
                                            "/tmp/shot.png",
                                            "desktop.screenshot")))([]))))

def _lost_capture_events():
    """Attach a capture whose file is gone; return the events emitted."""
    ev: list = []
    loop._attach_image([], DeadSandbox(), 1, "/tmp/gone.png",
                      "desktop.screenshot", None,
                      lambda t, p: ev.append((t, p)))
    return ev


safe("lost_capture_emits_a_status_event", lambda: (
    # gh #77 bug 3: the bytes could not be read, so the model went out
    # with no frame while its own tool result still named the path. The
    # silence is what made the owner's question unanswerable -- a frame
    # that did NOT make the trip has to be a row in the transcript too.
    (lambda ev: (any(t == "status" and "frame" in str(p).lower()
                     for t, p in ev), str(ev)[:140]))(
        _lost_capture_events())))

fails = sum(1 for _, ok in RESULTS if not ok)
print(f"TOTAL {len(RESULTS)} FAIL {fails}")
sys.exit(1 if fails else 0)
