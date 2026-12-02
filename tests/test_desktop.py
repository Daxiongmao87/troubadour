"""Contract test for the desktop.* driver (agentcore/desktop.py).

Script-style like the other tests/: plain checks, one PASS/FAIL line per
check, exit non-zero on any FAIL. No network, no docker: a FakeSandbox
records every run()/exec_detached() command string and returns canned
results; time.sleep is monkeypatched to a no-op.

Pinned contract:
- click / key / type / scroll / drag / open command strings (xdotool,
  xclip, DISPLAY=:1 prefix).
- every mutating action is followed by a fresh scrot screenshot run().
- agentcore.tools registers all 12 desktop.* tools consistently in
  TOOL_SCHEMAS and TOOL_CLASS, and no browser.* tools exist.
"""
from __future__ import annotations

import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import desktop, tools  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
DESKTOP_NAMES = {
    "desktop.screenshot", "desktop.click", "desktop.key", "desktop.type",
    "desktop.scroll", "desktop.move", "desktop.drag", "desktop.cursor",
    "desktop.windows", "desktop.focus", "desktop.open", "desktop.zoom",
}
FAKE_PNG = b"\x89PNG fake"


def check(name: str, ok: bool, detail: str = "") -> None:
    """Record and print one check result."""
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class FakeSandbox:
    """Records commands; scrot runs return a base64 PNG, others rc 0."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.payloads: list = []

    def run(self, user_id, cmd, stdin=None):
        self.calls.append(("run", cmd))
        self.payloads.append(stdin)
        if "scrot" in cmd:
            return {"rc": 0, "out": base64.b64encode(FAKE_PNG).decode(),
                    "err": ""}
        return {"rc": 0, "out": "", "err": ""}

    def exec_detached(self, user_id, cmd):
        self.calls.append(("detached", cmd))


def drive(name, args):
    """Execute one desktop tool against a fresh FakeSandbox."""
    sb = FakeSandbox()
    ok, out = desktop.execute(name, args, sb, "u1")
    return sb, ok, out


def runs(sb):
    return [c for k, c in sb.calls if k == "run"]


def has_fresh_screenshot(sb, action_idx):
    """True if a scrot run() occurs after the call at action_idx."""
    return any(k == "run" and "scrot -o" in c
               for k, c in sb.calls[action_idx + 1:])


def assert_no_browser(names):
    """Raise AssertionError if any tool name starts with 'browser.'."""
    bad = [n for n in names if n.startswith("browser.")]
    if bad:
        raise AssertionError(f"browser tools present: {bad}")


def main() -> int:
    """Run all checks; return process exit code."""
    desktop.time.sleep = lambda s: None  # monkeypatch settle sleeps

    # click
    sb, ok, _ = drive("desktop.click", {"x": 10, "y": 20})
    c = runs(sb)[0]
    check("click single", ok and "mousemove --sync 10 20 click "
          "--clearmodifiers 1" in c, c)
    check("click DISPLAY prefix", c.startswith("DISPLAY=:1 xdotool "), c)
    check("click fresh screenshot", has_fresh_screenshot(sb, 0))
    sb, ok, _ = drive("desktop.click", {"x": 10, "y": 20, "clicks": 3})
    c = runs(sb)[0]
    check("click repeat 3", "--repeat 3 --delay 0.05" in c, c)

    # key
    sb, ok, _ = drive("desktop.key", {"combo": "ctrl+s"})
    c = runs(sb)[0]
    check("key ctrl+s", "key --clearmodifiers ctrl+s" in c, c)
    check("key fresh screenshot", has_fresh_screenshot(sb, 0))

    # type ASCII
    sb, ok, _ = drive("desktop.type", {"text": "hello world"})
    c = runs(sb)[0]
    check("type ascii", "type --clearmodifiers --delay 12" in c
          and "'hello world'" in c, c)
    check("type ascii fresh screenshot", has_fresh_screenshot(sb, 0))

    # type non-ASCII -> clipboard paste
    sb, ok, _ = drive("desktop.type", {"text": "héllo ✓"})
    c = runs(sb)[0]
    check("type non-ascii xclip+ctrl+v",
          "xclip -selection clipboard" in c and "ctrl+v" in c, c)
    check("type non-ascii no xdotool type",
          not any("xdotool type" in r for r in runs(sb)))
    check("type non-ascii fresh screenshot", has_fresh_screenshot(sb, 0))

    # scroll
    sb, ok, _ = drive("desktop.scroll",
                      {"x": 5, "y": 6, "direction": "down", "amount": 2})
    c = runs(sb)[0]
    check("scroll down amount 2", "--repeat 2" in c and c.endswith(" 5")
          and "mousemove --sync 5 6" in c, c)
    check("scroll fresh screenshot", has_fresh_screenshot(sb, 0))
    for d, btn in (("up", 4), ("left", 6), ("right", 7)):
        sb, ok, _ = drive("desktop.scroll",
                          {"x": 5, "y": 6, "direction": d, "amount": 1})
        c = runs(sb)[0]
        check(f"scroll {d} -> button {btn}", c.endswith(f" {btn}"), c)

    # move
    sb, ok, _ = drive("desktop.move", {"x": 7, "y": 8})
    c = runs(sb)[0]
    check("move", "mousemove --sync 7 8" in c, c)
    check("move fresh screenshot", has_fresh_screenshot(sb, 0))

    # drag ordering
    sb, ok, _ = drive("desktop.drag",
                      {"x1": 1, "y1": 2, "x2": 300, "y2": 400})
    c = runs(sb)[0]
    parts = ["mousemove --sync 1 2", "mousedown 1",
             "mousemove --sync 300 400", "mouseup 1"]
    idx = [c.find(p) for p in parts]
    check("drag order", all(i >= 0 for i in idx) and idx == sorted(idx), c)
    check("drag fresh screenshot", has_fresh_screenshot(sb, 0))

    # focus
    sb, ok, _ = drive("desktop.focus", {"id": "0x01200003"})
    c = runs(sb)[0]
    check("focus", "windowactivate --sync 0x01200003" in c, c)
    check("focus fresh screenshot", has_fresh_screenshot(sb, 0))

    # open -> exec_detached
    sb, ok, _ = drive("desktop.open", {"app": "xfce4-terminal --hold"})
    det = [c for k, c in sb.calls if k == "detached"]
    check("open exec_detached raw app",
          det == ["DISPLAY=:1 xfce4-terminal --hold"], repr(det))
    check("open detached before screenshot",
          bool(sb.calls) and sb.calls[0][0] == "detached")
    check("open fresh screenshot", has_fresh_screenshot(sb, 0))

    # tools registry
    schema_names = [s["function"]["name"] for s in tools.TOOL_SCHEMAS]
    schema_desk = {n for n in schema_names if n.startswith("desktop.")}
    class_desk = {n for n in tools.TOOL_CLASS if n.startswith("desktop.")}
    check("schemas has all 12 desktop.*", DESKTOP_NAMES <= schema_desk,
          str(sorted(DESKTOP_NAMES - schema_desk)))
    check("TOOL_CLASS has all 12 desktop.*", DESKTOP_NAMES <= class_desk,
          str(sorted(DESKTOP_NAMES - class_desk)))
    check("schemas desktop.* == TOOL_CLASS desktop.*",
          schema_desk == class_desk,
          str(sorted(schema_desk ^ class_desk)))
    try:
        assert_no_browser(schema_names + list(tools.TOOL_CLASS))
        check("no browser.* tools", True)
    except AssertionError as exc:
        check("no browser.* tools", False, str(exc))

    # negative control: the browser-absence assertion must fire
    try:
        assert_no_browser(["desktop.click", "browser.x"])
        check("negative control: browser.x detected", False,
              "assert_no_browser did not raise")
    except AssertionError:
        check("negative control: browser.x detected", True)

    # large-payload write: base64 must stream on stdin, never in the
    # command string (real crash: docker exec bash -lc arg exceeds the
    # ~128KB MAX_ARG_STRLEN limit -> OSError Errno 7 on big screenshots)
    sb = FakeSandbox()
    big = b"\x89PNG" + b"x" * 2_000_000
    ok, _ = tools._write_b64(sb, "u1", "/tmp/big.png", big)
    check("large write: payload not in argv", len(runs(sb)[-1]) < 4096,
          f"cmd len {len(runs(sb)[-1])}")
    check("large write: payload on stdin",
          bool(sb.payloads) and sb.payloads[-1] is not None
          and len(sb.payloads[-1]) > 2_000_000)
    check("large write: ok flag", ok)

    failed = [n for n, ok in RESULTS if not ok]
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
