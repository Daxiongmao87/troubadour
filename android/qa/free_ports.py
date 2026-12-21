"""Refuse to start the J13 walk while something else holds one of its ports.

The walk's server start only waits until its port answers. With a server from
an earlier run still there, that one answers, and the edges that stop and start
the server are judged against a process the walk does not control.
"""
from __future__ import annotations

from pathlib import Path
import socket
import subprocess


def taken(ports) -> list[int]:
    """The ports with a listener on any IPv4 address. Nothing is sent to it."""
    # J13 runs on Linux with KVM. Check non-loopback listeners too, without
    # reserving a port on every interface. TCP state 0A is LISTEN.
    table = Path("/proc/net/tcp")
    listening = set()
    if table.exists():
        for row in table.read_text().splitlines()[1:]:
            fields = row.split()
            if fields[3] == "0A":
                listening.add(int(fields[1].split(":")[1], 16))
    held = []
    for port in ports:
        if port in listening:
            held.append(port)
            continue
        with socket.socket() as probe:
            # Without this a connection the last walk just closed counts as held.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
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
