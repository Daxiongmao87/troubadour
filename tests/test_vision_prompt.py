"""The model is told whether it can actually see (issue #6).

The system prompt claimed, unconditionally, that desktop frames arrive in the
model's context. Whether they do is decided per call by the vision gate
(agentcore.loop._vision_mode), and when they did not, the model was never
told: it narrated screens it never received, or insisted a frame it did
receive never arrived. After an ``auto`` strip (the endpoint rejected images)
the chat silently became text-only, and only the transcript, not the model,
was told.

Expected values, written before the fix:

1. prompt by capability - vision "off": the system prompt says the model
   cannot see the screen and does NOT claim frames are auto-attached;
   "on" and "auto": it claims them, as before. The prompt differs by
   capability (the regression someone would reintroduce by refactoring
   ``system()``).
2. the gate reaches the model - run_turn with vision off sends that prompt.
3. an ``auto`` strip is told to the model - after the endpoint rejects images
   the very next request carries a note that the chat is text-only, and the
   note is still there on a LATER turn (the images are gone from replay, so
   the note has to persist or the model forgets and the user is talking to a
   blind model neither of them knows about).

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Pure store +
loop + a scripted client; no network.
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from agentcore import client, loop, prompts, tools  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:150]}")


store = Store(os.path.join(tempfile.mkdtemp(prefix="tbvis-"), "d.db"))
uid = store.create_user("v@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k", "model": "m",
                         "context_window": 24000})

# ---- 1. the prompt differs by capability
off = prompts.system(uid, store, vision="off")
on = prompts.system(uid, store, vision="on")
auto = prompts.system(uid, store, vision="auto")
check("1a. vision off: the prompt says the model cannot see the screen",
      "cannot see" in off.lower() and "auto-attached" not in off, off[300:520])
check("1b. vision on and auto: frames are claimed as before",
      "auto-attached" in on and "auto-attached" in auto)
check("1c. the prompt differs by capability", off != on)

# ---- 2/3. through the loop
buf = io.BytesIO()
Image.new("RGB", (64, 64), (10, 120, 200)).save(buf, "PNG")
PNG = base64.b64encode(buf.getvalue()).decode()


class Sandbox:
    def get_takeover(self, uid):
        return False

    def ensure(self, uid):
        return {}

    def run(self, uid, cmd, stdin=None):
        return {"rc": 0, "out": PNG if cmd.startswith("base64") else "", "err": ""}


tools.execute = lambda *a, **k: (True, "/home/guest/workspace/screenshots/desktop-1.png")
SEEN: list[list[dict]] = []
MODE = {"reject_images": False}


def fake(cfg, messages, tools=None, on_delta=None, **kw):
    if not tools:
        return {"content": "summary", "reasoning": None, "tool_calls": [], "usage": {}}
    SEEN.append(json.loads(json.dumps(messages)))
    has_img = any(isinstance(m.get("content"), list)
                  and any(p.get("type") == "image_url" for p in m["content"]) for m in messages)
    if MODE["reject_images"] and has_img:
        raise client.LLMError("LLM HTTP 400: this model does not support image input")
    done = {"content": "I looked.", "reasoning": None, "tool_calls": [], "usage": {}}
    if has_img:
        return done
    if any(m.get("role") == "tool" for m in messages):
        return done                              # the tool already ran this chat
    last = next((str(m.get("content")) for m in reversed(messages)
                 if m.get("role") == "user"), "")
    if "take a screenshot" in last:
        return {"content": None, "reasoning": None, "usage": {},
                "tool_calls": [{"id": "s1", "name": "desktop.screenshot", "arguments": "{}"}]}
    return done


client.chat = fake


def turn(chat, text, vision):
    store.events_append(chat, "user_message", {"text": text})
    SEEN.clear()
    cfg = dict(store.settings_get(uid), vision=vision)
    loop.run_turn(uid, chat, text, store=store, sandbox=Sandbox(), cfg=cfg,
                  emit=lambda t, p: store.events_append(chat, t, p),
                  gate=lambda *a: "allow")


chat_a = store.chat_create(uid, "a", "side")["id"]
turn(chat_a, "hello", "off")
sysmsg = str(SEEN[0][0].get("content"))
check("2. run_turn with vision off sends the 'cannot see' prompt",
      "cannot see" in sysmsg.lower() and "auto-attached" not in sysmsg, sysmsg[300:400])

chat_b = store.chat_create(uid, "b", "side")["id"]
MODE["reject_images"] = True
turn(chat_b, "take a screenshot and tell me what you see", "auto")
after = [m for req in SEEN for m in req]
second = SEEN[-1]
note_now = any("text-only" in str(m.get("content")) and m.get("role") == "user" for m in second)
check("3a. after an auto strip the next request tells the model the chat is text-only",
      note_now, str([str(m.get('content'))[:60] for m in second if m.get('role') == 'user']))
SEEN.clear()
MODE["reject_images"] = False
store.events_append(chat_b, "user_message", {"text": "what is on the screen now?"})
loop.run_turn(uid, chat_b, "what is on the screen now?", store=store, sandbox=Sandbox(),
              cfg=dict(store.settings_get(uid), vision="auto"),
              emit=lambda t, p: store.events_append(chat_b, t, p), gate=lambda *a: "allow")
later = "\n".join(str(m.get("content")) for m in SEEN[0] if m.get("role") == "user")
check("3b. a LATER turn still carries it (replay would otherwise forget)",
      "text-only" in later, later[-200:])

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
