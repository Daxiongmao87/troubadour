"""Node-side capability detection and strictly authorized RPC handlers (#80).

Enforces every permission boundary ON THE NODE ITSELF as defense-in-depth
alongside server-side enforcement:
* Least privilege by default — unauthorized ops fail closed immediately.
* Filesystem & file-transfer ops verify resolved canonical paths against
  ``allowed_paths`` (preventing ``..`` and symlink escape).
* Bounded transfers (`<= 10 MiB`) and bounded command output (`<= 64 KiB`).
* Live command cancellation via ``cancel_event`` (terminates process cleanly).
* Explicit capability reporting: unsupported capabilities (e.g. headless
  desktop without a user GUI session) are reported transparently and never
  attempt to bypass OS permissions.
"""
from __future__ import annotations

import base64
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

MAX_TRANSFER_BYTES = 10 * 1024 * 1024
MAX_OUTPUT_CHARS = 65536
#: What a command that declares no timeout gets, per method.
DEFAULT_COMMAND_TIMEOUT_S = {"shell": 60.0, "shell.readonly": 30.0}
#: The ceiling on a declared timeout. The node advertises it to the server as the
#: capability ``timeout_max_s``, so a call that asks for more is refused the
#: moment it is made instead of running for this long and then reporting a timeout
#: indistinguishable from a hung command (#296).
MAX_COMMAND_TIMEOUT_S = 300.0
#: How long a command being stopped is given to exit after it is terminated, and
#: again after it is killed, before the node reports it as still running.
TERMINATE_GRACE_S = 2.0
KILL_GRACE_S = 2.0
_READONLY_CMDS = {"ls", "dir", "cat", "head", "tail", "wc", "pwd", "whoami",
                  "uname", "date", "df", "du", "ps", "uptime", "hostname", "git"}
_READONLY_META = re.compile(r"[;|&`$()<>\n\r]")


class HandlerError(RuntimeError):
    """Returned as a structured RPC failure to the server."""


def detect_os_arch() -> tuple[str, str]:
    sysname = platform.system().lower()
    os_norm = "macos" if sysname == "darwin" else ("windows" if sysname == "windows" else "linux")
    mach = platform.machine().lower()
    if mach in ("x86_64", "amd64"):
        arch = "x86_64"
    elif mach in ("arm64", "aarch64"):
        arch = "arm64"
    else:
        arch = mach or "unknown"
    return os_norm, arch


def detect_capabilities() -> dict:
    """Probe actual host capabilities without bypassing OS permission gates."""
    os_name, _ = detect_os_arch()
    has_desktop = False
    desktop_reason = "no active graphical user session detected"
    if os_name == "linux":
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            has_desktop = bool(
                shutil.which("scrot") or shutil.which("grim")
                or shutil.which("import") or shutil.which("gnome-screenshot")
            )
            desktop_reason = "ok" if has_desktop else "no screenshot helper installed in user session"
    elif os_name == "macos":
        has_desktop = bool(shutil.which("screencapture"))
        desktop_reason = "requires macOS Screen Recording / Accessibility consent"
    elif os_name == "windows":
        has_desktop = bool(shutil.which("powershell"))
        desktop_reason = "requires interactive Windows user session"

    return {
        "sysinfo": True,
        "fs_read": True,
        "fs_write": True,
        "file_transfer": True,
        "shell_readonly": True,
        "shell": True,
        "app_launch": bool(
            (os_name == "linux" and shutil.which("xdg-open"))
            or (os_name == "macos" and shutil.which("open"))
            or os_name == "windows"
        ),
        "desktop": has_desktop,
        "desktop_control": False,
        "desktop_note": desktop_reason,
        # The node's own timing policy, advertised so the server can honour a
        # declared timeout up to here and refuse one beyond it at the moment of
        # the call (#296).
        "timeout_max_s": MAX_COMMAND_TIMEOUT_S,
        "timeout_default_s": dict(DEFAULT_COMMAND_TIMEOUT_S),
    }


def _resolve_allowed(target: str, allowed_paths: list[str]) -> Path:
    if not allowed_paths:
        raise HandlerError("node policy has no allowed_paths configured")
    raw = str(target or "").strip()
    if not raw or "\x00" in raw:
        raise HandlerError("invalid path")
    cand = Path(raw).expanduser().resolve()
    for root in allowed_paths:
        try:
            r = Path(root).expanduser().resolve()
        except OSError:
            continue
        if cand == r or r in cand.parents:
            return cand
    raise HandlerError(f"path {raw!r} is outside node allowed_paths")


def _group_kwargs() -> dict:
    """Start the command as the leader of its own process group.

    So stopping it can reach everything it started. ``proc.terminate()`` alone
    only ever reached the direct child: a command that backgrounded a job, or a
    shell that forked its last command instead of exec'ing it, kept running on
    the host after the node had reported the command timed out (#296).
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _group_id(pid: int) -> int | None:
    """The command's process-group id, where the OS has one."""
    if os.name != "posix":
        return None
    try:
        return os.getpgid(pid)
    except OSError:
        return None


def _stop_group(group: int | None, proc, force: bool) -> str | None:
    """Stop the command and everything it started. None, or how it fell short."""
    how = "killed" if force else "terminated"
    if os.name == "nt":
        return _taskkill_tree(proc, force)
    if group is not None:
        try:
            os.killpg(group, signal.SIGKILL if force else signal.SIGTERM)
            return None
        except ProcessLookupError:
            return None           # the whole group is already gone
        except OSError as exc:
            note = f"its process group could not be signalled ({exc})"
    else:
        note = "its process group was already gone"
    try:
        (proc.kill() if force else proc.terminate())
    except OSError as exc:
        return f"{note}, and the command itself could not be stopped ({exc})"
    return f"{note}; only the direct child was {how}"


def _taskkill_tree(proc, force: bool) -> str | None:
    """Windows: stop the process tree with the OS tool, since there is no group."""
    cmd = ["taskkill", "/T", "/PID", str(proc.pid)] + (["/F"] if force else [])
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=5.0)
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            (proc.kill() if force else proc.terminate())
        except OSError:
            pass
        return f"the process tree could not be stopped ({exc}); only the child was sent a signal"
    if done.returncode == 0:
        return None
    if "not found" in (done.stdout or "").lower():
        return None               # taskkill says the tree is already gone
    try:
        (proc.kill() if force else proc.terminate())
    except OSError:
        pass
    return ((done.stdout or done.stderr or "taskkill failed").strip()[:160]
            or "the process tree could not be stopped")


def _wait_for_exit(proc, budget: float) -> int | None:
    """The exit code if the command exited within ``budget``, else None."""
    deadline = time.monotonic() + budget
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    return proc.poll()


def _group_survivors(group: int | None) -> list[dict] | None:
    """Every process still in the command's group, or None where this OS cannot say.

    Without this the node could only report the direct child and would have to
    guess about the rest; the report says what was counted, never what was hoped.
    """
    if group is None or not Path("/proc").is_dir():
        return None
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()
            state, pgrp = fields[0], int(fields[2])
        except (OSError, ValueError, IndexError):
            continue
        if pgrp != group or state == "Z":     # a zombie has exited; it is not running
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            cmd = ""
        found.append({"pid": int(entry.name), "cmd": cmd.strip()[:120]})
    return found


def _stop_report(proc, group: int | None, headline: str, asked: float) -> str:
    """Stop an abandoned command and describe what was actually observed.

    The node is the only party that can see the remote process, so it is the one
    that decides the wording: the exit is waited for, the group is enumerated
    afterwards, and whatever survived is named by pid. "timed out" on its own
    cannot tell a caller whether retrying is safe or whether it must look first.
    """
    notes = [n for n in [_stop_group(group, proc, force=False)] if n]
    rc = _wait_for_exit(proc, TERMINATE_GRACE_S)
    if rc is None:
        notes.extend(n for n in [_stop_group(group, proc, force=True)] if n)
        rc = _wait_for_exit(proc, KILL_GRACE_S)
    survivors = _group_survivors(group)

    parts = [headline]
    if asked > MAX_COMMAND_TIMEOUT_S:
        parts.append(f"asked for {asked:g}s but this node allows at most "
                     f"{MAX_COMMAND_TIMEOUT_S:g}s")
    if rc is None:
        parts.append(f"pid {proc.pid} is STILL RUNNING: it did not exit after being "
                     "terminated and killed - inspect it before retrying")
    else:
        parts.append(f"pid {proc.pid} terminated (exit rc {rc})")
        if survivors:
            alive = ", ".join(f"pid {s['pid']} {s['cmd']}".strip() for s in survivors[:8])
            parts.append(f"{len(survivors)} process it started is STILL RUNNING: "
                         f"{alive} - inspect them before retrying")
        elif survivors == []:
            parts.append("no process from its process group is left")
        else:
            parts.append("the processes it started could not be counted on this OS")
    parts.extend(notes)
    return "; ".join(parts)


def _run_subprocess(cmd, timeout: float, cancel_event: threading.Event | None,
                    shell: bool = False, cwd: str | None = None,
                    stream_cb=None) -> dict:
    """Run one command for the duration it declared, and stop it honestly.

    ``timeout`` is what the caller asked for and is honoured up to
    ``MAX_COMMAND_TIMEOUT_S``; a command cancelled or timed out mid-flight is
    stopped together with everything it started, and the error says what became
    of it (#296).
    """
    asked = float(timeout)
    budget = max(1.0, min(asked, MAX_COMMAND_TIMEOUT_S))
    proc = subprocess.Popen(
        cmd,
        shell=shell,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        **_group_kwargs(),
    )
    group = _group_id(proc.pid)
    chunks: list[str] = []
    total = 0

    def _reader():
        nonlocal total
        assert proc.stdout is not None
        for line in proc.stdout:
            if total < MAX_OUTPUT_CHARS:
                take = line[: MAX_OUTPUT_CHARS - total]
                chunks.append(take)
                total += len(take)
                if stream_cb:
                    try:
                        stream_cb(take)
                    except Exception:
                        pass

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    started = time.monotonic()
    deadline = started + budget
    cancelled = False
    timed_out = False
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        if time.monotonic() >= deadline:
            timed_out = True
            break
        time.sleep(0.05)
    if cancelled or timed_out:
        if cancelled:
            headline = (f"command cancelled after {time.monotonic() - started:.1f}s of the "
                        f"{budget:g}s it asked for")
        else:
            headline = f"command timed out after {budget:g}s"
        report = _stop_report(proc, group, headline, asked)
        t.join(timeout=2.0)
        raise HandlerError(report)
    t.join(timeout=2.0)   # the child exited; its last lines may still be in the pipe
    return {"rc": int(proc.returncode or 0), "output": "".join(chunks)}


def execute_rpc(method: str, params: dict, permissions: dict,
                cancel_event: threading.Event | None = None,
                stream_cb=None) -> dict:
    """Execute one RPC method strictly enforcing node-side permissions."""
    perms = permissions if isinstance(permissions, dict) else {}
    p = params if isinstance(params, dict) else {}
    caps = detect_capabilities()

    if method == "sysinfo":
        if not perms.get("sysinfo", True):
            raise HandlerError("sysinfo disabled on node")
        os_name, arch = detect_os_arch()
        usage = shutil.disk_usage(str(Path.home()))
        return {
            "os": os_name,
            "arch": arch,
            "platform": platform.platform(),
            "hostname": socket.gethostname(),
            "cpu_count": os.cpu_count() or 1,
            "disk_free_bytes": usage.free,
            "disk_total_bytes": usage.total,
            "capabilities": caps,
        }

    if method == "fs.list":
        if not perms.get("fs_read"):
            raise HandlerError("fs_read disabled on node")
        target = _resolve_allowed(p.get("path") or "", perms.get("allowed_paths") or [])
        if not target.is_dir():
            raise HandlerError("path is not a directory")
        entries = []
        for child in sorted(target.iterdir())[:500]:
            try:
                st = child.stat()
                entries.append({
                    "name": child.name,
                    "is_dir": child.is_dir(),
                    "size": st.st_size,
                })
            except OSError:
                continue
        return {"path": str(target), "entries": entries}

    if method == "fs.read":
        if not perms.get("fs_read"):
            raise HandlerError("fs_read disabled on node")
        target = _resolve_allowed(p.get("path") or "", perms.get("allowed_paths") or [])
        if not target.is_file():
            raise HandlerError("file not found")
        raw = target.read_bytes()
        truncated = len(raw) > MAX_OUTPUT_CHARS
        return {
            "path": str(target),
            "content": raw[:MAX_OUTPUT_CHARS].decode("utf-8", errors="replace"),
            "size": len(raw),
            "truncated": truncated,
        }

    if method == "fs.write":
        if not perms.get("fs_write"):
            raise HandlerError("fs_write disabled on node")
        target = _resolve_allowed(p.get("path") or "", perms.get("allowed_paths") or [])
        content = str(p.get("content") or "")
        data = content.encode("utf-8")
        if len(data) > MAX_TRANSFER_BYTES:
            raise HandlerError("content exceeds transfer limit")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {"path": str(target), "bytes_written": len(data)}

    if method == "file.download":
        if not perms.get("file_transfer"):
            raise HandlerError("file_transfer disabled on node")
        target = _resolve_allowed(p.get("path") or "", perms.get("allowed_paths") or [])
        if not target.is_file():
            raise HandlerError("file not found")
        size = target.stat().st_size
        if size > MAX_TRANSFER_BYTES:
            raise HandlerError(f"file exceeds {MAX_TRANSFER_BYTES}-byte transfer limit")
        raw = target.read_bytes()
        return {
            "path": str(target),
            "name": target.name,
            "size": len(raw),
            "content_b64": base64.b64encode(raw).decode("ascii"),
        }

    if method == "file.upload":
        if not perms.get("file_transfer"):
            raise HandlerError("file_transfer disabled on node")
        target = _resolve_allowed(p.get("path") or "", perms.get("allowed_paths") or [])
        raw = base64.b64decode(str(p.get("content_b64") or ""), validate=True)
        if len(raw) > MAX_TRANSFER_BYTES:
            raise HandlerError(f"file exceeds {MAX_TRANSFER_BYTES}-byte transfer limit")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return {"path": str(target), "bytes_written": len(raw)}

    if method == "shell.readonly":
        if not perms.get("shell_readonly"):
            raise HandlerError("shell_readonly disabled on node")
        cmd_s = str(p.get("cmd") or "").strip()
        if not cmd_s or _READONLY_META.search(cmd_s):
            raise HandlerError("shell.readonly forbids shell metacharacters")
        toks = shlex.split(cmd_s)
        if not toks or toks[0] not in _READONLY_CMDS:
            raise HandlerError(f"command {toks[0] if toks else ''!r} is not allowlisted for shell.readonly")
        cwd = None
        if p.get("cwd"):
            cwd = str(_resolve_allowed(p["cwd"], perms.get("allowed_paths") or []))
        return _run_subprocess(
            toks, float(p.get("timeout") or DEFAULT_COMMAND_TIMEOUT_S["shell.readonly"]),
            cancel_event, shell=False, cwd=cwd, stream_cb=stream_cb)

    if method == "shell":
        if not perms.get("shell"):
            raise HandlerError("shell disabled on node")
        cmd_s = str(p.get("cmd") or "").strip()
        if not cmd_s:
            raise HandlerError("cmd is required")
        cwd = None
        if p.get("cwd"):
            cwd = str(Path(str(p["cwd"])).expanduser().resolve())
        return _run_subprocess(
            cmd_s, float(p.get("timeout") or DEFAULT_COMMAND_TIMEOUT_S["shell"]),
            cancel_event, shell=True, cwd=cwd, stream_cb=stream_cb)

    if method == "app.launch":
        if not perms.get("app_launch"):
            raise HandlerError("app_launch disabled on node")
        if not caps.get("app_launch"):
            raise HandlerError("app_launch is unsupported on this host")
        target = str(p.get("target") or "").strip()
        if not target:
            raise HandlerError("target is required")
        os_name, _ = detect_os_arch()
        if os_name == "macos":
            subprocess.Popen(["open", target])
        elif os_name == "windows":
            os.startfile(target)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", target])
        return {"launched": target}

    if method in ("desktop.screenshot", "desktop.input"):
        if not perms.get("desktop"):
            raise HandlerError("desktop disabled on node")
        if not caps.get("desktop"):
            raise HandlerError(f"desktop unavailable: {caps.get('desktop_note')}")
        if method == "desktop.screenshot":
            result = _capture_screenshot()
            if cancel_event is not None and cancel_event.is_set():
                raise HandlerError("screen sharing cancelled")
            return result
        if not perms.get("desktop_control"):
            raise HandlerError("desktop control disabled on node")
        raise HandlerError(
            "desktop.input requires the interactive user-session helper with OS Accessibility consent")

    raise HandlerError(f"unsupported method {method!r}")


def _capture_screenshot() -> dict:
    """Capture one bounded PNG screenshot using the OS user-session tool."""
    import tempfile

    os_name, _ = detect_os_arch()
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        out_path = Path(tf.name)
    try:
        if os_name == "macos" and shutil.which("screencapture"):
            r = subprocess.run(["screencapture", "-x", str(out_path)], capture_output=True, timeout=10)
        elif os_name == "linux" and shutil.which("scrot"):
            r = subprocess.run(["scrot", str(out_path)], capture_output=True, timeout=10)
        elif os_name == "linux" and shutil.which("grim"):
            r = subprocess.run(["grim", str(out_path)], capture_output=True, timeout=10)
        else:
            raise HandlerError("no supported screenshot command available in user session")
        if r.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            raise HandlerError("desktop screenshot failed (check OS screen-capture permission)")
        raw = out_path.read_bytes()
        if len(raw) > MAX_TRANSFER_BYTES:
            raise HandlerError("screenshot exceeds transfer limit")
        return {"mime": "image/png", "size": len(raw),
                "image_b64": base64.b64encode(raw).decode("ascii")}
    finally:
        try:
            out_path.unlink(missing_ok=True)
        except OSError:
            pass
