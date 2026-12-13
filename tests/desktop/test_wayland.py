"""Simulated portal grants with a real GStreamer test pattern. No login bus required."""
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
