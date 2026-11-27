"""Interest distillation: the defects found in the owner's real interests.

The live account held 15 interests, every one active, and the pattern was
visible at a glance:

  * the same subject over and over: "atlas.app UX sweep and user-journey gap
    analysis" / "Atlas.app UX sweep and missing user journeys", two rows on
    "context compaction", two on the stuck stop button, two on subagent
    desktop control, ... Only an exact (topic, kind) pair collided, and the
    distill prompt never showed the model what it already held;
  * a topic cut off mid-thought ("... cron/project separation, model fallback,
    ") by a bare ``[:120]``;
  * evidence REPLACED on every pass instead of merged, so a topic seen on
    three nights kept only the last night's messages;
  * a re-derived topic the model called "tentative" DEMOTED an active row,
    and nothing ever promoted a dormant one;
  * "Remove" only retired the exact row: the next night's paraphrase came
    straight back;
  * the list was ordered by first creation, and the API gave the UI only
    ``chat_id`` + ``seq``, so evidence read "message 2430".

Expected values, written before measuring anything:

1. clean   - a topic of 150 chars is stored at most 81 chars (80 + the
   ellipsis), cut at a word boundary, never ending in punctuation, with a
   trailing "…" that says it was cut; a short topic is stored untouched.
2. prompt  - distill's request carries the account's existing topics under
   ``existing`` and the removed ones under ``removed``, and its system
   prompt tells the model to reuse an existing topic and never to resurrect
   a removed one.
3. dedupe  - a candidate that is a paraphrase of an existing topic (token
   overlap >= 0.5) creates NO new row: the existing row gains the new
   evidence and keeps its own wording; an unrelated candidate still lands.
   A candidate close to a RETIRED topic is dropped.
4. state   - an active row re-derived as tentative stays active; a dormant
   row whose merged evidence spans two distinct days becomes active; one
   day of evidence stays dormant; a watch without a URL stays dormant.
5. merge   - evidence of two passes is unioned, newest first, capped at 8,
   and expires 30 days after the NEWEST message.
6. heal    - two existing rows that are paraphrases of each other are
   consolidated at the start of the next pass: one row remains (the older
   id), holding both rows' evidence and the stronger state.
7. order   - interest_list is newest-activity first, not first-created.
8. api     - GET /api/interests adds ``excerpt`` (<= 140 chars of the
   message) and ``chat_title`` to every evidence item, and an evidence item
   whose chat was deleted is still listed, with nulls, not an error.
9. removed - DELETE /api/interests/{id}, then a distill pass that returns
   the same subject reworded: nothing is recorded.

Script-style like tests/test_api_contract.py: PASS/FAIL per check, exit
code non-zero on any FAIL. In-process (TestClient + temp DB + fake model).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbint-", dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand",
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false")
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from agentcore import client as llm  # noqa: E402
from server import deps, interests  # noqa: E402
from server.app import app  # noqa: E402

store = deps.store
RESULTS: list[tuple[str, bool]] = []
DAY = 86400
NOW = int(time.time())
SETTINGS = {"base_url": "http://x/v1", "api_key": "k", "model": "m"}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


# ---- a fake model: the test sets REPLY, and sees what distill sent -------
SENT: list[list[dict]] = []
REPLY: list = []


def fake_chat(_settings, messages, **_kw):
    SENT.append(messages)
    return {"content": json.dumps(REPLY)}


llm.chat = fake_chat

c = TestClient(app, raise_server_exceptions=False)
c.post("/api/register", json={"email": "i@t.co", "password": "secret1"})
uid = store.get_user_by_email("i@t.co")["id"]
chat = store.chat_create(uid, "stop button chat", "side")["id"]
chat2 = store.chat_create(uid, "compaction chat", "side")["id"]


def say(chat_id: int, text: str, ago_days: float = 0.0) -> None:
    """One human message, back-dated so day-spread evidence is testable."""
    seq = store.events_append(chat_id, "user_message", {"text": text})
    store._conn.execute(
        "UPDATE events SET created_at = ? WHERE chat_id = ? AND seq = ?",
        (NOW - int(ago_days * DAY), chat_id,
         seq["seq"] if isinstance(seq, dict) else seq))
    store._conn.commit()


for i, text in enumerate([
        "the stop button is stuck again on the main chat",
        "context compaction does not seem to run at all",
        "can you plan a UX sweep of the atlas.app journeys",
        "a UX sweep with missing user journeys listed too"]):
    say(chat if i % 2 == 0 else chat2, text, ago_days=0)   # one day, exactly


def pass_with(reply):
    REPLY[:] = reply
    SENT.clear()
    interests.distill(store, uid, SETTINGS, NOW)


def rows():
    return store.interest_list(uid, NOW)


def ev(*idx):
    return list(idx)


# --- 1. clean ---------------------------------------------------------------
long_topic = ("how the Troubador agent should handle desktop visibility, "
              "subagent delegation, cron/project separation, model fallback, "
              "and a few more things")
pass_with([{"topic": long_topic, "kind": "interest", "strength": "strong",
            "evidence": ev(0)},
           {"topic": "Portal 2 sale", "kind": "interest", "strength": "strong",
            "evidence": ev(1)}])
topics = [r["topic"] for r in rows()]
cut = next((t for t in topics if t.startswith("how the Troubador")), "")
check("a 150-char topic is stored at most 81 chars with an ellipsis",
      0 < len(cut) <= 81 and cut.endswith("…"), repr(cut))
kept = cut[:-1]
check("the cut is at a word boundary and never after punctuation",
      bool(kept) and long_topic.startswith(kept)
      and not kept.endswith((" ", ",", ";", ":", "-", "/"))
      and not long_topic[len(kept)].isalnum(), repr(cut))
check("a short topic is stored untouched", "Portal 2 sale" in topics,
      str(topics))

# --- 2. prompt --------------------------------------------------------------
pass_with([])
system = SENT[-1][0]["content"]
payload = json.loads(SENT[-1][1]["content"])
check("the request carries existing topics",
      isinstance(payload, dict) and "Portal 2 sale" in
      [e["topic"] if isinstance(e, dict) else e
       for e in payload.get("existing", [])], str(payload)[:160])
check("the system prompt says to reuse and never resurrect",
      "reuse" in system.lower() and "removed" in system.lower(), system[-200:])

# --- 3. dedupe --------------------------------------------------------------
pass_with([{"topic": "UX sweep of the atlas.app user journeys",
            "kind": "open_question", "strength": "strong", "evidence": ev(2)}])
base = [r for r in rows() if "UX sweep" in r["topic"]]
pass_with([{"topic": "atlas.app UX sweep, missing user journeys",
            "kind": "interest", "strength": "strong", "evidence": ev(3)}])
after = [r for r in rows() if "ux sweep" in r["topic"].lower()]
check("a paraphrase of an existing topic adds no row",
      len(base) == 1 and len(after) == 1, f"{len(base)} -> {len(after)}")
check("the existing row keeps its wording and kind, and gains the evidence",
      after and after[0]["topic"] == base[0]["topic"]
      and after[0]["kind"] == "open_question"
      and len(after[0]["evidence"]) == 2, str(after)[:200])
n_before = len(rows())
pass_with([{"topic": "choosing a new espresso machine", "kind": "interest",
            "strength": "strong", "evidence": ev(0)}])
check("an unrelated topic still lands", len(rows()) == n_before + 1)

# --- 4. state ---------------------------------------------------------------
sweep = after[0]
pass_with([{"topic": sweep["topic"], "kind": sweep["kind"],
            "strength": "tentative", "evidence": ev(0)}])
now_row = next(r for r in rows() if r["id"] == sweep["id"])
check("an active row re-derived as tentative stays active",
      now_row["state"] == "active", now_row["state"])

pass_with([{"topic": "learning to bake sourdough", "kind": "interest",
            "strength": "tentative", "evidence": ev(0)}])
dorm = next(r for r in rows() if "sourdough" in r["topic"])
check("a single mention is recorded dormant", dorm["state"] == "dormant",
      dorm["state"])
# the same day again: still one day of evidence
pass_with([{"topic": "learning to bake sourdough", "kind": "interest",
            "strength": "tentative", "evidence": ev(1)}])
dorm = next(r for r in rows() if "sourdough" in r["topic"])
check("more mentions on the same day stay dormant", dorm["state"] == "dormant",
      dorm["state"])
say(chat, "I baked my first sourdough loaf", ago_days=3)
older = next(i for i, m in enumerate(store.recent_user_messages(uid))
             if "first sourdough loaf" in m["text"])
pass_with([{"topic": "learning to bake sourdough", "kind": "interest",
            "strength": "tentative", "evidence": ev(older)}])
dorm = next(r for r in rows() if "sourdough" in r["topic"])
check("evidence on a second distinct day promotes it to active",
      dorm["state"] == "active", f"{dorm['state']} {len(dorm['evidence'])} ev")

for _ in range(2):
    pass_with([{"topic": "Some Game", "kind": "watch", "strength": "strong",
                "source": "steam", "evidence": ev(0)},
               {"topic": "Unlinked Page Watch", "kind": "watch",
                "strength": "strong", "evidence": ev(1)}])
check("a watch with no URL stays dormant after repeats",
      next(r for r in rows() if r["topic"] == "Unlinked Page Watch")["state"]
      == "dormant")

# --- 5. merge ---------------------------------------------------------------
sour = next(r for r in rows() if "sourdough" in r["topic"])
refs = [(e["chat_id"], e["seq"]) for e in sour["evidence"]]
check("evidence from separate passes is unioned",
      len(refs) == len(set(refs)) >= 3, str(refs))
newest = max(e["created_at"] for e in sour["evidence"])
check("expiry is 30 days after the newest message",
      sour["expires_at"] == newest + 30 * DAY,
      f"{sour['expires_at']} vs {newest + 30 * DAY}")
check("evidence is listed newest first",
      [e["created_at"] for e in sour["evidence"]]
      == sorted((e["created_at"] for e in sour["evidence"]), reverse=True))
for k in range(12):
    say(chat2, f"sourdough note {k}", ago_days=0.01 * k)
msgs = store.recent_user_messages(uid)
idx = [i for i, m in enumerate(msgs) if "sourdough note" in m["text"]]
pass_with([{"topic": "learning to bake sourdough", "kind": "interest",
            "strength": "strong", "evidence": idx}])
sour = next(r for r in rows() if "sourdough" in r["topic"])
check("evidence is capped at 8", len(sour["evidence"]) == 8,
      str(len(sour["evidence"])))

# --- 6. heal ----------------------------------------------------------------
a = store.interest_record(uid, "context compaction handling", "open_question",
                          "dormant", [{"chat_id": chat, "seq": 1,
                                       "created_at": NOW - 5 * DAY}], NOW)
b = store.interest_record(uid, "handling of context compaction", "interest",
                          "active", [{"chat_id": chat2, "seq": 1,
                                      "created_at": NOW - DAY}], NOW)
ids = sorted(r["id"] for r in rows() if "compaction" in r["topic"])
check("setup: two paraphrase rows exist", len(ids) == 2, str(ids))
pass_with([])
left = [r for r in rows() if "compaction" in r["topic"]]
check("the next pass consolidates them into one row (the older id)",
      len(left) == 1 and left[0]["id"] == ids[0], str([r["id"] for r in left]))
check("it holds both rows' evidence and the stronger state",
      left and len(left[0]["evidence"]) == 2 and left[0]["state"] == "active",
      str(left)[:200])

# --- 7. order ---------------------------------------------------------------
listed = rows()
newest_seen = [max((e["created_at"] for e in r["evidence"]), default=0)
               for r in listed]
check("the list is newest-activity first", newest_seen == sorted(
    newest_seen, reverse=True), str(newest_seen))

# --- 8. api -----------------------------------------------------------------
r = c.get("/api/interests")
body = r.json()
first_ev = [e for row in body for e in row["evidence"]]
check("GET /api/interests answers", r.status_code == 200 and body, r.text[:100])
check("every evidence item carries excerpt and chat_title",
      first_ev and all("excerpt" in e and "chat_title" in e for e in first_ev),
      str(first_ev[:1]))
check("an excerpt is the message text, at most 140 chars",
      all((e.get("excerpt") is None or len(e["excerpt"]) <= 140) for e in first_ev)
      and any(e.get("excerpt") and "sourdough" in e["excerpt"] for e in first_ev),
      str([e.get("excerpt") for e in first_ev][:3]))
store.chat_delete(uid, chat2)
r = c.get("/api/interests")
check("evidence of a deleted chat is listed with nulls, not an error",
      r.status_code == 200 and any(
          e.get("excerpt") is None and e.get("chat_title", 1) is None
          for row in r.json() for e in row["evidence"]), r.text[:100])

# --- 9. removed -------------------------------------------------------------
victim = next(r for r in rows() if "espresso" in r["topic"])
d = c.delete(f"/api/interests/{victim['id']}")
check("DELETE retires the interest", d.status_code == 200)
pass_with([{"topic": "choosing an espresso machine", "kind": "interest",
            "strength": "strong", "evidence": ev(0)}])
check("a reworded version of a removed topic is not recorded",
      not any("espresso" in r["topic"] for r in rows()),
      str([r["topic"] for r in rows()]))
payload = json.loads(SENT[-1][1]["content"])
check("the removed topic is shown to the model as removed",
      any("espresso" in (t if isinstance(t, str) else t.get("topic", ""))
          for t in payload.get("removed", [])), str(payload.get("removed")))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
