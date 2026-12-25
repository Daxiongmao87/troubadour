"""#258 over HTTP: POST /api/chats/{id}/rewind against the real server
and the fake LLM, judged by the fake LLM's own request log.

Expected values, written before running:
1. 404 for a chat id the user does not own; 400 for a missing to_seq and
   for a to_seq that is an assistant row; 400 for an empty edit; 400 for a
   to_seq that is true, fractional or a string, and 400 "attachment not
   found" for an attachment id that is too large for SQLite, fractional,
   true or a string. None of them writes an event.
2. mode=regen on "question 2": 200 with {mode: regen, from_seq: to_seq};
   a new assistant reply is stored; the model request that produced it
   carries "question 2" exactly once, the rewind note, and neither
   "reply 2" nor "question 3"; no second "question 2" user_message row.
3. mode=edit on "question 2" (still visible after the regen) with new
   text: 200; the turn request carries the new text; the note reaches the
   model (in the turn request, or in the summariser request when the
   fake env's 16k window compacts first and folds the rewind row); no
   logged request carries "question 2", "reply 2", "question 3" or
   "reply 3"; the old rows are still stored.
4. card_action on a card inside a withdrawn range: 409 (control: not
   refused as withdrawn before the rewind).
Script-style PASS/FAIL.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

LOG = Path(tempfile.mkdtemp(prefix="rwh-", dir=os.environ.get("TMPDIR"))) / "llm.jsonl"
os.environ["FAKE_LOG"] = str(LOG)

import requests  # noqa: E402
from journey_kit import Env  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
NOTE = "The user rewound the conversation here"


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:900]}")


def seed(store, uid, chat):
    for i in (1, 2, 3):
        store.events_append(chat, "user_message", {"text": f"question {i}"})
        store.events_append(chat, "assistant_message", {"text": f"reply {i}"})
        if i == 2:  # a card the regen on question 2 withdraws
            store.events_append(chat, "card", {"spec": {"version": 1, "title": "Pick", "components": []}})
    store.claim_greeting(uid)


def requests_log():
    return [json.loads(x) for x in LOG.read_text().splitlines() if x.strip()] if LOG.exists() else []


def turn_request():
    """The last request that is a turn, not a compaction (the fake env's
    small context window makes the server compact first)."""
    reqs = [r for r in requests_log()
            if not str(r["messages"][0].get("content", "")).startswith("You write the memory")]
    return reqs[-1] if reqs else {"messages": []}


def texts(req):
    return [m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
            for m in req["messages"]]


def main() -> int:
    env = Env(seed=seed).start()
    try:
        s = requests.Session()
        s.cookies.set("tb_session", env.new_cookie())
        url = f"{env.base}/api/chats/{env.chat}/rewind"
        evs = env.store.events_after(env.chat, 0)
        seq = {(e["type"], e["payload"].get("text")): e["seq"] for e in evs}
        card = next(e["seq"] for e in evs if e["type"] == "card")
        curl = f"{env.base}/api/chats/{env.chat}/card_action"
        pre = s.post(curl, json={"card_seq": card, "validate_only": True})
        check("1f control: the card is not refused as withdrawn before any rewind",
              "withdrawn" not in pre.text, f"{pre.status_code} {pre.text}")

        r = s.post(f"{env.base}/api/chats/999999/rewind", json={"to_seq": 1, "mode": "regen"})
        check("1a a chat that is not yours: 404", r.status_code == 404, r.text)
        r = s.post(url, json={"mode": "regen"})
        check("1b missing to_seq: 400", r.status_code == 400, r.text)
        r = s.post(url, json={"to_seq": seq[("assistant_message", "reply 2")], "mode": "regen"})
        check("1c an assistant row: 400", r.status_code == 400, r.text)
        r = s.post(url, json={"to_seq": seq[("user_message", "question 2")], "mode": "edit", "text": " "})
        check("1d an empty edit: 400", r.status_code == 400, r.text)
        r = s.post(url, json={"to_seq": seq[("user_message", "question 2")], "mode": "edit", "text": 5})
        check("1g a non-string edit text: 400, not 500", r.status_code == 400, f"{r.status_code} {r.text}")
        # gh #660: ids that are not integers are refused, not coerced
        q1 = seq[("user_message", "question 1")]
        r = s.post(url, json={"to_seq": True, "mode": "regen"})
        check(f"1h to_seq true (question 1 is seq {q1}): 400", r.status_code == 400, f"{r.status_code} {r.text}")
        r = s.post(url, json={"to_seq": q1 + 0.9, "mode": "regen"})
        check("1i a fractional to_seq: 400", r.status_code == 400, f"{r.status_code} {r.text}")
        r = s.post(url, json={"to_seq": str(q1), "mode": "regen"})
        check("1j a string to_seq: 400", r.status_code == 400, f"{r.status_code} {r.text}")
        att = env.store.attachment_add(env.uid, env.chat, "a.txt", "text/plain", 1, "a.txt")["id"]
        for tag, bad in (("1k too large for SQLite", 10 ** 30), ("1l fractional", att + 0.9),
                         (f"1m true (the upload is id {att})", True), ("1n a string", str(att))):
            r = s.post(url, json={"to_seq": q1, "mode": "edit", "text": "x", "attachments": [bad]})
            check(f"{tag} attachment id: 400 attachment not found",
                  r.status_code == 400 and "attachment not found" in r.text
                  and "Python int" not in r.text, f"{r.status_code} {r.text}")
        # 2a below answers 409 if any of these left the chat busy
        check("1e refusals wrote nothing", len(env.store.events_after(env.chat, 0)) == len(evs),
              [(e["seq"], e["type"]) for e in env.store.events_after(env.chat, 0)[len(evs):]])

        LOG.write_text("")
        q2 = seq[("user_message", "question 2")]
        r = s.post(url, json={"to_seq": q2, "mode": "regen"})
        body = r.json() if r.ok else r.text
        check("2a regen: 200 with from_seq = to_seq",
              r.status_code == 200 and body.get("mode") == "regen" and body.get("from_seq") == q2, body)
        end = time.time() + 20
        while time.time() < end and not requests_log():
            time.sleep(0.1)
        while time.time() < end and env.store.events_after(env.chat, 0)[-1]["type"] != "assistant_message":
            time.sleep(0.1)
        t = texts(turn_request())
        check("2b regen: the model saw question 2 once, the note, no reply 2 or question 3",
              sum(x == "question 2" for x in t) == 1 and any(NOTE in x for x in t)
              and "reply 2" not in t and "question 3" not in t, [x[:60] for x in t[1:]])
        dup = [e for e in env.store.events_after(env.chat, 0)
               if e["type"] == "user_message" and e["payload"].get("text") == "question 2"]
        check("2c regen: no second question 2 row", len(dup) == 1, len(dup))
        r = s.post(curl, json={"card_seq": card, "validate_only": True})
        check("2d a card inside the withdrawn range: 409", r.status_code == 409 and "withdrawn" in r.text,
              f"{r.status_code} {r.text}")

        LOG.write_text("")
        n0 = len(env.store.events_after(env.chat, 0))
        r = s.post(url, json={"to_seq": q2, "mode": "edit", "text": "question two, reworded"})
        check("3a edit: 200", r.status_code == 200, r.text)
        if not r.ok:
            print([(e["seq"], e["type"], e["payload"]) for e in env.store.events_after(env.chat, 0)])
        end = time.time() + 20
        while time.time() < end and not (
                len(env.store.events_after(env.chat, 0)) > n0 + 2
                and env.store.events_after(env.chat, 0)[-1]["type"] == "assistant_message"):
            time.sleep(0.1)
        t = texts(turn_request())
        every = [texts(q) for q in requests_log()]
        gone = {"question 2", "reply 2", "question 3", "reply 3"}
        check("3b edit: the turn request carries the new text",
              "question two, reworded" in t, [x[:60] for x in t[1:]])
        # this turn compacts first (small fake window) and the fold covers
        # the rewind row, so the note may reach the model inside the
        # summariser's request rather than the turn's; either counts
        check("3c edit: the note reached the model; no request carried a withdrawn row",
              any(NOTE in x for r in every for x in r) and not any(gone & set(r) for r in every),
              [[x[:40] for x in r[1:]] for r in every])
        kept = {e["payload"].get("text") for e in env.store.events_after(env.chat, 0)}
        check("3d edit: the old rows are still stored", {"question 2", "reply 3"} <= kept)
    finally:
        env.stop()
    fails = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
