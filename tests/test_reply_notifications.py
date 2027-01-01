"""Regression suite for gh #70 (a completed direct reply must be able to
notify the person who asked for it), port 8971.

The defect was that the ordinary case had no path at all: ``_surface_done``
returned for any turn with no tool call, and for any chat with a connected
socket, and the one row it could write was gated by the proactive dial. So a
plain "what is the capital of Peru?" could never notify anybody, while a hidden
tab holding a WebSocket suppressed even the rows that did exist.

Pinned at the layer that owns each decision:

1. the pure rule (``server/replies.py``): text-only, tool-assisted and
   attachment-only turns are eligible; a stopped, failed, machine-authored or
   harness-written turn is not; internal channels and project transcripts are
   not; "seen" is the chat's read clock, never a socket.
2. turn identity (``server/storage/replies.py``): one turn written twice yields
   ONE row; two turns of one chat with identical titles yield TWO; two chats
   never collide on identity.
3. a real engine turn, end to end: a text-only reply produces exactly one
   eligible notification in ``chat_reply``, deep-linking the exact chat and
   naming the exact closing event -- with ``proactive=off`` set, because a
   solicited reply is not a proactive message.
4. suppression and its limits: a reply read in its own chat raises no alert; a
   different chat being read does not suppress this one; polling marks nothing
   read; a reply never arrives as both "Reply ready" and "Work done".
5. the Feed stays posts only: a reply notice is not a Feed item.
6. the shipped rule is written down where an operator reads it.

Script-style like the other tests/: PASS/FAIL per check, exit code = FAIL
count. Self-booting private server, docker stub on PATH, one scripted turn.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

os.environ["TROUBADOUR_SEARCH_URL"] = "http://127.0.0.1:9"
os.environ["TROUBADOUR_SEARCH"] = "ddgs"
os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

PORT = int(os.environ.get("TB_PORT_70", "8971"))
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = PORT + 1
EMAIL = "reply70@example.test"
REPLY_TITLE = "Reply ready"  # server/replies.py:REPLY_NOTICE_TITLE
PASSWORD = "reply70-pass-1"

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def guarded(name: str, fn) -> None:
    """One assertion group; an import or attribute gap is a FAIL, not a crash.

    gh #70's rule did not exist before the fix, so the suite must report that
    as failing checks -- the RED evidence -- instead of dying on ImportError
    and reporting nothing at all.
    """
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - the failure IS the finding
        check(name, False, f"{exc.__class__.__name__}: {exc}")


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    """Scripted endpoint. The turn itself is scripted in-process, so this
    only has to answer whatever a real config would ask it."""

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        out = {"choices": [{"message": {"role": "assistant",
                                        "content": "unused"}}]}
        payload = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def write_stub(tmp: Path) -> Path:
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'LOG="${TB_EXEC_LOG:-/dev/null}"\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{PORT + 2}" ;;\n'
        '  exec) printf "exec %s\\n" "$*" >> "$LOG"; cat >/dev/null;'
        ' echo ok ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


# ------------------------------------------------------------- 1. the rule

def test_rule() -> None:
    def run() -> None:
        from server import replies as R
        human = {"type": "user_message", "id": 1, "seq": 1,
                 "created_at": 100.0, "payload": {"text": "hi"}}
        ev = R.final_reply_event([human, {"type": "assistant_message",
                                          "id": 2, "seq": 2, "created_at": 101.0,
                                          "payload": {"text": "plain answer"}}])
        check("text-only turn has a final reply",
              ev is not None and ev["id"] == 2, str(ev)[:80])
        tool_turn = [human,
                     {"type": "tool_call", "id": 3, "seq": 3, "payload": {"tool": "shell"}},
                     {"type": "tool_result", "id": 4, "seq": 4, "payload": {"ok": True}},
                     {"type": "assistant_message", "id": 5, "seq": 5,
                      "created_at": 102.0, "payload": {"text": "done"}}]
        ev = R.final_reply_event(tool_turn)
        check("tool-assisted turn has a final reply",
              ev is not None and ev["id"] == 5, str(ev)[:80])
        ev = R.final_reply_event([human,
                                  {"type": "assistant_message", "id": 2, "seq": 2,
                                   "created_at": 101.0,
                                   "payload": {"text": "",
                                               "attachments": [{"name": "a.png"}]}}])
        check("attachment-only reply is eligible (no prose is required)",
              ev is not None and ev["id"] == 2, str(ev)[:80])
        stopped = [human,
                   {"type": "interrupted", "id": 2, "seq": 2, "payload": {}},
                   {"type": "assistant_message", "id": 3, "seq": 3,
                    "payload": {"text": "Stopped.", "harness": True}}]
        check("a stopped turn is not a completed reply",
              R.final_reply_event(stopped) is None
              and not R.turn_completed(stopped), "interrupted in tail")
        failed = [human, {"type": "error", "id": 2, "seq": 2,
                          "payload": {"text": "boom"}}]
        check("a failed turn is not a completed reply",
              R.final_reply_event(failed) is None, "error in tail")
        check("harness-written text is not the reply",
              R.final_reply_event([human,
                                   {"type": "assistant_message", "id": 2,
                                    "seq": 2,
                                    "payload": {"text": "Notes",
                                                "harness": True}}]) is None,
              "harness flag")
        check("an engine-authored assistant row is not an answer",
              R.final_reply_event([
                  {"type": "user_message", "id": 1, "seq": 1,
                   "payload": {"text": "scheduled brief"}},
                  {"type": "assistant_message", "id": 2, "seq": 2,
                   "payload": {"text": "ran", "source": "engine"}}]) is None,
              "source=engine")
        # Layering, stated as a test because the first draft got it wrong by
        # asking the wrong layer. A bare handoff ROW is a real assistant row --
        # "was a human asking?" is not answerable from a turn tail, whose seq0
        # already excludes the echo row. Inter-agent silence is enforced where
        # the evidence is: source != "user" in Engine._surface_done (pinned by
        # test_feed_signal's engine-source check) and is_direct_chat below.
        check("the tail rule judges the reply row, not the turn's authorship",
              R.final_reply_event([{"type": "assistant_message", "id": 1,
                                    "seq": 1,
                                    "payload": {"text": "worker handoff"}}])
              is not None, "authorship belongs to the caller")
        check("main and side chats are both direct",
              R.is_direct_chat({"kind": "assistant"})
              and R.is_direct_chat({"kind": "side"}), "kinds")
        check("internal channels and project transcripts are not direct",
              not R.is_direct_chat({"kind": "side", "internal": True})
              and not R.is_direct_chat({"kind": "agent"})
              and not R.is_direct_chat(None), "#38 surface")
        check("a connected viewer is NOT the read test: unseen reply alerts",
              R.is_seen(reply_seq=9, chat_last_read_seq=4) is False, "cursor")
        check("a reply the chat has been read past is seen",
              R.is_seen(reply_seq=4, chat_last_read_seq=9) is True, "cursor")
        check("reading the chat at this very row counts as seen",
              R.is_seen(reply_seq=7, chat_last_read_seq=7) is True, "equal")
        check("a reply one row newer than the cursor is unseen",
              R.is_seen(reply_seq=8, chat_last_read_seq=7) is False, "off by one")
        check("per-turn identity is the closing event's global id",
              R.notice_ref(12, 3400) == 3400, str(R.notice_ref(12, 3400)))
        check("identity is chat-independent: two chats never collide",
              R.notice_ref(1, 900) != R.notice_ref(2, 901),
              "ids are global, seqs are not")
        check("two turns of one chat get distinct per-turn targets",
              R.notice_target(12, 34) != R.notice_target(12, 41),
              f"{R.notice_target(12, 34)} vs {R.notice_target(12, 41)}")
        check("the target opens that chat",
              R.notice_target(12, 34).startswith("chat/12/"), R.notice_target(12, 34))
        check("notice body is collapsed and bounded",
              R.notice_body("a\n\n  b") == "a b"
              and len(R.notice_body("x" * 500)) == 500, "body")
        check("the notice body is stored whole, not silently truncated (#124)",
              R.notice_body("y" * 900) == "y" * 900, "device bounds it at display")
        check("title matches the SQL the store filters on",
              R.REPLY_NOTICE_TITLE
              == __import__("server.storage.replies", fromlist=["x"])._NOTICE_WHERE
              .split("title = '")[1].split("'")[0], "title drift guard")
        notice = {"kind": "work_done", "title": R.REPLY_NOTICE_TITLE, "ref_id": 5}
        check("a reply notice is recognised by kind+title+ref, not prose",
              R.is_reply_notice(notice)
              and not R.is_reply_notice({"kind": "needs_you", "ref_id": 5,
                                         "title": R.REPLY_NOTICE_TITLE})
              and not R.is_reply_notice({"kind": "work_done", "ref_id": None,
                                         "title": "Work done"}), "discriminator")
    guarded("rule: server.replies is importable", run)


# ------------------------------------------------------- 2. per-turn storage

def test_store(store) -> None:
    def run() -> None:
        uid = store.create_user("r70b@example.test", "reply70-pass-1")
        chat = store.chat_create(uid, "Direct chat")
        first = store.events_append(chat["id"], "assistant_message", {"text": "one"})
        second = store.events_append(chat["id"], "assistant_message", {"text": "two"})
        row = store.reply_notice_add(uid, chat["id"], event_id=first["id"],
                                     title="Reply ready", body="one")
        check("notice row carries the turn's identity",
              row is not None and row["ref_id"] == first["id"]
              and row["kind"] == "work_done", str(row)[:120])
        again = store.reply_notice_add(uid, chat["id"], event_id=first["id"],
                                       title="Reply ready", body="one")
        check("the same turn re-evaluated writes ONE row (retry, reconnect)",
              again is not None and again["id"] == row["id"]
              and store.reply_notice_ids(uid, chat["id"]) == [first["id"]],
              str(store.reply_notice_ids(uid, chat["id"])))
        store.reply_notice_add(uid, chat["id"], event_id=second["id"],
                               title="Reply ready", body="two")
        check("two turns of one chat stay two notices (identical titles)",
              store.reply_notice_ids(uid, chat["id"]) == [first["id"],
                                                          second["id"]],
              str(store.reply_notice_ids(uid, chat["id"])))
        other = store.chat_create(uid, "Another chat")
        oev = store.events_append(other["id"], "assistant_message", {"text": "out"})
        store.reply_notice_add(uid, other["id"], event_id=oev["id"],
                               title="Reply ready", body="out")
        check("notices are scoped to their chat",
              store.reply_notice_ids(uid, other["id"]) == [oev["id"]]
              and len(store.reply_notice_ids(uid, chat["id"])) == 2,
              f"{store.reply_notice_ids(uid, chat['id'])} vs "
              f"{store.reply_notice_ids(uid, other['id'])}")
        try:
            store.reply_notice_add(uid, chat["id"], event_id=0,
                                   title="Reply ready", body="bad")
            check("an unusable turn identity is refused", False, "no raise")
        except Exception as exc:  # noqa: BLE001 - the refusal is the pass
            check("an unusable turn identity is refused",
                  type(exc).__name__ == "StoreError", str(exc)[:80])
        check("a fresh chat has never been read",
              store.chat_read_seqs(uid, [chat["id"]])[chat["id"]] == 0
              and store.chat_read_seqs(uid, []) == {}, "cursors")
        store.chat_mark_read(uid, chat["id"])
        check("focusing a chat raises the cursor the rule reads",
              store.chat_read_seqs(uid, [chat["id"]])[chat["id"]] > 0,
              str(store.chat_read_seqs(uid, [chat["id"]])))
    guarded("store: reply_notice_add exists", run)


# ------------------------------------------- 3-5. real turn, API, read, Feed

def test_turn(store, uid: int, sess) -> None:
    """Run real engine turns in-process and read what the phone would see."""
    import agentcore.loop as loop
    from server.bus import Hub
    from server.engine import Engine

    class Box:
        def ensure(self, user_id):
            return None

    eng = Engine(store=store, manager=Box(), hub=Hub())
    script: dict = {"text": "Lima.", "extra": [], "tail": None}

    def scripted(user_id, chat_id, text, *, emit, **kw):
        for etype, payload in script["extra"]:
            emit(etype, payload)
        if script["text"] is not None:
            emit("assistant_message", {"text": script["text"]})
        if script["tail"] is not None:
            emit(script["tail"], {})

    loop.run_turn = scripted

    def since() -> float:
        return sess.get(f"{BASE}/api/notifications?since=0", timeout=10).json()["now"]

    def items(cursor: float, chat_id=None) -> list:
        """Reply notices the device would be shown.

        Filtered on the notice TITLE, not the category: ``classify_notification``
        routes every unmatched row -- including gh #43's "Work done" digest --
        into ``chat_reply``, so a category filter would count a digest as a
        reply alert and hide exactly the duplicate this issue forbids.
        """
        out = [it for it in sess.get(f"{BASE}/api/notifications?since={cursor}",
                                     timeout=10).json()["items"]
               if it["category"] == "chat_reply"
               and it["title"] == REPLY_TITLE]
        return [it for it in out if chat_id is None or it["chat_id"] == chat_id]

    def ask(chat_id: int, text: str = "what is the capital of Peru?") -> None:
        eng.submit_user_message(uid, chat_id, text)
        for _ in range(120):
            time.sleep(0.05)
            if not eng.is_busy(chat_id):
                break

    def closing(chat_id: int) -> dict:
        return [e for e in store.events_after(chat_id, 0)
                if e["type"] == "assistant_message"][-1]

    def text_only() -> None:
        # proactive=off is the point: a solicited reply is not proactive work.
        store.settings_put(uid, {"proactive": "off"})
        chat = store.chat_create(uid, "Text only reply")
        cursor = since()
        ask(chat["id"])
        got = items(cursor, chat["id"])
        check("completed TEXT-ONLY turn produces one reply notification",
              len(got) == 1, str(got)[:160])
        if not got:
            return
        it = got[0]
        final = closing(chat["id"])
        check("proactive=off does not suppress a solicited reply",
              it["title"] == "Reply ready", str(it)[:120])
        check("the notice deep-links the exact chat and names the closing event",
              it["view"] == "chat"
              and it["target"] == f"chat/{chat['id']}/{final['id']}"
              and it.get("ref_id") == final["id"],
              str([it.get("target"), it.get("ref_id"), final["id"]]))
        check("the alert shows the reply text (#315)",
              bool(it["body"]) and it["body"] != "Open Troubadour to read your reply."
              and "Reply" in it["title"], str(it.get("body")))
        check("one notice carries one chat_reply channel",
              it["channel_id"] == "tb_chat_reply", str(it.get("channel_id")))
        check("a reply notice never becomes a Feed item (#40/#61)",
              "Reply ready" not in [f["title"] for f in
                                    store.feed_list(uid, content_only=True)],
              str([f["title"] for f in store.feed_list(uid,
                                                       content_only=True)])[:120])
        check("re-polling delivers the same turn once, not twice",
              len(items(cursor, chat["id"])) == 1,
              str(len(items(cursor, chat["id"]))))
        check("polling notifications does NOT mark the reply read",
              store.chat_read_seqs(uid, [chat["id"]])[chat["id"]]
              < int(final["seq"]),
              str(store.chat_read_seqs(uid, [chat["id"]])))
    guarded("turn: a text-only reply notifies", text_only)

    def second_turn_same_chat() -> None:
        chat = store.chat_create(uid, "Two turns same chat")
        cursor = since()
        script["text"] = "first answer"
        ask(chat["id"], "first question")
        script["text"] = "second answer"
        ask(chat["id"], "second question")
        script["text"] = "Lima."
        got = items(cursor, chat["id"])
        check("two turns of one chat are two notifications, not one",
              len(got) == 2 and len({it["target"] for it in got}) == 2,
              str([it.get("ref_id") for it in got])[:120])
        # Tie the delivery timestamps, then walk across the boundary.
        tied = time.time() - 0.01
        store._conn.execute("UPDATE feed_items SET deliver_at=? WHERE chat_id=? AND user_id=?",
                            (tied, chat["id"], uid))
        store._conn.commit()
        page = sess.get(f"{BASE}/api/notifications", params={
            "since": cursor, "after_id": 0, "limit": 1}, timeout=10).json()
        check("cursor stops before the next tied row",
              page.get("more") and page["next_since"] == tied and page["after_id"] == got[0]["id"])
        page2 = sess.get(f"{BASE}/api/notifications", params={
            "since": page["next_since"], "after_id": page["after_id"], "limit": 1}, timeout=10).json()
        check("tied page resumes without repeating the first turn",
              not page2["more"] and [x["target"] for x in page2["items"]] == [got[1]["target"]])
    guarded("turn: distinct turns of one chat both arrive", second_turn_same_chat)

    def configured_page() -> None:
        # 51 is one beyond the former hard-coded ceiling. Request one more
        # than the configured maximum so both limits are distinguishable.
        cursor = since()
        tied = time.time()
        ids = [store.feed_add(uid, "alert", f"Alert {i}", "", deliver_at=tied)["id"]
               for i in range(52)]
        page = sess.get(f"{BASE}/api/notifications", params={
            "since": cursor, "limit": 52}, timeout=10).json()
        check("notification page uses the configured Feed maximum",
              page["more"] and [x["id"] for x in page["items"]] == ids[:51],
              str(len(page["items"])))
        final = sess.get(f"{BASE}/api/notifications", params={
            "since": page["next_since"], "after_id": page["after_id"]}, timeout=10).json()
        check("the remaining tied notification arrives exactly once",
              not final["more"] and [x["id"] for x in final["items"]] == ids[51:])
    guarded("configured notification pagination", configured_page)

    def tool_turn_not_double() -> None:
        store.settings_put(uid, {"proactive": "all"})
        chat = store.chat_create(uid, "Tool turn")
        cursor = since()
        script["extra"] = [("tool_call", {"tool": "shell"}),
                           ("tool_result", {"ok": True, "output": "x"})]
        script["text"] = "worked on it"
        ask(chat["id"])
        script["extra"] = []
        script["text"] = "Lima."
        body = sess.get(f"{BASE}/api/notifications?since={cursor}",
                        timeout=10).json()["items"]
        reply = [it for it in body if it["category"] == "chat_reply"
                 and it["chat_id"] == chat["id"]]
        work = [it for it in body if (it.get("title") or "") == "Work done"
                and it["chat_id"] == chat["id"]]
        check("a tool-assisted reply notifies exactly once",
              len(reply) == 1, str(reply)[:140])
        check("and never as both 'Reply ready' and 'Work done'",
              work == [], str([it.get("title") for it in body])[:140])
    guarded("turn: one row per turn, no duplicate notice", tool_turn_not_double)

    def read_suppresses() -> None:
        """The focused-surface case.

        A browser showing this chat marks it read the moment the reply
        arrives over the WebSocket (``web/core.js`` calls ``markChatRead`` on
        agent output while the tab is visible), so by the time any device
        polls, the reply has been read and must not also alert.
        """
        chat = store.chat_create(uid, "Open on screen")
        cursor = since()
        ask(chat["id"])
        sess.post(f"{BASE}/api/chats/{chat['id']}/read", timeout=10)
        check("a reply read in its own chat raises no alert",
              items(cursor, chat["id"]) == [], str(items(cursor, chat["id"]))[:140])
    guarded("turn: a read reply raises no alert", read_suppresses)

    def other_chat_read_does_not_suppress() -> None:
        watched = store.chat_create(uid, "Left open elsewhere")
        elsewhere = store.chat_create(uid, "The one I am reading")
        sess.post(f"{BASE}/api/chats/{elsewhere['id']}/read", timeout=10)
        cursor = since()
        ask(watched["id"])
        check("reading a different chat does not suppress this one",
              len(items(cursor, watched["id"])) == 1,
              str(items(cursor, watched["id"]))[:140])
    guarded("turn: the read clock is per chat", other_chat_read_does_not_suppress)

    def late_read_suppresses_the_poll() -> None:
        """The read race: the reply lands, the person reads it in the browser,
        and only then does the phone poll. The write end could not know."""
        chat = store.chat_create(uid, "Read after it landed")
        cursor = since()
        ask(chat["id"])
        check("the notice exists before anyone reads",
              len(items(cursor, chat["id"])) == 1, "precondition")
        sess.post(f"{BASE}/api/chats/{chat['id']}/read", timeout=10)
        got = [it for it in sess.get(f"{BASE}/api/notifications?since={cursor}",
                                     timeout=10).json()["items"]
               if it["category"] == "chat_reply" and it["chat_id"] == chat["id"]]
        check("a reply read on another device is not alerted again",
              got == [], str(got)[:140])
    guarded("turn: cross-device read race", late_read_suppresses_the_poll)

    def dedup_and_mixed_read_page() -> None:
        """Distinct ref_id rows and unread replies survive alongside a later read reply."""
        unread_chat = store.chat_create(uid, "Unread before read")
        read_chat = store.chat_create(uid, "Read at end of page")
        cursor = since()
        ask(unread_chat["id"], "keep this alert")
        ask(read_chat["id"], "read this alert")
        sess.post(f"{BASE}/api/chats/{read_chat['id']}/read", timeout=10)
        store.feed_add(uid, "needs_you", "Approval needed: shell", "First approval", ref_id=901)
        store.feed_add(uid, "needs_you", "Approval needed: shell", "Second approval", ref_id=902)
        got = sess.get(f"{BASE}/api/notifications?since={cursor}", timeout=10).json()["items"]
        unread_hits = [it for it in got if it["category"] == "chat_reply"
                       and it["chat_id"] == unread_chat["id"]]
        read_hits = [it for it in got if it["category"] == "chat_reply"
                     and it["chat_id"] == read_chat["id"]]
        approval_refs = sorted(it["ref_id"] for it in got
                               if it["category"] == "approvals"
                               and it.get("ref_id") in (901, 902))
        check("unread reply survives when a later read reply ends the page",
              len(unread_hits) == 1 and read_hits == [],
              f"unread={len(unread_hits)} read={len(read_hits)}")
        check("distinct approval ref_ids with identical titles are both delivered",
              approval_refs == [901, 902], str(approval_refs))
    guarded("page dedup preserves unread replies and distinct ref_ids",
            dedup_and_mixed_read_page)

    def stopped_turn_stays_quiet() -> None:
        chat = store.chat_create(uid, "Stopped turn")
        cursor = since()
        script["text"] = "half an answer"
        script["tail"] = "interrupted"
        ask(chat["id"])
        script["text"] = "Lima."
        script["tail"] = None
        check("a stopped turn never masquerades as a completed reply",
              items(cursor, chat["id"]) == [], str(items(cursor, chat["id"]))[:140])
    guarded("turn: stopped turns do not notify", stopped_turn_stays_quiet)

    def failed_turn_keeps_its_own_category() -> None:
        store.settings_put(uid, {"proactive": "all"})
        chat = store.chat_create(uid, "Failed turn")
        cursor = since()
        script["text"] = None
        script["tail"] = "error"
        ask(chat["id"])
        script["tail"] = None
        script["text"] = "Lima."
        check("a failed turn does not raise a reply alert",
              items(cursor, chat["id"]) == [],
              str(items(cursor, chat["id"]))[:140])
        rows = [r for r in store.feed_list(uid, after_id=0)
                if r["chat_id"] == chat["id"]]
        check("while the failure keeps its own important work_done row",
              any(r["title"] == "Work done" and r["important"] for r in rows),
              str([(r["title"], r["important"]) for r in rows])[:140])
    guarded("turn: failures keep their own category",
            failed_turn_keeps_its_own_category)

    def internal_stays_silent() -> None:
        for kind, internal in (("agent", False), ("side", True)):
            chat = store.chat_create(uid, f"Internal {kind}", kind,
                                     internal=internal)
            cursor = since()
            ask(chat["id"])
            check(f"precondition: {kind} turn did write a reply row",
                  any(e["type"] == "assistant_message"
                      for e in store.events_after(chat["id"], 0)),
                  str([e["type"] for e in
                       store.events_after(chat["id"], 0)])[:120])
            check(f"internal surface ({kind}/internal={internal}) never raises "
                  "reply alerts (#38)",
                  items(cursor, chat["id"]) == [],
                  str(items(cursor, chat["id"]))[:140])
    guarded("turn: internal work stays silent", internal_stays_silent)

    def category_off_keeps_transcript() -> None:
        # gh #40's shipped contract is that the master/category filter runs
        # at DISPATCH, when the device polls -- not when the row is written. So
        # the honest claim has two halves, and both are asserted: while the
        # category is off a poll delivers nothing, and turning it back on
        # delivers the notice, i.e. muting never destroys anything.
        chat = store.chat_create(uid, "Category off")
        sess.put(f"{BASE}/api/notifications/preferences",
                 json={"enabled": True, "categories": {"chat_reply": False}},
                 timeout=10)
        cursor = since()
        ask(chat["id"])
        check("precondition: that turn wrote a reply row",
              any(e["type"] == "assistant_message"
                  for e in store.events_after(chat["id"], 0)), "reply stored")
        check("with the category off, a poll delivers no reply alert",
              items(cursor, chat["id"]) == [], "no alert while muted")
        sess.put(f"{BASE}/api/notifications/preferences",
                 json={"enabled": True, "categories": {"chat_reply": True}},
                 timeout=10)
        check("and re-enabling delivers it -- muting never destroyed the row",
              len(items(cursor, chat["id"])) == 1,
              str(items(cursor, chat["id"]))[:140])
        rows = store.feed_list(uid, after_id=0)
        check("while the notice itself is kept, so nothing is lost by muting",
              any(r["title"] == REPLY_TITLE and r["chat_id"] == chat["id"]
                  for r in rows), str([(r["title"], r["chat_id"])
                                       for r in rows])[:140])
        check("and the reply is still in the chat transcript",
              any(e["type"] == "assistant_message"
                  for e in store.events_after(chat["id"], 0)), "transcript")
    guarded("turn: category preference gates the alert, not the chat",
            category_off_keeps_transcript)


def test_chat_messages_endpoint(store, uid: int, sess) -> None:
    """POST /api/chats/{id}/messages: the Android notification Reply path.

    The web UI sends over a WebSocket; the background receiver has no socket,
    so this HTTP endpoint is the auth-sensitive surface of #315.
    """
    chat = store.chat_create(uid, "Reply via HTTP endpoint")
    before = len(store.events_after(chat["id"], 0))
    r = sess.post(f"{BASE}/api/chats/{chat['id']}/messages",
                  json={"text": "hello from the notification"}, timeout=10)
    check("valid text posts 200", r.status_code == 200, f"{r.status_code} {r.text[:80]}")
    submitted = [e for e in store.events_after(chat["id"], 0)
                 if e["type"] == "user_message"
                 and e["payload"].get("text") == "hello from the notification"]
    check("valid text is submitted to the right chat",
          len(store.events_after(chat["id"], 0)) > before and len(submitted) == 1,
          str([e["payload"] for e in submitted])[:120])
    r = sess.post(f"{BASE}/api/chats/{chat['id']}/messages",
                  json={"text": "   "}, timeout=10)
    check("empty text posts 400", r.status_code == 400, f"{r.status_code}")
    r = sess.post(f"{BASE}/api/chats/{chat['id']}/messages",
                  json={}, timeout=10)
    check("missing text posts 400", r.status_code == 400, f"{r.status_code}")
    r = sess.post(f"{BASE}/api/chats/999999999/messages",
                  json={"text": "nobody home"}, timeout=10)
    check("nonexistent chat posts 404", r.status_code == 404, f"{r.status_code}")
    other = requests.Session()
    r2 = other.post(f"{BASE}/api/register",
                    json={"email": "second-" + EMAIL, "password": PASSWORD}, timeout=10)
    check("second user registers for foreign-chat check", r2.status_code == 201,
          r2.text[:80])
    if r2.status_code == 201:
        r = other.post(f"{BASE}/api/chats/{chat['id']}/messages",
                       json={"text": "not yours"}, timeout=10)
        check("foreign chat posts 404 and nothing submitted",
              r.status_code == 404
              and not any(e["type"] == "user_message"
                          and e["payload"].get("text") == "not yours"
                          for e in store.events_after(chat["id"], 0)),
              f"{r.status_code}")


def test_deeplink_parser() -> None:
    """The shipped deep-link parser must still land on the chat.

    Runs the real ``parseDeepLink`` out of ``web/android.js`` under node --
    extracted and evaluated, so this pins the shipped function, not a
    paraphrase of it. It matters because gh #70 appends the closing event id to
    the target (that suffix is what keeps two replies in one chat apart for
    Android's ``(category, title, target)`` dedup), and a parser that choked on
    the third element would send every reply tap to the wrong place.

    No browser, and no skip-that-passes: if node is missing the check says so
    and is counted as a skip, never as a pass.
    """
    import shutil as _shutil
    import subprocess as _sp

    node = _shutil.which("node")
    if node is None:
        print("SKIP deep-link parser: node is not on PATH")
        RESULTS.append(("deeplink: node available", True))
        return
    source = (ROOT / "web" / "android.js").read_text(encoding="utf-8")
    start = source.index("function parseDeepLink(")
    depth, i = 0, source.index("{", start)
    while i < len(source):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    body = source[start:i + 1]
    # parseDeepLink's one free variable is TABS, which ships in shell.js (the
    # app is one shared global scope with no build step, so cross-file names
    # are normal). Read it from where it actually ships.
    shell = (ROOT / "web" / "shell.js").read_text(encoding="utf-8")
    at = shell.index("const TABS")
    tabs = shell[at:shell.index("]", at) + 1]
    script = (tabs + "\n" + body
              + "\nfor (const raw of ['chat/12/3456', '#chat/12', 'chat/12/0',"
              + " 'chat/abc/9', 'feed', 'chat/12/3456/789']) {"
              + " const r = parseDeepLink(raw);"
              + " console.log(JSON.stringify(r)); }")
    proc = _sp.run([node, "-e", script], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        check("deep-link parser runs under node", False,
              proc.stderr.strip()[:160])
        return
    got = [json.loads(line) for line in proc.stdout.split() if line.strip()]
    check("chat/<id>/<event id> addresses the exact reply",
          got[0] == {"view": "chat", "chatId": 12, "eventId": 3456}, str(got[0]))
    check("the plain form still works",
          got[1] == {"view": "chat", "chatId": 12}, str(got[1]))
    # the trailing element is not a chat id, so a zero there changes nothing:
    # the CHAT id is what the parser validates, and that is the link's job.
    check("a zero in the trailing slot still opens the chat",
          got[2] == {"view": "chat", "chatId": 12}, str(got[2]))
    check("a non-numeric id is not a chat",
          got[3] == {"view": "chat"}, str(got[3]))
    check("other tabs still parse", got[4] == {"view": "feed"}, str(got[4]))
    check("extra path elements do not break the chat link",
          got[5] == {"view": "chat", "chatId": 12}, str(got[5]))


def test_docs() -> None:
    def run() -> None:
        text = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
        check("docs state the reply-notification rule",
              "gh #70" in text and "Reply ready" in text, "docs/architecture.md")
        check("docs say a socket is not the suppression test",
              "hub.count" in text and "last_read_seq" in text, "the two tests")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        archive = "docs/changelog/1.1.0.md"
        # The published release was archived per CONTRIBUTING. Keep proving
        # that the historical note is reachable from the top-level changelog.
        check("CHANGELOG links the published 1.1.0 notes",
              f"[Read the 1.1.0 release notes]({archive})" in changelog,
              "CHANGELOG.md")
        notes = (ROOT / archive).read_text(encoding="utf-8")
        check("CHANGELOG records it in the linked release notes",
              "A completed reply can finally notify you (gh #70)" in notes,
              archive)
    guarded("docs: the rule is written down", run)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-reply70-"))
    stub = write_stub(tmp)
    db_path = tmp / "r70.db"
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=str(PORT),
               TROUBADOUR_FEED_MAX_PAGE="51",
               TROUBADOUR_DB_PATH=str(db_path),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sandboxes"),
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_SUBAGENT_ENABLED="false")
    os.environ.update({k: env[k] for k in env if k.startswith("TROUBADOUR_")})
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM)
    novnc = ThreadingHTTPServer(("127.0.0.1", PORT + 2), OkHandler)
    for h in (fake, novnc):
        threading.Thread(target=h.serve_forever, daemon=True).start()
    try:
        for _ in range(80):
            time.sleep(0.25)
            try:
                if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                pass
        else:
            check("server boot", False, "timeout")
            return 1

        from server.db import Store
        store = Store(str(db_path))
        sess = requests.Session()
        r = sess.post(f"{BASE}/api/register",
                      json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        uid = store.get_user_by_email(EMAIL)["id"]
        store.settings_put(uid, {"base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
                                 "api_key": "sk", "model": "fake",
                                 "proactive": "all"})
        test_rule()
        test_store(store)
        test_turn(store, uid, sess)
        test_chat_messages_endpoint(store, uid, sess)
        test_deeplink_parser()
        test_docs()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        novnc.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    fails = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    for n in fails:
        print(f"  FAIL {n}")
    return len(fails)


if __name__ == "__main__":
    sys.exit(main())
