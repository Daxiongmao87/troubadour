"""Attended macOS 14+ ScreenCaptureKit and Quartz. Do not prompt for TCC rights."""
from __future__ import annotations

import os
import threading

from .attended import Monitor, require

note = "ScreenCaptureKit • clicks also require Accessibility in System Settings."
unavailable = "Check the macOS console, Screen Recording, PyObjC and macOS 14 or later."


def interactive():
    import Quartz as cg
    session = cg.CGSessionCopyCurrentDictionary()
    require(session and session.get(cg.kCGSessionOnConsoleKey)
            and session.get(cg.kCGSessionUserIDKey) == os.geteuid()
            and not session.get("CGSSessionScreenIsLocked")
            and cg.CGPreflightScreenCaptureAccess())


def control_allowed():
    from ApplicationServices import AXIsProcessTrusted
    interactive()
    return bool(AXIsProcessTrusted())


def result(start, check):
    """The node RPC worker waits off the UI thread until completion or cancellation."""
    ready = threading.Event()
    values = []

    def complete(value, error):
        values.append((value, error))
        ready.set()

    start(complete)
    while not ready.wait(.1):
        check()
    check()
    value, error = values[0]
    require(error is None and value is not None)
    return value


def monitors():
    import Quartz as cg
    import ScreenCaptureKit as kit
    interactive()
    require(hasattr(kit, "SCScreenshotManager"))
    # PyObjC returns (error, display array, count).
    status, _, count = cg.CGGetActiveDisplayList(0, None, None)
    require(status == 0 and count)
    status, displays, actual = cg.CGGetActiveDisplayList(count, None, None)
    require(status == 0 and count == actual)
    outputs = {}
    for display in displays[:actual]:
        bounds = cg.CGDisplayBounds(display)
        name = str(display)
        mode = cg.CGDisplayCopyDisplayMode(display)
        require(mode and not cg.CGDisplayIsAsleep(display))
        outputs[name] = Monitor(name, int(bounds.origin.x), int(bounds.origin.y),
                                int(bounds.size.width), int(bounds.size.height),
                                (display, cg.CGDisplayModeGetPixelWidth(mode),
                                 cg.CGDisplayModeGetPixelHeight(mode), cg.CGDisplayRotation(display)))
    return outputs


def capture(output, check):
    import Quartz as cg
    import ScreenCaptureKit as kit
    from Foundation import NSMutableData
    interactive()
    content = result(lambda done: kit.SCShareableContent.
                     getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                         False, True, done), check)
    display = next((item for item in content.displays() if item.displayID() == output.identity[0]), None)
    require(display is not None and monitors().get(output.name) == output)
    selector = kit.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
    config = kit.SCStreamConfiguration.alloc().init()
    config.setWidth_(output.identity[1])
    config.setHeight_(output.identity[2])
    config.setShowsCursor_(False)
    image = result(lambda done: kit.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
        selector, config, done), check)
    data = NSMutableData.data()
    dest = cg.CGImageDestinationCreateWithData(data, "public.png", 1, None)
    require(dest is not None)
    cg.CGImageDestinationAddImage(dest, image, None)
    require(cg.CGImageDestinationFinalize(dest))
    return bytes(data), cg.CGImageGetWidth(image), cg.CGImageGetHeight(image)


def click(x, y, check):
    import Quartz as cg
    check()
    require(control_allowed())
    press, release = [cg.CGEventCreateMouseEvent(None, event, (x, y), cg.kCGMouseButtonLeft)
                      for event in (cg.kCGEventLeftMouseDown, cg.kCGEventLeftMouseUp)]
    require(press is not None and release is not None)
    check()
    try:
        cg.CGEventPost(cg.kCGHIDEventTap, press)
    finally:
        cg.CGEventPost(cg.kCGHIDEventTap, release)
