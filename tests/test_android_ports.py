"""The J13 walk refuses to start on a port something else is serving.

    python3 tests/test_android_ports.py

Runs the real walk entry point with free stand-in ports, since a walk may be
using the fixed ones on this host, and a docker stub that records every call.
"""
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("A_PORT", "OTHER_PORT", "B_PORT", "PORT", "DEVTOOLS_PORT")
RUNNER = """
import sys, types
root, apk, shots, *ports = sys.argv[1:]
sys.argv = ["j13_check.py", apk, shots]
sys.path.insert(0, root + "/android/qa")
import j13_check as walk
walk.A_PORT, walk.OTHER_PORT, walk.B_PORT, walk.https_setup.PORT, walk.DEVTOOLS_PORT = map(int, ports)
class Env:
    def __init__(self, **kw):
        print("SERVERS STARTED", flush=True)
        sys.exit(7)
sys.modules["journey_kit"] = types.SimpleNamespace(Env=Env)
sys.exit(walk.main())
"""
FAILED = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" ({detail[-300:]})" if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


def listener(address="127.0.0.1"):
    s = socket.create_server((address, 0))
    return s, s.getsockname()[1]


def walk(ports, running="false"):
    with tempfile.TemporaryDirectory() as folder:
        calls = Path(folder) / "calls"
        calls.touch()
        stub = Path(folder) / "docker"
        stub.write_text(f'#!/bin/sh\necho "$1" >> "{calls}"\necho {running}\n')
        stub.chmod(0o755)
        done = subprocess.run([sys.executable, "-c", RUNNER, str(ROOT), folder, f"{folder}/shots",
                               *map(str, ports)], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"})
        return done.returncode, done.stdout + done.stderr, set(calls.read_text().split())


def main() -> int:
    held = [listener() for _ in NAMES]
    ports = [port for _, port in held]
    for s, _ in held:
        s.close()
    code, out, _ = walk(ports)
    check("clear ports let the walk start", code == 7 and "SERVERS STARTED" in out, out)
    for index, name in enumerate(NAMES):
        for address in ("127.0.0.1", "0.0.0.0"):
            s, port = listener(address)
            code, out, calls = walk([*ports[:index], port, *ports[index + 1:]])
            check(f"{name} held on {address}: refused, naming the port",
                  code == 1 and f"port {port} already in use" in out, out)
            check(f"{name} held on {address}: no server started, emulator only inspected",
                  "SERVERS STARTED" not in out and calls == {"inspect"}, f"{calls} {out}")
            with socket.create_connection(("127.0.0.1", port), timeout=5):
                client = s.accept()[0]
                client.close()
            check(f"{name} held on {address}: the listener still serves", True)
            s.close()
    s, port = listener()
    code, out, _ = walk([*ports[:4], port], running="true")
    check("a running emulator may hold the DevTools port", code == 7, out)
    s.close()
    # The server closes first, so its side of the connection stays in TIME_WAIT.
    s, port = listener()
    client = socket.create_connection(("127.0.0.1", port))
    s.accept()[0].close()
    client.close()
    s.close()
    code, out, _ = walk([port, *ports[1:]])
    check("a connection just closed does not count as held", code == 7, out)
    print(f"{'FAILED' if FAILED else 'OK'}: {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
