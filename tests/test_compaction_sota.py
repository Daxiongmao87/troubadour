"""Compaction keeps the newest 20% verbatim and summarises only the oldest 80%, well.

Expected values, written before running (the owner's live summary: 1,468 characters for
118 messages, only environment notes, cut off mid-sentence, 9x smaller than the one before it):

PARETO SPLIT
 1. the unsummarised conversation is split by size: the newest ~20% (whole turns, never less than
    the live turn) stays word for word; the summariser is shown the older ~80% and NONE of the tail
 2. when even the live turn alone is bigger than 20%, only the live turn is kept (never eaten)

THE SUMMARY (structure, as Claude Code's and Factory's evaluations favour)
 3. the first fold asks for the seven sections (intent; decisions and constraints; work done and
    state; files/commands/identifiers; errors and fixes; open questions and pending tasks; where it
    left off with a verbatim next-step quote) with a scratchpad that is discarded
 4. the stored text is the <summary> only: no <analysis>, no tags
 5. a fold over an existing summary UPDATES it (anchored merge): the update prompt, the old memory
    as the head, only the newly covered span as new input, and "keep every still-true fact"
 6. a summary that was cut off before it closed is never stored: one retry with twice the room;
    a second cut-off stores nothing and the turn still gets its reply
 7. the summariser's request carries headroom beyond the summary (scratchpad, reasoning), and the
    summary's own ceiling is large (12,288 tokens on a big window), not 2,048

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, loop, summary  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


class Fake:
    """tools=None -> the summariser (scripted replies); otherwise a plain reply."""

    def __init__(self, replies=None):
        self.replies = list(replies or [])
        self.calls: list[tuple[list, dict]] = []

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        if tools is None:
            self.calls.append((json.loads(json.dumps(messages, default=str)), kw))
            r = self.replies.pop(0) if self.replies else \
                "<analysis>ok</analysis><summary>## 1. Intent\nthe memory</summary>"
            if isinstance(r, tuple):
                return {"content": r[0], "finish_reason": r[1], "reasoning": None, "tool_calls": [], "usage": {}}
            return {"content": r, "finish_reason": "stop", "reasoning": None, "tool_calls": [], "usage": {}}
        return {"content": "ok", "reasoning": None, "tool_calls": [], "usage": {}}


class Sandbox:
    def get_takeover(self, u):
        return False


tmp = Path(tempfile.mkdtemp(prefix="tbsota-"))
config.UPLOAD_ROOT = str(tmp / "up")
store = Store(str(tmp / "d.db"))
uid = store.create_user("s@e.dev", "pass-123")


def seed(chat, turns, start=1, size=400):
    for i in range(start, start + turns):
        store.events_append(chat, "user_message", {"text": f"turn {i} question " + "q" * size})
        store.events_append(chat, "assistant_message", {"text": f"reply {i} " + "a" * size})


def run(chat, text, fake, **cfg_extra):
    evs = []
    store.events_append(chat, "user_message", {"text": text})

    def emit(t, p):
        evs.append((t, p))
        store.events_append(chat, t, p)
    cfg = {"base_url": "http://f/v1", "api_key": "k", "model": "m", "policy": "standard", "vision": "off",
           "compact_chars": 40000, "timeout": 5}
    cfg.update(cfg_extra)
    client.chat = fake.chat
    loop.run_turn(uid, chat, text, store=store, sandbox=Sandbox(), cfg=cfg, emit=emit, gate=lambda *a: "deny")
    return evs


def sums(chat):
    return [e for e in store.events_after(chat, 0) if e["type"] == "summary"]


def flat(msgs):
    return " ".join(str(m.get("content") or "") for m in msgs)


# 1 + 3 + 4
c1 = store.chat_create(uid, "pareto")["id"]
seed(c1, 40)
f1 = Fake(["<analysis>scratch</analysis>\n<summary>\n## 1. Intent\nship it\n## 7. Where it left off\nnext</summary>"])
run(c1, "and now?", f1)
ask, kw = f1.calls[0]
asked = flat(ask)
sm = sums(c1)
tail_start = sm[0]["payload"]["covers_to"] + 1 if sm else 0
kept = [e for e in store.events_after(c1, sm[0]["payload"]["covers_to"]) if e["type"] in ("user_message", "assistant_message")] if sm else []
kept_chars = sum(len(json.dumps(e["payload"])) for e in kept)
total_chars = sum(len(json.dumps(e["payload"])) for e in store.events_after(c1, 0) if e["type"] in ("user_message", "assistant_message"))
older_turns_seen = all(f"turn {i} question" in asked for i in (1, 5))
tail_turns_in_ask = [i for i in range(1, 41) if f"turn {i} question" in asked and i >= 34]
check("1. the tail (about the newest 20%) is word for word and the summariser sees only the older part",
      bool(sm) and 0.10 <= kept_chars / total_chars <= 0.25 and older_turns_seen and not tail_turns_in_ask
      and "and now?" not in asked,
      f"kept {kept_chars}/{total_chars} = {kept_chars / total_chars:.2f}; tail turns in ask: {tail_turns_in_ask}")
sysmsg = ask[0]["content"]
check("3. the first fold asks for the seven sections, a discarded scratchpad, and a verbatim next-step quote",
      all(w in sysmsg for w in ("Intent", "Decisions and constraints", "Work done and current state",
                                "Files, commands and identifiers", "Errors and fixes",
                                "Open questions and pending tasks", "Where it left off"))
      and "<analysis>" in sysmsg and "<summary>" in sysmsg and "verbatim" in sysmsg
      and "CURRENT MEMORY" not in sysmsg, sysmsg[:80])
stored = sm[0]["payload"]["text"] if sm else ""
check("4. the stored text is the summary only", "scratch" not in stored and "<summary>" not in stored
      and stored.startswith("## 1. Intent"), stored[:60])

# 5: a second fold updates
seed(c1, 40, start=41)
f2 = Fake(["<summary>## 1. Intent\nship it, then audit</summary>"])
run(c1, "and then?", f2)
ask2, _ = f2.calls[0]
sys2 = ask2[0]["content"]
asked2 = flat(ask2)
check("5. a second fold UPDATES the memory: update prompt, old memory as head, only the new span",
      "CURRENT MEMORY" in sys2 and "keep every still-true fact" in sys2
      and ask2[1]["content"].startswith(summary._SUMMARY_PREFIX) and "ship it" in ask2[1]["content"]
      and "turn 41 question" in asked2 and "turn 5 question" not in asked2
      and "Update the current memory" in ask2[-1]["content"], sys2[:60])

# 2: the live turn alone is bigger than 20%
c2 = store.chat_create(uid, "live")["id"]
seed(c2, 6, size=200)
f3 = Fake()
run(c2, "x" * 6000, f3, compact_chars=12000)
sm2 = sums(c2)
live_rows = [e for e in store.events_after(c2, sm2[0]["payload"]["covers_to"]) if e["type"] == "user_message"] if sm2 else []
check("2. a live turn bigger than 20% is kept alone, never eaten",
      bool(sm2) and len(live_rows) == 1 and len(live_rows[0]["payload"]["text"]) == 6000, f"rows={len(live_rows)}")

# 6: cut off, retried, then refused
c3 = store.chat_create(uid, "cut")["id"]
seed(c3, 30)
f4 = Fake([("<analysis>long thinking...", "length"), "<summary>## 1. Intent\ncomplete</summary>"])
run(c3, "go", f4, compact_chars=30000)
rooms = [kw.get("max_tokens") for _, kw in f4.calls]
check("6a. cut off once, retried with twice the room, then stored",
      len(f4.calls) == 2 and rooms[1] == 2 * rooms[0] and sums(c3) and "complete" in sums(c3)[0]["payload"]["text"],
      f"calls={len(f4.calls)} rooms={rooms}")
c4 = store.chat_create(uid, "cut2")["id"]
seed(c4, 30)
f5 = Fake([("<summary>## 1. Intent\nends mid sent", "length"), ("<summary>## 1. Intent\nstill cut", "length")])
evs = run(c4, "go", f5, compact_chars=30000)
check("6b. cut off twice: nothing is stored and the turn still replies",
      not sums(c4) and any(t == "assistant_message" for t, _ in evs), f"calls={len(f5.calls)}")

# 7: headroom and the ceiling
c5 = store.chat_create(uid, "room")["id"]
seed(c5, 30)
f6 = Fake()
run(c5, "go", f6, context_window=262144, token_ratio=3.4, compact_chars=0, max_output_tokens=2000, compact_margin_tokens=500)
big = [kw.get("max_tokens") for _, kw in f6.calls]
check("7. on a 262k window the summary may be 12,288 tokens and the request adds headroom for the scratchpad",
      summary._summary_tokens({"context_window": 262144}) == 12288 and (not big or big[0] == 12288 + summary._SUMMARY_HEADROOM_TOKENS),
      f"cap={summary._summary_tokens({'context_window': 262144})} request={big[:1]}")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
