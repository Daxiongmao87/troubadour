"""gh #99: live chat preempts background inference and requeues it first.

Expected values, written before running. A real local HTTP server stands in
for the provider, and it models capacity honestly: one slot (a semaphore),
released only when the handler sees the connection close. A cancel that
merely dropped the local request would leave the provider's slot held and
the next request would 429 -- so "the provider released capacity" is a
measured claim, never an assumption.

1. ROUTING (separate endpoints configured): project work, scheduled engine
   turns, auto-titles, and the other autonomous housekeeping callers
   (nightly pass, feed research, feed notifications, heartbeat) use the
   subagent endpoint, never main, and a down subagent endpoint defers the
   job instead of silently falling back to main. A foreground-invoked
   subagent keeps its main fallback.
2. ONE SLOT: background A generating, background B queued, a user message
   arrives -> A is cancelled at once (not after its generation), the
   provider releases the slot, the user runs, then A runs before B. With
   spare slots nothing is cancelled; with two slots and one needed, only
   one background call is cancelled (the newest: least work lost).
3. REQUEUE: preemption is not a Stop or a failure. The preempted turn
   raises Preempted, discards partial output, keeps completed tool
   results, says nothing in the transcript, and the project requeues at
   the front of the queue without consuming a stint check. Repeated
   preemption requeues again; a Stop landing in the same instant wins.
4. CANCELLATION REALLY FREES THE SLOT: the silent-stream case (a stream
   emitting no tokens at all) is still cancelled promptly, and the
   provider's release is observed. A provider that cannot release is
   exposed in the snapshot and takes no new background work on its only
   slot while user-first is on.
5. YIELDING IS NOT CONTENTION: a waiter on a non-preemptible endpoint
   says why ("non-preemptible", not "pause"/"queue"), and a preempted
   turn puts no yield/requeue chatter in any transcript.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
import os
import select
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
tmp = Path(tempfile.mkdtemp(prefix="tbpreempt-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(tmp / "d.db"),
                  TROUBADOUR_SANDBOX_ROOT=str(tmp / "sb"),
                  TROUBADOUR_UPLOAD_ROOT=str(tmp / "up"))

from agentcore import client, llm_gate, loop, tools  # noqa: E402
from server import chat_titles, config, deps  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


MAIN = "http://main/v1"
SUB = "http://sub/v1"


# --------------------------------------------------------------------------
# A provider that models capacity: a semaphore, released only when the
# handler sees the connection close. It writes SSE comment pings while a
# generation runs, so a disconnect is noticed within ~0.1 s even when no
# token is emitted -- without the pings a silent stream would hold the
# slot for the whole generation after a cancel.
# --------------------------------------------------------------------------
class Provider:
    def __init__(self, capacity=1):
        self.sem = threading.Semaphore(capacity)
        self.plan: dict[str, list] = {}   # marker -> [gen seconds, ...] per request
        self.events: list[tuple] = []     # (kind, marker, t)
        self.lock = threading.Lock()

    def log(self, kind, marker):
        with self.lock:
            self.events.append((kind, marker, time.monotonic()))

    def times(self, kind, marker):
        return [t for k, m, t in self.events if k == kind and m == marker]

    def first(self, kind, marker):
        ts = self.times(kind, marker)
        return ts[0] if ts else None


PROV = Provider(capacity=1)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        marker = "?"
        for m in body.get("messages") or []:
            c = str(m.get("content") or "")
            if c.startswith("who:"):
                marker = c.split()[0][4:]
        if not PROV.sem.acquire(blocking=False):
            PROV.log("429", marker)
            payload = b'{"error":"busy"}'
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        PROV.log("acquire", marker)
        try:
            gens = PROV.plan.get(marker) or [0.3]
            gen = gens.pop(0) if len(gens) > 1 else gens[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            # one token frame (unless the plan says silent), then pings
            if gen != "silent":
                frame = {"choices": [{"delta": {"content": f"{marker}-tok "}}]}
                self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode())
                self.wfile.flush()
            deadline = time.monotonic() + (30.0 if gen == "silent" else float(gen))
            while time.monotonic() < deadline:
                # select() wakes the instant the client closes (FIN), so
                # the slot is released in ~1 ms, not a poll later: the
                # next request must find it free, not 429.
                remaining = deadline - time.monotonic()
                try:
                    r, _, _ = select.select([self.connection], [], [],
                                            min(remaining, 0.5))
                except (OSError, ValueError):
                    PROV.log("disconnect", marker)
                    return
                if r:
                    try:
                        if self.connection.recv(1, socket.MSG_PEEK) == b"":
                            PROV.log("disconnect", marker)
                            return
                    except OSError:
                        PROV.log("disconnect", marker)
                        return
                    # Readable but not a FIN: the client sent something
                    # unexpected. Do not spin on it.
                    time.sleep(0.05)
                    continue
                try:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    PROV.log("disconnect", marker)
                    return
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            PROV.log("disconnect", marker)
        finally:
            PROV.sem.release()
            PROV.log("release", marker)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}/v1"

llm_gate.GRACE_S = 0.2
config.BACKGROUND_IDLE_S = 5
config.BACKGROUND_RETRIES = 0
config.BACKGROUND_BACKOFF_S, config.BACKGROUND_BACKOFF_MAX_S = 0.1, 0.2
config.ENDPOINT_COOLDOWN_S, config.ENDPOINT_COOLDOWN_MAX_S = 60, 60

store = Store(str(tmp / "d.db"))
deps.store = store
uid = store.create_user("p@e.dev", "pass-123")
store.settings_put(uid, {"base_url": MAIN, "api_key": "k", "model": "m",
                         "subagent_base_url": SUB, "subagent_api_key": "ks",
                         "subagent_model": "s", "context_window": 24000,
                         "llm_concurrency": 1, "subagent_concurrency": 1})


class Hub:
    def publish(self, *a):
        pass

    def count(self, c):
        return 0


class Sandbox:
    def ensure(self, u):
        return {}

    def get_takeover(self, u):
        return False

    def run(self, u, cmd, stdin=None):
        return {"rc": 0, "out": "", "err": ""}


eng = Engine(store, Sandbox(), Hub())
REAL_CHAT_FN = client.chat


def bg_cfg(chat_id, limit=1, base=BASE):
    return dict(base_url=base, api_key="k", model="m", timeout=30,
                _priority="background", _chat_id=chat_id,
                _llm_limits={base.rstrip("/"): limit}, user_first="pause")


def user_cfg(chat_id, limit=1, base=BASE):
    return dict(base_url=base, api_key="k", model="m", timeout=30,
                _priority="user", _chat_id=chat_id,
                _llm_limits={base.rstrip("/"): limit}, user_first="pause")


def run_chat(cfg, marker, out, key):
    """client.chat on a thread; records Preempted vs a reply."""
    try:
        r = client.chat(cfg, [{"role": "user", "content": f"who:{marker} hi"}],
                        on_delta=lambda *a: None)
        out[key] = ("ok", r.get("content"), time.monotonic())
    except llm_gate.Preempted as exc:
        out[key] = ("preempted", str(exc), time.monotonic())
    except Exception as exc:  # noqa: BLE001
        out[key] = ("error", repr(exc), time.monotonic())


def wait_until(cond, timeout=5.0, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return False


# --------------------------------------------------------------------------
# 1. ROUTING: autonomous work uses the subagent endpoint, never main.
# --------------------------------------------------------------------------
def scripted_chat_factory(calls, actions, reply="done"):
    def fake(cfg, messages, tools=None, on_delta=None, **kw):
        calls.append({"model": cfg["model"], "base_url": cfg["base_url"],
                      "fallback": "_fallback" in cfg,
                      "messages": list(messages)})
        act = actions[min(len(calls), len(actions)) - 1]
        if act == "ok":
            return {"content": reply, "reasoning": None,
                    "tool_calls": [], "usage": {}}
        if act == "tool":
            return {"content": None, "reasoning": None,
                    "tool_calls": [{"id": "t1", "name": "fs.read",
                                    "arguments": '{"path":"/x"}'}],
                    "usage": {}}
        if act == "preempt":
            raise llm_gate.Preempted("scripted preemption")
        raise client.LLMError(act)
    return fake


class StubSandbox:
    def get_takeover(self, user_id):
        return False


# 1a. project worker turns
proj = store.project_add(uid, "routed worker", "do it", time.time(), 1, 100000,
                         manager_chat_id=store.assistant_chat(uid))
calls: list[dict] = []
seen_cfg: list[dict] = []
orig_run_turn = loop.run_turn


def fake_run_turn(user_id, chat_id, text, *, store, sandbox, cfg, emit, gate,
                  depth=0):
    seen_cfg.append(dict(cfg))
    return orig_run_turn(user_id, chat_id, text, store=store, sandbox=sandbox,
                         cfg=dict(cfg, _single_attempt=True), emit=emit,
                         gate=gate, depth=depth)


loop.run_turn = fake_run_turn
client.chat = scripted_chat_factory(calls, ["ok"], reply="done. [project: continue]")
try:
    eng._project_tick(store.project_get(proj["id"]))
    ok = wait_until(lambda: seen_cfg, timeout=5)
    time.sleep(0.5)
finally:
    loop.run_turn = orig_run_turn
    client.chat = REAL_CHAT_FN
check("1a. a project worker turn runs on the subagent endpoint, never main",
      ok and seen_cfg and seen_cfg[0]["base_url"] == SUB
      and calls and calls[0]["base_url"] == SUB
      and not any(c["base_url"] == MAIN for c in calls),
      f"cfg={seen_cfg[0].get('base_url') if seen_cfg else None} "
      f"calls={[(c['base_url'], c['model']) for c in calls]}")
check("1a2. an autonomous worker gets no silent main fallback",
      bool(seen_cfg) and "_fallback" not in seen_cfg[0],
      str({k: v for k, v in (seen_cfg[0] if seen_cfg else {}).items()
           if k in ("base_url", "_fallback")}))

# 1b. scheduled engine turns
client.chat = scripted_chat_factory(calls := [], ["ok"], reply="ok. [notify: none]")
eng_chat = store.chat_create(uid, "sched", "side")
try:
    eng._run_turn(uid, eng_chat["id"], "scheduled thing", source="engine",
                  label="Scheduled task")
finally:
    client.chat = REAL_CHAT_FN
check("1b. a scheduled engine turn runs on the subagent endpoint, never main",
      calls and calls[0]["base_url"] == SUB
      and not any(c["base_url"] == MAIN for c in calls)
      and not any(c["fallback"] for c in calls),
      f"calls={[(c['base_url'], c['fallback']) for c in calls]}")

# 1c. auto-titles
title_calls: list[dict] = []
title = chat_titles._generate_title(
    dict(store.settings_get(uid)), [{"role": "user", "text": "hello world"}],
    chat_fn=scripted_chat_factory(title_calls, ["ok"], reply='{"title": "Hello World"}'))
check("1c. auto-titles run on the subagent endpoint, never main",
      title == "Hello World" and title_calls
      and title_calls[0]["base_url"] == SUB
      and not any(c["fallback"] for c in title_calls),
      f"title={title!r} calls={title_calls}")

# 1d. a down subagent endpoint defers; the job never touches main
down_calls: list[dict] = []


def down_fn(cfg, messages, tools=None, on_delta=None, **kw):
    down_calls.append({"base_url": cfg["base_url"]})
    raise client.LLMError("network error: Connection refused")


title_calls.clear()
try:
    chat_titles._generate_title(dict(store.settings_get(uid)),
                                [{"role": "user", "text": "hello world"}],
                                chat_fn=down_fn)
    raised = False
except client.LLMError:
    raised = True
check("1d. a down subagent endpoint defers the title instead of taking main",
      raised and down_calls and all(c["base_url"] == SUB for c in down_calls),
      f"raised={raised} calls={down_calls}")


def base_cfg_sub():
    return loop.subagent_cfg(dict(store.settings_get(uid)),
                             allow_main_fallback=False)


def run_turn_case(scripted):
    chat = store.chat_create(uid, "sub fallback", "side")
    store.events_append(chat["id"], "user_message", {"text": "hello"})
    evs: list[tuple[str, dict]] = []

    def _emit(t, p):
        evs.append((t, p))

    orig_chat, orig_exec = client.chat, tools.execute
    client.chat = scripted
    tools.execute = (lambda user_id, name, args, st, sb, cfg, cid:
                     (True, "tool out"))
    try:
        loop.run_turn(uid, chat["id"], "hello", store=store,
                      sandbox=StubSandbox(), cfg=base_cfg_sub(), emit=_emit,
                      gate=lambda *a: "allow")
    except client.LLMError as exc:
        evs.append(("error", {"text": str(exc)}))
    finally:
        client.chat, tools.execute = orig_chat, orig_exec
    return evs


calls_1d2: list[dict] = []
s = scripted_chat_factory(calls_1d2, ["network error: Connection refused"])
evs = run_turn_case(s)
statuses = [str(p.get("text", "")) for t, p in evs if t == "status"]
check("1d2. no main fallback for an autonomous turn: one call, sub only, no fallback line",
      len(calls_1d2) == 1 and calls_1d2[0]["base_url"] == SUB
      and not calls_1d2[0]["fallback"]
      and any(t == "error" for t, _ in evs)
      and not any("subagent endpoint failed" in t for t in statuses),
      f"calls={calls_1d2} statuses={statuses}")

# 1e. a foreground-invoked subagent keeps its main fallback (it is the
# person's own turn, not background work)
cu = dict(store.settings_get(uid), _priority="user")
check("1e. foreground-invoked subagents keep the main fallback",
      "_fallback" in loop.subagent_cfg(cu)
      and loop.subagent_cfg(cu)["_fallback"]["base_url"] == MAIN,
      "")


# --------------------------------------------------------------------------
# 2. ONE SLOT: A generating, B queued, user arrives.
# --------------------------------------------------------------------------
def reset_provider(capacity=1):
    PROV.sem = threading.Semaphore(capacity)
    PROV.plan = {}
    PROV.events = []
    client._down.clear()
    llm_gate.reset_non_preemptible()


def run_user_with_retry(cfg, marker, out, key, attempts=4):
    """A user request: one 429 caused by provider propagation latency is
    retried (the slot was freed, just not yet observed); a slot that was
    never freed 429s every attempt inside the window and fails."""
    last = None
    for _ in range(attempts):
        try:
            r = client.chat(cfg, [{"role": "user", "content": f"who:{marker} hi"}],
                            on_delta=lambda *a: None)
            out[key] = ("ok", r.get("content"), time.monotonic())
            return
        except client.LLMError as exc:
            last = exc
            if "429" not in str(exc):
                out[key] = ("error", repr(exc), time.monotonic())
                return
            time.sleep(0.2)
    out[key] = ("error", repr(last), time.monotonic())


reset_provider(1)
PROV.plan = {"A": [30.0, 0.3], "B": [0.3], "U": [0.5]}
out2: dict = {}
tA_done = threading.Event()


def run_a_requeue():
    try:
        r = client.chat(bg_cfg(101), [{"role": "user", "content": "who:A hi"}],
                        on_delta=lambda *a: None)
        out2["A"] = ("ok-first", r.get("content"), time.monotonic())
    except llm_gate.Preempted:
        out2["A-preempt"] = time.monotonic()
        try:
            r = client.chat(bg_cfg(101), [{"role": "user", "content": "who:A hi"}],
                            on_delta=lambda *a: None)
            out2["A-retry"] = ("ok", r.get("content"), time.monotonic())
        except Exception as exc:  # noqa: BLE001
            out2["A-retry"] = ("error", repr(exc), time.monotonic())
    finally:
        tA_done.set()


tA = threading.Thread(target=run_a_requeue, daemon=True)
tA.start()
check("2a0. background A starts generating",
      wait_until(lambda: PROV.first("acquire", "A") is not None, timeout=5))
tB = threading.Thread(target=run_chat, args=(bg_cfg(102), "B", out2, "B"),
                      daemon=True)
tB.start()
time.sleep(0.5)
t_user = time.monotonic()
tU = threading.Thread(target=run_user_with_retry,
                      args=(user_cfg(103), "U", out2, "U"), daemon=True)
tU.start()
ok_pre = wait_until(lambda: "A-preempt" in out2, timeout=5)
check("2a. the user cancels A at once, not after its 30 s generation",
      ok_pre and out2["A-preempt"] - t_user < 3.0,
      f"preempted after {out2.get('A-preempt', 0) - t_user:.2f}s")
tU.join(5)
tA_done.wait(5)
tB.join(5)
rel_a = PROV.first("release", "A")
acq_u = PROV.first("acquire", "U")
check("2b. the provider releases the slot before the user takes it",
      rel_a is not None and acq_u is not None and rel_a < acq_u
      and PROV.times("disconnect", "A"),
      f"release={rel_a} acquire={acq_u} disconnects={len(PROV.times('disconnect', 'A'))}")
check("2c. the user request runs (it did not wait for the background job)",
      out2.get("U", (None,))[0] == "ok"
      and out2["U"][2] - t_user < 5.0,
      f"user={out2.get('U')}")
a_retry = out2.get("A-retry", (None, None, 0))[2]
b_start = PROV.first("acquire", "B")
check("2d. the preempted job runs again before the queued job",
      out2.get("A-retry", (None,))[0] == "ok" and b_start is not None
      and a_retry and a_retry < b_start,
      f"A-retry={a_retry} B-acquire={b_start}")
check("2e. B completes after A",
      out2.get("B", (None,))[0] == "ok",
      f"B={out2.get('B')}")
check("2f. the preempted call raised Preempted, not a silent partial answer",
      out2.get("A-preempt") is not None
      and out2.get("A-retry", (None, None, ""))[1] is not None
      and "A-tok" in str(out2.get("A-retry", (None, None, ""))[1]),
      f"A-retry={out2.get('A-retry')}")

# 2g. spare slots: nothing is cancelled
reset_provider(3)
PROV.plan = {"A": [2.0], "B": [2.0], "U": [0.2]}
out3: dict = {}
ths = [threading.Thread(target=run_chat, args=(bg_cfg(201, limit=3), "A", out3, "A"), daemon=True),
       threading.Thread(target=run_chat, args=(bg_cfg(202, limit=3), "B", out3, "B"), daemon=True)]
for t in ths:
    t.start()
wait_until(lambda: PROV.first("acquire", "B") is not None, timeout=5)
tU3 = threading.Thread(target=run_user_with_retry,
                       args=(user_cfg(203, limit=3), "U", out3, "U"), daemon=True)
tU3.start()
for t in ths + [tU3]:
    t.join(8)
check("2g. with a free slot the user cancels nothing",
      out3.get("A", (None,))[0] == "ok" and out3.get("B", (None,))[0] == "ok"
      and out3.get("U", (None,))[0] == "ok"
      and not PROV.times("disconnect", "A") and not PROV.times("disconnect", "B"),
      f"out3={out3}")

# 2h. cancel only as much as needed: two slots, one needed -> one cancel
reset_provider(2)
PROV.plan = {"A": [2.0], "B": [30.0], "C": [0.3], "U": [0.2]}
out4: dict = {}
tA4 = threading.Thread(target=run_chat, args=(bg_cfg(301, limit=2), "A", out4, "A"), daemon=True)
tA4.start()
wait_until(lambda: PROV.first("acquire", "A") is not None, timeout=5)
time.sleep(0.3)  # B is the newest call: the one that should be cancelled
tB4 = threading.Thread(target=run_chat, args=(bg_cfg(302, limit=2), "B", out4, "B"), daemon=True)
tB4.start()
wait_until(lambda: PROV.first("acquire", "B") is not None, timeout=5)
tC4 = threading.Thread(target=run_chat, args=(bg_cfg(303, limit=2), "C", out4, "C"), daemon=True)
tC4.start()
time.sleep(0.5)
tU4 = threading.Thread(target=run_user_with_retry,
                       args=(user_cfg(304, limit=2), "U", out4, "U"), daemon=True)
tU4.start()
for t in (tA4, tB4, tC4, tU4):
    t.join(10)
check("2h. exactly one background call is cancelled (the newest), the other finishes",
      out4.get("B", (None,))[0] == "preempted"
      and out4.get("A", (None,))[0] == "ok"
      and out4.get("U", (None,))[0] == "ok"
      and out4.get("C", (None,))[0] == "ok",
      f"out4={out4}")


# --------------------------------------------------------------------------
# 4. CANCELLATION REALLY FREES THE SLOT, even for a silent stream.
# --------------------------------------------------------------------------
reset_provider(1)
PROV.plan = {"S": ["silent", 0.3], "U": [0.2]}
out5: dict = {}
tS = threading.Thread(target=run_chat, args=(bg_cfg(401), "S", out5, "S"), daemon=True)
tS.start()
check("4a0. the silent background stream is in flight",
      wait_until(lambda: PROV.first("acquire", "S") is not None, timeout=5))
time.sleep(0.5)  # the stream has emitted nothing for half a second
t_s = time.monotonic()
tU5 = threading.Thread(target=run_user_with_retry,
                       args=(user_cfg(403), "U", out5, "U"), daemon=True)
tU5.start()
tS.join(6)
tU5.join(6)
check("4a. a silent stream is still cancelled promptly",
      out5.get("S", (None,))[0] == "preempted"
      and out5["S"][2] - t_s < 3.0,
      f"S={out5.get('S')}")
check("4b. the provider released the silent stream's slot, and the user ran",
      PROV.times("disconnect", "S") and PROV.first("release", "S") is not None
      and PROV.first("release", "S") < (PROV.first("acquire", "U") or 1e18)
      and out5.get("U", (None,))[0] == "ok",
      f"S={out5.get('S')} U={out5.get('U')}")

# 4c. a provider that cannot release: exposed, and background is not
# admitted to the only slot while user-first is on.
llm_gate.PREEMPT_WAIT_S = 0.5
NP_BASE = "http://nonpreempt/v1"
end_fake = threading.Event()
fake_started = threading.Event()


def fake_noncancel(cfg_, messages, tools=None, on_delta=None, max_tokens=None):
    if cfg_.get("_priority") == "user":
        return {"content": "user ok", "reasoning": None, "tool_calls": [],
                "usage": {}}
    call_id = cfg_.get("_gate_call_id")
    llm_gate.register_cancel(call_id, lambda: None)  # cancel does nothing
    fake_started.set()
    end_fake.wait(10)
    return {"content": "late", "reasoning": None, "tool_calls": [],
            "usage": {}}


orig_request = client._chat_request
client._chat_request = fake_noncancel
np_out: dict = {}
try:
    tNP = threading.Thread(target=run_chat,
                           args=(dict(bg_cfg(501), base_url=NP_BASE,
                                     _llm_limits={NP_BASE: 1}),
                                 "NP", np_out, "NP"), daemon=True)
    tNP.start()
    fake_started.wait(5)
    tU6 = threading.Thread(target=run_chat,
                           args=(dict(user_cfg(502), base_url=NP_BASE,
                                     _llm_limits={NP_BASE: 1}),
                                 "NP", np_out, "U"), daemon=True)
    tU6.start()
    marked = wait_until(
        lambda: NP_BASE in llm_gate.snapshot()["non_preemptible"], timeout=5)
    check("4c. a provider that does not release is exposed in the snapshot",
          marked, str(llm_gate.snapshot()))
    end_fake.set()
    tNP.join(5)
    tU6.join(5)
    check("4d. the user still gets in once the background call ends",
          np_out.get("U", (None,))[0] == "ok",
          f"U={np_out.get('U')}")

    # admission: a new background request must not take the only slot now
    notes: list = []
    started: list = []

    def bg_blocked():
        c = dict(bg_cfg(503), base_url=NP_BASE, _llm_limits={NP_BASE: 1},
                 _wait_note=notes.append)
        try:
            with llm_gate.slot(c):
                started.append(time.monotonic())
                time.sleep(0.2)
        except Exception as exc:  # noqa: BLE001
            started.append(exc)

    tBG = threading.Thread(target=bg_blocked, daemon=True)
    tBG.start()
    time.sleep(1.0)
    snap = llm_gate.snapshot()
    why = [w["why"] for w in snap["waiting"] if w["chat_id"] == 503]
    check("4e. no new background work is admitted to the only slot (and it says why)",
          not started and why == ["non-preemptible"]
          and any("can't release" in n for n in notes),
          f"started={started} why={why} notes={notes}")
    # ... while a user request is admitted at once
    u_ok: list = []

    def _user_now():
        try:
            u_ok.append(client.chat(
                dict(user_cfg(504), base_url=NP_BASE,
                     _llm_limits={NP_BASE: 1}),
                [{"role": "user", "content": "x"}],
                on_delta=lambda *a: None))
        except Exception as exc:  # noqa: BLE001
            u_ok.append(exc)

    tU7 = threading.Thread(target=_user_now, daemon=True)
    tU7.start()
    check("4f. the user is admitted at once on the non-preemptible endpoint",
          wait_until(lambda: bool(u_ok), timeout=2)
          and isinstance(u_ok[0], dict) and u_ok[0].get("content") == "user ok",
          f"u_ok={u_ok}")
    llm_gate.reset_non_preemptible()
    check("4g. clearing the mark admits background work again",
          wait_until(lambda: started, timeout=5), f"started={started}")
    tBG.join(3)
finally:
    client._chat_request = orig_request
    llm_gate.PREEMPT_WAIT_S = 5.0
    llm_gate.reset_non_preemptible()


# --------------------------------------------------------------------------
# 3. REQUEUE: preemption is not a Stop or a failure.
# --------------------------------------------------------------------------
def run_turn_preempt_case(actions, stop_first=False):
    """One run_turn with a scripted client.chat; returns (events, calls)."""
    calls: list[dict] = []
    chat = store.chat_create(uid, "preempt turn", "side")
    store.events_append(chat["id"], "user_message", {"text": "hello"})
    evs: list[tuple[str, dict]] = []

    def _emit(t, p):
        # The turn's rows are stored as well as listed, so a later
        # run_turn replays them -- that is what "completed work is
        # preserved" means.
        evs.append((t, p))
        store.events_append(chat["id"], t, p)

    fake = scripted_chat_factory(calls, actions)
    orig_chat, orig_exec = client.chat, tools.execute
    client.chat = fake
    tools.execute = (lambda user_id, name, args, st, sb, cfg, cid:
                     (True, "tool out"))
    stop_ev = None
    if stop_first:
        stop_ev = threading.Event()
        stop_ev.set()
    raised = None
    try:
        cfg = dict(base_cfg_sub(), _single_attempt=True)
        if stop_ev is not None:
            cfg["_stop"] = stop_ev
        loop.run_turn(uid, chat["id"], "hello", store=store,
                      sandbox=StubSandbox(), cfg=cfg, emit=_emit,
                      gate=lambda *a: "allow")
    except llm_gate.Preempted as exc:
        raised = exc
    except Exception as exc:  # noqa: BLE001
        raised = exc
    finally:
        client.chat, tools.execute = orig_chat, orig_exec
    return chat["id"], evs, calls, raised


def ev_types(evs, *types):
    return [p for t, p in evs if t in types]


# 3a. a tool ran, then the next model call is preempted
cid3, evs3, calls3, raised3 = run_turn_preempt_case(["tool", "preempt"])
check("3a. a preempted turn raises Preempted (not Stop, not an error)",
      isinstance(raised3, llm_gate.Preempted),
      f"raised={raised3!r}")
check("3b. the preempted turn says nothing in the transcript",
      not ev_types(evs3, "assistant_message")
      and not [p for t, p in evs3 if t == "status"
               and any(w in str(p.get("text", "")).lower()
                       for w in ("preempt", "yield", "paused"))]
      and not ev_types(evs3, "error"),
      f"events={[(t, str(p)[:80]) for t, p in evs3]}")
tool_results = ev_types(evs3, "tool_result")
check("3c. completed work survives: the tool result is stored",
      len(tool_results) == 1 and tool_results[0].get("output") == "tool out",
      f"tool_results={tool_results}")

# 3d. the re-run resumes from the completed tool result
calls4: list[dict] = []
fake4 = scripted_chat_factory(calls4, ["ok"], reply="done")
orig_chat, orig_exec = client.chat, tools.execute
client.chat = fake4
tools.execute = (lambda *a: (True, "tool out"))
evs4: list[tuple[str, dict]] = []
try:
    loop.run_turn(uid, cid3, "hello", store=store, sandbox=StubSandbox(),
                  cfg=dict(base_cfg_sub(), _single_attempt=True),
                  emit=lambda t, p: evs4.append((t, p)),
                  gate=lambda *a: "allow")
finally:
    client.chat, tools.execute = orig_chat, orig_exec
replayed = calls4[0]["messages"] if calls4 else []
check("3d. the re-run replays the completed tool result instead of redoing it",
      any(m.get("role") == "tool" and "tool out" in str(m.get("content"))
          for m in replayed)
      and [p.get("text") for t, p in evs4 if t == "assistant_message"] == ["done"],
      f"replayed roles={[m.get('role') for m in replayed]}")

# 3e. repeated preemption requeues again; the third run completes
cid5, evs5, calls5, raised5 = run_turn_preempt_case(["preempt"])
cid5b, evs5b, calls5b, raised5b = run_turn_preempt_case(["preempt"])
_, evs5c, calls5c, raised5c = run_turn_preempt_case(["ok"], )
check("3e. repeated preemption requeues each time; the next run completes",
      isinstance(raised5, llm_gate.Preempted)
      and isinstance(raised5b, llm_gate.Preempted)
      and raised5c is None
      and [p.get("text") for t, p in evs5c
           if t == "assistant_message"] == ["done"],
      f"r5={raised5!r} r5b={raised5b!r} r5c={raised5c!r}")

# 3f. cancellation race: a Stop landing in the same instant wins
cid6, evs6, calls6, raised6 = run_turn_preempt_case(["preempt"], stop_first=True)
check("3f. Stop beats preemption: the turn ends Stopped, it does not requeue",
      raised6 is None
      and any(p.get("text") == "Stopped." and p.get("harness")
              for t, p in evs6 if t == "assistant_message"),
      f"raised={raised6!r} events={[(t, str(p)[:60]) for t, p in evs6]}")

# 3g. a preempted project turn requeues at the front without consuming a check
proj2 = store.project_add(uid, "preempted worker", "do it", time.time(), 3,
                          100000, manager_chat_id=store.assistant_chat(uid))
turn_cfgs: list[dict] = []
turn_calls = {"n": 0}


def scripted_run_turn(user_id, chat_id, text, *, store, sandbox, cfg, emit,
                      gate, depth=0):
    turn_cfgs.append(dict(cfg))
    turn_calls["n"] += 1
    if turn_calls["n"] == 1:
        raise llm_gate.Preempted("scripted preemption")
    return None


loop.run_turn = scripted_run_turn
try:
    eng._project_tick(store.project_get(proj2["id"]))
    ok1 = wait_until(lambda: turn_calls["n"] >= 1, timeout=5)
    time.sleep(0.8)
    p2 = store.project_get(proj2["id"])
    evs_p2 = store.events_after(proj2["chat_id"], 0)
    check("3g. a preempted project turn requeues at the front (due now, check restored)",
          ok1 and p2["status"] == "running" and p2["next_check_at"] == 0
          and p2["stint_checks"] == 0 and p2["checks"] == 0,
          f"status={p2['status']} next={p2['next_check_at']} "
          f"stint={p2['stint_checks']} checks={p2['checks']}")
    check("3h. the preempted project turn writes no error and no answer",
          not [e for e in evs_p2 if e["type"] == "error"]
          and not [e for e in evs_p2 if e["type"] == "assistant_message"],
          f"events={[(e['type'], str(e['payload'])[:60]) for e in evs_p2]}")
    eng._project_tick(store.project_get(proj2["id"]))
    check("3i. the requeued project turn runs again (same job, second attempt)",
          wait_until(lambda: turn_calls["n"] >= 2, timeout=5),
          f"turn_calls={turn_calls['n']}")
finally:
    loop.run_turn = orig_run_turn

# 3j. a preempted scheduled turn ends silently: no error event, no notify
sched_chat = store.chat_create(uid, "preempt sched", "side")
seq0 = store.events_last_seq(sched_chat["id"])
client.chat = scripted_chat_factory([], ["preempt"])
try:
    eng._run_turn(uid, sched_chat["id"], "scheduled thing", source="engine",
                  label="Scheduled task")
finally:
    client.chat = REAL_CHAT_FN
tail = store.events_after(sched_chat["id"], seq0)
check("3j. a preempted scheduled turn leaves no error in the transcript",
      not [e for e in tail if e["type"] == "error"],
      f"tail={[(e['type'], str(e['payload'])[:60]) for e in tail]}")


# 1f. the nightly pass (interest distillation, watch checks, memory
# tidy) receives the subagent endpoint, never main: _fire builds the
# settings the whole pass runs on, so stubbing _jobs captures the
# routing decision itself.
from server import feed_notifications, heartbeat, nightly  # noqa: E402
deps.engine = eng
captured_nightly: list[dict] = []
orig_jobs = nightly._jobs
orig_submit = eng.submit_user_message
orig_harvest = nightly._harvest_digest
nightly._jobs = lambda *a: captured_nightly.append(a[3]) or []  # noqa: E731
eng.submit_user_message = lambda *a, **k: None  # noqa: E731
nightly._harvest_digest = lambda *a, **k: None  # noqa: E731
try:
    nightly._fire(uid)
finally:
    nightly._jobs = orig_jobs
    eng.submit_user_message = orig_submit
    nightly._harvest_digest = orig_harvest
check("1f. nightly pass settings route to the subagent endpoint, no main fallback",
      len(captured_nightly) == 1
      and captured_nightly[0].get("base_url") == SUB
      and "_fallback" not in captured_nightly[0],
      f"captured={captured_nightly}")

# 1g. feed research (world topics + researched posts) runs on the
# subagent endpoint: feed_refresh builds its own settings.
captured_feed: list[dict] = []
from server import feed_posts, research  # noqa: E402
orig_enabled = research.enabled
orig_topics = feed_posts.derive_world_topics
orig_generate = feed_posts.generate
research.enabled = lambda: True  # noqa: E731
feed_posts.derive_world_topics = lambda *a: captured_feed.append(a[2])  # noqa: E731
feed_posts.generate = lambda *a, **k: captured_feed.append(a[2])  # noqa: E731
try:
    ok_feed = nightly.feed_refresh(store, eng, uid, wait=True)
finally:
    research.enabled = orig_enabled
    feed_posts.derive_world_topics = orig_topics
    feed_posts.generate = orig_generate
check("1g. feed research settings route to the subagent endpoint, no main fallback",
      ok_feed and len(captured_feed) == 2
      and all(c.get("base_url") == SUB and "_fallback" not in c
              for c in captured_feed),
      f"ok={ok_feed} captured={captured_feed}")

# 1h. the heartbeat tick runs on the subagent endpoint: tick routes its
# own settings (it is only ever called autonomously, from the loop).
store.memory_write(uid, "HEARTBEAT", "## Checks\nCheck the deploy\n")
calls_1h: list[dict] = []
orig_chat = client.chat


def _chat_1h(cfg, messages, tools=None, on_delta=None, **kw):
    calls_1h.append({"base_url": cfg.get("base_url"),
                     "fallback": cfg.get("_fallback")})
    return {"content": json.dumps({"notes": []})}


client.chat = _chat_1h
try:
    rc_1h = heartbeat.tick(store, eng, uid, dict(store.settings_get(uid)))
finally:
    client.chat = orig_chat
check("1h. heartbeat tick runs on the subagent endpoint, no main fallback",
      rc_1h == 0 and len(calls_1h) == 1
      and calls_1h[0]["base_url"] == SUB and not calls_1h[0]["fallback"],
      f"rc={rc_1h} calls={calls_1h}")

# 1i. the feed notification composer runs on the subagent endpoint:
# flush routes its own settings before composing.
store.feed_add(uid, "post", "T", "B",
               sources=[{"url": "https://example.com/x", "title": "x"}],
               batch_notice=True, watch_id=1)
calls_1i: list[dict] = []


def _chat_1i(cfg, messages, tools=None, on_delta=None, **kw):
    calls_1i.append({"base_url": cfg.get("base_url"),
                     "fallback": cfg.get("_fallback")})
    return {"content": json.dumps(
        {"sentences": [{"text": "hi", "items": [1]}]})}


client.chat = _chat_1i
try:
    # the notice window matures FEED_NOTIFY_BATCH_S after creation
    flushed = feed_notifications.flush(store, uid,
                                       now=time.time() + 1000)
finally:
    client.chat = orig_chat
check("1i. feed notification composer runs on the subagent endpoint, no main fallback",
      flushed and len(calls_1i) == 1
      and calls_1i[0]["base_url"] == SUB and not calls_1i[0]["fallback"],
      f"flushed={flushed} calls={calls_1i}")


# --------------------------------------------------------------------------
# 5. YIELDING IS NOT CONTENTION (wait reasons; see also 4e).
# --------------------------------------------------------------------------
# The non-preemptible waiter in 4e already proved the distinct why/note.
# The preempted turns above (3b, 3h, 3j) prove no yield chatter reaches
# any transcript.
failed = [n for n, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
sys.exit(1 if failed else 0)
