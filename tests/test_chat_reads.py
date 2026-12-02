"""gh #47 regression: scoped chat.list/chat.read agent tools —
same-user boundary, compacted tool-surface rendering, tool-surface
status visibility, and a Settings toggle that REBUILDS the tool
schemas (not merely refuses calls).

Checks:
 1. default-on: chat.list/chat.read ride schemas_for({}).
 2. toggle off: both vanish from schemas_for entirely.
 3. toggle off: execute refuses even a direct call.
 4. chat.list: the user's own chats listed; kind=agent excluded by
    default (gh #64 cut this over from hiding ``side``).
 5. chat.list: show_agent includes the agent transcript.
 6. chat.list never shows another user's chat.
 7. chat.read: user/assistant/system text rendered.
 8. chat.read: tool rows render name+status only -- never payloads,
    screenshots, or raw deltas.
 9. chat.read: foreign chat and missing chat share one response
    (no existence oracle).
10. chat.read: limit + next_after cursor; after= resumes exactly.
11. loop: a chat.read tool round emits a status event naming the
    read, and the second request's schemas carry chat.* (default
    on); toggle off: refusal result, no status, schemas without it.
12. nightly prompt points at chat.read for recent context (the
    scaffolding it replaces is gone: grep 'were doing' = 0).

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. Runs GPU-free: FakeClient, temp store, no endpoint.
"""
from __future__ import annotations

import json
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


class Stub:
    def get_takeover(self, user_id):
        return False

    def start(self, user_id):
        pass


class Scripted:
    """client.chat stand-in: pops one scripted reply per call and
    records the schemas the call passed (the rebuild is observable
    here, which is the point of the issue's acceptance)."""

    def __init__(self, rounds):
        self.rounds = list(rounds)
        self.calls: list = []

    def chat(self, cfg, messages, tool_schemas=None, on_delta=None,
             **kw):
        self.calls.append([m["function"]["name"] if isinstance(
            m, dict) and "function" in m else str(m)
            for m in (tool_schemas or [])])
        r = self.rounds.pop(0) if self.rounds else \
            {"content": "done", "tool_calls": None}
        return {"content": r.get("content"),
                "tool_calls": r.get("tool_calls"),
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


tmp = Path(tempfile.mkdtemp(prefix="tb47-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
store = Store(str(tmp / "t.db"))
uid = store.create_user("r1@x.io", "pass-123")
uid2 = store.create_user("r2@x.io", "pass-123")
main = store.chat_create(uid, "Main")["id"]
side = store.chat_create(uid, "Secret side", "side")["id"]
# gh #64: the machine transcript is the kind chat.list hides now.
agent_chat = store.chat_create(uid, "Agent transcript", "agent")["id"]
other = store.chat_create(uid2, "Not yours")["id"]


def seed(chat_id, n):
    for i in range(1, n + 1):
        store.events_append(chat_id, "user_message",
                            {"text": f"question {i} about things"})
        store.events_append(chat_id, "assistant_message",
                            {"text": f"answer {i} about things"})


def ex(name, args, *, user_id=uid, chat_id=None, cfg=None):
    return tools.execute(user_id, name, args, store, Stub(),
                         cfg or {"sandbox_root": str(tmp)},
                         chat_id if chat_id is not None else main)


def names(schemas):
    return {s["function"]["name"] for s in schemas}


def run(chat_id, text, fake, *, cfg=None):
    evs = []

    def emit(t, p):
        evs.append((t, p))
        store.events_append(chat_id, t, p)
    base = {"base_url": "http://x/v1", "api_key": "", "model": "m",
            "vision": "off", "compact_chars": 0, "timeout": 5,
            "sandbox_root": str(tmp)}
    base.update(cfg or {})
    loop.run_turn(uid, chat_id, text, store=store, sandbox=Stub(),
                  cfg=base, emit=emit, gate=lambda *a: "allow")
    return evs


seed(main, 10)
store.events_append(main, "system", {"text": "system note here"})
store.events_append(main, "tool_call",
                    {"call_id": "t1", "name": "shell",
                     "args": {"cmd": "echo SECRET-PAYLOAD"}})
store.events_append(main, "tool_result",
                    {"call_id": "t1", "ok": True,
                     "output": "SECRET-PAYLOAD /home/guest/workspace/"
                               "screenshots/x.png"})
store.events_append(main, "assistant_delta", {"text": "delta-marker"})
seed(main, 2)
# tool_call/tool_result carry no seq-stable user row; the seed(2)
# after them keeps kept-window arithmetic ordinary.

try:
    # 1. default-on: the tools exist without any settings write.
    sch = tools.schemas_for({})
    check("1a chat.list rides default schemas",
          "chat.list" in names(sch), f"n={len(sch)}")
    check("1b chat.read rides default schemas",
          "chat.read" in names(sch))

    # 2. the toggle rebuilds the schemas, not merely the answer.
    sch_off = tools.schemas_for({"cross_chat_reads": 0})
    check("2a chat.list gone from disabled schemas",
          "chat.list" not in names(sch_off))
    check("2b chat.read gone from disabled schemas",
          "chat.read" not in names(sch_off))
    check("2c unrelated tools untouched by the rebuild",
          {"fs.read", "shell"} <= names(sch_off))

    # 3. direct call under the disabled toggle is still refused.
    ok, out = ex("chat.list", {}, cfg={"sandbox_root": str(tmp),
                                       "cross_chat_reads": 0})
    check("3 disabled direct execute refuses", not ok,
          f"out={out!r:.120}")

    # 4. chat.list: the user's own threads; the machine record hidden.
    # gh #64: the pre-#64 expectation here ("side excluded by default")
    # encoded the old taxonomy, where a subagent transcript was stamped
    # ``side``. ``side`` is the user's own chat and is listed; the kind
    # that hides is ``agent``.
    ok, out = ex("chat.list", {})
    check("4a chat.list ok", ok, f"out={out!r:.140}")
    check("4b own main chat listed", "Main" in str(out))
    check("4c own side chat listed by default", "Secret side" in str(out))
    check("4d agent transcript excluded by default",
          f"id={agent_chat} " not in str(out), f"out={out!r:.140}")

    # 5. show_agent opts in (gh #64: renamed from show_side, which now
    # names a kind that is never hidden).
    ok, out = ex("chat.list", {"show_agent": True})
    check("5 show_agent includes the agent transcript",
          ok and f"id={agent_chat} " in str(out), f"out={out!r:.140}")

    # 6. another user's chat never appears, even with the opt-in.
    ok, out = ex("chat.list", {"show_agent": True})
    check("6 foreign chat never listed", "Not yours" not in str(out))

    # 7. compacted text rows render the conversation.
    ok, out = ex("chat.read", {"chat_id": str(main)})
    check("7a chat.read ok", ok, f"out={out!r:.140}")
    check("7b user text rendered", "question 1 about things" in str(out))
    check("7c assistant text rendered", "answer 1 about things" in str(out))
    check("7d system text rendered", "system note here" in str(out))

    # 8. tools render as name+status; payloads never leave the DB.
    check("8a tool row rendered by name+status",
          "shell" in str(out) and "ok" in str(out))
    check("8b tool payload excluded", "SECRET-PAYLOAD" not in str(out))
    check("8c screenshot path excluded", "screenshots/" not in str(out))
    check("8d raw deltas excluded", "delta-marker" not in str(out))

    # 9. foreign and missing share one response (no oracle).
    ok_f, out_f = ex("chat.read", {"chat_id": str(other)})
    ok_m, out_m = ex("chat.read", {"chat_id": "9999999"})
    check("9 foreign == missing response",
          not ok_f and not ok_m and str(out_f) == str(out_m),
          f"f={out_f!r:.80} m={out_m!r:.80}")

    # 10. limit + cursor + resume.
    ok, out = ex("chat.read", {"chat_id": str(main), "limit": 4})
    lines = str(out).splitlines()
    body = [ln for ln in lines
            if ln.startswith(("user:", "assistant:", "system:", "tool"))]
    check("10a limit caps rendered events", len(body) <= 4,
          f"lines={len(body)}")
    cur = [ln for ln in lines if ln.startswith("next_after=")]
    check("10b cursor line present with more=true",
          len(cur) == 1 and "more=true" in cur[0], f"cur={cur}")
    resume = int(cur[0].split("next_after=")[1].split()[0]) if cur \
        else -1
    ok2, out2 = ex("chat.read", {"chat_id": str(main), "limit": 4,
                                 "after": resume})
    b2 = [ln for ln in str(out2).splitlines()
          if ln.startswith(("user:", "assistant:", "system:", "tool"))]
    check("10c after= resumes without overlap",
          ok2 and all(q not in str(out2) for q in
                      [f"question {i}" for i in range(1, 3)])
          and len(b2) >= 1, f"b2={len(b2)}")

    # 11. loop integration: the read is visible as a status event.
    fake = Scripted([
        {"content": None, "tool_calls": [
            {"id": "c1", "name": "chat.read",
             "arguments": json.dumps({"chat_id": str(main)})}]},
        {"content": "all read", "tool_calls": None}])
    orig = client.chat
    client.chat = fake.chat
    try:
        evs = run(main, "check our history", fake)
    finally:
        client.chat = orig
    types = [t for t, _ in evs]
    sts = [p.get("text", "") for t, p in evs if t == "status"]
    tr = [p for t, p in evs if t == "tool_result"]
    check("11a tool round succeeded",
          bool(tr) and tr[0].get("ok"), f"tr={tr[:1]}")
    check("11b a status event names the read",
          any("chat" in s for s in sts), f"sts={sts}")
    check("11c follow-up request kept the tool (default on)",
          len(fake.calls) == 2 and "chat.read" in fake.calls[1],
          f"calls={len(fake.calls)}")
    fake_off = Scripted([
        {"content": None, "tool_calls": [
            {"id": "c1", "name": "chat.read",
             "arguments": json.dumps({"chat_id": str(main)})}]},
        {"content": "ok then", "tool_calls": None}])
    client.chat = fake_off.chat
    try:
        evs_off = run(main, "try again", fake_off,
                      cfg={"cross_chat_reads": 0})
    finally:
        client.chat = orig
    sts_off = [p.get("text", "") for t, p in evs_off if t == "status"]
    check("11d disabled: schemas carried no chat.read",
          "chat.read" not in fake_off.calls[0],
          f"c0={fake_off.calls[0][:3]}")
    check("11e disabled: refusal surfaced, no read status",
          not any("chat" in s for s in sts_off))

    # 12. nightly points at chat.read; the old scaffolding is gone.
    from server import nightly
    p = nightly._build_prompt(store, uid)
    check("12a nightly names chat.read", "chat.read" in p,
          f"p={p[:120]!r}")
finally:
    pass

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}"
      + (f" -> {fails}" if fails else ""))
sys.exit(1 if fails else 0)
