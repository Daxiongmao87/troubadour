"""Private child of test_node_panel.py. No connection or device enrollment."""
import os
from pathlib import Path
import signal
import sys
import threading
import time
import tkinter as tk
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "nodes"))
from troubadour_node.__main__ import install_signal_handlers
from troubadour_node.client import NodeDaemon
from troubadour_node.panel import _panel_poll_ms, run_panel


def main():
    daemon = NodeDaemon("https://node.example.test", name="Idle", keystore=Mock())
    interrupted = threading.Event()
    poll_ms = _panel_poll_ms()
    assert poll_ms > 0, poll_ms

    def idle():
        # Synchronize with the mapped window, sample idle CPU over 200 ms,
        # then signal from outside the Tk thread without posting another window event.
        interval = poll_ms / 1000
        while not tk._default_root.winfo_viewable():
            daemon.stop_event.wait(interval)
        cpu0 = time.process_time()
        daemon.stop_event.wait(0.2)
        idle_cpu_ms = (time.process_time() - cpu0) * 1000
        print(f"MEASURE idle_panel poll_ms={poll_ms} idle_cpu_ms={idle_cpu_ms:.2f}", flush=True)
        print("Sending SIGTERM to the idle panel", flush=True)
        os.kill(os.getpid(), signal.SIGTERM)
        daemon.stop_event.wait()

    daemon.run_forever = idle
    install_signal_handlers(daemon, on_signal=interrupted.set)
    run_panel(daemon)
    assert interrupted.is_set() and daemon.stop_event.is_set()


if __name__ == "__main__":
    main()
