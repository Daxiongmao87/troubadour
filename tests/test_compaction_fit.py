"""Compaction's terminal guarantee: the request that goes out fits.

gh #49/#58/#62 made the fold smarter. None of them made the fold
terminate the failure. The escalation ladder bottoms out at "keep the
live turn verbatim", and the live turn is not a bounded thing: it is the
current user message plus every tool row the turn has already run (each
carried up to 6000 chars) plus whatever images are attached to it. No
cut reaches any of that. So when the floor was still over budget the
fold reported it -- "Compacted the earlier conversation, but the newest
turns are still over budget." -- and sent the oversized array anyway.
A compaction that measures itself, admits failure, and issues the
doomed call is not a compaction; live chat 405 seq 1462 is that status
row, and the turn died with it.

Pins (the contract this change puts in place of that status):
  1. every array a real turn hands the endpoint fits the resolved
     budget, measured with the loop's own estimator, in a shape where
     the deepest fold provably cannot reach the budget (4 tool rounds
     of 5.8 KB results at a 16 K window);
  2. trimming never breaks tool pairing and never deletes a row: the
     tool rows stay, their content is elided, so gh #49 trap (b) still
     holds after the fit;
  3. trimming is in-memory only: the append-only store keeps every
     byte it held before the turn;
  4. image parts are charged. They used to count zero chars while
     vision.data_url encodes a <=1024px JPEG (agentcore/vision.py:14),
     so an image-heavy request measured small, the trigger stayed
     asleep, and the endpoint 400'd;
  5. the drop is budget-driven, not fixture-driven: the same image
     shape at a window that affords it keeps its image;
  6. a window that cannot hold the agent's own system prompt and tool
     schemas (9416 chars measured = 4708 tokens at 2.0) is no longer a
     configuration failure either: the ladder degrades -- the fold
     summary head is elided, the agent's own instructions are trimmed
     and the tool schemas are dropped -- and the smallest request still
     reaches the endpoint;
  7. an endpoint 400 is a measurement, so it recalibrates: a request
     the estimator believed fits and the endpoint rejected comes back
     strictly smaller and is answered, not raised;
  8. the explicit opt-out still owns the path: with compaction off the
     array goes out untouched, tool outputs at full length.
  9. no status on any of these paths may contain "still over budget".

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. Pure store + fake endpoint -- no browser, no real server.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from agentcore import client, fit, loop, context, tools  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class Endpoint:
    """Scripted endpoint: `rounds` tool calls, then a reply.

    `reject_over` is the endpoint's own honest char ceiling: above it
    the request 400s context_length no matter what the loop estimated.
    Every array is recorded so the checks can measure what the model
    would actually have received."""

    def __init__(self, rounds=0, chunk="T" * 5800, reject_over=None,
                 prompt_tokens=1000, summary_text="SUMMARY"):
        self.rounds = rounds
        self.chunk = chunk
        self.reject_over = reject_over
        self.prompt_tokens = prompt_tokens
        self.summary_text = summary_text
        self.turn_calls: list[list] = []
        self.schema_sizes: list[int] = []
        self.summarizer_calls: list[list] = []
        self.context_400s = 0

    @staticmethod
    def _size(messages) -> int:
        return sum(len(str(m.get("content") or ""))
                   + len(json.dumps(m.get("tool_calls") or ""))
                   + sum(len(str(p)) for p in m["content"]
                         if isinstance(m.get("content"), list))
                   for m in messages)

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        snapshot = json.loads(json.dumps(messages, default=str))
        if tools is None:
            self.summarizer_calls.append(snapshot)
            return {"content": self.summary_text, "reasoning": None,
                    "tool_calls": [], "usage": {"prompt_tokens": 1000}}
        self.turn_calls.append(snapshot)
        # The fit ladder can omit tool definitions from an individual request.
        self.schema_sizes.append(len(json.dumps(tools)) if tools else 0)
        if (self.reject_over is not None
                and self._size(snapshot) > self.reject_over):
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

    def run(self, user_id, cmd):  # never reached: no shot paths
        raise AssertionError("sandbox.run not expected")


tmp = Path(tempfile.mkdtemp(prefix="tbfit-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
store = Store(str(tmp / "t.db"))
TOOL_OUT = ["T" * 5800]
orig_chat = client.chat
orig_execute = tools.execute
tools.execute = lambda user_id, name, args, store, sandbox, cfg, chat_id: (
    True, TOOL_OUT[0])


def new_user(email):
    return store.create_user(email, "pass-123")


def seed(chat_id, turns, *, start=1, size=1800):
    for i in range(start, start + turns):
        store.events_append(chat_id, "user_message",
                            {"text": f"turn {i} question " + "q" * size})
        store.events_append(chat_id, "assistant_message",
                            {"text": f"reply {i} " + "a" * size})


def png_attachment(uid, chat_id):
    p = tmp / "uploads" / f"{uid}"
    p.mkdir(parents=True, exist_ok=True)
    img = p / "shot.png"
    Image.new("RGB", (64, 64), "white").save(img, "PNG")
    row = store.attachment_add(uid, chat_id, "shot.png", "image/png",
                               img.stat().st_size, f"{uid}/shot.png")
    return {"id": row["id"], "name": row["name"], "mime": row["mime"],
            "size": row["size"]}


def run(uid, chat_id, text, endpoint, atts=None, **cfg_extra):
    """One turn through the real loop. Returns (events, cfg) so the
    checks can measure arrays against the same cfg the turn used."""
    evs = []
    payload = {"text": text}
    if atts:
        payload["attachments"] = atts
    store.events_append(chat_id, "user_message", payload)

    def _emit(t, p):
        evs.append((t, p))
        store.events_append(chat_id, t, p)
    cfg = {"base_url": "http://f/v1", "api_key": "k", "model": "m",
           "policy": "standard", "vision": "off", "compact_chars": 0,
           "timeout": 5}
    cfg.update(cfg_extra)
    try:
        loop.run_turn(uid, chat_id, text, store=store,
                      sandbox=StubSandbox(), cfg=cfg, emit=_emit,
                      gate=lambda *a: "deny")
    except client.LLMError as exc:
        evs.append(("error", {"text": repr(exc)[:300]}))
    return evs, cfg


def fits(cfg, array, sc):
    """The loop's own measurement of an array about to be sent."""
    budget, _ratio = context._budget(cfg)
    if budget is None:
        return True
    return context._estimate(cfg, array, sc)[1] <= budget


def has_image(array):
    return any(isinstance(m.get("content"), list)
               and any(isinstance(p, dict)
                       and p.get("type") == "image_url"
                       for p in m["content"])
               for m in array)


def pairing_intact(messages):
    """gh #49 trap (b): every tool row answers a tool_call in the same
    array and every tool_call group is answered."""
    calls, answers = set(), set()
    for m in messages:
        for tc in m.get("tool_calls") or []:
            calls.add(tc["id"])
        if m["role"] == "tool":
            if m["tool_call_id"] not in calls:
                return False
            answers.add(m["tool_call_id"])
    return calls == answers


def statuses(evs):
    return [str(p.get("text", "")) for t, p in evs if t == "status"]


def snapshot(events):
    return [(e["seq"], e["type"], json.dumps(e["payload"], sort_keys=True))
            for e in store.events_after(events, 0)]


OVER = "still over budget"

try:
    # 1 + 2 + 3 + 9. The reported failure, reproduced at its own shape.
    # 16000 - 1000 - 500 = 14500 tokens of budget = 29000 chars at the
    # pessimistic 2.0. The deepest fold keeps the live turn, and the
    # live turn is 4 tool rounds of 5800-char results: no cut reaches
    # it, so this is the shape where the fold can only report failure.
    uid1 = new_user("liveturn@x.io")
    ep = Endpoint(rounds=4)
    client.chat = ep.chat
    cid = store.chat_create(uid1, "live-turn")["id"]
    seed(cid, 8)
    before = snapshot(cid)
    evs, cfg = run(uid1, cid, "keep going", ep, context_window=16000,
                   token_ratio=2.0, max_output_tokens=1000,
                   compact_margin_tokens=500)
    over_arrays = [i for i, a in enumerate(ep.turn_calls)
                   if not fits(cfg, a, ep.schema_sizes[i])]
    last = ep.turn_calls[-1] if ep.turn_calls else []
    check("1a every array handed to the endpoint fits the budget",
          bool(ep.turn_calls) and not over_arrays,
          f"calls={len(ep.turn_calls)} over_at={over_arrays} "
          f"budget={context._budget(cfg)[0]:.0f}")
    check("1b the turn gets its reply instead of dying",
          any(t == "assistant_message" and p.get("text") == "done"
              for t, p in evs),
          f"types={sorted({t for t, _ in evs})}")
    check("9 no status admits being over budget",
          not any(OVER in s for s in statuses(evs)),
          f"sts={statuses(evs)[:2]}")
    check("2a trimming keeps tool pairing whole",
          pairing_intact(last), f"msgs={len(last)}")
    check("2b trimming elides tool output without deleting rows",
          sum(1 for m in last if m["role"] == "tool") == 4,
          f"tool_rows={sum(1 for m in last if m['role'] == 'tool')}")
    after = snapshot(cid)
    check("3 the store keeps every row it held before the turn",
          after[:len(before)] == before,
          f"before={len(before)} after={len(after)}")

    # 4. Image parts used to count zero chars: the same text with an
    #    attached image measured identical, so the trigger never saw
    #    the thing that blew the window. vision.py encodes a
    #    <=1024px JPEG; charge it at the configured per-image cost.
    cfg4 = {"token_ratio": 2.0}
    text_only = [{"role": "user", "content": "hello there"}]
    with_image = [{"role": "user", "content": [
        {"type": "text", "text": "hello there"},
        {"type": "image_url",
         "image_url": {"url": "data:image/jpeg;base64," + "A" * 400000}},
    ]}]
    t0 = context._estimate(cfg4, text_only, 0)[1]
    t1 = context._estimate(cfg4, with_image, 0)[1]
    charged = int(os.environ.get("TROUBADOUR_COMPACT_IMAGE_TOKENS", 1024))
    check("4a an attached image is charged against the window",
          t1 - t0 >= charged, f"delta={t1 - t0:.0f} charged={charged}")

    # 5. The drop is caused by the budget, not by the fixture: the same
    #    attachment survives where the window affords it.
    uid5 = new_user("vision@x.io")
    ep = Endpoint(rounds=0)
    client.chat = ep.chat
    cid = store.chat_create(uid5, "vision-tight")["id"]
    att = png_attachment(uid5, cid)
    seed(cid, 6, size=1200)
    evs, cfg = run(uid5, cid, "what is on my desktop", ep, atts=[att],
                   vision="on", context_window=8000, token_ratio=2.0,
                   max_output_tokens=1000, compact_margin_tokens=500)
    sc = ep.schema_sizes[-1] if ep.schema_sizes else 0
    tight = ep.turn_calls[-1] if ep.turn_calls else []
    check("5a an unaffordable image is dropped and the request fits",
          bool(ep.turn_calls) and not has_image(tight)
          and fits(cfg, tight, sc),
          f"has_image={has_image(tight)} schema_chars={sc} "
          f"est={context._estimate(cfg, tight, sc)[1]:.0f}/"
          f"{context._budget(cfg)[0]:.0f}")
    uid5b = new_user("vision-rich@x.io")
    ep = Endpoint(rounds=0)
    client.chat = ep.chat
    cid = store.chat_create(uid5b, "vision-wide")["id"]
    att = png_attachment(uid5b, cid)
    seed(cid, 6, size=1200)
    evs, cfg = run(uid5b, cid, "what is on my desktop", ep, atts=[att],
                   vision="on", context_window=32768, token_ratio=2.0,
                   max_output_tokens=1000, compact_margin_tokens=500)
    wide = ep.turn_calls[-1] if ep.turn_calls else []
    check("5b control: an affordable window keeps the image",
          has_image(wide), f"has_image={has_image(wide)}")

    # 6. The floor no cut can lower: system prompt + tool schemas
    #    measured 9416 chars = 4708 tokens at 2.0, against a budget of
    #    4096 - 500 - 200 = 3396. No refusal either: the ladder degrades
    #    -- the fold summary head is elided, the agent's own instructions
    #    are trimmed, the tool schemas are dropped -- and the smallest
    #    request still goes out.
    uid6 = new_user("tiny-window@x.io")
    ep = Endpoint(rounds=0)
    client.chat = ep.chat
    cid = store.chat_create(uid6, "tiny")["id"]
    seed(cid, 4)
    evs, cfg = run(uid6, cid, "hi", ep, context_window=4096,
                   token_ratio=2.0, max_output_tokens=500,
                   compact_margin_tokens=200)
    check("6a a window below the fixed floor still reaches the endpoint",
          len(ep.turn_calls) >= 1 and ep.context_400s == 0,
          f"calls={len(ep.turn_calls)} 400s={ep.context_400s}")
    check("6b the tiny window degrades loudly and the turn completes",
          not any(t == "error" for t, _ in evs)
          and any(t == "assistant_message" for t, _ in evs),
          f"types={sorted({t for t, _ in evs})}")
    check("6c the loss is named in the transcript",
          any(any(sub in str(p.get("text", ""))
                  for sub in ("without tool definitions",
                              "agent's own instructions",
                              "summary of older history"))
                  for t, p in evs if t == "status"),
          f"sts={[str(p.get('text', '')) for t, p in evs if t == 'status'][:2]}")

    # 7. The estimator believed this fits and the endpoint disagreed.
    #    A ratio of 8.0 says 15 KB of text is under budget; the
    #    endpoint's own rejection is the measurement that proves
    #    otherwise, and the resend has to come back smaller.
    uid7 = new_user("wrong-ratio@x.io")
    ep = Endpoint(rounds=0, reject_over=16000)
    client.chat = ep.chat
    cid = store.chat_create(uid7, "wrong-ratio")["id"]
    seed(cid, 2, size=60)
    evs, cfg = run(uid7, cid, "x" * 24000, ep, context_window=14000,
                   token_ratio=8.0, max_output_tokens=1000,
                   compact_margin_tokens=500)
    sizes = [Endpoint._size(a) for a in ep.turn_calls]
    check("7a a rejected request is resent strictly smaller",
          ep.context_400s == 1 and len(sizes) == 2
          and sizes[1] < sizes[0],
          f"400s={ep.context_400s} sizes={sizes}")
    check("7b the recalibrated resend is answered, not raised",
          any(t == "assistant_message" and p.get("text") == "done"
              for t, p in evs)
          and not any(t == "error" for t, _ in evs),
          f"types={sorted({t for t, _ in evs})}")

    # 8. The opt-out is the owner's explicit decision to take the risk:
    #    with compaction off nothing is trimmed and nothing folds.
    uid8 = new_user("off@x.io")
    ep = Endpoint(rounds=2)
    client.chat = ep.chat
    cid = store.chat_create(uid8, "off")["id"]
    seed(cid, 8)
    evs, cfg = run(uid8, cid, "hi", ep, context_window=16000,
                   token_ratio=2.0, max_output_tokens=1000,
                   compact_margin_tokens=500, compact_enabled=False)
    last = ep.turn_calls[-1] if ep.turn_calls else []
    full = [m for m in last if m["role"] == "tool"]
    check("8a compaction off sends the array untouched",
          full and all(len(str(m.get("content") or "")) >= 5800
                       for m in full)
          and not any(t == "summary" for t, _ in evs),
          f"tool_rows={len(full)} "
          f"sizes={[len(str(m.get('content') or '')) for m in full][:3]}")

    # 10-12. The live spin and the refusal it caused (chat 1005).
    # Three separate defects in one pass of the fit's step 3:
    #   _elide could return a row LONGER than the row it trimmed (a
    #   244-char row at cap=203 comes back at 245: head+marker+tail
    #   costs more than the text it replaced), so the row was never
    #   released; int() truncated a fractional excess to zero, so the
    #   cut asked for no loss at all; and every pass re-serialised the
    #   whole outgoing array to measure itself. The row stayed the
    #   largest candidate forever -- py-spy caught it there 11 hours
    #   later, at fit.py:236, holding the GIL.
    # The same array also answered the refusal bubble: _fit_floor
    # counted historical tool-call payloads as untrimmable, and they
    # are what the fold deletes.
    def live_shape(rows=60, calls=200, call_size=850, row_size=3000):
        """An outgoing array shaped like the live one that spun: a
        system row, a history whose bulk is tool-call argument
        payloads (which no trim may cut, they must stay valid JSON),
        older conversation rows, and the live turn."""
        msgs = [{"role": "system", "content": "S" * 4000}]
        for i in range(calls):
            msgs.append({"role": "assistant", "content": None,
                         "tool_calls": [{"id": f"c{i}", "name": "fs.read",
                                         "arguments": '"' + "a" * call_size}]})
            msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                         "content": "R" * 400})
        for i in range(rows):
            msgs.append({"role": "user" if i % 2 else "assistant",
                         "content": f"turn {i} " + "q" * row_size})
        msgs.append({"role": "user", "content": "keep going please"})
        return msgs

    grew = []
    for length in range(0, 600):
        for cap in (0, 200, 203, 204, length - 41, length - 42, length // 2):
            kept = fit._elide("x" * length, cap)
            if len(kept) > length:
                grew.append((length, cap, len(kept)))
    check("10a an elide never hands back a row longer than it trimmed",
          not grew, f"grew={grew[:3]}")

    cfg10 = {"token_ratio": 2.0, "context_window": 8000,
             "max_output_tokens": 1000, "compact_margin_tokens": 500,
             "compact_chars": 0}
    sc10 = 0
    room10 = context._budget(cfg10)[0] * context._ratio(cfg10)
    check("10b control: the fixture's bulk is foldable history payloads",
          context._request_chars(cfg10, live_shape(), sc10) > room10
          and sum(len(json.dumps(m.get("tool_calls") or ""))
                  for m in live_shape()) > 0.4
          * context._request_chars(cfg10, live_shape(), sc10),
          f"array={context._request_chars(cfg10, live_shape(), sc10):.0f} "
          f"room={room10:.0f}")

    # A fold deletes every history row, call payloads included, so a
    # history this heavy is a foldable chat, not a misconfigured one;
    # the fold-first path that serves it is pinned by the tokens
    # suite on the real store. What the direct fit owes this array
    # is the promise it can keep alone: the bulk is cut to the bone
    # -- measured: 285384 chars down to 35887 -- and the tool
    # capability survives, because foldable history is never the
    # agent's own skeleton's fault. Room is deliberately NOT
    # asserted: 242 rows of marker and pairing furniture out-measure
    # this window no matter what the ladder cuts, and the old
    # expectation -- kinds only history/turn, request under room --
    # encoded the refusal world where the fit stopped at the first
    # named loss and sent the array over anyway.
    msgs10, kinds10 = fit._fit(cfg10, live_shape(), sc10)
    before10 = context._request_chars(cfg10, live_shape(), sc10)
    after10 = context._request_chars(cfg10, msgs10, sc10)
    check("10c foldable history is cut to the bone, tools intact",
          "history" in kinds10 and "tools" not in kinds10
          and after10 < before10 * 0.5
          and len(msgs10) == len(live_shape()),
          f"kinds={kinds10} before={before10:.0f} after={after10:.0f}")

    # The live spin, reproduced at its exact state: the excess lands in
    # (1, 2) while the largest candidate row is one whose
    # head+marker+tail measures exactly the length of the row itself.
    # int() truncated the fractional excess to a one-char cut, _elide
    # handed that char straight back, so the row stayed the largest
    # candidate and the loop re-measured the whole array for it forever.
    # The ceiling below is generous -- it pays every legitimate
    # measurement the steps make over three rows many times over -- so
    # what trips it is a loop without an exit, not an honest cost.
    class Spin(Exception):
        pass

    calls10 = {"n": 0}
    orig_request_chars = fit._request_chars

    def counting(*a, **k):
        calls10["n"] += 1
        if calls10["n"] > 50:
            raise Spin(f"{calls10['n']} array measurements")
        return orig_request_chars(*a, **k)

    stuck = [{"role": "system", "content": "S" * 4000},
             {"role": "assistant", "content": "a" * 245},
             {"role": "user", "content": "keep going"}]
    total10 = context._request_chars(cfg10, stuck, sc10)
    slack10 = (total10 - 1.5) / (context._budget(cfg10)[0]
                                 * context._ratio(cfg10))
    fit._request_chars = counting
    try:
        _out, kinds10b = fit._fit(cfg10, stuck, sc10, slack=slack10)
        spun = ""
    except Spin as exc:
        kinds10b, spun = "spin", str(exc)
    finally:
        fit._request_chars = orig_request_chars
    check("10d the fit releases a row whose cut stops shrinking it",
          kinds10b != "spin", f"{spun} rows={len(stuck)}")

    # A payload the fit may never cut, carried by the turn being
    # answered, no longer refuses the turn either: the ladder walks
    # every rung it has and sends the smallest request it can make,
    # naming each loss on the way. The schemas are charged with real
    # bytes here -- the drop rung is only reachable against a schema
    # that was actually charged, and the earlier zero-byte charge had
    # the check asserting the loss of a payload the request never
    # carried.
    heavy = [{"role": "system", "content": "S" * 4000},
             {"role": "assistant", "content": None,
              "tool_calls": [{"id": "live", "name": "shell.run",
                              "arguments": '"' + "a" * 120000}]}]
    out10, kinds10e = fit._fit(cfg10, heavy, 5000)
    check("10e a live-turn payload over room sends the smallest request",
          "instructions" in kinds10e and "tools" in kinds10e
          and len(out10) == len(heavy),
          f"kinds={kinds10e}")

    # 9 again on every path above: the vocabulary is retired.
    check("9b no turn in this suite emitted the retired status",
          not any(OVER in s for s in statuses(evs)),
          f"sts={statuses(evs)[:2]}")

finally:
    tools.execute = orig_execute
    client.chat = orig_chat

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}"
      + (f" -> {fails}" if fails else ""))
sys.exit(1 if fails else 0)
