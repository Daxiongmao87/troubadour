"""The HTTPS front the J13 emulator walk uses for E01, E02, E21 and E23.

    python3 tests/test_android_https_setup.py

Checks the front itself: a client without the throwaway authority refuses it,
one with it connects, and a held answer stays back on a reused connection too.
What the app does with it is checked on the emulator (android/qa/j13_check.py).
"""
import contextlib
import http.client
import http.server
import io
import socket
import ssl
import sys
import tempfile
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "android/qa"))
import https_setup  # noqa: E402

FAILED = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" ({detail})" if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


class Server(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def main() -> int:
    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    # A free port: the emulator walk may be using the fixed one on this host.
    front = https_setup.Https("unused", upstream.server_address[1], port=0)
    port, folder = front.listener.getsockname()[1], front.dir
    try:
        def connect(ctx):
            # The certificate names 10.0.2.2, the emulator's name for this host.
            c = http.client.HTTPSConnection("10.0.2.2", port, context=ctx, timeout=10)
            c._create_connection = lambda addr, *a, **k: socket.create_connection(
                ("127.0.0.1", addr[1]), *a, **k)
            return c

        try:
            connect(ssl.create_default_context()).request("GET", "/")
            check("a client without the authority refuses the front", False, "it connected")
        except ssl.SSLCertVerificationError as exc:
            check("a client without the authority refuses the front", "local issuer" in str(exc), exc)
        c = connect(ssl.create_default_context(cafile=str(front.authority)))
        c.request("GET", "/")
        check("a client with it connects, name and dates checked", c.getresponse().read() == b"ok")
        first, done = c.sock, threading.Event()

        def again():
            c.request("GET", "/")
            c.getresponse().read()
            done.set()

        with front.held():
            threading.Thread(target=again, daemon=True).start()
            check("a held answer stays back on a reused connection", not done.wait(1.5))
        check("and arrives once released", done.wait(10))
        check("the connection was the same one", c.sock is first)
    finally:
        front.close()
        upstream.shutdown()
    check("the keys are deleted afterwards", not folder.exists())
    check("the front has stopped serving", not front.thread.is_alive())
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
        check("a connection after close is refused", False, "it was accepted")
    except ConnectionRefusedError:
        check("a connection after close is refused", True)

    with tempfile.TemporaryDirectory() as tmp, socket.create_server(("127.0.0.1", 0)) as taken:
        before, tempfile.tempdir = tempfile.tempdir, tmp
        try:
            for name, port_, broken in (("a taken port", taken.getsockname()[1], False),
                                        ("a failed certificate", 0, True)):
                real = https_setup.Https._certificates
                if broken:
                    https_setup.Https._certificates = lambda self: (_ for _ in ()).throw(OSError("x"))
                try:
                    https_setup.Https("unused", 1, port=port_).close()
                    check(f"{name} is reported", False)
                except OSError:
                    check(f"{name} leaves nothing behind", not list(Path(tmp).iterdir()))
                finally:
                    https_setup.Https._certificates = real
        finally:
            tempfile.tempdir = before

    # Trust is taken back on close. adb() returns "" for a command that failed, so
    # only the script's own word counts, and a dead device does not stop the teardown.
    def closing(answer):
        asked = []

        def adb(*args, **kwargs):
            asked.append(args)
            return answer() if "[ remove = add ]" in args[-1] else ""

        front = https_setup.Https("unused", 1, port=0, adb=adb)
        front.changed, out = True, io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(https_setup.time, "sleep"):
            front.close()
        check("the keys are gone whatever the device said", not front.dir.exists())
        return asked, out.getvalue()

    def gone():
        raise TimeoutError("no device")

    asked, said = closing(lambda: "removed")
    check("close takes the trust back, as a normal user again", not said and ("unroot",) in asked, said)
    check("a removal adb lost is reported", "may still trust" in closing(lambda: "")[1])
    check("a dead device is reported, not raised", "no device" in closing(gone)[1])
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
