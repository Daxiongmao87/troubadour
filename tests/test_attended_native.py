"""Native desktop contract tests. No user desktop calls on any runner."""
import ctypes
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nodes"))
from troubadour_node import windows
from troubadour_node.attended import Attended, Monitor, HandlerError


def reject(fn, *args):
    try:
        fn(*args)
    except HandlerError:
        return
    raise AssertionError("unexpected desktop access")


native = Mock()
local = Mock(return_value=True)
left = Monitor("left", -1000, -100, 1000, 800, (1, 2))
main = Monitor("main", 0, 0, 640, 480, (0, 1))
native.monitors.return_value = {"left": left, "main": main}
native.control_allowed.return_value = True
native.capture.return_value = b"test frame", 1500, 1200
backend = Attended(local, native)
ws = object()
check = Mock()


def observe():
    return backend.run("desktop.screenshot", dict(display="left"), ws, check, True)["screen"]


def click(screen, x=-500, y=0):
    return backend.run("desktop.input", dict(screen=screen, x=x, y=y, action="click"), ws, check, True)


reject(backend.run, "desktop.screenshot", {}, ws, check)
first = observe()
assert first["origin"] == [-1000, -100] and first["scale"] == 1.5
second = click(first)
native.click.assert_called_once_with(-500, 0, check)
assert second["screen"]["frame_id"] != first["frame_id"]
reject(click, first)
print("PASS explicit secondary display, fractional scale, signed origin, confirmation and replay")
reject(click, observe(), 0)
first = observe()
local.return_value = False
reject(click, first)
local.return_value = True
first = observe()
native.control_allowed.return_value = False
reject(click, first)
native.control_allowed.return_value = True
first = observe()
native.monitors.return_value = {"main": main}
reject(click, first)
assert native.click.call_count == 1
print("PASS off-display, local denial, permission removal and display change")


def console_session(pid, result):
    result._obj.value = 1
    return 1


def desktop_name(handle, kind, name, size, length):
    length._obj.value = 8 * ctypes.sizeof(ctypes.c_wchar)
    if name is not None:
        name.value = "Default"
    return 1


kernel, user = Mock(), Mock()
kernel.ProcessIdToSessionId.side_effect = console_session
kernel.WTSGetActiveConsoleSessionId.return_value = 1
user.OpenInputDesktop.return_value = 1
user.GetUserObjectInformationW.side_effect = desktop_name
with patch.object(ctypes, "windll", SimpleNamespace(kernel32=kernel, user32=user), create=True):
    assert windows.control_allowed()
    kernel.ProcessIdToSessionId.side_effect = None
    kernel.ProcessIdToSessionId.return_value = 1
    reject(windows.interactive)
    kernel.ProcessIdToSessionId.side_effect = console_session

    def locked(handle, kind, name, size, length):
        length._obj.value = 8 * ctypes.sizeof(ctypes.c_wchar)
        if name is not None:
            name.value = "Secure"
        return 1

    user.GetUserObjectInformationW.side_effect = locked
    reject(windows.interactive)
    user.GetUserObjectInformationW.side_effect = desktop_name
    kernel.WTSGetActiveConsoleSessionId.return_value = 2
    reject(windows.interactive)
    kernel.WTSGetActiveConsoleSessionId.return_value = 1
    user.OpenInputDesktop.return_value = 0
    reject(windows.click, 0, 0, check)
    user.SendInput.assert_not_called()
    user.OpenInputDesktop.return_value = 1
    user.SendInput.return_value = 0
    reject(windows.click, 0, 0, check)
    user.SendInput.assert_called_once()
    user.SendInput.reset_mock()
    user.SendInput.side_effect = [1, 1]
    reject(windows.click, 0, 0, check)
    assert [c.args[0] for c in user.SendInput.call_args_list] == [2, 1]
print("PASS console change, denied desktop, rejected input and partial release")
if os.name == "nt":
    assert ctypes.sizeof(windows.Input) == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
    print("PASS native Windows mouse INPUT layout")
