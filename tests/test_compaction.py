"""gh #49 regression: context compaction — append-only summary events,
a replay window, and the two traps the issue measured.

Pins:
  1. gh #58 semantics: the explicit opt-out (compact off) changes
     nothing and never calls the summarizer, while compact_chars=0
     ALONE no longer means off -- the token trigger folds at a
     resolved window; a caller with no resolved window (outside the
     engine's override chain) keeps the #49 char-cap semantics;
  2. over the limit -> exactly one ``summary`` event, ``covers_to`` on a
     turn boundary (the event at covers_to+1 is a non-engine user_message);
  3. the assembled context shrinks past the compaction and lands under
     the limit;
  4. the newest ~20% of the conversation (whole turns, never less than the
     live turn) stays verbatim in the windowed tail, and only the older
     remainder is summarised;
  5. pairing (trap b): the windowed replay never carries a tool result
     without its tool_call, nor a tool_call group without its results;
  6. image index (trap a): with a summary in the head, the current
     turn's image parts still ride the CURRENT user message — the naive
     prepend (summary inside the replayed list, +1 kept) glues them to
     a stale assistant message and fails this loudly;
  7. the summary payload carries the keys app.js already renders
     (text) plus covers_to;
  8. _replay is idempotent and store-reopen stable;
  9. summarizer failure -> no summary event, one status, the turn
     proceeds with the unshrunk context;
 10. chained compaction: covers_to strictly grows, the second
     summarizer call sees the first summary, replay starts from the last;
 11. cross-user isolation: compacting one chat emits nothing into the
     other user's chat on the same store;
 12. an endpoint that 400s oversized contexts succeeds after compaction
     (the terminal failure from the issue becomes one status + a reply).
 13. trap (b) at the source: a tool raising between the tool_call
     event and its result still pairs (ok=False, "no result").
 14. late enable: the covered span overflows the summarizer's own
     window -- the fold trims to budget and still recovers the turn.
 15. a cap below the agent's own skeleton: the fold still lands, the
     retired "over budget" sentence never appears, the log names the
     unreachable cap, and the turn still gets its reply.

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. Pure store + fake client.chat — no browser, no endpoint.
The fake discriminator mirrors the real call sites: run_turn passes
tools.TOOL_SCHEMAS for turn calls and None for the summarizer.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from agentcore import client, loop, fold  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class FakeClient:
    """Scripted client.chat. tools=TOOL_SCHEMAS -> a turn reply;
    tools=None -> the summarizer. Records every call's messages so the
    tests can inspect what the model actually would have received."""

    def __init__(self, turn_text="ok", summary_text="SUMMARY",
                 fail_summarizer=False, reject_over=None,
                 first_tool=None, reject_summarizer_over=None):
        self.turn_text = turn_text
        self.summary_text = summary_text
        self.fail_summarizer = fail_summarizer
        self.reject_over = reject_over  # char total over which 400s
        self.first_tool = first_tool  # scripted tool_call, 1st turn
        self.reject_summarizer_over = reject_summarizer_over
        self.turn_calls: list[list] = []
        self.summarizer_calls: list[list] = []

    @staticmethod
    def _size(messages) -> int:
        return sum(len(str(m.get("content") or ""))
                   + len(json.dumps(m.get("tool_calls") or ""))
                   for m in messages)

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        snapshot = json.loads(json.dumps(messages, default=str))
        if tools is None:
            self.summarizer_calls.append(snapshot)
            if self.fail_summarizer:
                raise client.LLMError("LLM HTTP 500: no")
            if (self.reject_summarizer_over is not None
                    and self._size(messages)
                    > self.reject_summarizer_over):
                # the fold itself blowing the model's window -- the
                # late-enable failure (gh #49)
                raise client.LLMError(
                    "LLM HTTP 400: summarizer context length exceeded")
            return {"content": self.summary_text, "reasoning": None,
                    "tool_calls": [], "usage": {"prompt_tokens": 1234,
                                                "completion_tokens": 7}}
        self.turn_calls.append(snapshot)
        if (self.reject_over is not None
                and self._size(messages) > self.reject_over):
            raise client.LLMError(
                "LLM HTTP 400: context length exceeded for this request")
        if self.first_tool is not None:
            # trap-(b) script: this turn asks for a tool; the test
            # decides whether the tool answers or raises.
            ft, self.first_tool = self.first_tool, None
            return {"content": None, "reasoning": None,
                    "tool_calls": [ft], "usage": {}}
        return {"content": self.turn_text, "reasoning": None,
                "tool_calls": [], "usage": {"prompt_tokens": 999,
                                            "completion_tokens": 3}}


class StubSandbox:
    def get_takeover(self, user_id):
        return False


tmp = Path(tempfile.mkdtemp(prefix="tb49-"))
config.UPLOAD_ROOT = str(tmp / "uploads")  # vision rows live here
store = Store(str(tmp / "t.db"))
uid = store.create_user("c1@x.io", "pass-123")
uid2 = store.create_user("c2@x.io", "pass-123")

BIG = "x" * 4000


def seed(chat_id, turns, *, tool_group_at=None, engine_at=None, start=1):
    """turns: N exchanges -> user_message, [tool_call, tool_result],
    assistant_message. tool_group_at/engine_at: turn index (1-based)
    that also gets a tool group / an engine-source user message."""
    for i in range(start, start + turns):
        if engine_at == i:
            store.events_append(chat_id, "user_message",
                                {"text": "Nightly review ran",
                                 "source": "engine"})
        store.events_append(chat_id, "user_message",
                            {"text": f"turn {i} question " + "q" * 200})
        if tool_group_at == i:
            store.events_append(chat_id, "tool_call",
                                {"call_id": f"c{i}", "name": "fs.read",
                                 "args": {"path": "/x"}})
            store.events_append(chat_id, "tool_result",
                                {"call_id": f"c{i}", "ok": True,
                                 "output": BIG})
        store.events_append(chat_id, "assistant_message",
                            {"text": f"reply {i} " + "a" * 200})


def run(chat_id, text, fake, *, compact_chars, vision="off",
        atts=None, user_id=uid, **cfg_extra):
    evs = []
    payload = {"text": text}
    if atts:
        payload["attachments"] = atts
    store.events_append(chat_id, "user_message", payload)
    def _emit(t, p):
        # mirror Engine.emit: every non-transient row persists.
        evs.append((t, p))
        store.events_append(chat_id, t, p)
    cfg = {"base_url": "http://f/v1", "api_key": "k",
           "model": "m", "policy": "standard",
           "vision": vision, "compact_chars": compact_chars,
           "timeout": 5}
    cfg.update(cfg_extra)
    try:
        loop.run_turn(user_id, chat_id, text, store=store,
                      sandbox=StubSandbox(), cfg=cfg,
                      emit=_emit,
                      gate=lambda *a: "deny")
    except client.LLMError as exc:
        # mirror engine._run_turn's broad catch: a raised turn becomes
        # an error event, which is exactly what test 12 asserts absent.
        evs.append(("error", {"text": repr(exc)[:400]}))
    return evs


def summaries(chat_id):
    return [e for e in store.events_after(chat_id, 0)
            if e["type"] == "summary"]


def png_attachment(chat_id):
    p = tmp / "uploads" / f"{uid}"
    p.mkdir(parents=True, exist_ok=True)
    img = p / "shot.png"
    Image.new("RGB", (8, 8), "white").save(img, "PNG")
    row = store.attachment_add(uid, chat_id, "shot.png", "image/png",
                               img.stat().st_size, f"{uid}/shot.png")
    return {"id": row["id"], "name": row["name"], "mime": row["mime"],
            "size": row["size"]}


orig_chat = client.chat
try:
    # 6. trap (a): image index with a summary in the head. Written
    #    first per the issue: a naive prepend fails this check.
    fake = FakeClient()
    client.chat = fake.chat
    cid = store.chat_create(uid, "trap-a")["id"]
    seed(cid, 8)
    att = png_attachment(cid)
    run(cid, "look at this screenshot", fake, compact_chars=7000,
        vision="on", atts=[att])
    sm = summaries(cid)
    msgs = fake.turn_calls[-1] if fake.turn_calls else []
    parts = next((m for m in msgs if isinstance(m.get("content"), list)),
                 None)
    ok6 = bool(sm) and parts is not None \
        and parts["content"][0].get("text") == "look at this screenshot"
    check("6 image rides the current turn with a summary head",
          ok6, f"summaries={len(sm)} target-text="
               f"{(parts['content'][0].get('text')[:40] if parts else None)}")

    # 1. gh #58 redefined the default: "off" is the explicit switch
    #    (compact_enabled), and compact_chars=0 only removes the
    #    advanced char cap. Check 1d pins the flip #49 made legal.
    fake = FakeClient()
    client.chat = fake.chat
    cid = store.chat_create(uid, "default")["id"]
    seed(cid, 10)
    replay_before, *_ = fold._replay(store, cid)
    run(cid, "hello", fake, compact_chars=0, compact_enabled=False)
    replay_after, *_ = fold._replay(store, cid)
    same = (json.dumps(replay_before)
            == json.dumps([m for m in replay_after
                           if m.get("content") != "hello"
                           and not (m["role"] == "assistant"
                                    and m.get("content") == "ok")]))
    check("1a explicit off emits no summary", not summaries(cid),
          f"n={len(summaries(cid))}")
    check("1b replay byte-identical with compaction off", same)
    check("1c summarizer never called with compaction off",
          not fake.summarizer_calls)
    fake = FakeClient()
    client.chat = fake.chat
    cid1d = store.chat_create(uid, "zero-not-off")["id"]
    # 32768 is context._DEFAULT_WINDOW -- what the engine's chain resolves
    # to when the account, the env and /models discovery all come up
    # empty. The default is in force, so compact_chars=0 folds anyway.
    # 8192 (this fixture's old number) is not a foldable window any
    # more: the system prompt plus the tool schemas alone measure ~9.4k
    # chars, so an 8192-token window cannot hold a single request -- such
    # a window now degrades (instructions trimmed, tools dropped) and
    # the smallest request still goes out instead of the turn being
    # refused. 120 turns is what it takes for history to exceed the real
    # default's own budget.
    seed(cid1d, 120)
    run(cid1d, "hello", fake, compact_chars=0, context_window=32768)
    check("1d a resolved default window still folds at 0",
          bool(summaries(cid1d)) and bool(fake.summarizer_calls),
          f"summaries={len(summaries(cid1d))}")
    fake = FakeClient()
    client.chat = fake.chat
    cid1e = store.chat_create(uid, "no-window")["id"]
    seed(cid1e, 10)
    run(cid1e, "hello", fake, compact_chars=0)
    check("1e an unresolved window keeps the #49 char-cap semantics",
          not summaries(cid1e) and not fake.summarizer_calls,
          f"summaries={len(summaries(cid1e))}")

    # 2/3/4/5/7 together: one over-limit turn. seed(30) content is
    # ~17k chars (one 4k tool result at the KEPT turn 30 so the pairing
    # check below is not vacuous); limit 8000 triggers the cut, and the
    # kept window (turns 57-60 + current + that tool group) stays under
    # it. Contract pinned: the newest ~20% of the conversation, in whole
    # turns and never less than the live turn, stays verbatim.
    fake = FakeClient()
    client.chat = fake.chat
    cid = store.chat_create(uid, "compact")["id"]
    seed(cid, 60, tool_group_at=60, engine_at=20)
    before_msgs, *_ = fold._replay(store, cid)
    before_chars = sum(len(str(m.get("content") or "")) for m in before_msgs)
    LIMIT = 8000
    evs = run(cid, "next question", fake, compact_chars=LIMIT)
    sm = summaries(cid)
    check("2a exactly one summary event", len(sm) == 1, f"n={len(sm)}")
    boundary_ok = False
    if sm:
        cov = sm[0]["payload"]["covers_to"]
        nxt = store.events_after(cid, cov)
        boundary_ok = bool(nxt) and nxt[0]["type"] == "user_message" \
            and nxt[0]["payload"].get("source") != "engine"
    check("2b covers_to lands on a turn boundary", boundary_ok,
          f"covers_to={sm[0]['payload'].get('covers_to') if sm else None}")
    check("2c engine-source user rows are never kept boundaries",
          boundary_ok)
    after_msgs, *_ = fold._replay(store, cid)
    after_chars = sum(len(str(m.get("content") or "")) for m in after_msgs)
    check("3a context shrank", after_chars < before_chars,
          f"{before_chars} -> {after_chars}")
    check("3b windowed tail is under the limit", after_chars < LIMIT,
          f"after={after_chars} limit={LIMIT}")
    tail_texts = [str(m.get("content")) for m in after_msgs]
    check("4 the newest ~20% (whole turns, here 57-60 + the live one) stays verbatim; older turns do not",
          any("turn 60 question" in t for t in tail_texts)
          and any("turn 57 question" in t for t in tail_texts)
          and not any("turn 56 question" in t for t in tail_texts))
    call_ids, tool_ids = set(), set()
    orphan = False
    for m in after_msgs:
        for tc in m.get("tool_calls") or []:
            call_ids.add(tc["id"])
        if m["role"] == "tool":
            if m["tool_call_id"] not in call_ids:
                orphan = True
            tool_ids.add(m["tool_call_id"])
    check("5 pairing holds in the windowed tail", not orphan
          and call_ids == tool_ids and len(tool_ids) > 0,
          f"calls={sorted(call_ids)} tools={sorted(tool_ids)}")
    check("7 summary payload has text + covers_to",
          bool(sm) and {"text", "covers_to"} <= set(sm[0]["payload"]),
          f"keys={sorted(sm[0]['payload']) if sm else None}")

    # 8. idempotent + reopen-stable.
    r1, *_ = fold._replay(store, cid)
    r2, *_ = fold._replay(store, cid)
    store2 = Store(str(tmp / "t.db"))
    r3, *_ = fold._replay(store2, cid)
    j = lambda ms: json.dumps(ms, sort_keys=True)  # noqa: E731
    check("8a replay idempotent", j(r1) == j(r2))
    check("8b replay stable across Store reopen", j(r1) == j(r3))

    # 9. summarizer failure: no summary, one status, context unshrunk.
    fake = FakeClient(fail_summarizer=True)
    client.chat = fake.chat
    cid9 = store.chat_create(uid, "sumfail")["id"]
    # The cap has to be one a cut CAN reach for the status to mean
    # anything: 14500 sits above the floor the fit guards (the agent's
    # own skeleton -- system prompt plus tool schemas plus the minimal
    # live turn, ~9.9k chars) and below the seeded request with its
    # schemas (~21.5k), and the tool group gives the fit a row worth
    # cutting. The old 12000 was #62-era scale: gh #58's token
    # accounting moved that floor above it, the fit's unreachable-cap
    # guard then raised the aim to the floor and nothing cut -- the
    # same vacuous cap that once made 3000 mean nothing.
    # 2026-11-30: the system prompt's perseverance paragraph raised the
    # floor past 14500 (measured: 14800 and below cut nothing; 15000 to
    # 23000 pass; 26000 is over the request). 19000 is the middle of that
    # window, so the next prompt line does not silently empty this check.
    seed(cid9, 12, tool_group_at=12)
    evs = run(cid9, "after failure", fake, compact_chars=19000)
    st = [p for t, p in evs if t == "status"]
    check("9a no summary event when summarizer fails",
          not summaries(cid9))
    # gh #62 amended 11-22: with no fold to shrink, this window walks
    # the ladder past the rows -- history, instructions, tools -- and
    # the contract is one transcript line per kind of loss, never one
    # per round and never a repeat. The old pin of a single status
    # held only while the fit refused to touch the floor; here it cut
    # three kinds and named each exactly once. The 14500 retune under
    # gh #58 moved the trigger's scale, never this expectation.
    texts = [str(p.get("text")) for p in st]
    check("9b one status per loss kind",
          len(texts) == len(set(texts))
          and any(t.startswith("Trimmed older tool output")
                  for t in texts)
          and not any("still over budget" in t for t in texts),
          f"n={len(st)} sts={[t[:40] for t in texts]}")
    check("9c turn sent unshrunk", fake.turn_calls
          and len(fake.turn_calls[0]) >= 12 * 2 + 2,
          f"turn-msg-count={len(fake.turn_calls[0]) if fake.turn_calls else 0}")

    # 10. chained compaction, own chat: more turns after the first
    #     summary push the window over the limit again; the second cut
    #     covers strictly further and folds the first summary in.
    cid10 = store.chat_create(uid, "chain")["id"]
    seed(cid10, 30)
    fake = FakeClient(summary_text="SUMMARY-1")
    client.chat = fake.chat
    run(cid10, "third question", fake, compact_chars=8000)
    sm1 = summaries(cid10)
    check("10-pre first summary exists", len(sm1) == 1, f"n={len(sm1)}")
    seed(cid10, 30, start=31)
    fake = FakeClient(summary_text="SUMMARY-2")
    client.chat = fake.chat
    run(cid10, "fourth question", fake, compact_chars=8000)
    sm2 = summaries(cid10)
    check("10a second summary chains past the first", len(sm2) == 2
          and sm2[1]["payload"]["covers_to"] > sm2[0]["payload"]["covers_to"],
          f"n={len(sm2)} covers={[s['payload']['covers_to'] for s in sm2]}")
    check("10b second summarizer call saw the first summary",
          any("SUMMARY-1" in json.dumps(c) for c in fake.summarizer_calls))
    replayed, *_ = fold._replay(store, cid10)
    check("10c replay windows from the newest summary",
          not any("turn 29 question" in str(m.get("content"))
                  for m in replayed)
          and any("turn 60 question" in str(m.get("content"))
                  for m in replayed))

    # 11. cross-user isolation.
    fake = FakeClient()
    client.chat = fake.chat
    cid_b = store.chat_create(uid2, "other")["id"]
    seed(cid_b, 4)
    before_b = len(store.events_after(cid_b, 0))
    seed(cid10, 30, start=61)
    run(cid10, "keeps compacting", fake, compact_chars=8000)
    check("11 nothing lands in the other user's chat",
          len(store.events_after(cid_b, 0)) == before_b
          and not summaries(cid_b))

    # 12. an endpoint that rejects oversized contexts recovers: its
    #     first turn call would 400 on the un-compacted ~18k context;
    #     with compaction the request it sees is the shrunk window.
    fake = FakeClient(reject_over=15000)
    client.chat = fake.chat
    cid12 = store.chat_create(uid, "recover")["id"]
    seed(cid12, 40)
    evs = run(cid12, "please answer", fake, compact_chars=8000)
    turn_size = (sum(len(str(m.get("content") or ""))
                     for m in fake.turn_calls[-1])
                 if fake.turn_calls else 10 ** 9)
    check("12 rejected-oversized turn ends in a reply, not an error",
          any(t == "assistant_message" for t, _ in evs)
          and not any(t == "error" for t, _ in evs)
          and turn_size < 15000,
          f"types={sorted({t for t, _ in evs})} turn_size={turn_size}")
    # 13. trap (b) at the source: a tool that raises between the
    #     tool_call event and its result must still pair it. Pre-fix
    #     the exception escaped run_turn and the tool_call stayed
    #     unpaired forever -- every later replay then sent an
    #     assistant tool_calls row with no tool answer.
    exec_orig = loop.tools.execute

    def boom(*a, **k):
        raise RuntimeError("boom-49")
    loop.tools.execute = boom
    fake = FakeClient(first_tool={"id": "t13", "name": "fs.read",
                                  "arguments": "{}"})
    client.chat = fake.chat
    cid13 = store.chat_create(uid, "pairfix")["id"]
    seed(cid13, 3)
    try:
        evs = run(cid13, "read the file", fake, compact_chars=0)
    finally:
        loop.tools.execute = exec_orig
    tcall = [p for t, p in evs if t == "tool_call"]
    tres = [p for t, p in evs if t == "tool_result"]
    check("13a raising tool still pairs its tool_call",
          len(tcall) == 1 and len(tres) == 1
          and tres[0]["call_id"] == tcall[0]["call_id"]
          and tres[0]["ok"] is False
          and "no result" in tres[0]["output"],
          f"calls={tcall} results={tres}")
    check("13b turn continues to a reply after the tool error",
          any(t == "assistant_message" for t, _ in evs)
          and not any(t == "error" for t, _ in evs),
          f"types={sorted({t for t, _ in evs})}")
    calls13 = {e["payload"]["call_id"]
               for e in store.events_after(cid13, 0)
               if e["type"] == "tool_call"}
    results13 = {e["payload"]["call_id"]
                 for e in store.events_after(cid13, 0)
                 if e["type"] == "tool_result"}
    check("13c stored log replays well-formed",
          calls13 == results13, f"calls={calls13} results={results13}")

    # 14. late enable on a huge chat: the covered span itself blows
    #     the summarizer's own window -- same endpoint, same 400. The
    #     fold must fit its ask inside the limit (dropping oldest
    #     whole turn-groups) or no compaction ever lands and the chat
    #     stays terminal.
    fake = FakeClient(reject_over=20000, reject_summarizer_over=7000)
    client.chat = fake.chat
    cid14 = store.chat_create(uid, "late-on")["id"]
    seed(cid14, 40)
    evs = run(cid14, "please answer", fake, compact_chars=6000)
    in_size = (FakeClient._size(fake.summarizer_calls[0])
               if fake.summarizer_calls else 10 ** 9)
    check("14a fold fits the summarizer's own window",
          bool(summaries(cid14)) and in_size < 7000,
          f"summaries={len(summaries(cid14))} in_size={in_size}")
    check("14b budgeted fold still delivers a reply",
          any(t == "assistant_message" for t, _ in evs)
          and not any(t == "error" for t, _ in evs),
          f"types={sorted({t for t, _ in evs})}")

    # 15. a cap below the agent's own skeleton. compact_chars=2000 is
    #     smaller than the system prompt plus the tool schemas (~9.4k
    #     chars), so no fold, no cut and no escalation can reach it. The
    #     gh #62 answer used to be a transcript line admitting the request
    #     went out over budget; that sentence is retired on purpose -- the
    #     cap is a trim target the operator picked, not the endpoint's
    #     bound, and the window is what the fit guarantees. This check now
    #     pins the two halves of the replacement: the user is not told
    #     about a failure that is not happening, and the operator is told
    #     in the log that the cap cannot be met.
    fake = FakeClient()
    client.chat = fake.chat
    cid15 = store.chat_create(uid, "overbudget")["id"]
    seed(cid15, 6)
    cap_logs = []

    class _Grab(logging.Handler):
        def emit(self, record):
            cap_logs.append(record.getMessage())

    _h = _Grab(level=logging.WARNING)
    _log = logging.getLogger("troubadour.agent")
    _log.addHandler(_h)
    try:
        evs = run(cid15, "still here?", fake, compact_chars=7000)
    finally:
        _log.removeHandler(_h)
    sm15 = summaries(cid15)
    sts = [p.get("text", "") for t, p in evs if t == "status"]
    check("15a fold lands despite the unreachable cap",
          len(sm15) == 1, f"n={len(sm15)}")
    check("15b no status claims a budget failure that is not happening",
          not any("over budget" in s for s in sts), f"status={sts}")
    check("15c the operator is told the cap cannot be met",
          any("smallest possible request" in m
              or "is below the agent's own prompt" in m for m in cap_logs),
          f"logs={[m[:70] for m in cap_logs][:2]}")
    check("15d the turn still gets its reply",
          any(t == "assistant_message" for t, _ in evs),
          f"types={sorted({t for t, _ in evs})}")

finally:
    client.chat = orig_chat

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}"
      + (f" -> {fails}" if fails else ""))
sys.exit(1 if fails else 0)
