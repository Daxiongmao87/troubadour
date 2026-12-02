"""gh #53 regression: digest harvest is scoped to the turn that fired.

The nightly and cron digest harvests ran events_after(chat_id, 0) -
the last assistant_message in the whole chat - so a turn still running
at the deadline, or a silent turn after an older reply, posted a stale
digest of a previous turn. Pins:

  1. the wait deadlines are config.py env knobs (TROUBADOUR_NIGHTLY_WAIT_S
     / TROUBADOUR_CRON_WAIT_S), not hardcoded literals;
  2. fresh turn: digest body == the fresh reply capped to 200 chars like
     work_done; no stale text rides along; cadence advances;
  3. silent turn with an OLD reply in the chat: posts nothing;
  4. silent turn with an OLD reply covered by an active compaction
     summary: posts nothing (harvest window starts at the turn);
  5. busy-at-deadline: posts nothing, cadence still advances;
  6. cron digest, same call: a completed silent turn with an OLD reply
     in the chat posts no stale Cron summary; the wait deadline comes
     from config.CRON_WAIT_S read at fire time.

Script-style like test_compaction.py: PASS/FAIL per check, exit non-zero
on any FAIL. Pure store + scripted fake engine - no server, no LLM, no
browser. Env is set before the first server import so config picks the
wait knobs and the temp DB up. Against the unfixed code checks 1-6 FAIL;
check 5 pays the hardcoded 120 s deadline, the green run is ~4 s.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="tb53-"))
os.environ["TROUBADOUR_DB_PATH"] = str(TMP / "d.db")
os.environ["TROUBADOUR_SANDBOX_ROOT"] = str(TMP / "sandboxes")
os.environ["TROUBADOUR_UPLOAD_ROOT"] = str(TMP / "uploads")
os.environ["TROUBADOUR_NIGHTLY_WAIT_S"] = "1"
os.environ["TROUBADOUR_CRON_WAIT_S"] = "1"
os.environ["TROUBADOUR_CRON_TICK_S"] = "1"

from server import config  # noqa: E402
from server import deps  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


class FakeEngine:
    """Scripted engine: submit records and (optionally) lands a reply;
    is_busy drains a scripted queue, then reports ``tail_busy``."""

    def __init__(self, store, reply=None, busy_q=(), tail_busy=False):
        self.store = store
        self.reply = reply
        self.busy_q = list(busy_q)
        self.tail_busy = tail_busy
        self.submits = 0

    def user_busy(self, user_id):
        return False
    def user_busy_human(self, user_id):
        # gh #72: the proactive pass asks the humans-only predicate;
        # the scripted engine is never busy on either axis.
        return False

    def submit_user_message(self, user_id, chat_id, text, source="engine",
                            label=None, **kw):
        self.submits += 1
        self.store.events_append(chat_id, "user_message",
                                 {"text": text, "source": source})
        if self.reply is not None:
            self.store.events_append(chat_id, "assistant_message",
                                     {"text": self.reply})

    def is_busy(self, chat_id):
        if self.busy_q:
            return self.busy_q.pop(0)
        return self.tail_busy


def make_user(store, tag):
    uid = store.create_user(f"gh53{tag}@x.io", "gh53-pass-1")
    store.settings_put(uid, {"base_url": "http://127.0.0.1:9/v1",
                             "model": "fake", "proactive": "all",
                             "paused": False})
    store.settings_set_nightly_last(uid, 0)
    return uid, store.assistant_chat(uid)


def digest_rows(store, uid):
    return [x for x in store.feed_list(uid, after_id=0)
            if x["kind"] == "digest"]


def nightly_fire(uid):
    from server.nightly import _fire
    _fire(uid)


def main():
    store = deps.store

    # 1. the wait deadlines are env-driven config, not literals.
    check("config NIGHTLY_WAIT_S reads env",
          getattr(config, "NIGHTLY_WAIT_S", None) == 1,
          repr(getattr(config, "NIGHTLY_WAIT_S", None)))
    check("config CRON_WAIT_S reads env",
          getattr(config, "CRON_WAIT_S", None) == 1,
          repr(getattr(config, "CRON_WAIT_S", None)))

    # 2. fresh turn: digest == fresh reply capped to 200; no stale text.
    uid2, chat2 = make_user(store, "b")
    store.events_append(chat2, "assistant_message", {"text": "OLD DIGEST"})
    deps.engine = FakeEngine(store, reply="F" * 500)
    nightly_fire(uid2)
    rows2 = digest_rows(store, uid2)
    check("fresh turn posts exactly one digest", len(rows2) == 1,
          f"n={len(rows2)}")
    body2 = rows2[0]["body"] if rows2 else ""
    check("digest body is the fresh reply only",
          body2 == "F" * 200, f"head={body2[:40]!r} len={len(body2)}")
    st2 = store.settings_get(uid2)
    check("fresh turn advances cadence",
          float(st2.get("nightly_last") or 0) > 0)

    # 3. silent turn with an OLD reply present: posts nothing.
    uid3, chat3 = make_user(store, "c")
    store.events_append(chat3, "assistant_message", {"text": "OLD DIGEST"})
    deps.engine = FakeEngine(store, reply=None)
    nightly_fire(uid3)
    rows3 = digest_rows(store, uid3)
    check("silent turn posts no stale digest", not rows3, str(rows3)[:200])

    # 4. OLD reply covered by an active compaction summary: nothing.
    uid4, chat4 = make_user(store, "d")
    old = store.events_append(chat4, "assistant_message",
                              {"text": "COVERED OLD"})
    store.events_append(chat4, "summary",
                        {"text": "SUMMARY", "covers_to": old["seq"]})
    deps.engine = FakeEngine(store, reply=None)
    nightly_fire(uid4)
    rows4 = digest_rows(store, uid4)
    check("silent turn posts nothing under active summary", not rows4,
          str(rows4)[:200])

    # 5. busy at the deadline: posts nothing, cadence still advances.
    uid5, chat5 = make_user(store, "e")
    store.events_append(chat5, "assistant_message", {"text": "OLD DIGEST"})
    deps.engine = FakeEngine(store, reply=None, tail_busy=True)
    t0 = time.time()
    nightly_fire(uid5)
    waited = time.time() - t0
    rows5 = digest_rows(store, uid5)
    check("busy-at-deadline posts no digest", not rows5,
          f"waited={waited:.1f}s rows={str(rows5)[:120]}")
    st5 = store.settings_get(uid5)
    check("busy-at-deadline advances cadence",
          float(st5.get("nightly_last") or 0) > 0)

    # 6. cron digest, silent turn: the old full-chat harvest posts the
    # stale Cron summary within ~2 s; the scoped harvest posts nothing.
    from server.engine import Engine
    uid6, chat6 = make_user(store, "f")
    store.events_append(chat6, "assistant_message", {"text": "OLD CRON"})
    eng = Engine(store=store, manager=None, hub=None)
    fake = FakeEngine(store, reply=None)
    eng.submit_user_message = fake.submit_user_message
    eng.is_busy = fake.is_busy
    cron_id = store.cron_add(uid6, "tick", "100")
    with store._lock:
        store._conn.execute("UPDATE crons SET next_run = 1 WHERE id = ?",
                            (cron_id,))
        store._conn.commit()
    stop = threading.Event()
    th = threading.Thread(target=eng.cron_loop, args=(stop,), daemon=True)
    th.start()
    time.sleep(2.5)
    stop.set()
    th.join(timeout=5)
    rows6 = digest_rows(store, uid6)
    check("cron silent turn posts no stale digest", not rows6,
          str(rows6)[:200])

    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} checks passed")
    shutil.rmtree(TMP, ignore_errors=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
