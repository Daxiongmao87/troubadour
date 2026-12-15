"""The Feed researches what the owner SAID they want, not only what their chats mention.

Expected values, written before running (the owner's account had a Feed full of offers about
its own projects: its only interests were chat-derived and about Troubadour itself, and the
"Tell me about" section of the preferences file, which the template promises the Feed follows,
was never read):

1. "Tell me about" is read as written; the template's parenthetical guidance and blank lines are not topics
2. research topics, in order: the Tell-me-about lines, interests the owner added (wider-world
   topics follow, see test_feed_is_content); chat-derived topics about the person's own work, open
   questions and dormant rows are never researched; duplicates (any case) collapse
3. an interest the owner added is active, does not expire with chat evidence, and stating a
   removed one again brings it back; an empty one is refused
3d. a paraphrase of an owner-stated topic folds into the owner's row, which keeps its long life
4. POST /api/interests stores one (200) and refuses an empty one (400)
5. a nightly pass searches those topics, the owner's first (the search is what is asked)

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
tmp = Path(tempfile.mkdtemp(prefix="tbtopics-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(tmp / "d.db"),
                  TROUBADOUR_SANDBOX_ROOT=str(tmp / "sb"), TROUBADOUR_UPLOAD_ROOT=str(tmp / "up"))

from agentcore import client  # noqa: E402
from server import config, feed_posts, research, suppression  # noqa: E402
from server import feed_routes, routes  # noqa: E402
from server.db import Store  # noqa: E402
from server.storage.base import StoreError  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:150]}")


store = Store(str(tmp / "d.db"))
uid = store.create_user("t@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k", "model": "m", "context_window": 24000})
now = int(time.time())

# 1
template = store.memory_read(uid, "PROACTIVE_PREFERENCES")
check("1a. the shipped template names no topic", suppression.prefs_tell(template) == [], str(suppression.prefs_tell(template)))
store.memory_write(uid, "PROACTIVE_PREFERENCES", template.replace(
    "(topics you want brought to you; the Feed and check-ins follow this)\n",
    "New open-weight language models\n\nIndie game dev tooling\n(a guidance line)\n"))
tell = suppression.prefs_tell(store.memory_read(uid, "PROACTIVE_PREFERENCES"))
check("1b. Tell-me-about lines are read as written", tell == ["New open-weight language models", "Indie game dev tooling"], str(tell))

# 2 + 3
def ev():
    return [{"chat_id": 1, "seq": 1, "created_at": now}, {"chat_id": 1, "seq": 2, "created_at": now - 90000}]


store.interest_record(uid, "Troubadour feed UX gaps", "interest", "active", ev(), now)
store.interest_record(uid, "why the stop button sticks", "open_question", "active", ev(), now)
store.interest_record(uid, "a passing mention", "interest", "dormant", ev()[:1], now)
store.interest_state(uid, "retro handheld emulation", now)
store.interest_state(uid, "indie game dev tooling", now)          # duplicate of a Tell-me-about line, other case
topics = feed_posts.research_topics(store, uid)
check("2. order: Tell-me-about, owner-added; chat topics about their own work, open questions and dormant rows are "
      "never researched; no duplicates",
      topics == ["New open-weight language models", "Indie game dev tooling", "retro handheld emulation"], str(topics))
row = [r for r in store.interest_list(uid, now + 5 * 365 * 86400) if r["topic"] == "retro handheld emulation"]
check("3a. an owner-added interest is active and outlives chat evidence", row and row[0]["state"] == "active" and row[0]["source"] == "owner")
iid = row[0]["id"]
store.interest_retire(uid, iid)
gone = not [r for r in store.interest_list(uid, now) if r["topic"] == "retro handheld emulation"]
store.interest_state(uid, "retro handheld emulation", now)
back = [r for r in store.interest_list(uid, now) if r["topic"] == "retro handheld emulation"]
check("3b. removing and stating it again brings it back", gone and back and back[0]["state"] == "active")
try:
    store.interest_state(uid, "   ", now)
    empty = False
except StoreError:
    empty = True
check("3c. an empty interest is refused", empty)

# 3d: a chat-derived paraphrase of an owner-stated topic never displaces it
from server import interests as interest_mod  # noqa: E402
store.interest_state(uid, "open weight language models news", now)
store.interest_record(uid, "news about open weight language models", "interest", "active", ev(), now)
interest_mod.consolidate(store, uid, now)
left = [r for r in store.interest_list(uid, now + 400 * 86400) if "open weight language models" in r["topic"]]
check("3d. a chat paraphrase of an owner-stated topic folds into it, and the owner's row keeps its long life",
      len(left) == 1 and left[0]["source"] == "owner" and left[0]["topic"] == "open weight language models news",
      str([(r["topic"], r["source"]) for r in left]))

# 4
routes.user_from_request = lambda req: {"id": uid}
routes.store = store
feed_routes.user_from_request = routes.user_from_request
feed_routes.store = store
ok = routes.interest_add({"topic": "homelab hardware deals"}, None)
bad = routes.interest_add({"topic": ""}, None)
check("4. POST /api/interests: stores one, refuses an empty one",
      ok.get("ok") is True and getattr(bad, "status_code", 0) == 400
      and any(r["topic"] == "homelab hardware deals" for r in store.interest_list(uid, now)), str(ok))

# 5
asked: list[str] = []
config.SEARCH, config.SEARCH_URL = "ddgs", "http://search.invalid"
research.search = lambda q, limit=6: asked.append(q) or []
client.chat = lambda cfg, messages, tools=None, **kw: {"content": "[]", "reasoning": None, "tool_calls": [], "usage": {}}
feed_posts.generate(store, uid, store.settings_get(uid))
check("5. the nightly pass searches the owner's topics first",
      asked[:2] == ["New open-weight language models", "Indie game dev tooling"], str(asked))

# 6 (#34): per-topic seen/new state across all 3 sources, GET marks nothing, normalization holds
items_before = feed_posts.research_topics_with_status(store, uid)
check("6a. newly present topics (Tell-me-about + owner) start flagged new=True",
      len(items_before) >= 3 and all(it["new"] is True for it in items_before), str(items_before[:4]))
# Calling GET /api/feed marks NOTHING
feed_resp_1 = feed_routes.feed_list_route(None)
feed_resp_2 = feed_routes.feed_list_route(None)
check("6b. GET /api/feed returns topic_items and marks nothing across repeated polls",
      all(it["new"] is True for it in feed_resp_1["topic_items"])
      and all(it["new"] is True for it in feed_resp_2["topic_items"]),
      str(feed_resp_2["topic_items"][:3]))
# Explicit POST /api/feed/topics/seen marks current topics seen
res_mark = feed_routes.feed_topics_seen(None, {"topics": feed_resp_1["topics"]})
feed_resp_3 = feed_routes.feed_list_route(None)
check("6c. POST /api/feed/topics/seen clears new on all marked topics (incl. Tell me about)",
      res_mark.get("ok") is True and all(it["new"] is False for it in feed_resp_3["topic_items"]),
      str(feed_resp_3["topic_items"][:4]))
# Case/whitespace variant of already-seen topic stays seen (not new again)
store.interest_world(uid, "  INDIE   GAME DEV TOOLING ", now)
# Brand new world topic added AFTER last seen IS flagged new=True
store.interest_world(uid, "Rust async runtimes", now)
feed_resp_4 = feed_routes.feed_list_route(None)
by_t = {it["topic"].casefold(): it["new"] for it in feed_resp_4["topic_items"]}
check("6d. new world topic is flagged new=True while seen topics and case variants stay False",
      by_t.get("rust async runtimes") is True
      and by_t.get("indie game dev tooling") is False
      and by_t.get("new open-weight language models") is False,
      str(by_t))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
