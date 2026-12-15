"""gh #119 review round 1: close the review-o-tron findings on live-chat preempt.

Expected values, written before running. Each check names the thread it
closes (see pr119-round1-comments.json in the goal's hidden_files):

R1a. (High, llm_gate) the user-first pause is capacity-aware (gh #80):
  shared endpoint, limit 3, one user turn in flight -> up to 2
  background requests run; a further one waits for a slot, with the
  queue note (not the pause note), and is admitted as soon as a slot
  frees although the user turn is still active.
R1b. (High, llm_gate) with limit 0 (unlimited) the historic pause
  stands: background waits for the turn to end, with the pause note.
R1c. (High, client) the socket shutdown really unblocks a parked reader
  (urllib3 2.x chain via _original_response), and _abort_response says
  whether it reached a socket; a transport with no socket degrades to
  an off-thread close and reports False.
R1d. (Medium, client+gate) a degraded cancel never marks the endpoint
  non-preemptible: the user stops trying, waits for the call to end,
  and the snapshot stays clean.
R1e. (Medium, gate) _preempt_outcome only consults the waiter's own
  cancelled calls: another waiter's slow release is "released", a
  degraded hold is "degraded", an own real hold is "stuck".
R1f. (Medium, client) mid-body failures are still retried: a background
  call retries at the _chat_background level, a user call retries inside
  _post (it is not HTTP-streamed), and a _single_attempt call tries
  exactly once -- which also shows the _chat_background docstring still
  holds (thread 9: the JSONDecodeError path is retried, not lost).
R1g. (Medium, client) the stream_options rejection retry still works:
  a server that 400s on stream_options gets one retry without the
  field, and the rejection is cached. HTTP streaming follows the
  caller, not the priority: a streaming call is HTTP-streamed (live
  deltas) whoever made it, a non-streaming background call is streamed
  so it can be preempted, and a non-streaming user call is buffered
  so _post's retry still covers mid-body failures.
R1h. (High, feed_notifications) a preempted compose defers: flush
  returns False and the window stays due for the next tick.
R1i. (Medium, project_attention) a preempted decision stays silent:
  decide returns None instead of failing the project.
R1j. (file sizes) the loop.py split: subagent_cfg is re-exported from
  agentcore.loop, unchanged.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
tmp = Path(tempfile.mkdtemp(prefix="tbr119r1-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(tmp / "d.db"))

from agentcore import client, llm_gate, loop  # noqa: E402
from agentcore import loop_subagent  # noqa: E402
from server import config, feed_notifications, project_attention  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def wait_until(cond, timeout=5.0, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return False


llm_gate.GRACE_S = 0.2
config.BACKGROUND_IDLE_S = 5
config.BACKGROUND_RETRIES = 1
config.BACKGROUND_BACKOFF_S, config.BACKGROUND_BACKOFF_MAX_S = 0.05, 0.1
config.ENDPOINT_COOLDOWN_S, config.ENDPOINT_COOLDOWN_MAX_S = 60, 60

store = Store(str(tmp / "d.db"))
uid = store.create_user("r@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://main/v1", "api_key": "k",
                         "model": "m", "subagent_base_url": "http://sub/v1",
                         "subagent_api_key": "ks", "subagent_model": "s",
                         "llm_concurrency": 1, "subagent_concurrency": 1})


# --------------------------------------------------------------------------
# R1a/R1b. Capacity-aware pause (gh #80).
# --------------------------------------------------------------------------
def gate_cfg(url, who="background", limit=0, first="pause", **kw):
    return dict(base_url=url, _priority=who,
                _llm_limits={url.rstrip("/"): limit}, user_first=first, **kw)


def hold_slot(cfg, acquired, release, done):
    try:
        with llm_gate.slot(cfg):
            acquired.set()
            release.wait(10)
    except Exception as exc:  # noqa: BLE001
        done.append(exc)
    finally:
        done.append(True)


A = "http://r1a/v1"
llm_gate.turn_begin("u1", A)
acq_u, rel_u, done_u = threading.Event(), threading.Event(), []
t_u = threading.Thread(target=hold_slot,
                       args=(gate_cfg(A, "user", 3), acq_u, rel_u, done_u),
                       daemon=True)
t_u.start()
ok_u = wait_until(acq_u.is_set, timeout=5)
acq1, rel_bg, done1 = threading.Event(), threading.Event(), []
acq2, done2 = threading.Event(), []
t1 = threading.Thread(target=hold_slot,
                      args=(gate_cfg(A, "background", 3), acq1, rel_bg, done1),
                      daemon=True)
t2 = threading.Thread(target=hold_slot,
                      args=(gate_cfg(A, "background", 3), acq2, rel_bg, done2),
                      daemon=True)
t1.start()
t2.start()
ok_bg = wait_until(lambda: acq1.is_set() and acq2.is_set(), timeout=5)
notes3: list = []
acq3, done3 = threading.Event(), []
t3 = threading.Thread(target=hold_slot,
                      args=(dict(gate_cfg(A, "background", 3),
                                _wait_note=notes3.append, _chat_id=77),
                            acq3, rel_bg, done3), daemon=True)
t3.start()
time.sleep(0.8)
mid = llm_gate.snapshot()
why3 = [w["why"] for w in mid["waiting"] if w.get("chat_id") == 77]
check("R1a. limit 3, user turn in flight: 2 background requests run, the 3rd waits with the queue note",
      ok_u and ok_bg and not acq3.is_set() and why3 == ["queue"]
      and len(notes3) == 1 and "busy" in notes3[0]
      and "chatting" not in notes3[0],
      f"u={ok_u} bg={ok_bg} why={why3} notes={notes3}")
# Inspect eligibility under the gate lock, before a notify can let the
# earlier waiter refresh its state. A later caller can acquire this lock
# first when the slot frees.
with llm_gate._cv, patch.dict(llm_gate._inflight, {A: 2}):
    later = llm_gate._seq
    check("a later worker cannot jump the queued worker",
          not llm_gate._first_ready(A, (1, later)))
    check("a later user still outranks the queued worker",
          llm_gate._first_ready(A, (0, later)))
with llm_gate._cv:
    check("a worker with a higher account limit can use spare capacity",
          llm_gate._first_ready(A, (1, llm_gate._seq)))
plain = gate_cfg(A, limit=3)
check("no subagent settings preserve worker config",
      loop_subagent.subagent_cfg(plain, allow_main_fallback=False) == plain)
rel_u.set()  # a slot frees; the user turn is STILL active
ok_admit = wait_until(acq3.is_set, timeout=5)
check("R1a2. the waiting request is admitted once a slot frees, although the user turn is still active",
      ok_admit, f"acquired={acq3.is_set()}")
rel_bg.set()
for t in (t_u, t1, t2, t3):
    t.join(5)
llm_gate.turn_end("u1")

# R1b: limit 0 keeps the historic pause.
llm_gate.turn_begin("u2", A)
notes0: list = []
acq0, rel0, done0 = threading.Event(), threading.Event(), []
t0 = threading.Thread(target=hold_slot,
                      args=(dict(gate_cfg(A, "background", 0),
                                _wait_note=notes0.append, _chat_id=78),
                            acq0, rel0, done0), daemon=True)
t0.start()
time.sleep(0.6)
mid0 = llm_gate.snapshot()
why0 = [w["why"] for w in mid0["waiting"] if w.get("chat_id") == 78]
check("R1b. limit 0: background still waits out the user turn, with the pause note",
      not acq0.is_set() and why0 == ["pause"] and len(notes0) == 1
      and "chatting" in notes0[0],
      f"why={why0} notes={notes0}")
llm_gate.turn_end("u2")
ok0 = wait_until(acq0.is_set, timeout=5)
check("R1b2. the limit-0 waiter goes through once the turn ends",
      ok0, f"acquired={acq0.is_set()}")
rel0.set()
t0.join(5)


# --------------------------------------------------------------------------
# R1c. The socket shutdown really unblocks a parked reader.
# --------------------------------------------------------------------------
class ParkedHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b"data: {\"choices\":[{\"delta\":{\"content\":\"first\"}}]}\n\n")
        self.wfile.flush()
        time.sleep(30)  # park: no more bytes for 30 s


srv = ThreadingHTTPServer(("127.0.0.1", 0), ParkedHandler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]
resp = client.requests.post(
    f"http://127.0.0.1:{port}/v1/chat/completions",
    json={"model": "m", "messages": [], "stream": True},
    timeout=60, stream=True)
sock = client._socket_of(resp)
reader_done = threading.Event()
reader_errs: list = []


def _reader():
    try:
        for _line in resp.iter_lines(chunk_size=1):
            pass
    except Exception as exc:  # noqa: BLE001
        reader_errs.append(repr(exc))
    finally:
        reader_done.set()


t_r = threading.Thread(target=_reader, daemon=True)
t_r.start()
time.sleep(1.0)
t_abort = time.monotonic()
aborted = client._abort_response(resp)
done_fast = wait_until(reader_done.is_set, timeout=5)
check("R1c. _abort_response reaches a real socket and unblocks a parked reader",
      isinstance(sock, socket.socket) and aborted is True
      and done_fast and time.monotonic() - t_abort < 5.0,
      f"socket={type(sock).__name__} aborted={aborted} done={done_fast}")
resp.close()
srv.shutdown()


class _NoSockResp:
    """A transport with no socket handle (proxied/mocked)."""

    def __init__(self):
        self.closed = False
        self.raw = object()

    def close(self):
        self.closed = True


fake_resp = _NoSockResp()
degraded = client._abort_response(fake_resp)
check("R1c2. no socket handle degrades to an off-thread close and reports False",
      degraded is False
      and wait_until(lambda: fake_resp.closed, timeout=5),
      f"degraded={degraded} closed={fake_resp.closed}")


# --------------------------------------------------------------------------
# R1d. A degraded cancel never marks the endpoint non-preemptible.
# --------------------------------------------------------------------------
llm_gate.PREEMPT_WAIT_S = 0.5
NP_BASE = "http://r1d-np/v1"
end_np = threading.Event()
np_started = threading.Event()


def fake_degraded(cfg_, messages, tools=None, on_delta=None, max_tokens=None):
    if cfg_.get("_priority") == "user":
        return {"content": "user ok", "reasoning": None, "tool_calls": [],
                "usage": {}}
    call_id = cfg_.get("_gate_call_id")

    def _cancel():
        # the transport has no socket: report the degraded cancel
        llm_gate.note_cancel_degraded(call_id)

    llm_gate.register_cancel(call_id, _cancel)
    np_started.set()
    end_np.wait(10)
    return {"content": "late", "reasoning": None, "tool_calls": [],
            "usage": {}}


def np_bg_cfg(chat_id):
    return dict(base_url=NP_BASE, api_key="k", model="m", timeout=30,
                _priority="background", _chat_id=chat_id,
                _llm_limits={NP_BASE: 1}, user_first="pause")


def np_user_cfg(chat_id):
    return dict(base_url=NP_BASE, api_key="k", model="m", timeout=30,
                _priority="user", _chat_id=chat_id,
                _llm_limits={NP_BASE: 1}, user_first="pause")


def run_chat_np(cfg, out, key):
    try:
        r = client.chat(cfg, [{"role": "user", "content": "hi"}],
                        on_delta=lambda *a: None)
        out[key] = ("ok", r.get("content"))
    except Exception as exc:  # noqa: BLE001
        out[key] = ("error", repr(exc))


orig_request = client._chat_request
client._chat_request = fake_degraded
np_out: dict = {}
try:
    tNP = threading.Thread(target=run_chat_np,
                           args=(np_bg_cfg(601), np_out, "NP"), daemon=True)
    tNP.start()
    np_started.wait(5)
    tU = threading.Thread(target=run_chat_np,
                          args=(np_user_cfg(602), np_out, "U"), daemon=True)
    tU.start()
    time.sleep(1.5)  # past PREEMPT_WAIT_S: the wait has given up
    snap_np = llm_gate.snapshot()
    check("R1d. a degraded cancel does not mark the endpoint non-preemptible",
          NP_BASE not in snap_np["non_preemptible"],
          str(snap_np["non_preemptible"]))
    end_np.set()
    tNP.join(5)
    tU.join(5)
    check("R1d2. the user still gets in once the background call ends",
          np_out.get("U", (None,))[0] == "ok", f"U={np_out.get('U')}")
finally:
    client._chat_request = orig_request
    llm_gate.PREEMPT_WAIT_S = 5.0
    llm_gate.reset_non_preemptible()


# --------------------------------------------------------------------------
# R1e. _preempt_outcome consults only the waiter's own cancellations.
# --------------------------------------------------------------------------
llm_gate.PREEMPT_WAIT_S = 0.5
K = "http://r1e/v1"
now = time.monotonic()
with llm_gate._cv:
    llm_gate._calls[9001] = {"call_id": 9001, "endpoint": K,
                             "cancelled": True, "cancel_degraded": False}
    llm_gate._calls[9002] = {"call_id": 9002, "endpoint": K,
                             "cancelled": True, "cancel_degraded": True}
    try:
        o_wait = llm_gate._preempt_outcome(K, (now, frozenset({9001})))
        o_stuck = llm_gate._preempt_outcome(K, (now - 1.0, frozenset({9001})))
        o_degr = llm_gate._preempt_outcome(K, (now - 1.0, frozenset({9002})))
        o_rel = llm_gate._preempt_outcome(K, (now - 1.0, frozenset({9999})))
    finally:
        llm_gate._calls.pop(9001, None)
        llm_gate._calls.pop(9002, None)
check("R1e. preemption outcome: waiting inside the window, stuck on an own real hold, degraded on a degraded hold, released when only another waiter's call is held",
      (o_wait, o_stuck, o_degr, o_rel)
      == ("waiting", "stuck", "degraded", "released"),
      f"{o_wait}/{o_stuck}/{o_degr}/{o_rel}")
llm_gate.PREEMPT_WAIT_S = 5.0


# --------------------------------------------------------------------------
# R1f/R1g. Mid-body retry and the stream_options rejection cache.
# --------------------------------------------------------------------------
class TruncHandler(BaseHTTPRequestHandler):
    hits = 0
    lock = threading.Lock()

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        with TruncHandler.lock:
            TruncHandler.hits += 1
            hit = TruncHandler.hits
        if hit == 1:
            # headers promise 200 bytes, the body stops after 20: a
            # mid-body failure on the first attempt.
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "200")
            self.end_headers()
            self.wfile.write(b'{"choices": [{"message": {"content": "par')
            self.wfile.flush()
            self.close_connection = True
            return
        body = json.dumps({"choices": [{"message": {"content": "full answer"},
                                        "finish_reason": "stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv2 = ThreadingHTTPServer(("127.0.0.1", 0), TruncHandler)
threading.Thread(target=srv2.serve_forever, daemon=True).start()
BASE2 = f"http://127.0.0.1:{srv2.server_address[1]}/v1"


def chat_cfg(base, who="background", single=False):
    c = dict(base_url=base, api_key="k", model="m", timeout=10,
             _priority=who, _llm_limits={base.rstrip("/"): 0},
             user_first="pause")
    if single:
        c["_single_attempt"] = True
    return c


client._down.clear()
TruncHandler.hits = 0
bg_content = None
try:
    out_f = client.chat(chat_cfg(BASE2),
                        [{"role": "user", "content": "hi"}])
    bg_content = out_f.get("content")
    bg_ok = bg_content == "full answer"
except Exception:  # noqa: BLE001
    bg_ok = False
check("R1f. a background call retries a mid-body failure and succeeds",
      bg_ok and TruncHandler.hits == 2,
      f"content={bg_content!r} hits={TruncHandler.hits}")

client._down.clear()
TruncHandler.hits = 0
try:
    out_u = client.chat(chat_cfg(BASE2, "user"),
                        [{"role": "user", "content": "hi"}])
    u_ok = out_u.get("content") == "full answer"
except Exception as exc:  # noqa: BLE001
    u_ok, out_u = False, exc
check("R1f2. a user call retries a mid-body failure inside _post and succeeds",
      u_ok and TruncHandler.hits == 2,
      f"hits={TruncHandler.hits}")

client._down.clear()
TruncHandler.hits = 0
single_err = None
try:
    client.chat(chat_cfg(BASE2, "background", single=True),
                [{"role": "user", "content": "hi"}])
except Exception as exc:  # noqa: BLE001
    single_err = exc
check("R1f3. a _single_attempt call tries exactly once on a mid-body failure",
      TruncHandler.hits == 1 and isinstance(single_err, client.LLMError)
      and str(single_err).startswith("network error"),
      f"hits={TruncHandler.hits} err={single_err!r}")


class UsageHandler(BaseHTTPRequestHandler):
    hits = 0
    payloads: list = []
    lock = threading.Lock()

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        with UsageHandler.lock:
            UsageHandler.hits += 1
            UsageHandler.payloads.append(body)
        if "stream_options" in body:
            err = b'{"error": "unknown field stream_options"}'
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            self.wfile.write(err)
            return
        ok = json.dumps({"choices": [{"message": {"content": "ok"},
                                      "finish_reason": "stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(ok)))
        self.end_headers()
        self.wfile.write(ok)


srv3 = ThreadingHTTPServer(("127.0.0.1", 0), UsageHandler)
threading.Thread(target=srv3.serve_forever, daemon=True).start()
BASE3 = f"http://127.0.0.1:{srv3.server_address[1]}/v1"

# Capture the HTTP-level stream flag per request.
real_post = client.requests.post
stream_flags: list = []


def spy_post(*args, **kwargs):
    stream_flags.append(kwargs.get("stream"))
    return real_post(*args, **kwargs)


client.reset_usage_rejections()
UsageHandler.hits = 0
UsageHandler.payloads = []
client.requests.post = spy_post
try:
    out_g = client.chat(chat_cfg(BASE3, "user"),
                        [{"role": "user", "content": "hi"}],
                        on_delta=lambda *a: None)
    g_ok = out_g.get("content") == "ok"
    stream_user_flags = list(stream_flags)
    stream_flags.clear()
    out_g2 = client.chat(chat_cfg(BASE3, "user"),
                         [{"role": "user", "content": "hi"}],
                         on_delta=lambda *a: None)
    g2_ok = out_g2.get("content") == "ok"
    stream_flags.clear()
    out_plain = client.chat(chat_cfg(BASE3, "user"),
                            [{"role": "user", "content": "hi"}])
    plain_ok = out_plain.get("content") == "ok"
    plain_user_flags = list(stream_flags)
    stream_flags.clear()
    out_bg = client.chat(chat_cfg(BASE3, "background"),
                         [{"role": "user", "content": "hi"}],
                         on_delta=lambda *a: None)
    bg_flags = list(stream_flags)
finally:
    client.requests.post = real_post
check("R1g. the stream_options rejection is retried once without the field, then cached",
      g_ok and g2_ok and plain_ok and UsageHandler.hits == 5
      and len(UsageHandler.payloads) == 5
      and "stream_options" in UsageHandler.payloads[0]
      and all("stream_options" not in p for p in UsageHandler.payloads[1:]),
      f"hits={UsageHandler.hits} payloads={[('stream_options' in p) for p in UsageHandler.payloads]}")
check("R1g2. HTTP streaming follows the caller: streaming calls stream, a non-streaming user call is buffered, a non-streaming background call streams",
      stream_user_flags and all(f is True for f in stream_user_flags)
      and plain_user_flags and all(f is False for f in plain_user_flags)
      and bg_flags and all(f is True for f in bg_flags),
      f"stream-user={stream_user_flags} plain-user={plain_user_flags} bg={bg_flags}")
srv2.shutdown()
srv3.shutdown()


# --------------------------------------------------------------------------
# R1h/R1i. Preemption at the autonomous call sites defers, never fails.
# --------------------------------------------------------------------------
store.feed_add(uid, "post", "T", "B",
               sources=[{"url": "https://example.com/x", "title": "x"}],
               batch_notice=True, watch_id=1)
orig_chat = client.chat


def raising_chat(cfg, messages, tools=None, on_delta=None, **kw):
    raise llm_gate.Preempted("scripted preemption")


client.chat = raising_chat
try:
    flushed = feed_notifications.flush(store, uid,
                                       now=time.time() + 1000)
    due = store.feed_notice_due(uid, time.time() + 1000,
                                config.FEED_NOTIFY_BATCH_S)
    dec = project_attention.decide(
        dict(store.settings_get(uid)),
        {"review_reason": "cap", "last_report": "x", "prev_report": "",
         "stint": 1})
finally:
    client.chat = orig_chat
check("R1h. a preempted feed compose defers: flush returns False and the window stays due",
      flushed is False and len(due) == 1,
      f"flushed={flushed} due={len(due)}")
check("R1i. a preempted attention decision stays silent instead of failing the project",
      dec is None, f"decide={dec!r}")


# --------------------------------------------------------------------------
# R1j. The loop.py split keeps the public seam.
# --------------------------------------------------------------------------
check("R1j. subagent_cfg is re-exported from agentcore.loop, unchanged",
      loop.subagent_cfg is loop_subagent.subagent_cfg
      and callable(loop._fallback_eligible)
      and loop.subagent_cfg(
          {"base_url": "http://m/v1", "subagent_base_url": "http://s/v1",
           "subagent_api_key": "k", "subagent_model": "s"})["base_url"]
      == "http://s/v1",
      "")

failed = [n for n, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
sys.exit(1 if failed else 0)
