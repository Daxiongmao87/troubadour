"""#313 over HTTP: the rewind creation path is gone, stored rewinds still
honoured. POST /api/chats/{id}/rewind against the real server.

Expected values, written before running:
1. POST /api/chats/{id}/rewind answers 405 (the static mount; no handler
   remains) for valid, missing-field and unknown-chat requests, and
   writes nothing.
2. A card inside a stored rewind's withdrawn range answers 409 on
   card_action; a card after the rewind does not.
3. The seeded stored rewind event is the only rewind event in the chat:
   the POSTs above create none.
Script-style PASS/FAIL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import requests  # noqa: E402
from journey_kit import Env  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:900]}")


def seed(store, uid, chat):
    """Three exchanges, a stored rewind withdrawing question 2 / its card
    / reply 2 (as the removed controls stored it), then a fresh card."""
    for i in (1, 2, 3):
        store.events_append(chat, "user_message", {"text": f"question {i}"})
        store.events_append(chat, "assistant_message", {"text": f"reply {i}"})
        if i == 2:  # the card the stored rewind withdraws
            store.events_append(chat, "card", {"spec": {"version": 1, "title": "Pick", "components": []}})
    r1 = next(e["seq"] for e in store.events_after(chat, 0)
              if e["type"] == "assistant_message" and e["payload"].get("text") == "reply 1")
    store.events_append(chat, "rewind", {"from_seq": r1, "mode": "edit"})
    store.events_append(chat, "card", {"spec": {"version": 1, "title": "Fresh", "components": []}})
    store.claim_greeting(uid)


def main() -> int:
    env = Env(seed=seed).start()
    try:
        s = requests.Session()
        s.cookies.set("tb_session", env.new_cookie())
        url = f"{env.base}/api/chats/{env.chat}/rewind"
        evs = env.store.events_after(env.chat, 0)
        seq = {(e["type"], e["payload"].get("text")): e["seq"] for e in evs}
        cards = [e["seq"] for e in evs if e["type"] == "card"]
        withdrawn_card, fresh_card = cards[0], cards[1]
        curl = f"{env.base}/api/chats/{env.chat}/card_action"

        for tag, u, body in (
            ("1a valid regen", url, {"to_seq": seq[("user_message", "question 2")], "mode": "regen"}),
            ("1b missing to_seq", url, {"mode": "regen"}),
            ("1c unknown chat", f"{env.base}/api/chats/999999/rewind",
             {"to_seq": 1, "mode": "regen"}),
        ):
            r = s.post(u, json=body)
            check(f"{tag}: 405, no handler", r.status_code == 405, f"{r.status_code} {r.text[:120]}")
        check("1d the POSTs wrote nothing",
              len(env.store.events_after(env.chat, 0)) == len(evs),
              [(e["seq"], e["type"]) for e in env.store.events_after(env.chat, 0)[len(evs):]])

        r = s.post(curl, json={"card_seq": withdrawn_card, "validate_only": True})
        check("2a a card inside the withdrawn range: 409", r.status_code == 409 and "withdrawn" in r.text,
              f"{r.status_code} {r.text}")
        r = s.post(curl, json={"card_seq": fresh_card, "validate_only": True})
        check("2b a card after the rewind is not refused as withdrawn",
              "withdrawn" not in r.text, f"{r.status_code} {r.text}")

        rewinds = [e for e in env.store.events_after(env.chat, 0) if e["type"] == "rewind"]
        check("3 only the seeded stored rewind exists", len(rewinds) == 1, rewinds)
    finally:
        env.stop()
    fails = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
