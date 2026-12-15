"""Attended node session. Tk runs on the foreground thread."""
from __future__ import annotations

import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from urllib.parse import urlsplit

from .handlers import HandlerError


class _UnavailableAttended:
    """Degraded desktop backend when optional Wayland dependencies are absent."""

    def __init__(self, reason: str):
        self.reason = reason

    def capabilities(self):
        return dict(desktop=False, desktop_control=False, desktop_note=self.reason)

    def run(self, *args, **kwargs):
        raise HandlerError(self.reason)

    def close(self):
        pass


class SessionPanel:
    def __init__(self, root, daemon):
        self.root = root
        self.daemon = daemon
        self.paused = False
        self.stopped = False
        self._tk_thread = threading.current_thread()
        self._notices: queue.Queue = queue.Queue()
        self._confirms: queue.Queue = queue.Queue()
        self._bounds_lock = threading.Lock()
        self._bounds = None
        self._point_guard = False
        root.title("Troubadour • Local session")
        root.attributes("-topmost", True)
        root.resizable(False, False)
        box = ttk.Frame(root, padding=18)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=daemon.name, font="TkHeadingFont").pack(anchor="w")
        ttk.Label(box, text=urlsplit(daemon.server_url).hostname).pack(anchor="w")
        self.status = tk.StringVar(value="Waiting for a screen request")
        # Keep this window stationary across the observation and its action.
        status_box = ttk.Frame(box)
        status_box.pack(anchor="w", pady=12)
        for message in ("Waiting for a screen request", "Last request: share a screenshot",
                        "Last request: screen input", "Paused on this device"):
            size = ttk.Label(status_box, text=message)
            status_box.columnconfigure(0, minsize=max(size.winfo_reqwidth(),
                                       status_box.columnconfigure(0)["minsize"]))
            size.destroy()
        ttk.Label(status_box, textvariable=self.status).grid(row=0, column=0, sticky="w")
        actions = ttk.Frame(box)
        actions.pack(fill="x")
        self.toggle = ttk.Button(actions, text="Pause", command=self.pause)
        self.toggle.pack(side="left")
        self.end = ttk.Button(actions, text="Stop node", command=self.stop)
        self.end.pack(side="right")
        root.protocol("WM_DELETE_WINDOW", self.stop)
        root.bind("<Configure>", self._remember_bounds, add="+")
        self._remember_bounds()
        self._poll_id = root.after(10, self._poll_notices)
        daemon.screen_notice = self.notice
        if sys.platform == "darwin":
            from . import macos
            from .attended import Attended
            daemon.attended = Attended(self.confirm, macos)
        elif sys.platform == "win32":
            from . import windows
            from .attended import Attended
            daemon.attended = Attended(self.confirm, windows)
        elif sys.platform.startswith("linux") and os.getenv("WAYLAND_DISPLAY"):
            try:
                from .wayland import AttendedWayland
                daemon.attended = AttendedWayland(self.confirm)
            except Exception as exc:
                daemon.attended = _UnavailableAttended(
                    f"Wayland desktop backend unavailable: {exc}")
            # Portal clicks are stream-local coordinates, not root coordinates.
            self._point_guard = False
        elif sys.platform.startswith("linux"):
            from .x11 import AttendedX11
            daemon.attended = AttendedX11(self.confirm, self.point_blocked)
            self._point_guard = True

    def _remember_bounds(self, _event=None):
        try:
            bounds = (self.root.winfo_rootx(), self.root.winfo_rooty(),
                      self.root.winfo_width(), self.root.winfo_height())
        except tk.TclError:
            bounds = None
        with self._bounds_lock:
            self._bounds = bounds

    def point_blocked(self, x, y):
        """Whether (x, y) in root coordinates lands on this always-topmost panel."""
        with self._bounds_lock:
            bounds = self._bounds
        return bool(bounds and bounds[0] <= x < bounds[0] + bounds[2]
                    and bounds[1] <= y < bounds[1] + bounds[3])

    def confirm(self, display, params):
        if threading.current_thread() is self._tk_thread:
            return self._confirm(display, params)
        if self.stopped:
            return False
        done = threading.Event()
        result: list[bool] = []
        self._confirms.put((display, params, done, result))
        done.wait()
        return bool(result and result[0])

    def _confirm(self, display, params):
        if self.stopped or self.paused or not self.root.winfo_viewable():
            return False
        if (params is not None and params["action"] == "click"
                and self._point_guard
                and self.point_blocked(params["x"], params["y"])):
            return False
        request = "Share a screenshot"
        if params is not None:
            if params["action"] == "click":
                request = f"Click at ({params['x']}, {params['y']})"
            else:
                text = params["text"]
                shown = text if len(text) <= 80 else text[:77] + "..."
                request = f"Type {len(text)} characters {shown!r} into the focused window"
            request += " and share the resulting screenshot"
        return bool(messagebox.askyesno(
            "Troubadour • One request",
            f"{urlsplit(self.daemon.server_url).hostname}\n{request} on {display} "
            "with the configured model provider?", default="no", parent=self.root))

    def _show_notice(self, method):
        # Runs on the Tk thread only. A closed or minimized panel never
        # grants a screen request.
        if self.stopped or self.paused or not self.root.winfo_viewable():
            return False
        self.status.set("Last request: share a screenshot" if method == "desktop.screenshot" else "Last request: screen input")
        return not self.paused and not self.stopped

    def _poll_notices(self):
        if self.stopped:
            return
        while True:
            try:
                display, params, done, result = self._confirms.get_nowait()
            except queue.Empty:
                break
            result.append(self._confirm(display, params))
            done.set()
        while True:
            try:
                method, done, result = self._notices.get_nowait()
            except queue.Empty:
                break
            result.append(self._show_notice(method))
            done.set()
        self._poll_id = self.root.after(10, self._poll_notices)

    def notice(self, method):
        # RPC worker threads must not touch Tk. Ask the foreground loop and
        # wait for its verdict so a request never races window state.
        if threading.current_thread() is self._tk_thread:
            return self._show_notice(method)
        if self.stopped:
            return False
        done = threading.Event()
        result: list[bool] = []
        self._notices.put((method, done, result))
        done.wait()
        return bool(result and result[0])

    def pause(self):
        self.paused = not self.paused
        if self.paused:
            self.status.set("Paused on this device")
            self.toggle.configure(text="Resume")
            self.daemon.trigger_local_interrupt()
        else:
            self.daemon.resume_local()
            self.status.set("Waiting for a screen request")
            self.toggle.configure(text="Pause")

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        try:
            self.root.after_cancel(self._poll_id)
        except tk.TclError:
            pass
        while True:
            try:
                _, _, done, result = self._confirms.get_nowait()
            except queue.Empty:
                break
            result.append(False)
            done.set()
        while True:
            try:
                _, done, result = self._notices.get_nowait()
            except queue.Empty:
                break
            result.append(False)
            done.set()
        self.daemon.stop()
        self.root.destroy()


def _panel_poll_ms() -> int:
    """Return a positive Tk polling cadence so an idle panel wakes for SIGTERM without spinning."""
    try:
        ms = int(tk._tkinter.getbusywaitinterval())
    except (AttributeError, TypeError, ValueError):
        ms = 20
    return ms if ms > 0 else 20


def run_panel(daemon):
    root = tk.Tk()
    panel = SessionPanel(root, daemon)

    worker = threading.Thread(target=daemon.run_forever, daemon=True)
    poll_ms = _panel_poll_ms()

    worker = threading.Thread(target=daemon.run_forever, daemon=True)

    def observe_worker():
        # An idle native Tk loop can otherwise postpone Python's SIGTERM
        # handler indefinitely. Use a positive Tk polling cadence and
        # keep window teardown on its owning thread.
        if daemon.stop_event.is_set() or not worker.is_alive():
            panel.stop()
        else:
            root.after(poll_ms, observe_worker)

    def start():
        worker.start()
        observe_worker()

    root.after_idle(start)
    try:
        root.mainloop()
    finally:
        daemon.stop()
