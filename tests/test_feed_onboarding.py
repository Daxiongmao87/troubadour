"""Feed onboarding cards and Report post (gh #57/#61).

Expected values, written before measuring anything. The reference is the
reader's expectation (gh #57/#61): a new account opens the Feed and finds
a short set of agent-authored cards that explain the product, and every
card's ``⋯`` menu offers
exactly Report post and Delete.

1. register - a brand-new account's Feed already holds the onboarding
   set: SIX ``post`` cards, ordered so the first thing a reader sees is
   the "just getting started" card, all already SEEN (the tab badge is
   for what the agent writes later, not for a welcome the reader has not
   missed), and at least one ``actionable`` and one not.
2. once - signing in again, or the nightly pass, does not add a second
   set; a second account gets its own set and does not touch the first.
3. nightly fallback - an account created before this change (no post
   card yet, even if it holds event rows) gets the set at its first
   nightly pass; an account that deleted every card does NOT get it back
   (a dismissed post still counts as "has had its welcome").
4. report - POST /api/feed/{id}/report on a live card answers ok, kills
   the row (gone from GET /api/feed, ``dismissed_at`` set, unseen count
   drops) and records a 'report' reaction. A peer reporting my card, an
   unknown id and a card that is already dead all answer ok false.
5. report -> the writer - the reported title is in
   suppression.never_list, reaches generate()'s prompt context under
   ``never``, and a freshly written card with that title is refused.
6. undo - POST /api/feed/{id}/restore after a report revives the row AND
   withdraws the report, so Undo leaves no trace in what the writer
   avoids.

Script-style like tests/test_api_contract.py: PASS/FAIL per check, exit
code non-zero on any FAIL. In-process (TestClient + temp DB).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbonb-",
                       dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand",
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false")
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from agentcore import client as llm  # noqa: E402
from server import deps, feed_posts, suppression  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _feedkit import research_on  # noqa: E402
from server.app import app  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
FIRST = "Your Feed is just getting started"
LAST = "Come back soon to see what's new"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


def feed(c):
    return c.get("/api/feed").json()


store = deps.store

# --- 1. a new account opens onto the onboarding set --------------------------
a = TestClient(app, raise_server_exceptions=False)
r = a.post("/api/register", json={"email": "a@t.co", "password": "secret1"})
uid_a = store.get_user_by_email("a@t.co")["id"]
data = feed(a)
items = data.get("items", [])
titles = [i["title"] for i in items]
check("register seeds six post cards",
      len(items) == 6 and all(i["kind"] == "post" for i in items),
      f"{len(items)} {[i['kind'] for i in items]}")
check("the first card read is 'just getting started', the last 'come back'",
      titles[:1] == [FIRST] and titles[-1:] == [LAST], str(titles))
check("the set is already seen: badge count 0",
      len(items) == 6 and data.get("unseen") == 0
      and all(i["seen_at"] for i in items),
      f"unseen={data.get('unseen')}")
acts = [i["actionable"] for i in items]
check("some cards offer Let's do it, some do not",
      any(acts) and not all(acts), str(acts))
check("every card has a body",
      len(items) == 6 and all(len(i["body"]) > 30 for i in items))

# --- 2. once ----------------------------------------------------------------
a.post("/api/login", json={"email": "a@t.co", "password": "secret1"})
check("signing in again adds nothing", len(feed(a)["items"]) == 6)
b = TestClient(app, raise_server_exceptions=False)
b.post("/api/register", json={"email": "b@t.co", "password": "secret1"})
uid_b = store.get_user_by_email("b@t.co")["id"]
check("a second account has its own set; the first is untouched",
      len(feed(b)["items"]) == 6 and len(feed(a)["items"]) == 6)

# --- 3. nightly fallback ----------------------------------------------------
SETTINGS = {"base_url": "http://x/v1", "api_key": "k", "model": "m"}
CAPTURED: list[list[dict]] = []
REPLY = {"content": "[]"}


def fake_chat(_settings, messages, **_kw):
    CAPTURED.append(messages)
    return dict(REPLY)


llm.chat = fake_chat
old = store.create_user("old@t.co", "secret1")
store.feed_add(old, "work_done", "An old event row", "from before")
store.feed_prompt_put(old, "rockets")
feed_posts.generate(store, old, SETTINGS)
old_rows = store.feed_list(old)
posts = [r for r in old_rows if r["kind"] == "post"]
check("a pre-existing account with no post gets the set at its nightly pass",
      len(posts) == 6 and len(old_rows) == 7, f"{len(posts)} of {len(old_rows)}")
feed_posts.generate(store, old, SETTINGS)
check("the nightly pass does not seed twice",
      len(store.feed_list(old)) == 7)
for row in store.feed_list(old):
    store.feed_set_dismissed(old, row["id"], True)
feed_posts.generate(store, old, SETTINGS)
check("an account that deleted every card is not given them back",
      store.feed_list(old) == [], str(len(store.feed_list(old))))

# --- 4. report --------------------------------------------------------------
target = next(i for i in feed(a)["items"] if i["title"] == LAST)
before_unseen = feed(a)["unseen"]
r = a.post(f"/api/feed/{target['id']}/report")
check("report answers ok", r.status_code == 200 and r.json() == {"ok": True},
      r.text)
now = [i["title"] for i in feed(a)["items"]]
check("a reported card leaves the Feed", LAST not in now and len(now) == 5,
      str(now))
row = store._conn.execute(
    "SELECT dismissed_at FROM feed_items WHERE id = ?",
    (target["id"],)).fetchone()
kinds = [x["kind"] for x in store._conn.execute(
    "SELECT kind FROM feed_reactions WHERE item_id = ?",
    (target["id"],)).fetchall()]
check("it is killed softly and a 'report' reaction is stored",
      row["dismissed_at"] is not None and kinds == ["report"],
      f"{dict(row)} {kinds}")
check("a card already dead cannot be reported again",
      a.post(f"/api/feed/{target['id']}/report").json() == {"ok": False})
mine = next(i for i in feed(a)["items"] if i["title"] == FIRST)
check("a peer cannot report my card",
      b.post(f"/api/feed/{mine['id']}/report").json() == {"ok": False}
      and any(i["title"] == FIRST for i in feed(a)["items"]))
check("an unknown id reports not-ok",
      a.post("/api/feed/999999/report").json() == {"ok": False})
check("unseen count is unaffected by reporting a seen card",
      feed(a)["unseen"] == before_unseen)

# --- 5. the writer avoids it ------------------------------------------------
check("the reported title is on the never list",
      LAST in suppression.never_list(store, uid_a),
      str(suppression.never_list(store, uid_a)))
check("another account's never list does not carry it",
      LAST not in suppression.never_list(store, uid_b))
store.feed_prompt_put(uid_a, "rockets")
CAPTURED.clear()
ITEM = research_on(feed_posts.config, feed_posts.research, store, uid_a)
REPLY["content"] = json.dumps([
    {"title": LAST.upper(), "body": "again", "source_url": ITEM},
    {"title": "A fresh topic", "body": "Something new.", "source_url": ITEM}])
feed_posts.generate(store, uid_a, SETTINGS)
ctx = json.loads(CAPTURED[-1][-1]["content"]) if CAPTURED else {}
check("generate() context lists it under never", LAST in ctx.get("never", []),
      str(ctx.get("never")))
live = [i["title"] for i in store.feed_list(uid_a)]
check("a card with the reported title is refused, a fresh one is written",
      "A fresh topic" in live and LAST.upper() not in live
      and LAST not in live, str(live))

# --- 6. undo ----------------------------------------------------------------
r = a.post(f"/api/feed/{target['id']}/restore")
check("restore revives the reported card",
      r.json() == {"ok": True}
      and any(i["title"] == LAST for i in feed(a)["items"]))
check("and withdraws the report",
      LAST not in suppression.never_list(store, uid_a),
      str(suppression.never_list(store, uid_a)))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
