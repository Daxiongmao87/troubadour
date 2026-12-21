"""J13-E26: the Chrome link can sit behind the fixed mobile tab row."""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "android" / "qa"))
from browser_tap import hide_keyboard, reset_setup, setup_ready, tap_point  # noqa: E402


def check(label, value):
    print("PASS" if value else "FAIL", label)
    assert value, label


area = (0, 275, 1080, 2339)
root = ET.Element("hierarchy")
link = ET.SubElement(root, "node", text="Open the app", bounds="[410,2210][780,2330]")
goal = ET.SubElement(root, "node", text="Goals", bounds="[464,2212][619,2325]")
goal.set("class", "android.widget.Button")
check("do not tap through to Goals", tap_point(link, area, root) is None)
goal.set("text", "Library")
check("other bottom tabs also cover a link", tap_point(link, area, root) is None)
link.set("bounds", "[410,1520][780,1640]")
check("tappable after scrolling", tap_point(link, area, root) == (595, 1580))
link.set("bounds", "[410,120][780,225]")
check("reject toolbar coordinates", tap_point(link, area, root) is None)
link.set("bounds", "[0,0][0,0]")
check("reject hidden links", tap_point(link, area, root) is None)
check("a tab never blocks itself", tap_point(goal, area, root) == (541, 2268))
# gh #493: the fixed bar starts above its buttons. Chrome gives a tap in that
# strip to the nearest tab, so the whole bar covers a link (bounds as dumped).
bar = ET.SubElement(root, "node", text="Sections", bounds="[0,2186][1080,2339]")
bar.set("class", "android.view.View")
link.set("bounds", "[410,2140][780,2260]")
check("the strip above the tabs covers a link too", tap_point(link, area, root) is None)
link.set("bounds", "[410,2050][780,2170]")
check("a link just above the bar is tappable", tap_point(link, area, root) == (595, 2110))
check("the bar never blocks its own tabs", tap_point(goal, area, root) == (541, 2268))

# gh #493: a keyboard left open after sign-in pans the navbar off the screen.
for shown, expect in (("true", True), ("false", False)):
    sent = []

    def keyboard_adb(*args, state=shown, log=sent):
        log.append(args)
        return f"  mShowRequested=true mInputShown={state}\n" if "dumpsys" in args else ""

    hidden = hide_keyboard(keyboard_adb)
    check(f"keyboard shown={shown}: Escape is sent only to close it, never Back",
          hidden is expect and (("shell", "input", "keyevent", "111") in sent) is expect
          and ("shell", "input", "keyevent", "4") not in sent)

pkg = "org.troubadour.app"
check("launcher cannot receive setup input",
      not setup_ready(pkg, "com.android.launcher3/.Launcher", lambda: True))
check("exact package only", not setup_ready(pkg, pkg + ".other/.MainActivity", lambda: True))
check("wait for the address field", not setup_ready(pkg, pkg + "/.MainActivity", lambda: False))
check("foreground setup ready", setup_ready(pkg, pkg + "/.MainActivity", lambda: True))

# Reset/abort sequencing: exact adb order, delayed readiness, fail-closed abort.
calls = []


def fake_adb(*args):
    calls.append(args)
    return "started"


def polling_wait(predicate):
    for _ in range(10):
        if predicate():
            return True
    return False


foreground = iter(["com.android.launcher3/.Launcher", pkg + "/.MainActivity",
                   pkg + "/.MainActivity"])
fields = iter([False, True])
reset_setup(fake_adb, polling_wait, lambda: next(foreground), lambda: next(fields), pkg)
check("reset sequence order", calls == [
    ("shell", "am", "force-stop", pkg),
    ("shell", "pm", "clear", pkg),
    ("shell", "pm", "grant", pkg, "android.permission.POST_NOTIFICATIONS"),
    ("shell", "am", "start", "-n", pkg + "/.MainActivity"),
])
calls.clear()
try:
    reset_setup(fake_adb, polling_wait, lambda: "com.android.launcher3/.Launcher",
                lambda: True, pkg)
    aborted = ""
except AssertionError as exc:
    aborted = str(exc)
check("reset abort names foreground and launch",
      "foreground=com.android.launcher3/.Launcher" in aborted and "launch=started" in aborted)
check("one relaunch, then no adb call after the failed launch", len(calls) == 5
      and calls[-1] == calls[-2] == ("shell", "am", "start", "-n", pkg + "/.MainActivity"))

# gh #484: the launched process is killed with the old task, so nothing is in
# front for the whole first wait. One more launch recovers.
calls.clear()
foreground = iter([""] * 11 + [pkg + "/.MainActivity"])
reset_setup(fake_adb, polling_wait, lambda: next(foreground), lambda: True, pkg)
check("relaunch once after an empty foreground", [c[1:3] for c in calls].count(("am", "start")) == 2)

# Our app in front but off setup: a relaunch cannot help, so fail closed.
calls.clear()
try:
    reset_setup(fake_adb, polling_wait, lambda: pkg + "/.MainActivity", lambda: False, pkg)
    aborted = ""
except AssertionError as exc:
    aborted = str(exc)
check("no relaunch when the app is already in front",
      aborted.startswith("setup unavailable") and len(calls) == 4)
