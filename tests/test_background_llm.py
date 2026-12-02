"""Background model calls have no wall-clock cap and retry with backoff; a person's own call fails fast.

Expected values, written before running (the owner's Feed pass failed because a routed model
needed more than the 120 s a caller passed in, and nothing retried):

1. a background call whose caller passed a 1 s timeout still succeeds against a server that takes
   3 s to answer: the caller's cap does not apply (the only limit is silence)
2. a background call that keeps streaming (a token every second for 4 s) succeeds with an idle
   limit of 2 s: progress resets it
3. a background call that fails transiently (503, 503, then 200) is retried with exponential
   backoff (delays d, 2d) and succeeds
4. a refusal of the request itself (400) is not retried
5. a call the person is waiting on (priority user) is not retried: the first 503 is the error
6. Stop during a backoff wait ends it with Stopped, without another attempt
7. after the retries run out the last error is raised, and the endpoint is marked down
8. while an endpoint cools off, a background call to it fails at once without touching the network
9. a call the person waits on is not held by the cool-down: it reaches the server
10. once the cool-down is over, the next background call tries again; success clears the mark
11. an endpoint where nothing answers (connection refused) fails fast with no in-call backoff
    and is marked down; a second failure doubles the cool-down

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. A real local HTTP server; no model.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["TROUBADOUR_ENV_FILE"] = ""
from agentcore import client, llm_gate  # noqa: E402
from server import config  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


PLAN: list = []          # per request: ("slow", s) | ("stream", n, gap) | ("code", c)
HITS: list = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        HITS.append(time.monotonic())
        step = PLAN.pop(0) if PLAN else ("slow", 0)
        if step[0] == "code":
            body = b'{"error":"x"}'
            self.send_response(step[1]); self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body); return
        if step[0] == "slow":
            time.sleep(step[1])
            body = json.dumps({"choices": [{"message": {"content": "slow ok"}, "finish_reason": "stop"}]}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        if step[0] == "stream":
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            for i in range(step[1]):
                time.sleep(step[2])
                frame = {"choices": [{"delta": {"content": f"t{i} "}}]}
                self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode()); self.wfile.flush()
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
            self.wfile.flush()


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}/v1"
config.BACKGROUND_IDLE_S, config.BACKGROUND_RETRIES = 2, 2
config.BACKGROUND_BACKOFF_S, config.BACKGROUND_BACKOFF_MAX_S = 1, 10
MSG = [{"role": "user", "content": "hi"}]


def cfg(**kw):
    return dict(base_url=BASE, api_key="k", model="m", timeout=1, **kw)


# 1
PLAN[:] = [("slow", 3)]
config.BACKGROUND_IDLE_S = 5
r = client.chat(cfg(), MSG)
check("1. a background call ignores the caller's 1 s cap and gets a 3 s answer", r["content"] == "slow ok", r)

# 2
config.BACKGROUND_IDLE_S = 2
PLAN[:] = [("stream", 4, 1.0)]
r = client.chat(cfg(), MSG)
check("2. a stream that keeps producing outlives the idle limit", (r["content"] or "").startswith("t0 t1 t2 t3"), r["content"])

# 3
HITS.clear()
PLAN[:] = [("code", 503), ("code", 503), ("slow", 0)]
r = client.chat(cfg(), MSG)
gaps = [round(b - a, 1) for a, b in zip(HITS, HITS[1:])]
check("3. transient failures retry with exponential backoff, then succeed",
      r["content"] == "slow ok" and len(HITS) == 3 and gaps[0] >= 1 and gaps[1] >= 2, f"gaps={gaps}")

# 4
HITS.clear()
PLAN[:] = [("code", 400)]
try:
    client.chat(cfg(), MSG); raised = False
except client.LLMError:
    raised = True
check("4. a 400 is not retried", raised and len(HITS) == 1, f"hits={len(HITS)}")

# 5
HITS.clear()
PLAN[:] = [("code", 503), ("slow", 0)]
try:
    client.chat(cfg(_priority="user"), MSG); raised = False
except client.LLMError:
    raised = True
check("5. a call the person waits on fails fast: no retry", raised and len(HITS) == 1, f"hits={len(HITS)}")
PLAN.clear()

# 6
HITS.clear()
config.BACKGROUND_BACKOFF_S = 5
stop = threading.Event()
PLAN[:] = [("code", 503), ("slow", 0)]
out = {}


def run():
    try:
        client.chat(cfg(_stop=stop), MSG); out["r"] = "ok"
    except llm_gate.Stopped:
        out["r"] = "stopped"
    except Exception as exc:  # noqa: BLE001
        out["r"] = repr(exc)


th = threading.Thread(target=run); th.start()
time.sleep(1); stop.set(); th.join(5)
check("6. Stop during a backoff wait ends it, no further attempt", out.get("r") == "stopped" and len(HITS) == 1,
      f"{out} hits={len(HITS)}")
PLAN.clear()

# 7
config.BACKGROUND_BACKOFF_S = 1
HITS.clear()
PLAN[:] = [("code", 503)] * 5
try:
    client.chat(cfg(), MSG); raised = ""
except client.LLMError as exc:
    raised = str(exc)
check("7. after the retries run out the error is raised", "503" in raised and len(HITS) == 3, f"hits={len(HITS)} {raised[:40]}")
check("7b. ...and the endpoint is marked down", client.endpoint_cooling(BASE) > 0, client.endpoint_cooling(BASE))

# 8
HITS.clear()
PLAN[:] = [("slow", 0)]
try:
    client.chat(cfg(), MSG); raised = ""
except client.LLMError as exc:
    raised = str(exc)
check("8. a background call during the cool-down fails at once, no request sent",
      "cooling off" in raised and len(HITS) == 0, f"hits={len(HITS)} {raised[:60]}")

# 9
r = client.chat(cfg(_priority="user"), MSG)
check("9. a person's own call is not held by the cool-down", r["content"] == "slow ok" and len(HITS) == 1, r)

# 10
with client._down_lock:
    k = client._bkey({"base_url": BASE})
    client._down[k] = (client._down[k][0], time.time() - 1)
HITS.clear()
PLAN[:] = [("slow", 0)]
r = client.chat(cfg(), MSG)
check("10. after the cool-down the call tries again and success clears the mark",
      r["content"] == "slow ok" and len(HITS) == 1 and client.endpoint_cooling(BASE) == 0
      and client._bkey({"base_url": BASE}) not in client._down, f"hits={len(HITS)}")

# 11
import socket  # noqa: E402
sk = socket.socket(); sk.bind(("127.0.0.1", 0)); dead_port = sk.getsockname()[1]; sk.close()
DEAD = f"http://127.0.0.1:{dead_port}/v1"
config.BACKGROUND_BACKOFF_S = 5
config.ENDPOINT_COOLDOWN_S, config.ENDPOINT_COOLDOWN_MAX_S = 60, 1800
t0 = time.monotonic()
try:
    client.chat(dict(cfg(), base_url=DEAD), MSG); raised = ""
except client.LLMError as exc:
    raised = str(exc)
took = time.monotonic() - t0
first = client.endpoint_cooling(DEAD)
check("11. a refused connection fails fast (no backoff sleep) and marks the endpoint down",
      raised and took < 4 and 50 < first <= 60, f"took={took:.1f}s cool={first:.0f} {raised[:60]}")
with client._down_lock:
    kd = client._bkey({"base_url": DEAD})
    client._down[kd] = (client._down[kd][0], time.time() - 1)
try:
    client.chat(dict(cfg(), base_url=DEAD), MSG)
except client.LLMError:
    pass
second = client.endpoint_cooling(DEAD)
check("11b. a second failure doubles the cool-down", 110 < second <= 120, f"second={second:.0f}")

srv.shutdown()
failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
