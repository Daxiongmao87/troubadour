"""Refuse to start the J13 walk while something else holds one of its ports.

The walk's server start only waits until its port answers. With a server from
an earlier run still there, that one answers, and the edges that stop and start
the server are judged against a process the walk does not control.
"""
from __future__ import annotations

import socket
import subprocess


def taken(ports) -> list[int]:
    """The ports with a listener on any IPv4 address. Nothing is sent to it."""
    held = []
    for port in ports:
        with socket.socket() as probe:
            # Without this a connection the last walk just closed counts as held.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("0.0.0.0", port))
            except OSError:
                held.append(port)
    return held


def require(ports) -> None:
    if held := taken(ports):
        raise SystemExit(f"J13 not started: port {', '.join(map(str, held))} already in use. "
                         f"Stop what is listening there (ss -ltnp) and run it again.")


def running(container: str) -> bool:
    """Is the emulator container up? Its own adb then holds the DevTools port."""
    return subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", container],
                          capture_output=True, text=True).stdout.strip() == "true"
