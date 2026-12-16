"""gh #64: an agent can look at an image file it has.

``fs.read`` is text-only, so a sandbox PNG could only reach the model by
being painted onto the user's desktop first. ``fs.read_image`` attaches
the file to its own tool round instead, reusing the machinery that
already exists: ``vision.data_url`` (gh #45 <=1024px JPEG q85) and the
single image slot ``_attach_shot`` (gh #77) maintains for desktop
frames -- a frame and a file read share it, so three reads leave one
``image_url`` part, not three.

Script-style like the other tests/: plain checks, one PASS/FAIL line
per check, exit non-zero on any FAIL. In-process: temp store, stub
sandbox, scripted client. Expected values, written first:
- ``fs.read_image`` rides the tool schemas and is class read
  (gate-free, like ``fs.read``);
- a solid-red 64x64 PNG read through the real turn arrives as one
  ``image_url`` part whose decoded JPEG is still red;
- the control: a green PNG named blue.png arrives green -- the pixels
  rode the request, not the filename;
- three successive image reads leave at most one ``image_url`` part;
- unreadable bytes degrade loudly: a status event AND a harness note
  in-array, so the model never proceeds as if it saw the image;
- vision off attaches nothing and says so in-array;
- ``fs.read`` on the same PNG still fails (the gap this tool fills).
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agentcore import client, llm_gate, loop, tools  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


def safe(name: str, fn) -> None:
    """check() that turns an exception into a FAIL, never a crash."""
    try:
        ok, detail = fn()
    except Exception as exc:                      # noqa: BLE001
        ok, detail = False, repr(exc)[:160]
    check(name, ok, detail)


def _png(rgb) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), rgb).save(buf, format="PNG")
    return buf.getvalue()


RED_PNG = _png((255, 0, 0))
GREEN_PNG = _png((0, 200, 0))
RED_B64 = base64.b64encode(RED_PNG).decode()
GREEN_B64 = base64.b64encode(GREEN_PNG).decode()

#: sandbox path -> bytes the stub serves for ``base64 -w0``.
FILES = {
    "/home/guest/workspace/red.png": RED_B64,
    "/home/guest/workspace/blue.png": GREEN_B64,
    "/home/guest/workspace/gone.png": None,   # exists, bytes unreadable
}


class FakeSandbox:
    """Serves the fixture bytes; ``gone.png`` fails the re-read."""

    def get_takeover(self, user_id):
        return False

    def run(self, user_id, cmd, stdin=None, secrets=None):
        if cmd.startswith("test -f "):
            path = cmd[len("test -f "):].strip().strip("'\"")
            return {"rc": 0 if path in FILES else 1, "out": ""}
        if cmd.startswith("base64 -w0 "):
            path = cmd[len("base64 -w0 "):].strip().strip("'\"")
            b64 = FILES.get(path)
            if b64 is None:
                return {"rc": 1, "out": "", "err": "read failed"}
            return {"rc": 0, "out": b64}
        if cmd.startswith("cat "):
            raise UnicodeDecodeError("utf-8", b"\x89PNG", 0, 1,
                                     "invalid start byte")
        return {"rc": 0, "out": ""}


def _img_parts(msgs):
    return [p for m in msgs if isinstance(m.get("content"), list)
            for p in m["content"]
            if isinstance(p, dict) and p.get("type") == "image_url"]


def _decode(url: str):
    raw = base64.b64decode(url.split(",", 1)[1])
    return Image.open(io.BytesIO(raw)).convert("RGB")


def _centre(url: str):
    im = _decode(url)
    return im.getpixel((im.size[0] // 2, im.size[1] // 2))


def _image_call(msgs, path, idx=None, emit=None):
    """Call _attach_image the way run_turn does for fs.read_image."""
    name = path.rsplit("/", 1)[-1]
    return loop._attach_image(
        msgs, FakeSandbox(), 1, path, name, idx, emit, kind="image",
        caption=f"[harness auto-attached sandbox image file: {name}] "
                "— not user input; the user does not see this image in "
                "their UI; it is attached for the model only")


# --- the tool surface ------------------------------------------------------
safe("schema_lists_fs_read_image", lambda: (
    "fs.read_image" in [s["function"]["name"]
                        for s in tools.schemas_for({})], ""))

safe("fs_read_image_is_read_class", lambda: (
    tools.TOOL_CLASS.get("fs.read_image") == "read",
    repr(tools.TOOL_CLASS.get("fs.read_image"))))

safe("tool_returns_the_resolved_path", lambda: (
    tools.execute(1, "fs.read_image",
                  {"path": "/home/guest/workspace/red.png"},
                  None, FakeSandbox(), {}, 1)
    == (True, "/home/guest/workspace/red.png"), ""))

safe("tool_fails_missing_file", lambda: (
    (lambda ok, out: (not ok and "no such file" in out,
                      out[:80]))(*tools.execute(
        1, "fs.read_image", {"path": "/home/guest/workspace/nope.png"},
        None, FakeSandbox(), {}, 1))))

# --- the attach primitive --------------------------------------------------
def _one_read(path):
    """One image read; return (messages, image_url parts)."""
    msgs: list = []
    _image_call(msgs, path)
    return msgs, _img_parts(msgs)


safe("red_png_rides_as_jpeg_and_stays_red", lambda: (
    (lambda msgs, parts: (
        len(parts) == 1
        and parts[0]["image_url"]["url"].startswith(
            "data:image/jpeg;base64,")
        and (lambda r, g, b: r > 200 and g < 100 and b < 100)(
            *_centre(parts[0]["image_url"]["url"]))
        and "not user input" in msgs[-1]["content"][0]["text"].lower(),
        str(_centre(parts[0]["image_url"]["url"]))
        if parts else "no image part"))(
        *_one_read("/home/guest/workspace/red.png"))))

safe("green_file_named_blue_arrives_green", lambda: (
    (lambda msgs, parts: (
        len(parts) == 1
        and (lambda r, g, b: g > 150 and r < 100)(
            *_centre(parts[0]["image_url"]["url"])),
        "pixels, not filename"))(
        *_one_read("/home/guest/workspace/blue.png"))))

def _three_reads():
    """Three successive reads through the shared slot."""
    msgs: list = []
    idx = _image_call(msgs, "/home/guest/workspace/red.png")
    idx = _image_call(msgs, "/home/guest/workspace/blue.png", idx)
    idx = _image_call(msgs, "/home/guest/workspace/red.png", idx)
    priors = sum(1 for m in msgs
                 if m.get("content") == "[prior harness-attached image]")
    return len(_img_parts(msgs)), priors


safe("three_reads_leave_one_image_part", lambda: (
    (lambda parts, priors: (parts == 1 and priors == 2,
                            f"parts={parts} priors={priors}"))(
        *_three_reads())))


def _lost_events():
    ev: list = []
    msgs: list = []
    idx = _image_call(msgs, "/home/guest/workspace/gone.png",
                      emit=lambda t, p: ev.append((t, p)))
    return idx, ev, msgs


safe("unreadable_bytes_attach_nothing_and_say_so", lambda: (
    (lambda idx, ev, msgs: (
        idx is None and not _img_parts(msgs)
        and any(t == "status" and "could not be read" in str(p)
                for t, p in ev),
        str(ev)[:140]))(*_lost_events())))


# --- the real turn ---------------------------------------------------------
class FakeClient:
    """First turn call returns the scripted tool calls, then plain text.
    Records every turn request so the test can inspect what the model
    actually would have received."""

    def __init__(self, scripted):
        self.scripted = list(scripted)
        self.turn_calls: list[list] = []

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        snap = json.loads(json.dumps(messages, default=str))
        if tools is None:
            return {"content": "SUMMARY", "reasoning": None,
                    "tool_calls": [], "usage": {}}
        self.turn_calls.append(snap)
        if self.scripted:
            calls = self.scripted.pop(0)
            return {"content": None, "reasoning": None,
                    "tool_calls": calls, "usage": {}}
        return {"content": "noted", "reasoning": None,
                "tool_calls": [], "usage": {}}


def _run_turn(path, *, vision="on", rounds=None):
    tmp = Path(tempfile.mkdtemp(prefix="tb64-",
                                dir=os.environ.get("TMPDIR")))
    store = Store(str(tmp / "t.db"))
    uid = store.create_user("img64@x.io", "pass-1234")
    cid = store.chat_create(uid, "look")["id"]
    evs: list = []

    def _emit(t, p):
        evs.append((t, p))
        store.events_append(cid, t, p)

    store.events_append(cid, "user_message", {"text": "look at this"})
    fake = FakeClient(rounds or [[
        {"id": "c1", "name": "fs.read_image",
         "arguments": json.dumps({"path": path})}]])
    orig = client.chat
    try:
        client.chat = fake.chat
        loop.run_turn(uid, cid, "look at this", store=store,
                      sandbox=FakeSandbox(),
                      cfg={"base_url": "http://f/v1", "api_key": "k",
                           "model": "m", "policy": "standard",
                           "vision": vision, "compact_enabled": False,
                           "timeout": 5},
                      emit=_emit, gate=lambda *a: "deny")
    finally:
        client.chat = orig
    return fake, evs


def _second_request_has_image(fake):
    if len(fake.turn_calls) < 2:
        return False, "no second request"
    parts = _img_parts(fake.turn_calls[1])
    if len(parts) != 1:
        return False, f"image parts={len(parts)}"
    r, g, b = _centre(parts[0]["image_url"]["url"])
    return (r > 200 and g < 100 and b < 100,
            f"centre=({r},{g},{b})")


safe("turn_attaches_the_read_image", lambda: (
    _second_request_has_image(_run_turn(
        "/home/guest/workspace/red.png")[0])))

safe("turn_tool_result_names_the_file", lambda: (
    (lambda fake, evs: (
        any(t == "tool_result" and p.get("ok") is True
            and "red.png" in str(p.get("output", ""))
            for t, p in evs)
        and any(t == "status" and p.get("kind") == "activity" and p.get("visual_action")
                and p.get("text") == "Image read" for t, p in evs),
        str([p for t, p in evs if t == "tool_result"])[:140]))(
        *_run_turn("/home/guest/workspace/red.png"))))

safe("turn_lost_image_tells_the_model_in_array", lambda: (
    (lambda fake, evs: (
        len(fake.turn_calls) >= 2
        and not any(p.get("visual_action") for t, p in evs)
        and not _img_parts(fake.turn_calls[1])
        and any(isinstance(m.get("content"), str)
                and "could not be read or decoded" in m["content"]
                for m in fake.turn_calls[1])
        and any(t == "status" and "could not be read" in str(p)
                for t, p in evs),
        f"calls={len(fake.turn_calls)}"))(
        *_run_turn("/home/guest/workspace/gone.png"))))

safe("vision_off_attaches_nothing_and_says_so", lambda: (
    (lambda fake, evs: (
        len(fake.turn_calls) >= 2
        and not any(p.get("visual_action") for t, p in evs)
        and not _img_parts(fake.turn_calls[1])
        and any(isinstance(m.get("content"), str)
                and "vision is off" in m["content"]
                for m in fake.turn_calls[1]),
        f"calls={len(fake.turn_calls)}"))(
        *_run_turn("/home/guest/workspace/red.png", vision="off"))))

def visual_rounds():
    path = "/home/guest/workspace/red.png"
    call = {"name": "fs.read_image", "id": "same", "arguments": json.dumps({"path": path})}
    fake, events = _run_turn(path, rounds=[[call, dict(call, id="winner")], [call]])
    actions = [p for t, p in events if t == "status" and p.get("visual_action")]
    return ([p["call_id"] for p in actions] == ["winner", "same"]
            and len({p["visual_action"] for p in actions}) == 2
            and [len(_img_parts(msgs)) for msgs in fake.turn_calls] == [0, 1, 1], str(actions))


safe("only_slots_sent_count_once_across_rounds_with_reused_call_ids", visual_rounds)

def desktop_rounds():
    from unittest.mock import patch

    path = "/home/guest/workspace/screenshots/desktop-1.png"
    call = {"name": "desktop.screenshot", "id": "cap1", "arguments": "{}"}
    rounds = [[call], [dict(call, id="cap2")], [dict(call, id="missing")]]
    with patch.object(tools, "execute", return_value=(True, path)), \
            patch.object(tools, "publish_file", return_value=(False, None)), \
            patch.object(FakeSandbox, "run", side_effect=[
                {"rc": 0, "out": RED_B64}, {"rc": 0, "out": GREEN_B64}, {"rc": 1}]):
        fake, events = _run_turn(path, rounds=rounds)
    actions = [p for t, p in events if t == "status" and p.get("visual_action")]
    colors = [_centre(_img_parts(msgs)[0]["image_url"]["url"]) for msgs in fake.turn_calls[1:]]
    ids = [p["call_id"] for p in actions]
    return (ids == ["cap1", "cap2"] and len(colors) == 3 and colors[0][0] > 200
            and colors[1][1] > colors[1][0] and colors[1] == colors[2], f"{ids} {colors}")


safe("two_sent_desktop_frames_count_but_a_failed_replacement_does_not", desktop_rounds)

def _preempted_visual_events():
    tmp = Path(tempfile.mkdtemp(prefix="tb56-",
                                dir=os.environ.get("TMPDIR")))
    store = Store(str(tmp / "t.db"))
    uid = store.create_user("img56@x.io", "pass-1234")
    cid = store.chat_create(uid, "look")["id"]
    evs: list = []

    def emit(kind, payload):
        evs.append((kind, payload))
        store.events_append(cid, kind, payload)

    store.events_append(cid, "user_message", {"text": "look at this"})
    path = "/home/guest/workspace/red.png"
    calls = []

    class PreemptClient:
        def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
            if tools is None:
                return {"content": "SUMMARY", "reasoning": None,
                        "tool_calls": [], "usage": {}}
            calls.append(len(_img_parts(messages)))
            if len(calls) == 1:
                return {"content": None, "reasoning": None, "usage": {},
                        "tool_calls": [{"id": "c1", "name": "fs.read_image",
                                        "arguments": json.dumps({"path": path})}]}
            raise llm_gate.Preempted("live user request")

    orig = client.chat
    try:
        client.chat = PreemptClient().chat
        try:
            loop.run_turn(uid, cid, "look at this", store=store,
                          sandbox=FakeSandbox(),
                          cfg={"base_url": "http://f/v1", "api_key": "k",
                               "model": "m", "policy": "standard",
                               "vision": "on", "compact_enabled": False,
                               "timeout": 5},
                          emit=emit, gate=lambda *a: "deny")
        except llm_gate.Preempted:
            pass
    finally:
        client.chat = orig
    return calls, evs


safe("preempted_call_carries_image_but_emits_no_action", lambda: (
    (lambda calls, evs: (
        calls == [0, 1]
        and not any(p.get("visual_action") for t, p in evs),
        f"calls={calls}"))(*_preempted_visual_events())))

# --- fs.read is unchanged --------------------------------------------------
safe("fs_read_still_fails_on_png", lambda: (
    (lambda ok, out: (not ok and "UnicodeDecodeError" in out,
                      out[:100]))(*tools.execute(
        1, "fs.read", {"path": "/home/guest/workspace/red.png"},
        None, FakeSandbox(), {}, 1))))

fails = sum(1 for _, ok in RESULTS if not ok)
print(f"TOTAL {len(RESULTS)} FAIL {fails}")
sys.exit(1 if fails else 0)
