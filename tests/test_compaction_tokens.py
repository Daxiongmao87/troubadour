"""gh #58 regression: the compaction trigger counts TOKENS and is
re-checked INSIDE the tool-round loop, so the fold can fire in the one
situation where the window is actually exceeded -- mid-turn.

The three production deaths (chats 13/405/925: 4/5/67 tool rounds
already landed when the endpoint 400'd context_length) are replayed as
synthetic fixtures at the measured ~3.0-3.4 chars/token; each must now
survive with a delivered reply.

Pins:
  1. calibration: a real usage.prompt_tokens frame records a ratio
     sample on the account+model; no samples means the pessimistic
     2.0, which triggers earlier than a calibrated 3.2; the store's
     EMA converges and clamps at both ends.
  2. THE DECISIVE ONE: an under-budget turn whose tool rounds alone
     cross the budget folds mid-turn (proactive gate inside the
     loop) and delivers a reply -- every array the fake saw stayed
     under its reject threshold.
  3. the three production shapes survive: one status, the fold, a
     delivered reply, covers_to on a human user_message boundary, and
     tool-call pairing intact in the array that went out (trap b).
  4. reactive recovery: a deliberately wrong ratio lets an oversized
     request reach the endpoint; the context-length 400 forces ONE
     fold and the resend succeeds; a second failure still raises and
     can never loop.
  5. the diagnostics a fold produces (tokens, ratio, window, where the
     window came from) go to the log, never to the transcript, which
     gets one quiet sentence (gh #60); the chain itself (account ->
     env -> discovery -> default) is pinned in
     tests/test_settings_window.py.
  6. compact_enabled=false still means off on the new path.
  7. the log the diagnostics moved to is actually configured: the
     default level is INFO and the root logger has a handler, or every
     line above would be swallowed at WARNING.
  8. gh #62: a fold that cannot shrink is not a fold. The summariser's
     OUTPUT is bounded (max_tokens, plus a character clamp on what gets
     stored), the candidate is measured before its row lands, and the
     cut escalates only while going deeper still helps. gh #62 went
     further down the same road: when the agent's own skeleton -- system
     prompt plus tool schemas -- is bigger than the window, the turn is
     refused at entry with the setting named, because a fold, a
     summariser call and a 400 all buy the same nothing. Checks
     8d/8e/8f pin that, including the absence of the "still over
     budget" sentence gh #62 retired.

Script-style like tests/test_compaction.py: PASS/FAIL per check, exit
non-zero on any FAIL. Pure store + fake client.chat; no network, no
browser.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, loop, context, tools, prompts  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class _LogCapture(logging.Handler):
    """gh #60: the measurements a fold made have to exist somewhere
    once they stop riding the transcript, so the suite reads them back
    off the logger instead of off the status text."""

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
    """Scripted endpoint with a hard char ceiling.

    Emits one tool_call per call while the script lasts, then a plain
    reply; 400s context_length on any turn call whose message array
    exceeds reject_over (FakeClient-sized: content + serialized
    tool_calls). Records every turn array so "never sent oversized" is
    a measured claim, not a hoped-for one.
    """

    def __init__(self, *, rounds=8, chunk="T" * 5800, reject_over=None,
                 prompt_tokens=4000, always_reject=False,
                 summary_text="SUMMARY"):
        self.rounds = rounds
        self.chunk = chunk
        self.reject_over = reject_over
        self.prompt_tokens = prompt_tokens
        self.always_reject = always_reject
        self.summary_text = summary_text
        TOOL_OUT[0] = chunk  # the stub's tool_result body
        self.turn_calls: list[list] = []
        self.summarizer_calls: list[list] = []
        # gh #62: whether the fold ASKED for a bounded summary is a
        # property of the request, so the fake has to keep the kwargs.
        self.summarizer_kw: list[dict] = []
        self.context_400s = 0

    @staticmethod
    def _size(messages) -> int:
        return sum(len(str(m.get("content") or ""))
                   + len(json.dumps(m.get("tool_calls") or ""))
                   for m in messages)

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        snapshot = json.loads(json.dumps(messages, default=str))
        if tools is None:
            self.summarizer_calls.append(snapshot)
            self.summarizer_kw.append(dict(kw))
            return {"content": self.summary_text, "reasoning": None,
                    "tool_calls": [], "usage": {"prompt_tokens": 1000}}
        self.turn_calls.append(snapshot)
        size = self._size(snapshot)
        if (self.reject_over is not None
                and (self.always_reject or size > self.reject_over)):
            self.context_400s += 1
            raise client.LLMError(
                "LLM HTTP 400: This model's context length was "
                "exceeded (prompt is too many tokens)")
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


tmp = Path(tempfile.mkdtemp(prefix="tb58-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
store = Store(str(tmp / "t.db"))

BIG_OUT = "T" * 5800
orig_chat = client.chat
orig_execute = tools.execute
# One tool-output stub for every scripted run; grow_case sets the
# chunk size per shape.
TOOL_OUT = [BIG_OUT]


def big_tool(user_id, name, args, store, sandbox, cfg, chat_id):
    return True, TOOL_OUT[0]


tools.execute = big_tool


def new_user(email):
    return store.create_user(email, "pass-123")


def seed(chat_id, turns, *, start=1, size=180):
    for i in range(start, start + turns):
        store.events_append(chat_id, "user_message",
                            {"text": f"turn {i} question "
                                     + "q" * size})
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
        # mirror engine._run_turn's broad catch: a raised turn becomes
        # a terminal error event, which is exactly what must not be
        # the outcome of a recoverable context-length failure.
        evs.append(("error", {"text": repr(exc)[:300]}))
    return evs


def summaries(chat_id):
    return [e for e in store.events_after(chat_id, 0)
            if e["type"] == "summary"]


def pairing_intact(messages):
    """Every tool row answers a tool_call in the same array, and every
    tool_call group is answered (gh #49 trap b)."""
    calls, answers = set(), set()
    for m in messages:
        for tc in m.get("tool_calls") or []:
            calls.add(tc["id"])
        if m["role"] == "tool":
            if m["tool_call_id"] not in calls:
                return False
            answers.add(m["tool_call_id"])
    return calls == answers


try:
    # 1. calibration: one usage frame records one ratio sample; the
    #    store's EMA converges toward repeated samples and clamps.
    uid1 = new_user("cal@x.io")
    ep = ToolEndpoint(rounds=0, prompt_tokens=4000)
    client.chat = ep.chat
    cid = store.chat_create(uid1, "calib")["id"]
    seed(cid, 3)
    run(uid1, cid, "hello", ep)
    recorded = store.settings_token_ratio(uid1).get("m")
    first = ep.turn_calls[0]
    want = (context._context_chars(first)
            + len(json.dumps(tools.schemas_for({})))) / 4000
    check("1a usage frame records one calibration sample",
          recorded is not None and abs(recorded - want) < 0.01,
          f"recorded={recorded} want={want:.4f}")
    uid1b = new_user("cal2@x.io")
    r = 2.0
    for _ in range(12):
        r = store.settings_record_ratio(uid1b, "m", 3.2)
    check("1b EMA converges toward repeated samples",
          abs(r - 3.2) < 0.1, f"after 12 samples r={r:.3f}")
    uid1c = new_user("cal3@x.io")
    hi = 2.0
    for _ in range(40):
        hi = store.settings_record_ratio(uid1c, "m", 100.0)
    lo = hi
    for _ in range(40):
        lo = store.settings_record_ratio(uid1c, "m", 0.1)
    one = store.settings_record_ratio(new_user("cal4@x.io"), "m", 0.1)
    check("1c EMA clamps at both ends",
          abs(hi - 8.0) < 0.01 and abs(lo - 1.5) < 0.01
          and abs(one - 1.5) < 0.01,
          f"hi={hi:.2f} lo={lo:.2f} first_small={one:.2f}")
    check("1d no samples means the pessimistic 2.0",
          context._ratio({}) == context.PESSIMISTIC_RATIO)
    est_slow = context._estimate({"token_ratio": 2.0},
                              [{"role": "user", "content": "x" * 32000}],
                              0)[1]
    est_fast = context._estimate({"token_ratio": 3.2},
                              [{"role": "user", "content": "x" * 32000}],
                              0)[1]
    check("1e uncalibrated 2.0 triggers earlier than 3.2",
          est_slow > est_fast and est_slow < 16100 and est_fast > 10000,
          f"2.0 -> {est_slow} tok, 3.2 -> {est_fast} tok")

    # 2. THE DECISIVE ONE: an under-budget turn whose tool rounds alone
    #    cross the budget. The proactive gate inside the loop folds
    #    BEFORE the oversized send, so the endpoint's ceiling is never
    #    touched and the turn delivers a reply. History-dominated the
    #    way the production transcripts were: the current turn's
    #    rounds are fold-protected by contract, so the window has to
    #    hold them plus the kept tail -- and it does.
    def grow_case(user_id, *, window, ratio, rounds, chunk,
                  hist_turns, hist_size, compact_enabled=True):
        """One scripted mid-turn growth run; returns the evidence."""
        ep = ToolEndpoint(rounds=rounds, chunk=chunk,
                          reject_over=int((window - 1500) * ratio))
        client.chat = ep.chat
        cid = store.chat_create(user_id, "grow")["id"]
        seed(cid, hist_turns, size=hist_size)
        evs = run(user_id, cid, "keep going", ep,
                  context_window=window, token_ratio=ratio,
                  max_output_tokens=1000, compact_margin_tokens=500,
                  compact_enabled=compact_enabled)
        return ep, cid, evs

    uid2 = new_user("mid@x.io")
    ep, cid, evs = grow_case(uid2, window=20000, ratio=3.2, rounds=4,
                             chunk=BIG_OUT, hist_turns=8,
                             hist_size=2980)
    sizes = [ToolEndpoint._size(c) for c in ep.turn_calls]
    check("2a mid-turn fold: reply delivered, no terminal error",
          any(t == "assistant_message" for t, _ in evs)
          and not any(t == "error" for t, _ in evs),
          f"types={sorted({t for t, _ in evs})}")
    check("2b the fold fired mid-turn (summary exists, >1 call site)",
          bool(summaries(cid)) and len(ep.turn_calls) > 2,
          f"summaries={len(summaries(cid))} calls={len(ep.turn_calls)}")
    check("2c no array ever reached the endpoint's ceiling",
          bool(sizes) and max(sizes) <= ep.reject_over
          and ep.context_400s == 0,
          f"max={max(sizes) if sizes else None} ceiling={ep.reject_over} "
          f"400s={ep.context_400s}")
    sts = [p.get("text", "") for t, p in evs if t == "status"]
    check("2d a status named the compaction",
          any("Compacted the earlier conversation" in s for s in sts),
          f"n_status={len(sts)}")

    # 3. the three production shapes (chats 13/405/925: 4/5/67 tool
    #    rounds already landed when the window died, at the measured
    #    3.02-3.43 chars/token, window-dominated history). Each shape
    #    runs twice against the same ceiling: with the shipped
    #    semantics (no fold = what 0 COMPACT_CHARS shipped as) the
    #    transcript dies; with the token trigger and the in-loop gate
    #    it survives with a delivered reply, a human-boundary
    #    covers_to and paired tool rows in the array that went out.
    #    Transcripts are synthetic (the production DB is no test
    #    fixture); the shapes -- tool rounds 4/5/67, 3.43/3.31/3.02
    #    chars/token, window-dominated history -- are the measured
    #    ones from the issue's tables.
    shapes = [
        ("chat13", dict(window=20000, ratio=3.43, rounds=4,
                        chunk=BIG_OUT, hist_turns=8, hist_size=2980)),
        ("chat405", dict(window=20000, ratio=3.31, rounds=5,
                         chunk=BIG_OUT, hist_turns=8, hist_size=2980)),
        ("chat925", dict(window=36000, ratio=3.02, rounds=67,
                         chunk="T" * 800, hist_turns=15,
                         hist_size=2000)),
    ]
    for label, sh in shapes:
        uid_d = new_user(f"{label}-old@x.io")
        ep, cid, evs = grow_case(uid_d, compact_enabled=False, **sh)
        died = (any(t == "error" for t, _ in evs)
                and not any(t == "assistant_message" for t, _ in evs))
        uid3 = new_user(f"{label}@x.io")
        ep, cid, evs = grow_case(uid3, **sh)
        sm = summaries(cid)
        boundary_ok = False
        if sm:
            nxt = store.events_after(cid, sm[-1]["payload"]["covers_to"])
            boundary_ok = bool(nxt) and nxt[0]["type"] == "user_message" \
                and nxt[0]["payload"].get("source") != "engine"
        last = ep.turn_calls[-1] if ep.turn_calls else []
        survived = (any(t == "assistant_message" for t, _ in evs)
                    and not any(t == "error" for t, _ in evs)
                    and bool(sm) and boundary_ok and pairing_intact(last))
        check(f"3 {label} ({sh['rounds']} rounds, r={sh['ratio']}): "
              f"dies off, survives on",
              died and survived,
              f"died={died} survived={survived} summaries={len(sm)} "
              f"types={sorted({t for t, _ in evs})}")

    # 4. reactive recovery: the ratio lies (8.0), so the proactive
    #    gate waves the oversized request through; the endpoint's own
    #    context-length 400 forces ONE fold and the resend lands.
    uid4 = new_user("react@x.io")
    ep = ToolEndpoint(rounds=6, chunk=BIG_OUT, reject_over=36000)
    client.chat = ep.chat
    cid = store.chat_create(uid4, "reactive")["id"]
    seed(cid, 4)
    evs = run(uid4, cid, "grow it", ep,
              context_window=14000, token_ratio=8.0,
              max_output_tokens=1000, compact_margin_tokens=500)
    sts = [p.get("text", "") for t, p in evs if t == "status"]
    forced = [s for s in sts if "compacting and retrying" in s]
    check("4a wrong ratio still ends in a reply, not a death",
          any(t == "assistant_message" for t, _ in evs)
          and not any(t == "error" for t, _ in evs)
          and ep.context_400s >= 1,
          f"400s={ep.context_400s} types={sorted({t for t, _ in evs})}")
    check("4b exactly one forced fold, then the resend succeeds",
          len(forced) == 1 and len(summaries(cid)) == 1,
          f"forced={len(forced)} summaries={len(summaries(cid))}")

    # 4c. a server that 400s EVERY time: one forced fold, one resend,
    #     then the raise -- never an infinite continue.
    uid5 = new_user("dead@x.io")
    ep = ToolEndpoint(rounds=1, chunk=BIG_OUT, reject_over=1000,
                      always_reject=True)
    client.chat = ep.chat
    cid = store.chat_create(uid5, "still-dead")["id"]
    seed(cid, 4)
    evs = run(uid5, cid, "nope", ep,
              context_window=14000, token_ratio=8.0,
              max_output_tokens=1000, compact_margin_tokens=500)
    sts = [p.get("text", "") for t, p in evs if t == "status"]
    forced = [s for s in sts if "compacting and retrying" in s]
    check("4c a second context failure still raises",
          any(t == "error" for t, _ in evs)
          and len(ep.turn_calls) == 2 and len(forced) == 1,
          f"calls={len(ep.turn_calls)} forced={len(forced)} "
          f"types={sorted({t for t, _ in evs})}")

    # #626: llama.cpp returns the concrete request and slot token counts.
    llama_message = ("LLM HTTP 400: request (30000 tokens) exceeds the "
                     "available context size (14000 tokens)")
    llama_type = 'LLM HTTP 400: {"error":{"type":"exceed_context_size_error"}}'
    check("4d llama.cpp message and error type recognised",
          context._looks_like_context_error(llama_message)
          and context._looks_like_context_error(llama_type)
          and not context._looks_like_context_error("LLM HTTP 400: invalid key"))

    class LlamaEndpoint(ToolEndpoint):
        def __init__(self, failures, error):
            super().__init__(rounds=0)
            self.failures, self.error = failures, error
            self.ratios = []

        def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
            if tools is None:
                return super().chat(cfg, messages, tools, on_delta, **kw)
            self.ratios.append(context._ratio(cfg))
            if len(self.ratios) <= self.failures:
                self.turn_calls.append(json.loads(json.dumps(messages)))
                raise client.LLMError(self.error)
            result = super().chat(cfg, messages, tools, on_delta, **kw)
            result["usage"] = {}  # isolate calibration from the failed call
            return result

    for failures, error, tag in ((1, llama_message, "message"),
                                 (2, llama_message, "repeat"),
                                 (1, llama_type, "type")):
        uid = new_user(f"llama-{tag}@x.io")
        store.settings_record_ratio(uid, "m", 8.0)
        cid = store.chat_create(uid, tag)["id"]
        seed(cid, 8, size=1300)
        endpoint = LlamaEndpoint(failures, error)
        client.chat = endpoint.chat
        # Even explicit endpoint fallback must not bypass context recovery.
        evs = run(uid, cid, "recover", endpoint, context_window=14000,
                  token_ratio=8.0, max_output_tokens=1000,
                  compact_margin_tokens=500,
                  _fallback={"base_url": "http://other/v1",
                             "api_key": "k", "model": "other"})
        forced = [p for t, p in evs if t == "status" and
                  "compacting and retrying" in p.get("text", "")]
        check(f"4e llama {tag}: one forced retry is smaller",
              len(endpoint.turn_calls) == 2 and len(forced) == 1
              and endpoint._size(endpoint.turn_calls[1]) <
              endpoint._size(endpoint.turn_calls[0])
              and endpoint.ratios[1] < endpoint.ratios[0]
              and bool(summaries(cid)),
              f"calls={len(endpoint.turn_calls)} forced={len(forced)} "
              f"summaries={len(summaries(cid))}")
        check(f"4f llama {tag}: terminal outcome respects retry ceiling",
              any(t == "error" for t, _ in evs) == (failures == 2)
              and any(t == "assistant_message" for t, _ in evs) ==
              (failures == 1))
        saved = store.settings_token_ratio(uid)
        check(f"4g llama {tag}: only numeric measurement calibrates model",
              (saved["m"] < 8.0 if tag != "type" else saved["m"] == 8.0)
              and "other" not in saved, str(saved))

    uid = new_user("llama-overflow-route@x.io")
    cfg = {"model": "main", "_overflow": {"model": "other"},
           "token_ratio": 8.0, "context_window": 32000}
    # With no route identity, don't corrupt the primary model's EMA.
    observe = getattr(context, "_observe_context_error", None)
    bound = getattr(context, "_context_retry_bound", None)
    if observe is not None:
        observe(store, uid, cfg, [], llama_message, 60000)
    check("4h unidentifiable overflow route does not calibrate main",
          observe is not None and store.settings_token_ratio(uid) == {})
    error = client.LLMError(llama_message)
    error.model = "other"
    if observe is not None and bound is not None:
        counts = observe(store, uid, cfg, [], error, 60000)
        bound(cfg, [], 60000, counts)
    check("4i exact reported ratio and slot apply to actual model and retry",
          store.settings_token_ratio(uid) == {"other": 2.0}
          and cfg["token_ratio"] == 1.6 and cfg["context_window"] == 14000,
          str(store.settings_token_ratio(uid)))

    # 5. gh #60: what a fold measured goes to the log, and the
    #    transcript keeps one sentence with no numbers in it -- whatever
    #    the window's source was. The resting "not detected" state lives
    #    in Settings; an event per turn would be noise.
    uid6 = new_user("fallback@x.io")
    ep = ToolEndpoint(rounds=0)
    client.chat = ep.chat
    cid = store.chat_create(uid6, "fallback")["id"]
    seed(cid, 9, size=2980)
    LOGS.lines.clear()
    evs = run(uid6, cid, "hi", ep, context_window=20000,
              token_ratio=3.2, max_output_tokens=1000,
              compact_margin_tokens=500,
              context_window_source="default")
    sts = [str(p.get("text", "")) for t, p in evs if t == "status"]
    quiet = [s for s in sts if s.startswith("Compacted the earlier")]
    check("5a an assumed window reaches the log, not the transcript",
          len(quiet) == 1
          and not any(ch.isdigit() for s in sts for ch in s)
          and any("compacted chat=" in line and "window=20000" in line
                  and "source=default" in line for line in LOGS.lines),
          f"sts={sts[:1]} log={len(LOGS.lines)}")
    uid6b = new_user("resolved@x.io")
    ep = ToolEndpoint(rounds=0)
    client.chat = ep.chat
    cid = store.chat_create(uid6b, "resolved")["id"]
    seed(cid, 9, size=2980)
    LOGS.lines.clear()
    evs = run(uid6b, cid, "hi", ep, context_window=20000,
              token_ratio=3.2, max_output_tokens=1000,
              compact_margin_tokens=500,
              context_window_source="account")
    sts = [str(p.get("text", "")) for t, p in evs if t == "status"]
    check("5b a resolved window logs itself and stays quiet",
          any(s.startswith("Compacted the earlier") for s in sts)
          and not any("assumed" in s for s in sts)
          and any("source=account" in line for line in LOGS.lines),
          f"sts={sts[:1]}")

    # 6. the explicit opt-out still owns the new path: no gate, no
    #    reactive fold, the 400 kills the turn exactly as pre-#58.
    uid7 = new_user("off@x.io")
    ep = ToolEndpoint(rounds=6, chunk=BIG_OUT, reject_over=36000)
    client.chat = ep.chat
    cid = store.chat_create(uid7, "off")["id"]
    seed(cid, 4)
    evs = run(uid7, cid, "grow it", ep,
              context_window=14000, token_ratio=3.2,
              max_output_tokens=1000, compact_margin_tokens=500,
              compact_enabled=False)
    check("6 compact off restores the terminal failure",
          any(t == "error" for t, _ in evs) and not summaries(cid),
          f"types={sorted({t for t, _ in evs})}")

    # 7. gh #60 moved the diagnostics out of the transcript and into the
    #    log, which is only a destination if something configures it:
    #    nothing in this process ever called basicConfig, so the root
    #    sat at WARNING and Python's lastResort handler would have
    #    swallowed every INFO line. Measured on a logger this suite has
    #    not attached its own capture handler to, or the check would
    #    pass off AGENT_LOG's private level.
    check("7a the default log level is INFO",
          config.LOG_LEVEL == "INFO", f"level={config.LOG_LEVEL}")
    config.setup_logging()
    fresh = logging.getLogger("troubadour.routes")
    check("7b an INFO compaction line can actually reach a handler",
          fresh.getEffectiveLevel() <= logging.INFO
          and logging.getLogger().handlers,
          f"effective={fresh.getEffectiveLevel()} "
          f"handlers={len(logging.getLogger().handlers)}")

    # 8. gh #62: a fold that cannot shrink is not a fold. The summary is
    #    bounded at both ends (max_tokens on the request, a character
    #    clamp on what gets stored), the candidate is measured before its
    #    row lands, and a cut goes deeper ONLY when measuring says deeper
    #    can reach the budget -- never when the system prompt and tool
    #    schemas alone exceed the window, because there the extra
    #    summariser calls and the extra discarded turns buy nothing.
    uid8 = new_user("cap@x.io")
    ep = ToolEndpoint(rounds=0)
    client.chat = ep.chat
    cid = store.chat_create(uid8, "cap")["id"]
    seed(cid, 9, size=2980)
    run(uid8, cid, "hi", ep, context_window=20000, token_ratio=3.2,
        max_output_tokens=1000, compact_margin_tokens=500)
    check("8a the summariser is asked for a bounded answer",
          bool(ep.summarizer_kw)
          and ep.summarizer_kw[0].get("max_tokens") == 2400 + 4096,
          f"kw={ep.summarizer_kw[:1]}")

    #    8b the endpoint that ignores max_tokens still cannot write a
    #    summary past the clamp, and the fold still lands quietly (same
    #    history shape as 5a, which folds).
    uid8b = new_user("clamp@x.io")
    ep = ToolEndpoint(rounds=0, summary_text="S" * 200000)
    client.chat = ep.chat
    cid = store.chat_create(uid8b, "clamp")["id"]
    seed(cid, 9, size=2980)
    LOGS.lines.clear()
    evs = run(uid8b, cid, "hi", ep, context_window=20000,
              token_ratio=3.2, max_output_tokens=1000,
              compact_margin_tokens=500)
    sm = summaries(cid)
    stored = len(sm[-1]["payload"]["text"]) if sm else None
    sts = [str(p.get("text", "")) for t, p in evs if t == "status"]
    check("8b a runaway summary is clamped and the fold still fits",
          bool(sm) and stored is not None and stored <= 7680
          and any(s.startswith("Compacted the earlier conversation to "
                               "fit") for s in sts)
          and not any("still over budget" in s for s in sts)
          and any("clamped=True" in line for line in LOGS.lines),
          f"stored={stored} sts={sts[:1]}")

    #    8c the fold goes deeper when the contract depth cannot fit: the
    #    first tail is the newest ~20% (here about four turns), which busts the
    #    budget; the next is ~10% (two turns), which clears it.
    uid8c = new_user("escalate@x.io")
    ep = ToolEndpoint(rounds=0)
    client.chat = ep.chat
    cid = store.chat_create(uid8c, "escalate")["id"]
    seed(cid, 20, size=1500)
    LOGS.lines.clear()
    # Each turn adds ~3000 chars. Allow three turns plus the prompt,
    # schemas, output reservation and margin at four chars per token.
    floor = (len(prompts.system(uid8c, store, vision="off"))
             + len(json.dumps(tools.schemas_for({}))))
    window = (floor + 9000) // 4 + 1000 + 500
    evs = run(uid8c, cid, "keep going", ep, context_window=window,
              token_ratio=4.0, max_output_tokens=1000,
              compact_margin_tokens=500)
    sm = summaries(cid)
    last = ep.turn_calls[-1] if ep.turn_calls else []
    flat = " ".join(str(m.get("content") or "") for m in last)
    sts = [str(p.get("text", "")) for t, p in evs if t == "status"]
    check("8c the fold goes deeper when the 20% tail cannot fit and the 10% tail can",
          len(sm) == 1 and any("tail_share=0.10" in line for line in LOGS.lines)
          and any("folding deeper" in line for line in LOGS.lines)
          and "turn 20 question" in flat and "turn 17 question" not in flat
          and "keep going" in flat
          and not any("still over budget" in s for s in sts),
          f"summaries={len(sm)} sts={sts[:1]} "
          f"log={[l for l in LOGS.lines if 'compacted chat=' in l][:1]}")

    #    8d/8e/8f the floor that no cut can lower: window 4096 - 500 - 200
    #    = 3396 tokens of history room, while the agent's own skeleton
    #    (29 tool schemas 8019 chars + system prompt 1386 chars = 9405
    #    chars, 4702 tokens at ratio 2.0) is larger than the whole window.
    #    No turn is refused any more: the ladder degrades -- the fold
    #    summary head is elided, the agent's own instructions are
    #    trimmed, the tool schemas are dropped -- and the smallest
    #    request still goes out. The old refusal ("raise the context
    #    window in Settings") is gone, so this block pins its absence.
    uid8d = new_user("floor@x.io")
    ep = ToolEndpoint(rounds=1)
    client.chat = ep.chat
    cid = store.chat_create(uid8d, "floor")["id"]
    seed(cid, 6, size=2000)
    LOGS.lines.clear()
    evs = run(uid8d, cid, "hi", ep, context_window=4096, token_ratio=2.0,
              max_output_tokens=500, compact_margin_tokens=200)
    kinds = [t for t, _p in evs]
    errs = [str(p.get("text", "")) for t, p in evs if t == "error"]
    sts = [str(p.get("text", "")) for t, p in evs if t == "status"]
    check("8d a window below the skeleton floor still sends",
          len(ep.turn_calls) >= 1,
          f"turn_calls={len(ep.turn_calls)}")
    check("8e the degrade is loud and the turn completes",
          not errs
          and any(any(sub in s for sub in ("without tool definitions",
                                          "agent's own instructions",
                                          "summary of older history"))
                  for s in sts)
          and "assistant_message" in kinds,
          f"errs={errs[:1]} sts={sts[:2]} kinds={kinds}")
    check("8f no refusal is logged and no status admits being over budget",
          not any("refused chat=" in line for line in LOGS.lines)
          and not any("still over budget" in s for s in sts),
          f"log={[l for l in LOGS.lines if 'refused' in l][:1]} "
          f"sts={sts[:1]}")

finally:
    tools.execute = orig_execute
    client.chat = orig_chat

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}"
      + (f" -> {fails}" if fails else ""))
sys.exit(1 if fails else 0)
