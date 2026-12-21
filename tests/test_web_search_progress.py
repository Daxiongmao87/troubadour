"""Transient-empty web search and repeated-tool progress steering (ticket #248).

Expected values, written before running:

1. ddgs returning an empty list for both engines raises a retryable transient
   error instead of being reported as a clean "no results" success.
2. explicit "No results found" exceptions from both engines still return []
   (a genuine miss); an empty-list engine mixed with an explicit miss is
   treated as transient because the empty list cannot prove a real miss.
3. through tools.execute web.search, a transient empty is ok=False with a
   search-failed reason while an explicit miss remains ok=True "no results".
4. the loop repeat signature helper identifies identical call/result pairs
   (argument key order irrelevant), ignores a changed output, and signals
   exactly once when the same call/result reaches the threshold.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Fake ddgs; no
network, no server.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["TROUBADOUR_ENV_FILE"] = ""
from agentcore import client, loop, tools  # noqa: E402
try:
    from agentcore import repeat_guard  # noqa: E402
except ImportError:  # red baseline on an unpatched tree
    repeat_guard = None
from server import config, research  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


CALLS: list[str] = []
PLAN = {"text": None, "news": None}


class FakeDDGS:
    def __init__(self, timeout=None, **kw):
        self.timeout = timeout

    def _call(self, kind, query, **kw):
        CALLS.append(kind)
        val = PLAN[kind]
        if isinstance(val, Exception):
            raise val
        return val

    def text(self, query, **kw):
        return self._call("text", query, **kw)

    def news(self, query, **kw):
        return self._call("news", query, **kw)


orig_ddgs = research._ddgs
orig_search = config.SEARCH
orig_url = config.SEARCH_URL
try:
    config.SEARCH = "ddgs"
    config.SEARCH_URL = ""
    research._ddgs = lambda: FakeDDGS
    PLAN["text"] = []
    PLAN["news"] = []
    CALLS.clear()
    try:
        got = research.web_search("throttled query", limit=5)
        raised = ""
    except Exception as exc:  # noqa: BLE001
        got = None
        raised = str(exc)
    check("1. empty-list engines raise transient error, not a clean success",
          got is None and bool(raised), raised[:100])
    check("1b. the transient error names the empty/throttle cause",
          "empty" in raised.lower() and "transient" in raised.lower(), raised[:120])
    check("1c. both engines were attempted before raising",
          CALLS == ["text", "news"], CALLS)

    PLAN["text"] = RuntimeError("No results found.")
    PLAN["news"] = RuntimeError("No results found.")
    explicit = research.web_search("nothing real", limit=5)
    check("2. explicit No-results exceptions from both engines still return []",
          explicit == [], explicit)

    PLAN["text"] = []
    PLAN["news"] = RuntimeError("No results found.")
    try:
        research.web_search("mixed", limit=5)
        mixed_raised = ""
    except Exception as exc:  # noqa: BLE001
        mixed_raised = str(exc)
    check("2b. empty-list engine mixed with explicit miss is transient",
          "transient" in mixed_raised.lower(), mixed_raised[:100])

    class Web:
        web_search = staticmethod(research.web_search)

    PLAN["text"] = []
    PLAN["news"] = []
    ok_tr, out_tr = tools.execute(1, "web.search", {"query": "throttle"}, None, None,
                                  {"_web": Web}, 1)
    PLAN["text"] = RuntimeError("No results found.")
    PLAN["news"] = RuntimeError("No results found.")
    ok_ex, out_ex = tools.execute(1, "web.search", {"query": "real miss"}, None, None,
                                  {"_web": Web}, 1)
    check("3. tool boundary: transient is ok=False; explicit miss is ok=True no results",
          (not ok_tr) and "search failed" in out_tr and "transient" in out_tr
          and ok_ex and "no results for" in out_ex, f"{out_tr[:70]} | {out_ex[:70]}")
finally:
    research._ddgs = orig_ddgs
    config.SEARCH = orig_search
    config.SEARCH_URL = orig_url

sig_fn = getattr(repeat_guard, "tool_signature", None)
rec_fn = getattr(repeat_guard, "record_tool_signature", None)
seen: dict = {}
if sig_fn is None or rec_fn is None:
    check("4a. signature is stable across argument key order", False, "repeat_guard missing")
    check("4b. repeat steer signals exactly once at threshold 3", False, "repeat_guard missing")
    check("4c. a different result does not advance the repeated signature", False, "repeat_guard missing")
else:
    sig = sig_fn("web.search", {"query": "q", "news": False}, "raw", True, "same")
    sig_reordered = sig_fn("web.search", {"news": False, "query": "q"}, "raw", True, "same")
    sig_changed = sig_fn("web.search", {"query": "q", "news": False}, "raw", True, "other")
    check("4a. signature is stable across argument key order",
          sig == sig_reordered and sig != sig_changed, f"{sig[:2]}")
    states = [rec_fn(seen, sig) for _ in range(4)]
    check("4b. repeat steer signals exactly once at threshold 3",
          states == [False, False, True, False] and repeat_guard.REPEAT_STEER_AT == 3, states)
    check("4c. a different result does not advance the repeated signature",
          not rec_fn(seen, sig_changed), seen.get(sig_changed))


# 5. run_turn integration: three identical tool calls/results add one keep row
#    and the next model request carries the steering note.
import json  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402
from server.db import Store  # noqa: E402


class LoopSandbox:
    def get_takeover(self, user_id):
        return False

    def run(self, user_id, cmd, stdin=None, secrets=None):
        return {"rc": 0, "out": "same output\n", "err": ""}


def loop_repeat_case():
    with tempfile.TemporaryDirectory(prefix="tb248-") as td:
        store = Store(str(Path(td) / "repeat.db"))
        uid = store.create_user("repeat248@x.dev", "pass-123")
        store.settings_put(uid, {"base_url": "http://fake/v1", "api_key": "k",
                                 "model": "m"})
        chat = store.chat_create(uid, "repeat", "side")["id"]
        store.events_append(chat, "user_message", {"text": "list once"})
        reqs = []

        def fake_chat(cfg, messages, schemas=None, **kw):
            reqs.append(json.dumps(messages))
            n = len(reqs)
            if n <= 3:
                return {"tool_calls": [{
                    "id": f"call-{n}", "name": "fs.list",
                    "arguments": json.dumps({"path": "/x"})}]}
            return {"content": "Stopped repeating."}

        real = client.chat
        client.chat = fake_chat
        try:
            loop.run_turn(uid, chat, "list once", store=store,
                          sandbox=LoopSandbox(),
                          cfg=dict(store.settings_get(uid)),
                          emit=lambda t, p: store.events_append(chat, t, p),
                          gate=lambda *a: "allow")
        finally:
            client.chat = real
        evs = store.events_after(chat, 0)
        notes = [e for e in evs if e["type"] == "user_message"
                 and e["payload"].get("source") == "engine"
                 and "no progress" in e["payload"].get("text", "")]
        results = [e for e in evs if e["type"] == "tool_result"]
        final = evs[-1]
        store._conn.close()
        return (len(reqs) == 4 and len(notes) == 1
                and notes[0]["payload"].get("keep") is True
                and len(results) == 3 and all(r["payload"].get("ok") for r in results)
                and "[harness note]" in reqs[3]
                and final["type"] == "assistant_message"
                and final["payload"].get("text") == "Stopped repeating.")


repeat_ok = loop_repeat_case()
check("5. run_turn steers once after 3 identical tool results and keeps the note",
      repeat_ok)

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
