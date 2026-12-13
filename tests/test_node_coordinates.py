"""Synthetic displays only. Check the actual vision thumbnail, not an assumed ratio."""
import base64
import io
import os
import sys
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agentcore.node_frame import decode
from server.node_broker import NodeError

raw = io.BytesIO()
Image.new("RGB", (1920, 1080)).save(raw, "PNG")
screen = dict(display="left", generation=3, origin=[-1536, -6], scale=1.25, frame_id="a"*32)
payload = dict(size=raw.tell(), mime="image/png", image_b64=base64.b64encode(raw.getvalue()).decode())
frame = decode(7, dict(payload, screen=screen))
click = dict(action="click", frame_id=screen["frame_id"], x=512, y=288)
assert frame.command(7, click) == dict(screen=screen, action="click", x=-768, y=426)
assert frame.command(7, dict(click, x=0, y=0))["x"] == -1536
assert frame.command(7, dict(click, x=1023, y=575))["x"] == -2
assert frame.command(7, dict(action="type", text="España 🇪🇸", frame_id="a"*32))["text"] == "España 🇪🇸"
print("PASS downscaled image, fractional scale, negative origin and Unicode")


def refused(fn, *args):
    try:
        fn(*args)
    except NodeError:
        return
    raise AssertionError("accepted invalid frame or action")


for change in (dict(x=True), dict(y=576), dict(x=-1), dict(x=1024), dict(frame_id="b"*32),
               dict(action="shell"), dict(screen=screen), dict(action="type", text="x")):
    refused(frame.command, 7, dict(click, **change))
refused(frame.command, 8, click)
refused(decode(7, payload).command, 7, click)
for change in (dict(scale=0), dict(scale=False), dict(scale=float("nan")), dict(scale=float("inf")),
               dict(origin=[1]), dict(origin=[1, False]), dict(display=""), dict(frame_id="bad"),
               dict(generation=-1), dict(generation=True)):
    refused(decode, 7, dict(payload, screen=dict(screen, **change)))
print("PASS invalid metadata, wrong target, stale frame and unobserved coordinates refused")
