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

4. a refusal is remembered (issue #6 item 4) - after the endpoint rejects
   images, a second desktop action in the SAME turn attaches no frame (it
   used to attach one, get refused again with no recovery left, and fail the
   turn), and the NEXT turn sends no image and its prompt says the model
   cannot see because the endpoint does not take images (it used to promise
   frames, attach them, and pay a refused call every turn).
5. the cheap probe (issue #6 item 4) - when GET /models says the model's
   input is text only, an ``auto`` turn is told it cannot see and sends no
   image from the first request, with no refused call; when it lists image
   input, or says nothing, frames are claimed as before. The account's
   setting still wins: ``on`` is never turned off by metadata.

6. only an "images not supported" refusal is remembered - a request-specific
   refusal (too many images) still strips for the rest of that turn, but the
   next turn sends images again and its prompt still claims frames; a
   subagent's turn does not inherit its parent's refusal.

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

# ---- 4. a refusal is remembered
client.reset_window_cache()
CALLS: list[bool] = []                           # per request: carried an image?
orig_fake = client.chat


def fake2(cfg, messages, tools=None, on_delta=None, **kw):
    if not tools:
        return {"content": "summary", "reasoning": None, "tool_calls": [], "usage": {}}
    SEEN.append(json.loads(json.dumps(messages)))
    has_img = any(isinstance(m.get("content"), list)
                  and any(p.get("type") == "image_url" for p in m["content"]) for m in messages)
    CALLS.append(has_img)
    if has_img:
        raise client.LLMError("LLM HTTP 400: this model does not support image input")
    n_tool = sum(1 for m in messages if m.get("role") == "tool")
    last = next((str(m.get("content")) for m in reversed(messages)
                 if m.get("role") == "user" and "[harness" not in str(m.get("content"))), "")
    if "two screenshots" in last and n_tool < 2:
        return {"content": None, "reasoning": None, "usage": {},
                "tool_calls": [{"id": f"s{n_tool}", "name": "desktop.screenshot",
                                "arguments": "{}"}]}
    return {"content": "done", "reasoning": None, "tool_calls": [], "usage": {}}


client.chat = fake2
chat_c = store.chat_create(uid, "c", "side")["id"]
turn(chat_c, "take two screenshots", "auto")
errs = [e for e in store.events_after(chat_c, 0) if e["type"] == "error"]
check("4a. after a refusal, a later desktop action in the same turn attaches no frame",
      CALLS.count(True) == 1 and len(CALLS) >= 3 and not errs,
      f"calls={CALLS} errors={[e.get('payload') for e in errs]}")
CALLS.clear()
turn(chat_c, "what do you see now?", "auto")
sys2 = str(SEEN[0][0].get("content"))
check("4b. the next turn sends no image and pays no refused call",
      CALLS and not any(CALLS), f"calls={CALLS}")
check("4c. the next turn's prompt says it cannot see, because of the endpoint",
      "cannot see" in sys2.lower() and "does not accept images" in sys2
      and "auto-attached" not in sys2, sys2[300:520])
on_cfg = dict(store.settings_get(uid), vision="on")
check("4d. vision on is not overridden by a remembered refusal",
      loop._vision_mode(dict(on_cfg, _user_id=uid)) == "on")
other = dict(store.settings_get(uid), vision="auto")
check("4e. the refusal is this account's: another account on the same endpoint keeps auto",
      loop._vision_mode(dict(other, _user_id=uid)) == "off"
      and loop._vision_mode(dict(other, _user_id=uid + 999)) == "auto")
check("4f. ... and this credential's: another key on the same alias keeps auto",
      loop._vision_mode(dict(other, _user_id=uid,
                             api_key=str(other.get("api_key", "")) + "-other")) == "auto")
client.chat = orig_fake

# ---- 5. the /models probe
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
import threading  # noqa: E402


class Models(BaseHTTPRequestHandler):
    def do_GET(self):
        # one alias, routed by key: key "k-text" reaches a text-only model
        alias = ({"id": "alias", "architecture": {"input_modalities": ["text"]}}
                 if self.headers.get("Authorization", "").endswith("k-text") else
                 {"id": "alias", "architecture": {"input_modalities": ["text", "image"]}})
        body = json.dumps({"data": [
            alias,
            {"id": "txt", "architecture": {"input_modalities": ["text"]}},
            {"id": "img", "architecture": {"input_modalities": ["text", "image"]}},
            {"id": "mod", "architecture": {"modality": "text->text"}},
            {"id": "lite", "supports_vision": False},
            {"id": "ollama", "capabilities": ["completion", "vision"]},
            {"id": "bare"},
        ]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Models)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}/v1"
client.reset_window_cache()
seen = {m: client.discover_capabilities({"base_url": base, "model": m,
                                        "api_key": "k"}).get("vision")
        for m in ("txt", "img", "mod", "lite", "ollama", "bare")}
check("5a. /models modality metadata is read, and absent metadata stays unknown",
      seen == {"txt": False, "img": True, "mod": False, "lite": False,
               "ollama": True, "bare": None}, seen)

CALLS.clear()
client.chat = fake2                              # refuses any image
store.settings_put(uid, {"base_url": base, "model": "txt", "api_key": "k",
                         "context_window": 24000})
chat_d = store.chat_create(uid, "d", "side")["id"]
turn(chat_d, "take two screenshots", "auto")
sys3 = str(SEEN[0][0].get("content"))
check("5b. a text-only model per /models: auto sends no image, no refused call",
      CALLS and not any(CALLS), f"calls={CALLS}")
check("5c. ... and is told from the first request that it cannot see",
      "does not accept images" in sys3 and "auto-attached" not in sys3, sys3[300:520])
img_cfg = {"base_url": base, "model": "img", "api_key": "k", "vision": "auto"}
bare_cfg = {"base_url": base, "model": "bare", "api_key": "k", "vision": "auto"}
check("5d. an image model, or one with no metadata, keeps auto (frames claimed)",
      loop._vision_mode(img_cfg) == "auto" and loop._vision_mode(bare_cfg) == "auto"
      and "auto-attached" in prompts.system(uid, store, vision=loop._vision_mode(img_cfg)))
check("5e. the account setting wins: on stays on, off says the setting is off",
      loop._vision_mode({"base_url": base, "model": "txt", "api_key": "k",
                         "vision": "on"}) == "on"
      and "vision setting is off" in prompts.system(uid, store, vision="off",
                                                    vision_why="setting"))
client.reset_window_cache()
k_text = {"base_url": base, "model": "alias", "api_key": "k-text", "vision": "auto"}
k_img = {"base_url": base, "model": "alias", "api_key": "k-img", "vision": "auto"}
client.discover_capabilities(k_text)
check("5f. discovery is per credential: one key's text-only verdict leaves another key's alias alone",
      client.vision_known(k_text) is False and client.vision_known(k_img) is None
      and client.discover_capabilities(k_img).get("vision") is True
      and loop._vision_mode(k_img) == "auto" and loop._vision_mode(k_text) == "off")
client.chat = orig_fake
srv.shutdown()

# ---- 6. a request-specific refusal is not remembered
client.reset_window_cache()
store.settings_put(uid, {"base_url": "http://g/v1", "api_key": "k", "model": "m6",
                         "context_window": 24000})
REFUSE = {"left": 1}


def fake3(cfg, messages, tools=None, on_delta=None, **kw):
    if not tools:
        return {"content": "summary", "reasoning": None, "tool_calls": [], "usage": {}}
    SEEN.append(json.loads(json.dumps(messages)))
    has_img = any(isinstance(m.get("content"), list)
                  and any(p.get("type") == "image_url" for p in m["content"]) for m in messages)
    CALLS.append(has_img)
    if has_img and REFUSE["left"]:
        REFUSE["left"] -= 1
        raise client.LLMError("LLM HTTP 400: Too many images in request (max 5)")
    n_tool = sum(1 for m in messages if m.get("role") == "tool")
    last = next((str(m.get("content")) for m in reversed(messages)
                 if m.get("role") == "user" and "[harness" not in str(m.get("content"))), "")
    if "two screenshots" in last and n_tool < 2:
        return {"content": None, "reasoning": None, "usage": {},
                "tool_calls": [{"id": f"s{n_tool}", "name": "desktop.screenshot",
                                "arguments": "{}"}]}
    if "one screenshot" in last and n_tool < 1:
        return {"content": None, "reasoning": None, "usage": {},
                "tool_calls": [{"id": "t0", "name": "desktop.screenshot",
                                "arguments": "{}"}]}
    return {"content": "done", "reasoning": None, "tool_calls": [], "usage": {}}


client.chat = fake3
# 6d. a subagent turn does not inherit its parent's turn-local refusal
SEEN.clear()
chat_s = store.chat_create(uid, "s", "side")["id"]
store.events_append(chat_s, "user_message", {"text": "hello"})
loop.run_turn(uid, chat_s, "hello", store=store, sandbox=Sandbox(),
              cfg=dict(store.settings_get(uid), vision="auto", _images_refused=True),
              emit=lambda t, p: store.events_append(chat_s, t, p),
              gate=lambda *a: "allow", depth=1)
check("6d. a new (sub)agent turn starts without the parent turn's refusal",
      "auto-attached" in str(SEEN[0][0].get("content")))
CALLS.clear()
chat_e = store.chat_create(uid, "e", "side")["id"]
turn(chat_e, "take two screenshots", "auto")
errs6 = [e for e in store.events_after(chat_e, 0) if e["type"] == "error"]
check("6a. a request-specific refusal strips for the rest of that turn",
      CALLS.count(True) == 1 and not errs6, f"calls={CALLS}")
check("6b. ... and is not remembered for the endpoint",
      client.vision_known(dict(store.settings_get(uid), _user_id=uid)) is None)
CALLS.clear()
chat_f = store.chat_create(uid, "f", "side")["id"]
turn(chat_f, "take one screenshot", "auto")
sys6 = str(SEEN[0][0].get("content"))
check("6c. a later turn still sends images and claims frames",
      any(CALLS) and "auto-attached" in sys6, f"calls={CALLS}")
client.chat = orig_fake

# 7. which refusals are remembered: "takes no images" yes, a limit on this
# request's images (format, MIME type, size, count) no.
_LACKS = {
    "LLM HTTP 400: This model does not support image input": True,
    "LLM HTTP 422: vision is not enabled for this deployment": True,
    "LLM HTTP 400: model llama3 is not a multimodal model": True,
    "LLM HTTP 400: image format webp is not supported": False,
    "LLM HTTP 415: media type image/heic is not supported": False,
    "LLM HTTP 400: image too large, not supported above 20MB": False,
    "LLM HTTP 500: model does not support image": False,
    # the OpenAI-style envelope: only its message is read, not its "type"
    'LLM HTTP 400: {"error":{"message":"This model does not support image '
    'input","type":"invalid_request_error","param":null}}': True,
    'LLM HTTP 400: {"error":{"message":"Image format webp is not supported",'
    '"type":"invalid_request_error"}}': False,
    # an excerpt cut mid-JSON still yields its message
    'LLM HTTP 400: {"error":{"message":"vision is not enabled for this model",'
    '"type":"invalid_request_er': True,
}
wrong = [m for m, want in _LACKS.items()
         if loop._endpoint_lacks_vision(RuntimeError(m)) is not want]
check("7. only an endpoint-wide 'no images' refusal is remembered, not a "
      "format, type or size limit", not wrong, f"wrong={wrong}")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
