"""Run after J13 only on the disposable CI emulator kept for this fixture."""
import os
import sys
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import quote

from android_test import Fixture, check

if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        sys.exit("Use android_test.py for a local test on a disposable WebView")
    import j13_check as device

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        port = server.server_port
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            device.adb("shell", "pm", "clear", device.PKG)
            device.adb("shell", "pm", "grant", device.PKG, "android.permission.POST_NOTIFICATIONS")
            # Use the J13-E22 handoff. A fresh setup has no address to erase.
            origin = f"http://10.0.2.2:{port}"
            link = "troubadour://connect?server=" + quote(origin, safe="")
            device.adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", link)
            assert device.wait(lambda: device.text_of("address") == origin)
            device.tap("connect")
            assert device.wait(lambda: device.node("http_use") is not None)
            device.tap("http_use")
            page = device.cdp()
            try:
                assert page.wait_for("location.origin === '" + origin + "'")
                check(page, port)
            finally:
                device.shot("openui-interruption")
                page.close()
        finally:
            server.shutdown()
