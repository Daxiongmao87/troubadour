"""Shared foreground checks for one-shot native desktop backends."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import threading
import uuid

from .handlers import HandlerError, MAX_TRANSFER_BYTES


def require(value):
    if not value:
        raise HandlerError("Desktop unavailable or changed. Inspect the display again.")


@dataclass(frozen=True)
class Monitor:
    name: str
    left: int
    top: int
    width: int
    height: int
    identity: tuple


class Attended:
    def __init__(self, confirm, native):
        self.native = native
        self.confirm = confirm
        self.lock = threading.Lock()
        self.generation = 0
        self.last = None

    def close(self):
        self.last = None

    def capabilities(self):
        try:
            monitors = self.native.monitors()
            require(monitors)
            return dict(desktop=True, desktop_control=self.native.control_allowed(),
                        displays=list(monitors), desktop_note=self.native.note)
        except Exception:
            return dict(desktop=False, desktop_control=False, desktop_note=self.native.unavailable)

    def run(self, method, params, ws, check, control=False):
        require(self.lock.acquire(blocking=False))
        try:
            previous, self.last = self.last, None
            check()
            monitors = self.native.monitors()
            if method == "desktop.screenshot":
                display = params.get("display")
                if display is None and len(monitors) == 1:
                    display = next(iter(monitors))
                require(display in monitors and self.confirm(display, None))
                self.generation += 1
            else:
                require(method == "desktop.input" and control and previous and previous[0] is ws
                        and previous[1] == params.get("screen") and previous[2] == monitors
                        and params.get("action") == "click")
                display = previous[1]["display"]
                output = monitors[display]
                x, y = params.get("x"), params.get("y")
                require(type(x) is int and type(y) is int
                        and output.left <= x < output.left + output.width
                        and output.top <= y < output.top + output.height)
                require(self.confirm(display, params))
                check()
                require(self.native.control_allowed() and self.native.monitors() == monitors)
                self.native.click(x, y, check)
            check()
            require(self.native.monitors() == monitors)
            output = monitors[display]
            raw, width, height = self.native.capture(output, check)
            require(0 < len(raw) <= MAX_TRANSFER_BYTES and width > 0 and height > 0
                    and width * output.height == height * output.width
                    and self.native.monitors() == monitors)
            check()
            screen = dict(display=display, generation=self.generation, origin=[output.left, output.top],
                          scale=width / output.width, frame_id=uuid.uuid4().hex)
            if control:
                self.last = (ws, screen, monitors)
            return dict(mime="image/png", size=len(raw), width=width, height=height,
                        screen=screen, image_b64=base64.b64encode(raw).decode("ascii"))
        finally:
            self.lock.release()
