"""Guarantee: no turn is ever refused.

The refusal contract (gh #62) said a window too small for the agent's own
skeleton -- system prompt plus tool schemas -- ends the turn with an
error and no request. That is a dead turn for an operator who can only
change a Settings value, and it made the compaction story two-track:
"fits by trimming" versus "refused as unservable". It is now one ladder:
fold history, trim tool output/images, elide the summary head, elide the
system rows, drop the tool schemas -- and if even that measures over
the target, send anyway and say the request went out.

This file pins the four ends of that contract:

  1. a tiny window whose budget is exceeded by the agent's own skeleton
     still sends -- the stubbed LLM is called, and no emitted status or
     error text carries the retired refusal language;
  2. the degrade is loud: at least one of the three new loss kinds is
     named in the transcript, in the same register as the fold;
  3. a normal window with an oversized tool round is unaffected: the
     fit's history path still trims, the reply is delivered, and none of
     the new degrade strings appear;
  4. a request that already fits emits no fit or degrade statuses at
     all.

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. Pure store + fake client.chat; no network, no browser.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, loop, tools  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class _LogCapture(logging.Handler):
    """The refusal's log line is the one number worth reading back."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


LOGS = _LogCapture()
AGENT_LOG = logging.getLogger("troubadour.agent")
AGENT_LOG.addHandler(LOGS)
AGENT_LOG.setLevel(logging.INFO)
AGENT_LOG.propagate = False


class ToolEndpoint:
    """Scripted endpoint: `rounds` tool calls, then a reply.

    Every turn array is recorded so "the request went out" is a measured
    claim. A turn call is recorded only when the request reaches the
    endpoint.
    """

    def __init__(self, *, rounds=0, chunk="T" * 5800, prompt_tokens=1000,
                 summary_text="SUMMARY"):
        self.rounds = rounds
        self.chunk = chunk
        self.prompt_tokens = prompt_tokens
        self.summary_text = summary_text
        TOOL_OUT[0] = chunk
        self.turn_calls: list[list] = []
        self.summarizer_calls: list[list] = []

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        snapshot = json.loads(json.dumps(messages, default=str))
        if tools is None:
            self.summarizer_calls.append(snapshot)
            return {"content": self.summary_text, "reasoning": None,
                    "tool_calls": [], "usage": {"prompt_tokens": 1000}}
        self.turn_calls.append(snapshot)
        if len(self.turn_calls) <= self.rounds:
            return {"content": None, "reasoning": None,
                    "tool_calls": [{"id": f"r{len(self.turn_calls)}",
                                    "name": "fs.read",
                                    "arguments": '{"path":"/big"}'}],
                    "usage": {"prompt_tokens": self.prompt_tokens}}
        return {"content": "done", "reasoning": None, "tool_calls": [],
                "usage": {"prompt_tokens": self.prompt_tokens}}


class StubSandbox:
    def get_takeover(self, user_id):
        return False


tmp = Path(tempfile.mkdtemp(prefix="tbguar-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
store = Store(str(tmp / "t.db"))

BIG_OUT = "T" * 5800
orig_chat = client.chat
orig_execute = tools.execute
TOOL_OUT = [BIG_OUT]


def big_tool(user_id, name, args, store, sandbox, cfg, chat_id):
    return True, TOOL_OUT[0]


tools.execute = big_tool


def new_user(email):
    return store.create_user(email, "pass-123")


def seed(chat_id, turns, *, start=1, size=180):
    for i in range(start, start + turns):
        store.events_append(chat_id, "user_message",
                            {"text": f"turn {i} question " + "q" * size})
        store.events_append(chat_id, "assistant_message",
                            {"text": f"reply {i} " + "a" * size})


def run(user_id, chat_id, text, endpoint, **cfg_extra):
    evs = []
    store.events_append(chat_id, "user_message", {"text": text})

    def _emit(t, p):
        evs.append((t, p))
        store.events_append(chat_id, t, p)

    cfg = {"base_url": "http://f/v1", "api_key": "k", "model": "m",
           "policy": "standard", "vision": "off", "compact_chars": 0,
           "timeout": 5}
    cfg.update(cfg_extra)
    try:
        loop.run_turn(user_id, chat_id, text, store=store,
                      sandbox=StubSandbox(), cfg=cfg, emit=_emit,
                      gate=lambda *a: "deny")
    except client.LLMError as exc:
        # mirror engine._run_turn's broad catch: the turn's failures are
        # carried as an error event, which is what the checks read.
        evs.append(("error", {"text": repr(exc)[:300]}))
    return evs


def statuses(evs):
    return [str(p.get("text", "")) for t, p in evs if t == "status"]


def errors(evs):
    return [str(p.get("text", "")) for t, p in evs if t == "error"]


# The retired refusal language: the error the window used to raise when
# the skeleton alone exceeded the budget. Nobody may emit it anymore.
RETIRED_REFUSAL = (
    "Raise the context window",
    "smaller than the agent's own instructions",
)
# The three degrade kinds the ladder may name: lost older history (the
# fold summary head), the agent's own instructions, the tool schemas.
NEW_DEGRADE = (
    "summary of older history",
    "agent's own instructions",
    "without tool definitions",
)
# The fit's ordinary history-trim status, unchanged by the guarantee.
LIVE_TOOL_TRIM = "Trimmed earlier tool results from this turn"
FIT_LOSS = ("Removed images", "Trimmed older tool output", LIVE_TOOL_TRIM,
            "Shortened older conversation rows", "Shortened the current request",
            "The remaining request exceeds")

try:
    # 1+2. A window below the skeleton floor: the request cannot be
    # made to fit by any cut, so nothing may refuse the turn -- the
    # request goes out and the loss is named. 4096 - 500 - 200 = 3396
    # tokens of budget against a skeleton of 29 tool schemas plus the
    # system prompt (9405 chars = 4702 tokens at ratio 2.0).
    uid = new_user("tiny@x.io")
    ep = ToolEndpoint(rounds=0)
    client.chat = ep.chat
    cid = store.chat_create(uid, "tiny")["id"]
    seed(cid, 6, size=2000)
    evs = run(uid, cid, "hi", ep, context_window=4096, token_ratio=2.0,
              max_output_tokens=500, compact_margin_tokens=200)
    sts = statuses(evs)
    errs = errors(evs)
    check("1 tiny window: the request reaches the endpoint",
          len(ep.turn_calls) >= 1
          and not any(r in s for s in sts + errs for r in RETIRED_REFUSAL),
          f"turn_calls={len(ep.turn_calls)} errs={errs[:1]}")
    check("2 the degrade is loud: a new loss kind is named",
          any(any(sub in s for sub in NEW_DEGRADE) for s in sts),
          f"sts={sts[:3]}")

    # 3. Control, both now and after the guarantee: a normal window with
    # an oversized tool round still sends, the ordinary history-trim
    # status still fires, and no degrade string appears. 16000 - 1000 -
    # 500 = 14500 tokens of budget; the live turn is 4 tool rounds of
    # 5800-char results, so the fit has to trim before the request fits.
    uid = new_user("room@x.io")
    ep = ToolEndpoint(rounds=4, chunk=BIG_OUT)
    client.chat = ep.chat
    cid = store.chat_create(uid, "room")["id"]
    seed(cid, 8, size=1800)
    evs = run(uid, cid, "keep going", ep, context_window=16000,
              token_ratio=2.0, max_output_tokens=1000,
              compact_margin_tokens=500)
    sts = statuses(evs)
    errs = errors(evs)
    check("3 normal window: the trimmed history still sends",
          len(ep.turn_calls) >= 1
          and any(t == "assistant_message" and p.get("text") == "done"
                  for t, p in evs)
          and not errs,
          f"calls={len(ep.turn_calls)} types={sorted({t for t, _ in evs})}")
    check("3b the live-tool trim status names the actual loss",
          any(LIVE_TOOL_TRIM in s for s in sts), f"sts={sts}")
    check("3c no degrade string appears on the normal path",
          not any(any(sub in s for sub in NEW_DEGRADE) for s in sts),
          f"sts={sts[:2]}")

    # 4. Control: a request that already fits emits no fit or degrade
    # statuses at all.
    uid = new_user("fits@x.io")
    ep = ToolEndpoint(rounds=0)
    client.chat = ep.chat
    cid = store.chat_create(uid, "fits")["id"]
    seed(cid, 2)
    evs = run(uid, cid, "hello", ep, context_window=16000,
              token_ratio=2.0, max_output_tokens=1000,
              compact_margin_tokens=500)
    sts = statuses(evs)
    check("4 an under-budget request emits no fit or degrade status",
          not any(any(sub in s for sub in (*FIT_LOSS, *NEW_DEGRADE))
                  for s in sts),
          f"sts={sts[:2]}")

finally:
    tools.execute = orig_execute
    client.chat = orig_chat

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}"
      + (f" -> {fails}" if fails else ""))
sys.exit(1 if fails else 0)
