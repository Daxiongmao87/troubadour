"""Windows console desktop only. Never switch desktops or request elevation."""
import ctypes as c
from ctypes import wintypes as wt
import io
import os

from .attended import Monitor, require

note = "DXGI • confirm every capture and click locally. Elevated windows may reject input."
unavailable = "Check unlocked Windows console, DXGI, DXcam 0.3.0 and Pillow."


class Mouse(c.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("data", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", c.c_size_t)]


class Input(c.Structure):
    # MOUSEINPUT is the largest member of the Win32 INPUT union.
    _fields_ = [("kind", wt.DWORD), ("mouse", Mouse)]


def interactive():
    kernel, user = c.windll.kernel32, c.windll.user32
    session = wt.DWORD()
    require(kernel.ProcessIdToSessionId(os.getpid(), c.byref(session)))
    require(session.value and session.value == kernel.WTSGetActiveConsoleSessionId())
    user.OpenInputDesktop.restype = wt.HANDLE
    desktop = user.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
    require(desktop)
    try:
        size = wt.DWORD()
        user.GetUserObjectInformationW(wt.HANDLE(desktop), 2, None, 0, c.byref(size))
        require(size.value)
        name = c.create_unicode_buffer(size.value // c.sizeof(c.c_wchar))
        require(user.GetUserObjectInformationW(wt.HANDLE(desktop), 2, name, size, c.byref(size)))
        require(name.value.casefold() == "default")
    finally:
        user.CloseDesktop(wt.HANDLE(desktop))


def control_allowed():
    interactive()
    return True


def monitors():
    interactive()
    import dxcam
    from PIL import Image
    require(Image and dxcam)
    result = {}
    # DXcam 0.3.0 provides the DXGI output descriptions on its factory.
    for i, outputs in enumerate(dxcam.DXFactory().outputs):
        for j, output in enumerate(outputs):
            output.update_desc()
            if not output.attached_to_desktop:
                continue
            rect = output.desc.DesktopCoordinates
            name = output.devicename
            require(name and name not in result)
            result[name] = Monitor(name, rect.left, rect.top, *output.resolution,
                                   (i, j, output.hmonitor, output.rotation_angle))
    return result


def capture(output, check):
    import dxcam
    from PIL import Image
    interactive()
    device, index = output.identity[:2]
    with dxcam.create(device_idx=device, output_idx=index, backend="dxgi",
                      output_color="RGB", processor_backend="numpy") as camera:
        check()
        pixels = camera.grab()
        require(pixels is not None)
        image = Image.fromarray(pixels)
        require(image.size == (output.width, output.height))
        data = io.BytesIO()
        image.save(data, "PNG")
    return data.getvalue(), image.width, image.height


def click(x, y, check):
    user = c.windll.user32
    interactive()
    check()
    require(user.SetPhysicalCursorPos(x, y))
    point = wt.POINT()
    require(user.GetPhysicalCursorPos(c.byref(point)) and (point.x, point.y) == (x, y))
    interactive()
    check()
    events = (Input * 2)(Input(0, Mouse(flags=2)), Input(0, Mouse(flags=4)))
    sent = user.SendInput(2, events, c.sizeof(Input))
    if sent == 1:
        user.SendInput(1, c.byref(events[1]), c.sizeof(Input))
    require(sent == 2)
