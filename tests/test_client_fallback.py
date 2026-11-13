"""Regression: an endpoint that ignores stream=true must still answer.

gh #23 made every turn request a stream (loop.py always passes on_delta).
A non-SSE endpoint then hit _collect_stream, found no 'data:' lines, and
truncated the turn to empty content with no tool_calls — turns ended
instantly, which is what killed the stop contract in chat_stop.py.
Pins the mechanism at the client boundary: chat(on_delta=...) against a
server that answers a stream request with plain JSON must parse the
message normally. Red before the content-type fallback in client.py.
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, ".")
from agentcore import client  # noqa: E402

BODY = {"choices": [{"message": {
    "content": "plain answer",
    "tool_calls": [{"id": "t1", "type": "function",
                    "function": {"name": "goal.add",
                                 "arguments": "{\"title\": \"x\"}"}}]}}]}


class NonSSEHandler(BaseHTTPRequestHandler):
    """Answers a stream:true request with application/json, like an
    endpoint that does not implement streaming at all."""

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", "0"))
        req = json.loads(self.rfile.read(n) or b"{}")
        assert req.get("stream") is True, "test must request a stream"
        raw = json.dumps(BODY).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):  # silence
        pass


def main() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), NonSSEHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    cfg = {"base_url": f"http://127.0.0.1:{port}/v1", "api_key": "k",
           "model": "m", "timeout": 10}
    pieces: list[str] = []
    try:
        out = client.chat(cfg, [{"role": "user", "content": "hi"}],
                          tools=None, on_delta=pieces.append)
    finally:
        srv.shutdown()

    ok_content = out.get("content") == "plain answer"
    ok_calls = (len(out.get("tool_calls") or []) == 1
                and out["tool_calls"][0]["name"] == "goal.add")
    print(f"{'PASS' if ok_content else 'FAIL'} json_answer_parsed "
          f"content={out.get('content')!r}")
    print(f"{'PASS' if ok_calls else 'FAIL'} json_tool_calls_parsed "
          f"calls={out.get('tool_calls')}")
    print(f"{'PASS' if not pieces else 'FAIL'} no_deltas_from_json "
          f"pieces={pieces}")
    return 0 if (ok_content and ok_calls and not pieces) else 1


if __name__ == "__main__":
    sys.exit(main())
