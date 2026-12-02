"""Wait for a server a suite just spawned, instead of sleeping and hoping.

A fixed ``time.sleep(2.5)`` after ``subprocess.Popen`` is a race: on a
loaded host (this one runs at load 40+) a uvicorn app needs longer, the
first request is refused, and the suite reports a product failure that is
a boot-time failure. ``wait_up`` polls for the listening socket and says
plainly when the server never came up.
"""
from __future__ import annotations

import socket
import sys
import time
from urllib.parse import urlparse


def wait_up(target, timeout: float = 90.0) -> None:
    """Block until ``target`` (a URL, or a bare port) accepts connections.

    uvicorn opens its socket only after the app's startup has finished, so
    an accepted connection means the app is ready for the first request.
    Exits the suite (non-zero, with a reason) if it never comes up.
    """
    if isinstance(target, int) or str(target).isdigit():
        host, port = "127.0.0.1", int(target)
    else:
        parsed = urlparse(target if "://" in str(target) else f"http://{target}")
        host, port = parsed.hostname or "127.0.0.1", parsed.port or 80
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            socket.create_connection((host, port), timeout=1).close()
            return
        except OSError:
            time.sleep(0.2)
    sys.exit(f"server on {host}:{port} did not come up within {timeout:.0f}s")
