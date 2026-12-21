"""The J13 walk keeps its page when adb drops its port forward, not when the app dies.

    python3 tests/test_android_cdp.py

A stand-in DevTools endpoint plays the WebView and a switchable relay plays
`adb forward`; the real check runs on the emulator (android/qa/j13_check.py).
"""
import contextlib
import json
import socket
import sys
import threading
from http import HTTPStatus
from pathlib import Path

from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "android/qa"))
from cdp import Page  # noqa: E402

FAILED = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" ({detail})" if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


class Forward:
    """What `adb forward` gives the walk: a local port that a device drop removes."""

    def __init__(self):
        with socket.create_server(("127.0.0.1", 0)) as s:
            self.port = s.getsockname()[1]
        self.server, self.alive = None, True

    def __call__(self):
        if self.server or not self.alive:
            return
        self.server = serve(self.page, "127.0.0.1", self.port, process_request=self.listing)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def listing(self, ws, request):
        if request.path == "/json/list":
            return ws.respond(HTTPStatus.OK, json.dumps(
                [{"type": "page", "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/p"}]))
        return None

    def page(self, ws):
        self.ws = ws
        with contextlib.suppress(ConnectionClosed):
            for raw in ws:
                ws.send(json.dumps({"id": json.loads(raw)["id"], "result": {"result": {"value": 42}}}))

    def drop(self):
        self.ws.socket.shutdown(socket.SHUT_RDWR)
        self.server.shutdown()
        self.server = None


def main() -> int:
    forward = Forward()
    page = Page(forward.port, timeout=6, forward=forward)
    check("the page answers through the first forward", page.evaluate("1") == 42)
    forward.drop()
    try:
        again = page.evaluate("1")
    except Exception as exc:  # noqa: BLE001 - the failure under test
        again = repr(exc)
    check("a dropped forward is set up again and the page answers", again == 42, str(again))
    forward.drop()
    forward.alive = False
    try:
        page.evaluate("1")
        lost = "answered"
    except RuntimeError as exc:
        lost = str(exc)
    check("an app that is gone is still reported", lost == "the app's WebView lists no page", lost)
    print(f"{'FAILED' if FAILED else 'OK'}: {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
