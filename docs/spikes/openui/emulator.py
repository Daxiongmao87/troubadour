"""Run after J13 only on the disposable CI emulator kept for this fixture."""
import os
import sys
import threading
from http.server import ThreadingHTTPServer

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
            device.launch()
            assert device.on_setup()
            assert device.connect_http(f"http://10.0.2.2:{port}")
            page = device.cdp()
            try:
                check(page, port)
            finally:
                device.shot("openui-interruption")
                page.close()
        finally:
            server.shutdown()
