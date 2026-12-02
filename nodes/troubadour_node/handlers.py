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
import socket
import subprocess
import threading
import time
from pathlib import Path

MAX_TRANSFER_BYTES = 10 * 1024 * 1024
MAX_OUTPUT_CHARS = 65536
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
        "desktop_note": desktop_reason,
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


def _run_subprocess(cmd, timeout: float, cancel_event: threading.Event | None,
                    shell: bool = False, cwd: str | None = None,
                    stream_cb=None) -> dict:
    proc = subprocess.Popen(
        cmd,
        shell=shell,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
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
    deadline = time.monotonic() + max(1.0, min(float(timeout), 300.0))
    cancelled = False
    timed_out = False
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            proc.terminate()
            break
        if time.monotonic() >= deadline:
            timed_out = True
            proc.terminate()
            break
        time.sleep(0.05)
    if cancelled or timed_out:
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
    t.join(timeout=2.0)
    if cancelled:
        raise HandlerError("command cancelled")
    if timed_out:
        raise HandlerError("command timed out")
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
        return _run_subprocess(toks, float(p.get("timeout") or 30), cancel_event,
                               shell=False, cwd=cwd, stream_cb=stream_cb)

    if method == "shell":
        if not perms.get("shell"):
            raise HandlerError("shell disabled on node")
        cmd_s = str(p.get("cmd") or "").strip()
        if not cmd_s:
            raise HandlerError("cmd is required")
        cwd = None
        if p.get("cwd"):
            cwd = str(Path(str(p["cwd"])).expanduser().resolve())
        return _run_subprocess(cmd_s, float(p.get("timeout") or 60), cancel_event,
                               shell=True, cwd=cwd, stream_cb=stream_cb)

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
            return _capture_screenshot()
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
