"""Exercise a new installation with a private database and a loopback API."""
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from playwright.sync_api import expect, sync_playwright

from _boot import wait_up
from journey_kit import free_port

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "shots" / "owner-setup"
SHOTS.mkdir(parents=True, exist_ok=True)


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, body, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        self.send({"data": [{"id": "demo", "context_length": 8192}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["model"] == "denied":
            return self.send({"error": "private provider detail"}, 401)
        if body["model"] != "demo":
            return self.send({"choices": [{"message": {"content": "no call"}}]})
        if not any(tool["function"]["name"] == "setup_check" for tool in body.get("tools", [])):
            # The first chat can start a separate greeting after setup.
            return self.send({"choices": [{"message": {"content": "Welcome!"}}]})
        assert set(body) == {"model", "messages", "stream", "tools"}
        assert body["tools"][0]["function"]["name"] == "setup_check"
        call = {"id": "probe", "type": "function", "function": {"name": "setup_check", "arguments": "{}"}}
        self.send({"choices": [{"message": {"tool_calls": [call]}}]})


def verify(ok, label):
    print("PASS" if ok else "FAIL", label, flush=True)
    assert ok


def journey(browser, address, tmp, width, theme):
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, TROUBADOUR_PORT=str(port), TROUBADOUR_BIND="127.0.0.1",
               TROUBADOUR_DB_PATH=str(tmp / "d.db"), TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic", TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS="127.0.0.1",
               TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS="none", TROUBADOUR_ENV_FILE="",
               TROUBADOUR_CRON_ENABLED="false", TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_HEARTBEAT_ENABLED="false")
    code = subprocess.check_output([sys.executable, "-m", "server.setup_owner", "--valid-seconds", "600"],
                                   env=env, cwd=ROOT, text=True).splitlines()[-1]
    proc = subprocess.Popen([sys.executable, "-m", "server.main"], env=env, cwd=ROOT,
                            stdout=subprocess.DEVNULL)
    page = browser.new_page(reduced_motion="reduce", viewport={"width": width, "height": 812})
    page.on("pageerror", lambda error: print("page error", error))
    page.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
    key = f"{width}-{theme}"

    def shot(step):
        verify(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), key + " " + step)
        verify(page.evaluate("Array.from(document.querySelectorAll('input')).every(i => i.labels.length)"),
               "every field has a label")
        page.screenshot(path=str(SHOTS / f"{key}-{step}.png"))
        if width == 375:
            page.set_viewport_size({"width": 320, "height": 568})
            verify(page.evaluate("document.documentElement.scrollWidth <= innerWidth && "
                                 "document.querySelector('.owner-setup').scrollWidth <= innerWidth"),
                   "reflows at 320 px")
            page.screenshot(path=str(SHOTS / f"{key}-{step}-small.png"))
            page.set_viewport_size({"width": width, "height": 812})

    try:
        wait_up(port)
        verify(requests.post(base + "/api/register", json={}).status_code == 403, "signup closed")
        page.goto(base)
        page.wait_for_selector("#setup-code")
        shot("claim")
        page.keyboard.press("Tab")
        verify(page.evaluate("document.activeElement.id") == "setup-email", "keyboard order")
        page.fill("#setup-code", "wrong")
        page.fill("#setup-email", "owner@example.invalid")
        page.fill("#setup-password", secrets.token_urlsafe())
        page.click("form .btn--primary")
        page.get_by_text("check your setup code", exact=False).wait_for()
        page.screenshot(path=str(SHOTS / f"{key}-rejected.png"))
        page.fill("#setup-code", code)
        page.click("form .btn--primary")
        page.wait_for_selector("#setup-base_url")
        verify(code not in page.url, "code not in URL")
        page.reload()
        page.wait_for_selector("#setup-base_url")
        shot("model")
        page.fill("#setup-base_url", "http://192.168.1.12/v1")
        page.fill("#setup-model", "demo")
        page.click("form .btn--primary")
        page.get_by_text("private or local", exact=False).wait_for()
        page.fill("#setup-base_url", address)
        page.fill("#setup-model", "demo")
        page.context.set_offline(True)
        page.click("form .btn--primary")
        page.get_by_text("check your connection", exact=False).wait_for()
        page.screenshot(path=str(SHOTS / f"{key}-offline.png"))
        page.context.set_offline(False)
        page.fill("#setup-model", "denied")
        page.click("form .btn--primary")
        page.get_by_text("refused access", exact=False).wait_for()
        verify("private provider detail" not in page.content(), "provider errors kept private")
        page.fill("#setup-model", "plain")
        page.click("form .btn--primary")
        page.get_by_text("no valid tool call", exact=False).wait_for()
        page.get_by_text("Find available models").click()
        expect(page.locator("#setup-model")).to_have_value("demo")
        page.click("form .btn--primary")
        page.wait_for_selector("#setup-agent_name")
        shot("profile")
        page.reload()
        page.wait_for_selector("#setup-agent_name")
        if width == 375:
            page.get_by_text("Skip personalization").click()
        else:
            page.fill("#setup-agent_name", "Juniper")
            page.fill("#setup-identity", "I help with notes.")
            page.fill("#setup-preferences", "Short answers.")
            page.click("form .btn--primary")
        page.wait_for_selector(".sidebar", state="attached")
        me = page.request.get(base + "/api/me").json()
        verify(me["is_owner"] and not me["setup_step"], "completed setup")
        if width != 375:
            verify(me["agent_name"] == "Juniper", "agent name saved")
            for file, value in (("USER", "Short answers."), ("IDENTITY", "I help with notes.")):
                saved = page.request.get(base + "/api/memory/" + file).json()["text"]
                verify(saved.count(value) == 1, file + " saved once")
        verify(page.request.post(base + "/api/setup/model", data={}).status == 403, "setup closed")
    finally:
        page.close()
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as http, sync_playwright() as pw:
        threading.Thread(target=http.serve_forever, daemon=True).start()
        browser = pw.chromium.launch()
        for width in (375, 1280):
            for theme in ("light", "dark"):
                with tempfile.TemporaryDirectory() as tmp:
                    journey(browser, f"http://127.0.0.1:{http.server_port}/v1", Path(tmp), width, theme)
        coverage = ROOT / "shots" / "journeys" / "coverage.jsonl"
        coverage.parent.mkdir(parents=True, exist_ok=True)
        with coverage.open("a") as out:
            out.write(json.dumps({"edge": "J01-E16", "verdict": "pass", "viewports": ["d", "m"],
                                  "detail": "owner claim, provider validation, resume and optional profile"}) + "\n")
        browser.close()
        http.shutdown()
