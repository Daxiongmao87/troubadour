"""Simulated portal grants with a real GStreamer test pattern. No login bus required."""
import json
from pathlib import Path
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "nodes"))
from troubadour_node import wayland as w


def pattern(session, stream, check):
    pipeline = w.Gst.parse_launch("videotestsrc num-buffers=1 ! "
                                  "video/x-raw,format=RGB,width=160,height=90 ! "
                                  "pngenc snapshot=true ! appsink name=image sync=false")
    return w.pull(pipeline, check)


def reject(fn, *args):
    try:
        fn(*args)
    except w.HandlerError:
        return
    raise AssertionError("action unexpectedly accepted")


def grant():
    session = Mock()
    session.get_session_state.return_value = w.Xdp.SessionState.ACTIVE
    session.get_streams.return_value.unpack.return_value = [(41, dict(size=(128, 72), source_type=1))]
    session.get_devices.return_value = w.Xdp.DeviceType.POINTER
    return session


ws = object()
check = Mock()
local = Mock(return_value=True)
backend = w.AttendedWayland(local)


def request(method, params, control=True):
    return backend.run("desktop." + method, params, ws, check, control=control)


with patch.object(w, "unlocked", return_value=True), patch.object(w, "available", return_value=3), \
        patch.object(w, "select") as select, \
        patch.object(w, "snapshot", pattern):
    with patch.object(w, "available", side_effect=[1, 0]):
        caps = backend.capabilities()
        assert caps["desktop"] and not caps["desktop_control"]
    session = select.return_value = grant()
    view = request("screenshot", {}, False)
    assert view["width"] == 160 and view["height"] == 90 and view["screen"]["scale"] == 1.25
    session.close.assert_called_once()
    reject(request, "input", dict(action="click", screen=view["screen"], x=10, y=20))
    session.pointer_button.assert_not_called()
    print("PASS capture-only portal and real PNG encoding at fractional scale")
    session = select.return_value = grant()
    before = request("screenshot", {"display": "portal"})
    click = dict(action="click", screen=before["screen"], x=60, y=30)
    after = request("input", click)
    assert after["screen"]["frame_id"] != before["screen"]["frame_id"]
    session.pointer_position.assert_called_once_with(41, 60, 30)
    assert [c.args for c in session.pointer_button.call_args_list] == [
        (0x110, w.Xdp.ButtonState.PRESSED), (0x110, w.Xdp.ButtonState.RELEASED)]
    reject(request, "input", click)
    session.close.assert_called_once()
    print("PASS stream-local click, release, new observation and replay rejection")
    for case in ("portal closed", "display changed", "local denial", "outside display", "disconnect"):
        local.return_value = True
        session = select.return_value = grant()
        before = request("screenshot", {})
        params = dict(action="click", screen=before["screen"], x=60, y=30)
        if case == "portal closed":
            session.get_session_state.return_value = w.Xdp.SessionState.CLOSED
        elif case == "display changed":
            session.get_streams.return_value.unpack.return_value = [(42, dict(size=(128, 72)))]
        elif case == "local denial":
            local.return_value = False
        elif case == "outside display":
            params["x"] = 128
        else:
            backend.close()
        reject(request, "input", params)
        session.pointer_button.assert_not_called()
        session.close.assert_called_once()
        print("PASS", case)

# KWin keeps a combined stream even if one logical output changes size.
def kde_outputs(scale):
    return Mock(stdout=json.dumps({"outputs": [
        dict(name="Virtual-1", enabled=True, connected=True, rotation=1,
             currentModeId="0", pos=dict(x=0, y=0),
             size=dict(width=128, height=72), scale=scale)]}))


with patch.dict(w.os.environ, XDG_CURRENT_DESKTOP="KDE"), \
        patch.object(w, "unlocked", return_value=True), patch.object(w, "available", return_value=3), \
        patch.object(w, "select") as select, patch.object(w, "snapshot", pattern), \
        patch.object(w.shutil, "which", return_value="/usr/bin/kscreen-doctor") as doctor, \
        patch.object(w.subprocess, "run") as query:
    for changed in (kde_outputs(1.25), Mock(stdout="{}"), OSError("unavailable")):
        session = select.return_value = grant()
        query.side_effect = [kde_outputs(1), kde_outputs(1), changed]
        view = request("screenshot", {})
        reject(request, "input", dict(action="click", screen=view["screen"], x=8, y=9))
        session.pointer_position.assert_not_called()
        session.pointer_button.assert_not_called()
        session.close.assert_called_once()
    session = select.return_value = grant()
    query.side_effect = [kde_outputs(1), kde_outputs(1.25)]
    reject(request, "screenshot", {})
    session.close.assert_called_once()
    doctor.return_value = None
    assert not backend.capabilities()["desktop_control"]
    session = select.return_value = grant()
    assert request("screenshot", {})["width"] == 160
    session.close.assert_called_once()
    print("PASS stale or unreadable KDE layout rejects input, missing tool allows view only")

# Fractional scaling rounds pixel dimensions; allow integer rounding but reject
# real nonuniform transforms.
with patch.object(w, "unlocked", return_value=True), patch.object(w, "available", return_value=3), \
        patch.object(w, "select") as select, \
        patch.object(w, "snapshot", return_value=(b"data", 1708, 960)):
    session = grant()
    session.get_streams.return_value.unpack.return_value = [(41, dict(size=(1366, 768), source_type=1))]
    select.return_value = session
    view = backend.run("desktop.screenshot", {}, ws, check, control=False)
    assert view["width"] == 1708 and view["height"] == 960
    assert view["screen"]["scale"] == 1708 / 1366
    session.close.assert_called_once()
print("PASS fractional scale rounding accepted")
with patch.object(w, "unlocked", return_value=True), patch.object(w, "available", return_value=3), \
        patch.object(w, "select") as select, \
        patch.object(w, "snapshot", return_value=(b"data", 170, 90)):
    session = grant()
    select.return_value = session
    reject(lambda: backend.run("desktop.screenshot", {}, ws, check, control=False))
    session.close.assert_called_once()
print("PASS nonuniform aspect still rejected")

# Cancel during async session creation must finish and close a late-arriving session.
from types import SimpleNamespace


class FakeCancellable:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class LateContext:
    def __init__(self):
        self.callback = None

    def iteration(self, blocking):
        if self.callback is not None:
            callback, self.callback = self.callback, None
            callback(None, "late-session")
            return True
        return False


late_context = LateContext()
late_session = Mock()
starts = []
finishes = []


def late_start(cancel, callback, data):
    starts.append(cancel)
    late_context.callback = callback


def late_finish(result):
    finishes.append(result)
    return late_session


def cancel_check():
    raise w.HandlerError("cancelled")


with patch.object(w, "Gio", SimpleNamespace(Cancellable=FakeCancellable)):
    reject(w.complete, late_context, late_start, late_finish, cancel_check)
assert starts[0].cancelled and finishes == ["late-session"]
late_session.close.assert_called_once()
print("PASS cancelled session creation closes late grant")

# Cancel during session.start returns a bool; do not treat it as a session and
# keep the original cancellation error even if close raises.
class StartContext:
    def __init__(self):
        self.callback = None

    def iteration(self, blocking):
        if self.callback is not None:
            callback, self.callback = self.callback, None
            callback(None, True)
            return True
        return False


for finish_value, close_error in ((True, False), (Mock(close=Mock(side_effect=RuntimeError("close failed"))), True)):
    start_context = StartContext()
    with patch.object(w, "Gio", SimpleNamespace(Cancellable=FakeCancellable)):
        reject(w.complete, start_context,
               lambda cancel, callback, data: setattr(start_context, "callback", callback),
               lambda result, value=finish_value: value, cancel_check)
print("PASS cancelled start keeps original error and ignores non-session results")

# The drain wait is bounded if a broken portal never invokes its callback.
stuck_context = Mock()
stuck_context.iteration.return_value = False
with patch.object(w, "Gio", SimpleNamespace(Cancellable=FakeCancellable)), \
        patch.object(w, "CANCEL_DRAIN_TIMEOUT_S", 0.05):
    reject(w.complete, stuck_context,
           lambda cancel, callback, data: None,
           lambda result: True, cancel_check)
print("PASS cancellation drain timeout is bounded")

# push_thread_default failure must not leak the run lock.
leaky = w.AttendedWayland(local)
leaky.context = Mock()
leaky.context.push_thread_default.side_effect = RuntimeError("boom")
with patch.object(w, "GI_ERROR", None):
    try:
        leaky.run("desktop.screenshot", {}, ws, check, control=False)
    except RuntimeError:
        pass
    else:
        raise AssertionError("push failure unexpectedly succeeded")
assert not leaky.lock.locked()
assert leaky.lock.acquire(blocking=False)
leaky.lock.release()
print("PASS thread-default push failure releases lock")

# Missing python3-gi/Xdp/Gst degrades the backend instead of crashing the node.
import subprocess
check_missing = r'''
import builtins, sys
real_import = builtins.__import__
def blocked(name, *args, **kwargs):
    if name == "gi" or name.startswith("gi."):
        raise ImportError("missing gi")
    return real_import(name, *args, **kwargs)
builtins.__import__ = blocked
sys.path.insert(0, sys.argv[1])
from troubadour_node import wayland as gw
assert gw.GI_ERROR is not None
backend = gw.AttendedWayland(lambda *args: True)
caps = backend.capabilities()
assert caps["desktop"] is False and "python3-gi" in caps["desktop_note"], caps
try:
    backend.run("desktop.screenshot", {}, object(), lambda: None)
except gw.HandlerError:
    pass
else:
    raise AssertionError("degraded backend accepted a request")
assert not backend.lock.locked()
print("PASS degraded wayland backend refuses without locking")
'''
subprocess.run([sys.executable, "-c", check_missing,
                str(Path(__file__).resolve().parents[2] / "nodes")], check=True)


# Regression for #44: libportal's xdp_session_get_streams returns a borrowed
# GVariant while the GI typelib marks it transfer-full; PyGObject unrefs a
# borrowed pointer on collection and the third query aborts. stream_info()
# must suppress only that wrapper's unref (when the typelib claims caller
# ownership), keep no variants/sentinel on the session, and still notice a
# stream change on the next query.
class _Session:
    def __init__(self, variants):
        self.variants = list(variants)
        self.queries = 0

    def get_session_state(self):
        return w.Xdp.SessionState.ACTIVE

    def get_streams(self):
        self.queries += 1
        return self.variants[(self.queries - 1) % len(self.variants)]


if w.GLib is not None:
    assert hasattr(w, "_streams_variant"), "stream_info must guard borrowed variant ownership"
    def streams_variant(stream, size):
        return w.GLib.Variant("a(ua{sv})", [(stream, {
            "source_type": w.GLib.Variant("u", 1),
            "size": w.GLib.Variant("(ii)", size),
        })])
    one = streams_variant(51, (128, 72))
    two = streams_variant(52, (640, 360))
    sess = _Session([one, two])
    first = w.stream_info(sess)
    assert first == (51, (128, 72)), first
    if w._STREAMS_CALLER_OWNS == 2:
        assert not hasattr(one.unref, "__self__"), "borrowed unref was not suppressed"
    second = w.stream_info(sess)
    assert second == (52, (640, 360)), second
    assert sess.queries == 2
    assert not hasattr(sess, "_tb_stream_variants"), "session must not retain variants"
    print("PASS borrowed portal variant unref is suppressed only by ownership metadata and stream changes are observed")
else:
    print("PASS borrowed portal variant regression skipped: GI/Xdp unavailable")
