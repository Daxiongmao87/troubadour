"""Normal-chat delegation through the real server, HTTP endpoint and browser."""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from journey_kit import Env, VIEWPORTS, coverage_path, record
from playwright.sync_api import expect, sync_playwright

PARENT = "Parent-private history sentinel 64D9"
QUESTION = "Delegate one bounded task and report the result."
TASK = "Inspect only this synthetic record and summarize it. The complete task is longer than the title: CHILD-7CB1"
ANSWER = "Independent result CHILD-7CB1"
FAILURE = "synthetic child unavailable"


def seed(store, uid, cid):
    store.claim_greeting(uid)
    store.events_append(cid, "user_message", {"text": PARENT})
    store.events_append(cid, "assistant_message", {"text": "Earlier parent reply"})


def run(browser, size, fail):
    requests = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            i = len(requests)
            status = 200
            msg = {"role": "assistant"}
            if i == 1:
                msg.update(
                    content="Delegating now.",
                    tool_calls=[
                        {
                            "id": "delegation",
                            "type": "function",
                            "function": {
                                "name": "subagent.spawn",
                                "arguments": json.dumps({"task": TASK}),
                            },
                        }
                    ],
                )
            elif i == 2:
                if fail:
                    status = 502
                else:
                    rows = [
                        m["content"] for m in body["messages"] if m["role"] == "user"
                    ]
                    msg["content"] = ANSWER if rows == [TASK] else "Task missing"
            else:
                evidence = next(
                    (
                        m.get("content", "")
                        for m in body["messages"]
                        if m.get("tool_call_id") == "delegation"
                    ),
                    "",
                )
                wanted = FAILURE if fail else ANSWER
                msg["content"] = (
                    "Parent used result"
                    if wanted in evidence
                    else "Parent missing result"
                )
            payload = (
                {"error": {"message": FAILURE}}
                if status != 200
                else {
                    "id": "test",
                    "choices": [
                        {
                            "message": msg,
                            "finish_reason": "tool_calls"
                            if msg.get("tool_calls")
                            else "stop",
                        }
                    ],
                }
            )
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    endpoint = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=endpoint.serve_forever, daemon=True)
    thread.start()
    env = Env(seed=seed)
    env.store.settings_put(
        env.uid,
        {
            "base_url": f"http://127.0.0.1:{endpoint.server_port}/v1",
            "llm_concurrency": 1,
            "context_window": 65536,
            "subagent_concurrency": 1,
        },
    )
    ctx = browser.new_context(viewport=size, service_workers="block", bypass_csp=True)
    try:
        env.start()
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        page.goto(env.base)
        page.wait_for_function("state.ws && state.ws.readyState === WebSocket.OPEN")
        page.locator(".composer__ta").fill(QUESTION)
        page.locator(".composer__ta").press("Enter")
        expect(page.get_by_text("Parent used result", exact=True)).to_be_visible(
            timeout=15000
        )
        assert len(requests) == 3, len(requests)
        child_request = requests[1]
        assert [
            m["content"] for m in child_request["messages"] if m["role"] == "user"
        ] == [TASK]
        assert PARENT not in json.dumps(child_request["messages"])
        assert QUESTION not in json.dumps(child_request["messages"])
        assert "subagent.spawn" not in [
            t["function"]["name"] for t in child_request.get("tools", [])
        ]
        group = page.locator(".actgroup").filter(
            has=page.get_by_text("subagent.spawn", exact=False)
        )
        group.locator("summary").first.click()
        open_button = page.get_by_role("button", name="Open transcript")
        expect(open_button).to_be_visible()
        open_button.click()
        modal = page.get_by_role("dialog", name="Subagent transcript")
        expect(modal).to_be_visible()
        expect(modal.get_by_text(TASK, exact=True)).to_be_visible()
        expect(
            modal.get_by_text(FAILURE if fail else ANSWER, exact=not fail)
        ).to_be_visible()
        expect(modal.get_by_text(PARENT, exact=True)).to_have_count(0)
        shots = Path("shots")
        shots.mkdir(exist_ok=True)
        page.screenshot(
            path=shots
            / f"delegation-{size['width']}-{'failure' if fail else 'success'}.png"
        )
        modal.get_by_role("button", name="Close").click()
        expect(page.get_by_text("Parent used result", exact=True)).to_be_visible()
        events = page.request.get(f"{env.base}/api/chats/{env.chat}/events").json()
        result = [
            e["payload"]
            for e in events
            if e["type"] == "tool_result"
            and e["payload"].get("call_id") == "delegation"
        ]
        assert len(result) == 1 and result[0]["ok"] is not fail
        print(
            f"PASS {size['width']} {'failure' if fail else 'success'}: one slot, linked full task/result, parent resumes"
        )
    finally:
        ctx.close()
        env.stop()
        endpoint.shutdown()
        endpoint.server_close()
        thread.join(timeout=3)


if __name__ == "__main__":
    os.environ["TROUBADOUR_SUBAGENT_ENABLED"] = "true"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for fail, edge_id in ((False, "J03-E35"), (True, "J03-E36")):
            path = coverage_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                for size in VIEWPORTS.values():
                    run(browser, size, fail)
            except Exception:
                with path.open("a") as cov:
                    cov.write(record(edge_id, "fail", "delegation UI assertion failed") + "\n")
                raise
            with path.open("a") as cov:
                cov.write(record(edge_id, "pass", "real HTTP child and transcript", ["d", "m"]) + "\n")
        browser.close()
