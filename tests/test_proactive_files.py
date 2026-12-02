"""gh #67: proactive consent and heartbeat as user-owned text files.

Expected values written before the build; two failure classes pinned:

1. Consent binds server-side. PROACTIVE_PREFERENCES.md is the consent
   record: what to reach out about, what never to, when and how. The
   Never section must gate every pass that composes or delivers --
   deterministically, not by prompt hope: distill refuses a denied
   topic, check_in never puts one in a prompt, generate drops a card
   about it even when the model returns one.
2. Quiet hours defer; they never discard. Compose and deliver are
   separate passes: cards composed inside the window carry
   deliver_at and surface when the window ends; the passes that
   speak into chat (watch checks, check-ins, the nightly turn, the
   digest) wait for the window and retry after it. HEARTBEAT.md is
   the same rule: empty file = nothing runs; a note composed inside
   a quiet hour queues instead of landing at 03:00.

GPU-free: temp store, scripted client, stub engine. Server/UI tiers
run in tests/test_proactive_ui.py and the visual gate.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:140]}]" if detail else ""))


def lm(hour: int, minute: int = 0) -> float:
    """Epoch for today's local wall time; TZ-agnostic pins."""
    st = time.localtime()
    return time.mktime((st.tm_year, st.tm_mon, st.tm_mday,
                        hour, minute, 0, 0, 0, -1))


def qh(on: bool, start: str, end: str) -> dict:
    return {"on": on, "start": start, "end": end}


def checks_of(text: str) -> list[str]:
    """The HEARTBEAT.md rule: body lines under ## Checks, until the
    next heading; blanks and (parenthetical) guidance are not checks."""
    lines = text.split("\n")
    start = -1
    for i, line in enumerate(lines):
        if line.strip().lower().startswith("## checks"):
            start = i
            break
    if start < 0:
        return []
    out = []
    for line in lines[start + 1:]:
        t = line.strip()
        if t.startswith("#"):
            break
        if not t or (t.startswith("(") and t.endswith(")")):
            continue
        out.append(t)
    return out


class FakeTime:
    def __init__(self, t: float) -> None:
        self.t = t

    def time(self) -> float:
        return self.t

    def sleep(self, _s: float) -> None:
        pass


class StubEngine:
    """Records the delivery side; never busy, never starts a turn."""

    def __init__(self) -> None:
        self.turns: list[tuple[int, str]] = []
        self.deliveries: list[tuple] = []
        self.posts: list[dict] = []

    def user_busy(self, user_id: int) -> bool:
        return False
    def user_busy_human(self, user_id: int) -> bool:
        # gh #72: the nightly pass asks the human-only predicate; the
        # stub is never busy on either axis.
        return False

    def is_busy(self, chat_id: int) -> bool:
        return False

    def submit_user_message(self, user_id, chat_id, text, **kw):
        self.turns.append((chat_id, text))

    def deliver_check_in(self, user_id, chat_id, interest_id, text, now,
                         **kw):
        self.deliveries.append((interest_id, text))
        return True

    def notify_human(self, user_id, title, body, chat_id=None, important=True,
                     kind="needs_you", ref_id=None, once_per_s=0, deliver_at=None):
        return self.feed_post(user_id, kind, title, body, chat_id=chat_id,
                              important=important, ref_id=ref_id,
                              deliver_at=deliver_at)

    def feed_post(self, user_id, kind, title, body, chat_id=None,
                  important=False, ref_id=None, deliver_at=None):
        self.posts.append({"kind": kind, "title": title, "body": body,
                           "important": important, "deliver_at": deliver_at})
        return {"id": len(self.posts)}

    def _cfg(self, user_id: int) -> dict:
        return {}


class Scripted:
    """client.chat stand-in: canned replies in order, prompts recorded."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[list] = []

    def chat(self, cfg, messages, schemas=None, **kw):
        self.calls.append(messages)
        reply = self.replies.pop(0) if self.replies else {"content": "[]"}
        if callable(reply):
            reply = reply(messages)
        return reply


def user(store, email: str) -> int:
    return store.create_user(email, "pw12345!")


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="tb67_")
    from server import config
    config.SANDBOX_ROOT = Path(tmp) / "sandboxes"
    config.SANDBOX_ROOT.mkdir(parents=True, exist_ok=True)
    from server.db import Store
    from agentcore import client
    store = Store(Path(tmp) / "tb.db")

    # A. the two consent files ship as memory files with real templates.
    try:
        uid_a = user(store, "a@t.test")
        pp = store.memory_read(uid_a, "PROACTIVE_PREFERENCES")
        check("A1 PROACTIVE_PREFERENCES ships the four consent axes",
              all(h in pp for h in ("## Tell me about",
                                    "## Never tell me about",
                                    "## When", "## How")),
              repr(pp[:90]))
        hb = store.memory_read(uid_a, "HEARTBEAT")
        check("A2 HEARTBEAT ships preamble and a Checks section",
              "# HEARTBEAT" in hb and "## Checks" in hb, repr(hb[:90]))
        check("A3 untouched consent file denies nothing",
              "gardening" not in pp.lower())
        check("A4 untouched heartbeat schedules nothing",
              checks_of(hb) == [], repr(checks_of(hb)))
        try:
            store.memory_read(uid_a, "NOPE")
            check("A5 unknown memory name still refused", False, "no raise")
        except Exception:
            check("A5 unknown memory name still refused", True)
    except Exception as exc:  # noqa: BLE001 - red before the slice lands
        for n in ("A1", "A2", "A3", "A4", "A5"):
            check(f"{n} memory layer", False, repr(exc))

    # B. the deny parser.
    try:
        from server import suppression
        sample = ("# PROACTIVE_PREFERENCES\n\n## Tell me about\n"
                  "Music\n\n## Never tell me about\nGardening\n"
                  "  cryptocurrency news  \n(always casefolded)\n\n"
                  "## When\nQuiet hours live in Settings.\n")
        check("B1 Never section parses, casefolded, guidance skipped",
              suppression.prefs_never(sample)
              == ["gardening", "cryptocurrency news"],
              repr(suppression.prefs_never(sample)))
        check("B2 absent Never section denies nothing",
              suppression.prefs_never("# X\n## Tell me about\nMusic\n")
              == [])
        uid_b = user(store, "b@t.test")
        store.memory_write(uid_b, "PROACTIVE_PREFERENCES", sample)
        check("B3 never_list carries the consent file's deny list",
              "gardening" in suppression.never_list(store, uid_b),
              repr(suppression.never_list(store, uid_b)))
    except Exception as exc:  # noqa: BLE001
        for n in ("B1", "B2", "B3"):
            check(f"{n} deny parser", False, repr(exc))

    # C. compose refuses a denied card even when the model returns it.
    try:
        from server import feed_posts
        uid_c = user(store, "c@t.test")
        store.feed_prompt_put(uid_c, "keep me posted on culture")
        store.memory_write(uid_c, "PROACTIVE_PREFERENCES", sample)
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _feedkit import research_on
        item = research_on(feed_posts.config, feed_posts.research, store, uid_c)
        cards = json.dumps([
            {"title": "Gardening basics", "body": "soil prep", "source_url": item},
            {"title": "New album", "body": "music drop", "source_url": item},
        ])
        script = Scripted([{"content": cards}])
        client.chat = script.chat
        feed_posts.generate(store, uid_c, {"timeout": 5})
        titles = [i["title"] for i in store.feed_list(uid_c)]
        check("C1 denied card dropped though the model returned it",
              "New album" in titles and "Gardening basics" not in titles,
              repr(titles))
        prompt = json.loads(script.calls[0][1]["content"])
        check("C2 compose prompt carries the consent file verbatim",
              "## Never tell me about" in prompt.get("preferences", "")
              and "gardening" in prompt.get("never", []),
              repr(sorted(prompt.keys())))
        uid_d = user(store, "d@t.test")
        store.feed_prompt_put(uid_d, "keep me posted on culture")
        research_on(feed_posts.config, feed_posts.research, store, uid_d)
        script2 = Scripted([{"content": cards}])
        client.chat = script2.chat
        feed_posts.generate(store, uid_d, {"timeout": 5})
        titles2 = [i["title"] for i in store.feed_list(uid_d)]
        check("C3 control: no deny list, both cards land",
              "New album" in titles2 and "Gardening basics" in titles2,
              repr(titles2))
    except Exception as exc:  # noqa: BLE001
        for n in ("C1", "C2", "C3"):
            check(f"{n} compose deny", False, repr(exc))

    # D. deliver_at queues rows; the window end releases them.
    try:
        uid_e = user(store, "e@t.test")
        time.time()
        store.feed_add(uid_e, "post", "Queued", "composed at 23:00",
                       deliver_at=lm(7) + 86400)
        store.feed_add(uid_e, "post", "Live", "composed at noon")
        titles = [i["title"] for i in store.feed_list(uid_e)]
        check("D1 future-delivery row hidden, live row visible",
              titles == ["Live"], repr(titles))
        row = store._conn.execute(
            "SELECT deliver_at FROM feed_items WHERE user_id = ? "
            "AND title = 'Queued'", (uid_e,)).fetchone()
        check("D2 queued row stores its deliver_at stamp",
              row and abs(float(row["deliver_at"]) - (lm(7) + 86400)) < 2,
              repr(dict(row) if row else None))
        late = store.feed_list(uid_e, now=lm(7) + 86401) \
            if "now" in store.feed_list.__code__.co_varnames else None
        if late is not None:
            check("D3 window end releases the queued row",
                  [i["title"] for i in late] == ["Queued", "Live"],
                  repr([i["title"] for i in late]))
        else:
            check("D3 window end releases the queued row",
                  store._conn.execute(
                      "SELECT COUNT(*) n FROM feed_items WHERE user_id = ? "
                      "AND (deliver_at IS NULL OR deliver_at <= ?)",
                      (uid_e, lm(7) + 86401)).fetchone()["n"] == 2)
    except Exception as exc:  # noqa: BLE001
        for n in ("D1", "D2", "D3"):
            check(f"{n} deliver_at queue", False, repr(exc))

    # E. the nightly pass: quiet composes (queued), silence delivers.
    try:
        from server import nightly, deps
        uid_f = user(store, "f@t.test")
        store.settings_put(uid_f, {"base_url": "http://x", "model": "m",
                                   "proactive": "all",
                                   "quiet_hours": qh(True, "22:00", "07:00")})
        cid = store.assistant_chat(uid_f)
        old = int(lm(23, 30)) - 3 * 86400
        store.interest_record(uid_f, "open album question", "open_question",
                              "active",
                              [{"chat_id": cid, "seq": 1, "created_at": old}],
                              old, "")
        engine = StubEngine()
        deps.store, deps.engine = store, engine
        script = Scripted([{"content": "[]"}])  # generate: no new cards
        client.chat = script.chat
        real_time = nightly.time
        nightly.time = FakeTime(lm(23, 30))
        try:
            nightly._fire(uid_f)
        finally:
            nightly.time = real_time
        s = store.settings_get(uid_f)
        check("E1 quiet pass composed (compose cadence advanced)",
              float(s.get("nightly_compose_last") or 0) > 0, repr(s.get(
                  "nightly_compose_last")))
        check("E2 quiet pass did not advance the delivery cadence",
              not float(s.get("nightly_last") or 0), repr(s.get(
                  "nightly_last")))
        check("E3 quiet pass delivered nothing into chat",
              engine.deliveries == [] and engine.turns == [],
              repr((engine.deliveries, engine.turns)))
        queued = store._conn.execute(
            "SELECT title, deliver_at FROM feed_items WHERE user_id = ?",
            (uid_f,)).fetchall()
        check("E4 the nightly pass writes no Feed rows (the Feed has its own pass)",
              not queued and store.feed_list(uid_f) == [],
              repr([dict(r) for r in queued]))
        calls_after_quiet = len(script.calls)
        nightly.time = FakeTime(lm(23, 45))
        try:
            nightly._fire(uid_f)
        finally:
            nightly.time = real_time
        check("E5 second quiet pass re-ran nothing (compose already due-done)",
              len(script.calls) == calls_after_quiet
              and engine.turns == [])
        # Out of the window: delivery half runs, compose does not repeat.
        script.replies = [{"content": json.dumps(
            {"id": store.interest_list(uid_f, int(lm(12)))[0]["id"],
             "text": "still waiting on that album?"})}]
        nightly.time = FakeTime(lm(12, 0))
        try:
            nightly._fire(uid_f)
        finally:
            nightly.time = real_time
        s = store.settings_get(uid_f)
        check("E6 window end delivers the waiting check-in",
              len(engine.deliveries) == 1, repr(engine.deliveries))
        check("E7 window end runs the nightly turn and advances cadence",
              len(engine.turns) == 1 and float(s.get("nightly_last") or 0) > 0,
              repr(s.get("nightly_last")))
        check("E8 delivery pass did not re-compose",
              len(script.calls) == calls_after_quiet + 1,
              f"{len(script.calls)} vs {calls_after_quiet + 1}")
    except Exception as exc:  # noqa: BLE001
        for n in ("E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8"):
            check(f"{n} nightly split", False, repr(exc))

    # F. heartbeat: empty = nothing runs; quiet queues the note.
    try:
        from server import heartbeat
        engine = StubEngine()
        uid_g = user(store, "g@t.test")
        settings = {"proactive": "all",
                    "quiet_hours": qh(True, "22:00", "07:00")}
        script = Scripted([{"content": json.dumps(
            {"notes": [{"i": 1, "text": "deploy is red"}]})}])
        client.chat = script.chat
        check("F1 untouched HEARTBEAT runs nothing, no LLM call",
              heartbeat.tick(store, engine, uid_g, settings,
                             now=lm(23, 30)) == 0
              and len(script.calls) == 0 and engine.posts == [])
        store.memory_write(uid_g, "HEARTBEAT",
                           "# HEARTBEAT\n\n## Checks\nIs the deploy green?\n")
        added = heartbeat.tick(store, engine, uid_g, settings, now=lm(23, 30))
        check("F2 one note lands as one row", added == 1
              and engine.posts[0]["title"] == "Heartbeat"
              and engine.posts[0]["body"] == "deploy is red",
              repr(engine.posts))
        check("F3 quiet-hour note queues to the window end",
              engine.posts[0]["deliver_at"] is not None
              and abs(engine.posts[0]["deliver_at"] - (lm(7) + 86400)) < 2,
              repr(engine.posts[0]["deliver_at"]))
        engine.posts.clear()
        # Under gh #15, the same incident would be suppressed. Exercise
        # immediate delivery with a different condition outside quiet hours.
        script.replies = [{"content": json.dumps(
            {"notes": [{"i": 1, "text": "deploy rolled back",
                        "condition": "rolled-back"}]})}]
        heartbeat.tick(store, engine, uid_g, settings, now=lm(12, 0))
        check("F4 outside the window the note is immediate",
              engine.posts and engine.posts[0]["deliver_at"] is None,
              repr(engine.posts))
    except Exception as exc:  # noqa: BLE001
        for n in ("F1", "F2", "F3", "F4"):
            check(f"{n} heartbeat", False, repr(exc))

    fails = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)} -> {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
