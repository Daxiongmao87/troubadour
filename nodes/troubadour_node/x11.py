"""Optional, attended X11 backend. No listener, clipboard or persistent frames."""
from __future__ import annotations

import base64
from contextlib import closing
import os
import subprocess
import threading
import uuid

from .handlers import HandlerError, MAX_TRANSFER_BYTES


def require(condition):
    if not condition:
        raise HandlerError("X11 session unavailable or changed. Inspect the display again.")


LOGINCTL_TIMEOUT_S = 5.0


def unlocked():
    """Fail closed without a local, active, unlocked logind X11 session."""
    if (os.geteuid() == 0 or os.getenv("WAYLAND_DISPLAY")
            or not os.getenv("DISPLAY", "").startswith(":")):
        return False
    try:
        state = subprocess.run(["loginctl", "show-session", "self", "-p", "Active", "-p", "Remote",
                                "-p", "LockedHint", "-p", "Type", "-p", "Display", "-p", "User"],
                               capture_output=True, text=True, timeout=LOGINCTL_TIMEOUT_S,
                               check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    values = dict(line.split("=", 1) for line in state.stdout.splitlines() if "=" in line)
    return (values.get("Active") == "yes" and values.get("Remote") == "no"
            and values.get("LockedHint") == "no" and values.get("Type") == "x11"
            and values.get("User") == str(os.geteuid())
            and values.get("Display") == os.environ["DISPLAY"])


def monitors(capture):
    outputs = capture.monitors[1:]
    result = {m.get("output") or str(i): m for i, m in enumerate(outputs)}
    require(result and len(result) == len(outputs))
    return result


def session():
    from Xlib.display import Display
    require(unlocked())
    conn = Display()
    if not conn.has_extension("XTEST") or not conn.query_extension("MIT-SHM").present:
        conn.close()
        raise HandlerError("X11 requires MIT-SHM and XTEST")
    return closing(conn)


def target(conn):
    focus = conn.get_input_focus().focus
    return getattr(focus, "id", None)


def windows(conn):
    """Local-only stacking order and bounds. Never send titles or process data."""
    from Xlib import X
    visible = []
    for window in conn.screen().root.query_tree().children:
        if window.get_attributes().map_state == X.IsViewable:
            rect = window.get_geometry()
            visible.append((window.id, rect.x, rect.y, rect.width, rect.height))
    return visible


def click(conn, monitor, x, y, check, blocked=None):
    from Xlib import X
    from Xlib.ext import xtest
    for value, offset, size in ((x, "left", "width"), (y, "top", "height")):
        require(type(value) is int and monitor[offset] <= value < monitor[offset] + monitor[size])
    require(blocked is None or not blocked(x, y))
    root = conn.screen().root
    require(not root.query_pointer().mask)
    check()
    layout = windows(conn)
    xtest.fake_input(conn, X.MotionNotify, x=x, y=y)
    conn.sync()
    pointer = root.query_pointer()
    require((pointer.root_x, pointer.root_y) == (x, y) and not pointer.mask
            and windows(conn) == layout)
    require(blocked is None or not blocked(x, y))
    check()
    pointer = root.query_pointer()
    require((pointer.root_x, pointer.root_y) == (x, y) and not pointer.mask
            and windows(conn) == layout)
    require(blocked is None or not blocked(x, y))
    try:
        xtest.fake_input(conn, X.ButtonPress, 1)
    finally:
        xtest.fake_input(conn, X.ButtonRelease, 1)
        conn.sync()


def type_text(conn, text, focus, monitor, check):
    """Use only symbols present on this keyboard. Never replace a user's keymap."""
    from Xlib import X, XK
    from Xlib.ext import xtest
    require(focus and isinstance(text, str) and text and text.isprintable()
            and len(text.encode("utf-8")) <= MAX_TRANSFER_BYTES)
    root = conn.screen().root
    window = conn.create_resource_object("window", focus)
    rect = window.get_geometry()
    pos = root.translate_coords(window, 0, 0)
    require(monitor["left"] <= pos.x < monitor["left"] + monitor["width"]
            and monitor["top"] <= pos.y < monitor["top"] + monitor["height"]
            and pos.x + rect.width <= monitor["left"] + monitor["width"]
            and pos.y + rect.height <= monitor["top"] + monitor["height"])
    sequence = []
    for char in text:
        symbol = ord(char) if ord(char) <= 255 else ord(char) | 0x01000000
        candidates = [(code, level) for code, level in conn.keysym_to_keycodes(symbol)
                      if level in (0, 1)]
        require(candidates)
        sequence.append(candidates[0])
    need_shift = any(level for _, level in sequence)
    shift = conn.keysym_to_keycode(XK.XK_Shift_L) if need_shift else None
    require(not need_shift or shift)
    check()
    typed = 0
    try:
        for code, level in sequence:
            check()
            require(target(conn) == focus and not conn.screen().root.query_pointer().mask)
            try:
                if level:
                    xtest.fake_input(conn, X.KeyPress, shift)
                xtest.fake_input(conn, X.KeyPress, code)
            finally:
                xtest.fake_input(conn, X.KeyRelease, code)
                if level:
                    xtest.fake_input(conn, X.KeyRelease, shift)
                conn.sync()
            typed += 1
    except HandlerError:
        if typed:
            raise HandlerError(
                f"Typing stopped after {typed} of {len(sequence)} characters; "
                "inspect the display before retrying.") from None
        raise


class AttendedX11:
    def __init__(self, confirm, blocked=None):
        self.confirm = confirm
        self.blocked = blocked
        self.lock = threading.Lock()
        self.last = None
        self.generation = 0

    def capabilities(self):
        try:
            from mss import MSS
            with session(), MSS(backend="xshmgetimage") as capture:
                displays = list(monitors(capture))
            return dict(desktop=True, desktop_control=True, displays=displays,
                        desktop_note="X11 • local approval required")
        except Exception:
            return dict(desktop=False, desktop_control=False,
                        desktop_note="Check active unlocked X11, logind, MSS, python-xlib, MIT-SHM and XTEST")

    def close(self):
        self.last = None

    def run(self, method, params, ws, check, control=False):
        from mss import MSS
        from mss.tools import to_png
        require(self.lock.acquire(blocking=False))
        try:
            previous, self.last = self.last, None
            check()
            with session() as conn, MSS(backend="xshmgetimage") as capture:
                outputs = monitors(capture)
                if method == "desktop.screenshot":
                    display = params.get("display")
                    if display is None and len(outputs) == 1:
                        display = next(iter(outputs))
                    require(display in outputs and self.confirm(display, None))
                    self.generation += 1
                else:
                    require(previous and previous[0] is ws and previous[1] == params.get("screen")
                            and previous[2] == outputs)
                    display = previous[1]["display"]
                    require(params.get("action") in ("click", "type")
                            and (self.blocked is None or params["action"] != "click"
                                 or not self.blocked(params["x"], params["y"]))
                            and self.confirm(display, params))
                    require(unlocked())
                    with MSS(backend="xshmgetimage") as current:
                        require(monitors(current) == outputs)
                    require(windows(conn) == previous[4])
                    if params["action"] == "click":
                        click(conn, outputs[display], params["x"], params["y"], check,
                              blocked=self.blocked)
                    else:
                        type_text(conn, params["text"], previous[3], outputs[display], check)
                check()
                require(unlocked())
                with MSS(backend="xshmgetimage") as fresh:
                    require(monitors(fresh) == outputs)
                    region = outputs[display]
                    layout, focus = windows(conn), target(conn)
                    shot = fresh.grab(region)
                    require(layout == windows(conn) and focus == target(conn))
                    raw = to_png(shot.rgb, shot.size)
                require(len(raw) <= MAX_TRANSFER_BYTES)
                check()
                screen = dict(display=display, generation=self.generation, frame_id=uuid.uuid4().hex,
                              origin=[region["left"], region["top"]], scale=1)
                self.last = (ws, screen, outputs, focus, layout)
                return dict(screen=screen, mime="image/png", size=len(raw),
                            width=shot.width, height=shot.height,
                            image_b64=base64.b64encode(raw).decode("ascii"))
        finally:
            self.lock.release()
