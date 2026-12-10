"""A stand-in for the GitHub API that answers the first reads the way GitHub answers
a rate limit (403 + Retry-After + x-ratelimit-remaining: 0), then normally.

Run: python3 serve_gate.py PORT THROTTLE_COUNT THROTTLE_AFTER_SECONDS
Prints "LISTENING PORT" and serves until killed. Evidence only; not part of the app.
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SHA = "0123456789abcdef0123456789abcdef01234567"
REPO = "octo/troubadour"


def run(name, run_id, suite):
    return {"id": run_id, "name": name, "head_sha": SHA, "status": "completed",
            "conclusion": "success", "event": "push",
            "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
            "check_suite_id": suite}


def job(name, suite):
    return {"name": name, "head_sha": SHA, "status": "completed", "conclusion": "success",
            "check_suite": {"id": suite}}


RUNS = {"workflow_runs": [run("CI", 11, 110), run("Security", 12, 120)]}
CHECKS = {"check_runs": [job("lint", 110), job("tests (no browser)", 110), job("CI ok", 110),
                         job("secrets", 120), job("static analysis", 120)]}
WORKFLOWS = {"total_count": 2, "workflows": [{"name": "CI"}, {"name": "Security"}]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if self.server.left > 0:
            self.server.left -= 1
            body = json.dumps({"message": "You have exceeded a secondary rate limit. "
                                          "Please wait a moment before trying again."}).encode()
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", str(self.server.after))
            self.send_header("x-ratelimit-remaining", "0")
            self.send_header("x-ratelimit-reset", str(int(time.time()) + self.server.after))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            print(f"[stand-in] 403 rate limit -> {path}", flush=True)
            return
        body = RUNS if path.endswith("/actions/runs") else (
            CHECKS if path.endswith("/check-runs") else WORKFLOWS)
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        print(f"[stand-in] 200 -> {path}", flush=True)


port, throttle, after = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
server.left, server.after = throttle, after
print(f"LISTENING {server.server_address[1]}", flush=True)
server.serve_forever()
