"""Desktop driver: xdotool/wmctrl/scrot tools for the sandbox X display.

The agent drives its personal Linux desktop (XFCE on Xvfb ``:1``,
1600x900) through these ``desktop.*`` tools. Every command runs inside
the account's container via ``sandbox.run`` with ``DISPLAY=:1``; all
argument values are ``shlex.quote``-d and coordinates coerced to int.
Mutating actions sleep briefly, then return a fresh screenshot in the
same format as ``desktop.screenshot`` so the agent always acts on a
current view.
"""
import base64
import shlex
import time

_D = "DISPLAY=:1 "
_SETTLE_S = 0.8
_OPEN_SETTLE_S = 2.0
_SCROLL_BTN = {"up": 4, "down": 5, "left": 6, "right": 7}


def _q(v):
    return shlex.quote(str(v))


def _i(a, k, default=None):
    v = a.get(k, default)
    if v is None:
        raise KeyError(k)
    return int(v)


def _out(res):
    # Lazy imports: tools imports this module at load time.
    from .tools import _out as out
    return out(res)


def _xdo(sandbox, user_id, args):
    return sandbox.run(user_id, _D + "xdotool " + args)


def _save_png(sandbox, user_id, png, prefix):
    from .tools import _screenshot_to_file
    return _screenshot_to_file(sandbox, user_id, png, prefix)


def screenshot(sandbox, user_id):
    """Capture the full desktop; save under workspace/screenshots."""
    res = sandbox.run(
        user_id, "DISPLAY=:1 scrot -o /tmp/d.png && base64 -w0 "
        "/tmp/d.png")
    if res.get("rc") != 0:
        return _out(res)
    png = base64.b64decode((res["out"] or "").strip())
    return _save_png(sandbox, user_id, png, "desktop")


def _zoom(sandbox, user_id, a):
    x, y, w, h = (_i(a, k) for k in ("x", "y", "w", "h"))
    path = f"/tmp/z-{int(time.time() * 1000)}.png"  # a path inside the sandbox container, not on the host  # nosec B108
    res = sandbox.run(
        user_id, f"{_D}scrot -a {x},{y},{w},{h} {_q(path)} && "
        f"base64 -w0 {_q(path)}; rc=$?; rm -f {_q(path)}; exit $rc")
    if res.get("rc") != 0:
        return _out(res)
    png = base64.b64decode((res["out"] or "").strip())
    return _save_png(sandbox, user_id, png, "zoom")


def _type(sandbox, user_id, text):
    if text.isascii():
        return _xdo(sandbox, user_id,
                    f"type --clearmodifiers --delay 12 {_q(text)}")
    b64 = base64.b64encode(text.encode()).decode()
    path = f"/tmp/t-{int(time.time() * 1000)}.txt"  # a path inside the sandbox container, not on the host  # nosec B108
    return sandbox.run(
        user_id, f"printf %s {_q(b64)} | base64 -d > {_q(path)} && "
        f"{_D}xclip -selection clipboard -i {_q(path)} && "
        f"{_D}xdotool key --clearmodifiers ctrl+v; rc=$?; "
        f"rm -f {_q(path)}; exit $rc")


def _click(a):
    x, y = _i(a, "x"), _i(a, "y")
    btn, n = _i(a, "button", 1), _i(a, "clicks", 1)
    rep = f"--repeat {n} --delay 0.05 " if n > 1 else ""
    return (f"mousemove --sync {x} {y} click {rep}--clearmodifiers "
            f"{btn}")


def _scroll(a):
    x, y = _i(a, "x"), _i(a, "y")
    btn = _SCROLL_BTN[a["direction"]]
    n = _i(a, "amount", 3)
    rep = f"--repeat {n} --delay 0.1 " if n > 1 else ""
    return (f"mousemove --sync {x} {y} click --clearmodifiers {rep}"
            f"{btn}")


def _act(name, a, sandbox, user_id):
    """Run one mutating action; return the raw {rc,out,err} or None."""
    if name == "desktop.click":
        return _xdo(sandbox, user_id, _click(a))
    if name == "desktop.key":
        return _xdo(sandbox, user_id,
                    f"key --clearmodifiers {_q(a['combo'])}")
    if name == "desktop.type":
        return _type(sandbox, user_id, a["text"])
    if name == "desktop.scroll":
        return _xdo(sandbox, user_id, _scroll(a))
    if name == "desktop.move":
        return _xdo(sandbox, user_id,
                    f"mousemove --sync {_i(a, 'x')} {_i(a, 'y')}")
    if name == "desktop.drag":
        x1, y1, x2, y2 = (_i(a, k) for k in ("x1", "y1", "x2", "y2"))
        return _xdo(sandbox, user_id,
                    f"mousemove --sync {x1} {y1} mousedown 1 "
                    f"mousemove --sync {x2} {y2} mouseup 1")
    if name == "desktop.focus":
        return _xdo(sandbox, user_id,
                    f"windowactivate --sync {_q(a['id'])}")
    if name == "desktop.open":
        sandbox.exec_detached(user_id, _D + a["app"])
        return {"rc": 0, "out": "", "err": ""}
    return None


def execute(name, args, sandbox, user_id):
    """Run one ``desktop.*`` tool; returns (ok, output-text).

    Read tools return their output directly (screenshot/zoom in the
    screenshot format). Write tools execute, settle, then return a
    fresh desktop screenshot; a failed action returns its error output.
    """
    a = args or {}
    if name == "desktop.screenshot":
        return screenshot(sandbox, user_id)
    if name == "desktop.zoom":
        return _zoom(sandbox, user_id, a)
    if name == "desktop.cursor":
        return _out(_xdo(sandbox, user_id, "getmouselocation"))
    if name == "desktop.windows":
        return _out(sandbox.run(user_id, _D + "wmctrl -l -p -G"))
    res = _act(name, a, sandbox, user_id)
    if res is None:
        return False, f"unknown desktop tool {name}"
    if res.get("rc") != 0:
        return _out(res)
    time.sleep(_OPEN_SETTLE_S if name == "desktop.open" else _SETTLE_S)
    return screenshot(sandbox, user_id)
