"""Coordinate selection for native UIAutomator and Chrome."""
import re


def center(n) -> tuple[int, int]:
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", n.get("bounds")))
    return (x1 + x2) // 2, (y1 + y2) // 2


def tap_point(target, area, root):
    """Chrome exposes scrolled links even underneath the fixed navigation."""
    x, y = center(target)
    if not (area[0] < x < area[2] and area[1] < y < area[3]):
        return None
    label = target.get("text") or target.get("content-desc") or ""
    if root is not None and label.strip().lower() == "open the app":
        for node in root.iter("node"):
            # The bar named Sections starts above its buttons, and Chrome gives
            # a tap in that strip to the nearest one (gh #493).
            name = node.get("text") or node.get("content-desc")
            if node is target or (node.get("class") != "android.widget.Button" and name != "Sections"):
                continue
            left, top, right, bottom = map(int, re.findall(r"\d+", node.get("bounds")))
            if left <= x < right and top <= y < bottom:
                return None
    return x, y


def hide_keyboard(adb):
    """Close the soft keyboard: it pans the navbar off the screen (gh #493).
    Escape, not Back: the keyboard can close by itself after the check, and
    then Back leaves the page (measured) while Escape does nothing."""
    if "mInputShown=true" not in adb("shell", "dumpsys", "input_method"):
        return False
    adb("shell", "input", "keyevent", "111")
    return True


def setup_ready(package, activity, on_setup):
    """Never send setup input to the launcher or another package."""
    return activity.startswith(package + "/") and on_setup()


def reset_setup(adb, wait, resumed, on_setup, package):
    """Back to first launch, notifications allowed; abort if setup never shows.

    Injectable so the sequencing is unit-tested: callers type the setup
    address only after this returns, so a timeout must raise before any
    further adb call could deliver input to the wrong screen.
    """
    adb("shell", "am", "force-stop", package)
    adb("shell", "pm", "clear", package)
    adb("shell", "pm", "grant", package, "android.permission.POST_NOTIFICATIONS")
    start = ("shell", "am", "start", "-n", f"{package}/.MainActivity")
    result = adb(*start)
    if wait(lambda: setup_ready(package, resumed(), on_setup)):
        return
    # gh #484: the old task's remove-task timeout can kill the process just
    # started for the new one, and nothing relaunches it. Start once more
    # only when the app is not in front; a launch is not input.
    front = resumed()
    if not front.startswith(package + "/"):
        print(f"reset_setup: relaunching, foreground={front!r}", flush=True)
        result = adb(*start)
        if wait(lambda: setup_ready(package, resumed(), on_setup)):
            return
    raise AssertionError(f"setup unavailable, foreground={resumed()}, launch={result}")
