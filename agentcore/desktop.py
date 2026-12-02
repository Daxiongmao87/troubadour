"""Desktop driver: xdotool/wmctrl/scrot tools for sandbox X displays (#79).

Drives either the persistent primary desktop (``DISPLAY=:1``) or a lazily
provisioned, isolated project desktop session (``DISPLAY=:2..:N``) inside the
SAME account sandbox container. All arguments are ``shlex.quote``-d and
coordinates coerced to int; every screenshot uses a unique per-capture temp
file cleaned up immediately after reading (never a shared ``/tmp/d.png``).

When a ``DesktopSessionBroker`` is attached via ``cfg["_desktop_broker"]``,
concurrent projects automatically isolate into distinct sessions and mutating
actions enforce exclusive priority leases plus stale-frame invalidation after
any ownership handoff until a fresh screenshot is taken.
"""
import base64
import secrets
import shlex
import time

from sandboxctl.desktop_sessions import DesktopSessionError

_D = "DISPLAY=:1 "
_SETTLE_S = 0.8
_OPEN_SETTLE_S = 2.0
_SCROLL_BTN = {"up": 4, "down": 5, "left": 6, "right": 7}
_MUTATING = {
    "desktop.click", "desktop.key", "desktop.type", "desktop.scroll",
    "desktop.move", "desktop.drag", "desktop.focus", "desktop.open",
}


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


def _xdo(sandbox, user_id, args, env_prefix=_D):
    return sandbox.run(user_id, env_prefix + "xdotool " + args)


def _save_png(sandbox, user_id, png, prefix):
    from .tools import _screenshot_to_file
    return _screenshot_to_file(sandbox, user_id, png, prefix)


def _unique_tmp(tag: str, ext: str, session_id: str = "primary") -> str:
    safe_sid = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(session_id or "primary"))[:24]
    return f"/tmp/tb-{tag}-{safe_sid}-{int(time.time() * 1000)}-{secrets.token_hex(4)}.{ext}"  # nosec B108


def screenshot(sandbox, user_id, *, env_prefix=_D, session_id="primary"):
    """Capture the target desktop display via a unique temp file; save under workspace/screenshots."""
    path = _unique_tmp("shot", "png", session_id)
    res = sandbox.run(
        user_id,
        f"{env_prefix}scrot -o {_q(path)} && base64 -w0 {_q(path)}; rc=$?; rm -f {_q(path)}; exit $rc",
    )
    if res.get("rc") != 0:
        return _out(res)
    png = base64.b64decode((res["out"] or "").strip())
    prefix = "desktop" if session_id == "primary" else f"desktop-{session_id}"
    return _save_png(sandbox, user_id, png, prefix)


def _zoom(sandbox, user_id, a, *, env_prefix=_D, session_id="primary"):
    x, y, w, h = (_i(a, k) for k in ("x", "y", "w", "h"))
    path = _unique_tmp("zoom", "png", session_id)
    res = sandbox.run(
        user_id, f"{env_prefix}scrot -a {x},{y},{w},{h} {_q(path)} && "
        f"base64 -w0 {_q(path)}; rc=$?; rm -f {_q(path)}; exit $rc")
    if res.get("rc") != 0:
        return _out(res)
    png = base64.b64decode((res["out"] or "").strip())
    return _save_png(sandbox, user_id, png, "zoom")


def _type(sandbox, user_id, text, *, env_prefix=_D, session_id="primary"):
    if text.isascii():
        return _xdo(sandbox, user_id,
                    f"type --clearmodifiers --delay 12 {_q(text)}", env_prefix=env_prefix)
    b64 = base64.b64encode(text.encode()).decode()
    path = _unique_tmp("type", "txt", session_id)
    return sandbox.run(
        user_id, f"printf %s {_q(b64)} | base64 -d > {_q(path)} && "
        f"{env_prefix}xclip -selection clipboard -i {_q(path)} && "
        f"{env_prefix}xdotool key --clearmodifiers ctrl+v; rc=$?; "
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


def _act(name, a, sandbox, user_id, *, env_prefix=_D, session=None, session_id="primary"):
    """Run one mutating action; return the raw {rc,out,err} or None."""
    if name == "desktop.click":
        return _xdo(sandbox, user_id, _click(a), env_prefix=env_prefix)
    if name == "desktop.key":
        return _xdo(sandbox, user_id,
                    f"key --clearmodifiers {_q(a['combo'])}", env_prefix=env_prefix)
    if name == "desktop.type":
        return _type(sandbox, user_id, a["text"], env_prefix=env_prefix, session_id=session_id)
    if name == "desktop.scroll":
        return _xdo(sandbox, user_id, _scroll(a), env_prefix=env_prefix)
    if name == "desktop.move":
        return _xdo(sandbox, user_id,
                    f"mousemove --sync {_i(a, 'x')} {_i(a, 'y')}", env_prefix=env_prefix)
    if name == "desktop.drag":
        x1, y1, x2, y2 = (_i(a, k) for k in ("x1", "y1", "x2", "y2"))
        return _xdo(sandbox, user_id,
                    f"mousemove --sync {x1} {y1} mousedown 1 "
                    f"mousemove --sync {x2} {y2} mouseup 1", env_prefix=env_prefix)
    if name == "desktop.focus":
        return _xdo(sandbox, user_id,
                    f"windowactivate --sync {_q(a['id'])}", env_prefix=env_prefix)
    if name == "desktop.open":
        app_cmd = session.wrap_app_command(a["app"]) if session is not None else a["app"]
        sandbox.exec_detached(user_id, env_prefix + app_cmd)
        return {"rc": 0, "out": "", "err": ""}
    return None


def _resolve_session(user_id, sandbox, cfg):
    """Acquire an isolated session & lease if a desktop broker is configured."""
    if not isinstance(cfg, dict):
        return None, None, None, _D, "primary"
    broker = cfg.get("_desktop_broker")
    if broker is None:
        return None, None, None, _D, "primary"
    project_id = cfg.get("_desktop_project_id")
    if project_id is None:
        project_id = cfg.get("_project")
    session_id = cfg.get("_desktop_session_id") or broker.session_id_for_project(project_id)
    role = cfg.get("_desktop_role") or ("worker" if project_id else "manager")
    holder_id = cfg.get("_desktop_holder") or (
        f"project:{project_id}:{role}" if project_id else f"main:{user_id}:{role}"
    )
    parent_holder = cfg.get("_desktop_parent_holder")
    wait_s = float(cfg.get("_desktop_wait_s", 2.0))
    sess = broker.acquire(
        user_id, sandbox,
        session_id=session_id, project_id=project_id,
        holder_id=holder_id, role=role,
        parent_holder_id=parent_holder, wait_s=wait_s,
    )
    return broker, sess, holder_id, sess.env_prefix(), sess.session_id


def execute(name, args, sandbox, user_id, cfg=None):
    """Run one ``desktop.*`` tool; returns (ok, output-text)."""
    a = args or {}
    try:
        broker, sess, holder_id, env_prefix, session_id = _resolve_session(user_id, sandbox, cfg)
    except DesktopSessionError as exc:
        return False, str(exc)

    if name == "desktop.screenshot":
        ok, out = screenshot(sandbox, user_id, env_prefix=env_prefix, session_id=session_id)
        if ok and broker is not None and holder_id:
            broker.record_observation(user_id, session_id, holder_id)
        return ok, out
    if name == "desktop.zoom":
        ok, out = _zoom(sandbox, user_id, a, env_prefix=env_prefix, session_id=session_id)
        if ok and broker is not None and holder_id:
            broker.record_observation(user_id, session_id, holder_id)
        return ok, out
    if name == "desktop.cursor":
        return _out(_xdo(sandbox, user_id, "getmouselocation", env_prefix=env_prefix))
    if name == "desktop.windows":
        return _out(sandbox.run(user_id, env_prefix + "wmctrl -l -p -G"))

    if name in _MUTATING and broker is not None and holder_id:
        try:
            broker.check_mutation_fresh(user_id, session_id, holder_id)
        except DesktopSessionError as exc:
            return False, str(exc)

    res = _act(name, a, sandbox, user_id, env_prefix=env_prefix, session=sess, session_id=session_id)
    if res is None:
        return False, f"unknown desktop tool {name}"
    if res.get("rc") != 0:
        return _out(res)
    time.sleep(_OPEN_SETTLE_S if name == "desktop.open" else _SETTLE_S)
    ok, out = screenshot(sandbox, user_id, env_prefix=env_prefix, session_id=session_id)
    if ok and broker is not None and holder_id:
        broker.record_observation(user_id, session_id, holder_id)
    return ok, out
