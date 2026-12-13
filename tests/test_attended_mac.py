"""macOS adapter contracts. Never post events or request live screen access."""
from pathlib import Path
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nodes"))
from troubadour_node import macos
from troubadour_node.attended import HandlerError


def reject(fn, *args):
    try:
        fn(*args)
    except HandlerError:
        return
    raise AssertionError("unsafe input")


cg = Mock(kCGSessionOnConsoleKey="console", kCGSessionUserIDKey="uid")
rights = Mock()
session = {"console": True, "uid": 501}
cg.CGSessionCopyCurrentDictionary.return_value = session
cg.CGPreflightScreenCaptureAccess.return_value = True
rights.AXIsProcessTrusted.return_value = False
with patch.dict(sys.modules, Quartz=cg, ApplicationServices=rights), \
        patch.object(macos.os, "geteuid", return_value=501, create=True):
    macos.interactive()
    assert not macos.control_allowed()
    reject(macos.click, 1, 1, Mock())
    cg.CGEventPost.assert_not_called()
    rights.AXIsProcessTrusted.return_value = True
    for prop, value in (("console", False), ("uid", 502), ("CGSSessionScreenIsLocked", True)):
        with patch.dict(session, {prop: value}):
            reject(macos.click, 1, 1, Mock())
    cg.CGPreflightScreenCaptureAccess.return_value = False
    reject(macos.interactive)
    cg.CGEventPost.assert_not_called()
    cg.CGPreflightScreenCaptureAccess.return_value = True
    cg.CGEventCreateMouseEvent.side_effect = ["press", "release"]
    macos.click(-24, 30, Mock())
    assert [call.args[1] for call in cg.CGEventPost.call_args_list] == ["press", "release"]
    print("PASS independent screen and input grants, lock, account and paired events")

assert macos.result(lambda done: done("frame", None), Mock()) == "frame"
reject(macos.result, lambda done: done(None, "denied"), Mock())
reject(macos.result, lambda done: None, Mock(side_effect=HandlerError("cancelled")))
print("PASS ScreenCaptureKit completion, denial and cancellation")

if sys.platform == "darwin":
    import ApplicationServices
    import Quartz
    import ScreenCaptureKit as kit
    assert callable(ApplicationServices.AXIsProcessTrusted)
    for name in ("CGSessionCopyCurrentDictionary", "CGPreflightScreenCaptureAccess", "CGDisplayBounds",
                 "CGGetActiveDisplayList", "CGDisplayModeGetPixelWidth", "CGDisplayModeGetPixelHeight",
                 "CGDisplayIsAsleep", "CGDisplayCopyDisplayMode", "CGDisplayRotation",
                 "CGImageDestinationCreateWithData", "CGImageDestinationAddImage",
                 "CGImageDestinationFinalize", "CGEventCreateMouseEvent", "CGEventPost"):
        assert callable(getattr(Quartz, name)), name
    assert Quartz.kCGSessionOnConsoleKey and Quartz.kCGSessionUserIDKey
    assert kit.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_
    assert kit.SCContentFilter.initWithDisplay_excludingWindows_
    assert kit.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_
    print("PASS native Quartz, ApplicationServices and ScreenCaptureKit bindings")
