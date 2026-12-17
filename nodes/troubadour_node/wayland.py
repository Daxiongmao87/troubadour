"""On-demand capture from a single user-selected Wayland portal stream."""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import threading
import time
import uuid

try:
    import gi

    gi.require_version("Xdp", "1.0")
    gi.require_version("Gst", "1.0")
    from gi.repository import Gio, GLib, Gst, Xdp
    GI_ERROR = None
except (ImportError, ValueError) as _exc:
    gi = Gio = GLib = Gst = Xdp = None
    GI_ERROR = _exc

from .handlers import MAX_TRANSFER_BYTES, HandlerError


def require(value):
    if not value:
        raise HandlerError("Wayland session changed or unavailable. Request a new view.")


LOGINCTL_TIMEOUT_S = 5.0
CANCEL_DRAIN_TIMEOUT_S = 5.0


def unlocked():
    if not os.getenv("WAYLAND_DISPLAY") or os.geteuid() == 0:
        return False
    try:
        info = subprocess.run(["loginctl", "show-session", "self", "-p", "Type", "-p", "User",
                               "-p", "Active", "-p", "LockedHint", "-p", "Remote"],
                              capture_output=True, text=True, timeout=LOGINCTL_TIMEOUT_S,
                              check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return {"Type=wayland", "Active=yes", "Remote=no", "LockedHint=no",
            f"User={os.geteuid()}"}.issubset(info.stdout.splitlines())


def available(interface, name):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    value = bus.call_sync("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                          "org.freedesktop.DBus.Properties", "Get",
                          GLib.Variant("(ss)", ("org.freedesktop.portal." + interface, name)),
                          GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, -1, None)
    return value.unpack()[0]


def pull(pipeline, check):
    sink = pipeline.get_by_name("image")
    bus = pipeline.get_bus()
    try:
        require(pipeline.set_state(Gst.State.PLAYING) != Gst.StateChangeReturn.FAILURE)
        while True:
            check()
            sample = sink.emit("try-pull-sample", Gst.SECOND // 10)
            if sample:
                buf = sample.get_buffer()
                require(0 < buf.get_size() <= MAX_TRANSFER_BYTES)
                caps = sample.get_caps().get_structure(0)
                return (buf.extract_dup(0, buf.get_size()), caps.get_value("width"),
                        caps.get_value("height"))
            require(not bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS))
    finally:
        pipeline.set_state(Gst.State.NULL)


def snapshot(session, stream, check):
    pipeline = Gst.parse_launch("pipewiresrc name=screen ! videoconvert ! "
                                "video/x-raw,format=RGB ! pngenc snapshot=true ! appsink name=image sync=false")
    source = pipeline.get_by_name("screen")
    fd = session.open_pipewire_remote()
    require(fd >= 0)
    try:
        source.set_property("fd", fd)
        source.set_property("path", str(stream))
        return pull(pipeline, check)
    finally:
        os.close(fd)


def complete(context, start, finish, check):
    result = []
    cancel = Gio.Cancellable()
    start(cancel, lambda obj, res, *args: result.append(res), None)
    try:
        while not result:
            check()
            if not context.iteration(False):
                threading.Event().wait(.05)
        return finish(result[0])
    finally:
        if not result:
            cancel.cancel()
            deadline = time.monotonic() + CANCEL_DRAIN_TIMEOUT_S
            while not result and time.monotonic() < deadline:
                if not context.iteration(False):
                    threading.Event().wait(.05)
            if result:
                try:
                    late = finish(result[0])
                except Exception:
                    late = None
                close = getattr(late, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass


def select(context, control, check):
    portal = Xdp.Portal.new()
    if control:
        def create(*args):
            portal.create_remote_desktop_session(
                Xdp.DeviceType.POINTER, Xdp.OutputType.MONITOR, Xdp.RemoteDesktopFlags.NONE,
                Xdp.CursorMode.HIDDEN, *args)
        finish = portal.create_remote_desktop_session_finish
    else:
        def create(*args):
            portal.create_screencast_session(Xdp.OutputType.MONITOR, Xdp.ScreencastFlags.NONE,
                                             Xdp.CursorMode.HIDDEN, Xdp.PersistMode.NONE, None, *args)
        finish = portal.create_screencast_session_finish
    session = complete(context, create, finish, check)
    try:
        require(complete(context, lambda *args: session.start(None, *args), session.start_finish, check))
        return session
    except Exception:
        session.close()
        raise


def _streams_caller_owns():
    """GI transfer ownership for Xdp.Session.get_streams, or None.

    GI_TRANSFER_EVERYTHING (2) means the wrapper believes it owns the
    returned GVariant; anything else means it does not unref it.
    """
    try:
        import gi

        gi.require_version("Xdp", "1.0")
        from gi.repository import Xdp  # noqa: F401 - load the typelib
        info = (gi._gi.Repository.get_default().find_by_name("Xdp", "Session")
                .find_method("get_streams"))
        return info.get_caller_owns()
    except Exception:
        return None


_STREAMS_CALLER_OWNS = _streams_caller_owns()


def _streams_variant(session):
    raw = session.get_streams()
    # libportal's xdp_session_get_streams returns its stored GVariant without
    # a ref, while the GI typelib marks the return transfer-full. PyGObject's
    # GLib.Variant then unrefs that borrowed pointer on collection, corrupting
    # GLib type info; the third query aborts the process. Suppress only this
    # wrapper's unref, and only while the typelib claims caller ownership, so
    # sessions and wrappers are still collected normally with no leaked refs.
    if (_STREAMS_CALLER_OWNS == 2 and isinstance(raw, GLib.Variant)
            and hasattr(raw, "unref")):
        try:
            raw.unref = lambda: None
        except (AttributeError, TypeError):
            pass
    return raw


def stream_info(session):
    require(session.get_session_state() == Xdp.SessionState.ACTIVE)
    streams = _streams_variant(session).unpack()
    require(len(streams) == 1)
    stream, props = streams[0]
    require(props.get("source_type", 1) == 1)
    size = props.get("size")
    require(size and len(size) == 2 and min(size) > 0)
    return stream, tuple(size)


def kde_session():
    return ("kde" in os.getenv("XDG_CURRENT_DESKTOP", "").lower().split(":")
            or bool(os.getenv("KDE_FULL_SESSION")))


def output_layout():
    # KWin can keep the portal stream and size unchanged across a scale
    # change. Compare the local logical outputs too, without sending them.
    if not kde_session():
        return None
    try:
        result = subprocess.run(["kscreen-doctor", "-j"], capture_output=True,
                                timeout=LOGINCTL_TIMEOUT_S, check=True)
        outputs = json.loads(result.stdout)["outputs"]
        layout = sorted((o["name"], o["scale"], o["rotation"], o["currentModeId"],
                         o["pos"]["x"], o["pos"]["y"], o["size"]["width"], o["size"]["height"])
                        for o in outputs if o["enabled"] and o["connected"])
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        raise HandlerError("Cannot verify KDE output layout. Request a new view.") from None
    require(layout)
    return layout


def click(session, stream, size, params, check):
    require(params.get("action") == "click" and session.get_devices() & Xdp.DeviceType.POINTER)
    x, y = params.get("x"), params.get("y")
    require(type(x) is int and type(y) is int and 0 <= x < size[0] and 0 <= y < size[1])
    check()
    session.pointer_position(stream, x, y)
    check()
    # Linux input-event-codes.h BTN_LEFT. Coordinates are stream-local.
    try:
        session.pointer_button(0x110, Xdp.ButtonState.PRESSED)
    finally:
        session.pointer_button(0x110, Xdp.ButtonState.RELEASED)


class AttendedWayland:
    def __init__(self, confirm):
        self.confirm = confirm
        self.gi_error = GI_ERROR
        self.context = GLib.MainContext.new() if GI_ERROR is None else None
        self.lock = threading.Lock()
        self.session = None
        self.last = None
        self.generation = 0
        if GI_ERROR is None:
            Gst.init(None)

    def capabilities(self):
        if self.gi_error is not None:
            return dict(desktop=False, desktop_control=False,
                        desktop_note="Install python3-gi, GStreamer and xdg-desktop-portal")
        try:
            require(unlocked() and available("ScreenCast", "AvailableSourceTypes") & 1)
            require(all(Gst.ElementFactory.find(name) for name in
                        ("pipewiresrc", "videoconvert", "pngenc", "appsink")))
        except Exception:
            return dict(desktop=False, desktop_control=False,
                        desktop_note="Check local Wayland, logind, ScreenCast, PipeWire and GStreamer")
        try:
            pointer = bool(available("RemoteDesktop", "AvailableDeviceTypes") & int(Xdp.DeviceType.POINTER))
        except Exception:
            pointer = False
        if pointer and kde_session() and not shutil.which("kscreen-doctor"):
            return dict(desktop=True, desktop_control=False, displays=["portal"],
                        desktop_note="Install kscreen-doctor for KDE pointer control.")
        return dict(desktop=True, desktop_control=pointer, displays=["portal"],
                    desktop_note="Choose one monitor locally. Portal consent required. Click only."
                    if pointer else "Only screen sharing is available from this portal.")

    def close(self):
        session, self.session = self.session, None
        self.last = None
        if session is not None:
            session.close()

    def run(self, method, params, ws, check, control=False):
        require(GI_ERROR is None)
        require(self.lock.acquire(blocking=False))
        try:
            self.context.push_thread_default()
        except Exception:
            self.lock.release()
            raise
        try:
            previous, self.last = self.last, None
            check()
            require(unlocked())
            if method == "desktop.screenshot":
                self.close()
                require(params.get("display", "portal") == "portal")
                require(self.confirm("the monitor you select in the portal", None))
                check()
                control = control and self.capabilities()["desktop_control"]
                self.session = select(self.context, control, check)
                self.generation += 1
            else:
                require(control and previous and previous[0] is ws and previous[1] == params.get("screen"))
                require(params.get("action") == "click" and self.confirm("the selected monitor", params))
            session = self.session
            require(session is not None)

            def live():
                while self.context.pending():
                    self.context.iteration(False)
                check()
                require(session is self.session and session.get_session_state() == Xdp.SessionState.ACTIVE)

            live()
            require(unlocked())
            stream, size = stream_info(session)
            layout = output_layout() if control else None
            if method == "desktop.input":
                require((stream, size, layout) == previous[2])
                require(unlocked())
                click(session, stream, size, params, live)
            data, width, height = snapshot(session, stream, live)
            live()
            require(unlocked() and stream_info(session) == (stream, size))
            # The shared adapter has one scale. Allow integer rounding of a
            # fractional scale (at most one pixel per axis) but reject real
            # nonuniform transforms.
            require(abs(width * size[1] - height * size[0]) <= size[0] + size[1])
            screen = dict(display="portal", generation=self.generation, origin=[0, 0],
                          scale=width / size[0], frame_id=uuid.uuid4().hex)
            if control and session.get_devices() & Xdp.DeviceType.POINTER:
                require(layout == output_layout())
                require(unlocked())
                live()
                self.last = (ws, screen, (stream, size, layout))
            else:
                self.close()
            return dict(mime="image/png", size=len(data), width=width, height=height,
                        image_b64=base64.b64encode(data).decode("ascii"), screen=screen)
        except Exception:
            self.close()
            raise
        finally:
            try:
                self.context.pop_thread_default()
            finally:
                self.lock.release()
