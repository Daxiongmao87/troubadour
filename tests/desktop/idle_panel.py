"""Private child of test_node_panel.py. No connection or device enrollment."""
import os
from pathlib import Path
import signal
import sys
import threading
import tkinter as tk
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "nodes"))
from troubadour_node.client import NodeDaemon
from troubadour_node.panel import run_panel


def main():
    daemon = NodeDaemon("https://node.example.test", name="Idle", keystore=Mock())
    interrupted = threading.Event()

    def stop(*_):
        daemon.trigger_local_interrupt()
        daemon.stop()
        interrupted.set()

    def idle():
        # Synchronize with the mapped window, then signal from outside
        # the Tk thread without posting another window event.
        interval = tk._tkinter.getbusywaitinterval() / 1000
        while not tk._default_root.winfo_viewable():
            daemon.stop_event.wait(interval)
        daemon.stop_event.wait(interval)
        print("Sending SIGTERM to the idle panel", flush=True)
        os.kill(os.getpid(), signal.SIGTERM)
        daemon.stop_event.wait()

    daemon.run_forever = idle
    signal.signal(signal.SIGTERM, stop)
    run_panel(daemon)
    assert interrupted.is_set() and daemon.stop_event.is_set()


if __name__ == "__main__":
    main()
