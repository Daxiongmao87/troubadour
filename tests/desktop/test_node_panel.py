"""Run under a disposable Xvfb display with Tk installed. No actual screen access.

CI runs this in the tests (desktop X11) job; locally run:
    xvfb-run -a python3 tests/desktop/test_node_panel.py
"""
from pathlib import Path
import sys
import threading
import time
import tkinter as tk
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "nodes"))
from troubadour_node.client import NodeDaemon
from troubadour_node.panel import SessionPanel

daemon = NodeDaemon("https://node.example.test", name="Test device", keystore=Mock())
ws = daemon._ws = Mock()
root = tk.Tk()
panel = SessionPanel(root, daemon)
root.update()
assert panel.notice("desktop.screenshot")
assert "screenshot" in panel.status.get()
root.update()
geometry = root.winfo_geometry()
assert panel.notice("desktop.input")
root.update()
assert root.winfo_geometry() == geometry
print("PASS panel bounds stable between observation and input")
root.withdraw()
root.update()
assert not panel.notice("desktop.input")
root.deiconify()
root.update()
print("PASS visible request and hidden panel rejection")


def notice_from_worker(method):
    result = []
    worker = threading.Thread(target=lambda: result.append(panel.notice(method)))
    worker.start()
    for _ in range(200):
        root.update()
        if not worker.is_alive():
            break
        time.sleep(0.005)
    worker.join(timeout=1)
    assert not worker.is_alive(), "RPC worker blocked on the Tk event loop"
    return result


assert notice_from_worker("desktop.input") == [True]
assert "screen input" in panel.status.get()
root.withdraw()
root.update()
assert notice_from_worker("desktop.screenshot") == [False]
root.deiconify()
root.update()
print("PASS worker-thread notice is marshalled to the Tk loop")
main_thread = threading.current_thread()
confirm_threads = []


def ask(title, message, **kwargs):
    confirm_threads.append(threading.current_thread())
    return True


with patch("troubadour_node.panel.messagebox.askyesno", side_effect=ask) as ask_mock:
    result = []
    worker = threading.Thread(target=lambda: result.append(
        panel.confirm("HDMI-1", {"action": "type", "text": "hello"})))
    worker.start()
    for _ in range(200):
        root.update()
        if not worker.is_alive():
            break
        time.sleep(0.005)
    worker.join(timeout=1)
    assert not worker.is_alive() and result == [True], result
    assert confirm_threads == [main_thread], confirm_threads
    assert "hello" in ask_mock.call_args.args[1]
    root.update()
    px, py = root.winfo_rootx() + 1, root.winfo_rooty() + 1
    assert panel.point_blocked(px, py)
    ask_mock.reset_mock()
    assert panel.confirm("HDMI-1", {"action": "click", "x": px, "y": py}) is False
    ask_mock.assert_not_called()
print("PASS worker-thread confirm is marshalled to Tk and panel clicks are refused")
event = daemon._cancels["active"] = threading.Event()
panel.toggle.invoke()
assert event.is_set() and daemon._paused
assert not panel.notice("desktop.screenshot")
ws.send_json.assert_called_with({"type": "user_interrupt", "reason": "interrupted by local user"})
daemon._paused = False
assert daemon._paused
daemon._paused = True
panel.toggle.invoke()
assert daemon._paused
ws.send_json.assert_called_with({"type": "user_resume"})
print("PASS local and owner pauses remain independent, active work cancelled")
daemon._paused = False
assert not daemon._paused
daemon._permissions = {"desktop": True}


def capture(*args, **kwargs):
    daemon._permissions["desktop"] = False
    return {"image_b64": "synthetic"}


daemon.attended = None  # Exercise the legacy capture path even on X11.
with patch("troubadour_node.client.execute_rpc", side_effect=capture) as rpc:
    daemon._run_rpc_worker(ws, "test", "desktop.screenshot", {}, {"desktop": True})
rpc.assert_called_once()
reply = ws.send_json.call_args.args[0]
assert reply["ok"] is False and "result" not in reply and "synthetic" not in str(reply)
print("PASS permission removal discards local result")
panel.end.invoke()
assert daemon.stop_event.is_set()
ws.close.assert_called_once()
print("PASS local stop closes transport")

# Missing optional Wayland GI/portal typelibs must degrade the panel, not kill it.
import os
with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}), \
        patch.dict(sys.modules, {"troubadour_node.wayland": None}):
    degraded_daemon = NodeDaemon("https://node.example.test", name="Degraded", keystore=Mock())
    degraded_root = tk.Tk()
    degraded_panel = SessionPanel(degraded_root, degraded_daemon)
    degraded_root.update()
    degraded_caps = degraded_daemon.capabilities()
    assert degraded_caps["desktop"] is False
    assert "Wayland desktop backend unavailable" in degraded_caps["desktop_note"]
    assert degraded_panel._point_guard is False
    degraded_root.destroy()
print("PASS missing Wayland dependencies degrade panel capability")

# The native Tk loop must also let Python handle termination while no
# mouse, keyboard or network event is arriving. Sized explicitly for Python +
# Tk startup, a 200 ms idle CPU sample, and SIGTERM drain (independent of
# WebSocket transport defaults; an unpatched idle panel hangs past 15 s).
IDLE_PANEL_TIMEOUT_S = 30.0
if sys.platform.startswith("linux"):
    import subprocess
    subprocess.run([sys.executable, str(Path(__file__).with_name("idle_panel.py"))],
                   check=True, timeout=IDLE_PANEL_TIMEOUT_S)
    print("PASS idle panel responds to SIGTERM and stops its worker")
