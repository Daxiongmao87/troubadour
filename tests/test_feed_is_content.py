"""The Feed tab is researched posts. Notifications live in chat and on the phone.

Expected values, written before running (the owner's Feed, 2026-11-29: "Needs you / Project
stalled" cards on top, then "I can ..." offers, and not one researched post; muse.ai's Feed is
researched posts and nothing else, and the owner's own issue #8 puts notifications in the chat
they concern):

TAB
 1. /api/feed lists researched posts (with sources) and the welcome cards, and NOTHING else:
    no needs_you, digest, work_done, found or alert rows, no first-person "I can / I will ..."
    offers (the writer itself no longer writes an unsourced post)
 2. the unread badge counts only those
 3. the phone's notification check still sees the notification rows (push is unaffected)
NOTICES
 4. a project notification is a `notice` in the project's manager chat (title and text), and it
    never enters the model's context
 5. a heartbeat note is a notice in the main chat, not a Feed post
WRITER
 6. with search configured every post cites an item it was shown; an offer or an unsourced card
    from the model is dropped; a pass that found nothing calls no model and writes nothing
 7. with no search configured nothing is written (the old first-person fallback is gone)
TOPICS
 8. the Feed researches, in order: Tell-me-about, interests the owner added, then wider-world
    topics inferred from their messages; never the chat-derived topics about their own work,
    and a "world" topic that restates their own project is refused
 9. world topics are derived from the person's messages, stored as removable interests (source
    "world"), not re-proposed once removed, and not re-derived within three days
CADENCE
10. the Feed has its own pass every FEED_REFRESH_S (4 h): it runs once, not again inside the
    window, again after it; never while the person is mid-conversation; the nightly jobs no
    longer write Feed posts
11. /api/feed says what it researches (topics) and whether search is configured
12. a pass that failed is due again after FEED_RETRY_S (30 min), not after the 4-hour window

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
tmp = Path(tempfile.mkdtemp(prefix="tbfeedc-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(tmp / "d.db"),
                  TROUBADOUR_SANDBOX_ROOT=str(tmp / "sb"), TROUBADOUR_UPLOAD_ROOT=str(tmp / "up"))

from agentcore import client, fold  # noqa: E402
from server import config, deps, feed_posts, heartbeat, nightly, onboarding, research, feed_routes as routes  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


class Hub:
    def publish(self, *a):
        pass

    def count(self, c):
        return 0


class Sandbox:
    def ensure(self, u):
        return {}


store = Store(str(tmp / "d.db"))
deps.store = store
uid = store.create_user("f@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k", "model": "m", "proactive": "all",
                         "context_window": 24000})
eng = Engine(store, Sandbox(), Hub())
deps.engine = eng
main = store.assistant_chat(uid)
onboarding.seed(store, uid)
now = time.time()

# rows of every kind
store.feed_add(uid, "post", "LlamaIndex ships an OCR model", "[x](https://e.org/a) shipped.",
               sources=[{"title": "x", "url": "https://e.org/a"}])
store.feed_add(uid, "post", "I can file the two issues you specified", "offer", actionable=True)
store.feed_add(uid, "post", "I will add a regression test", "first-person filler", actionable=True)
for kind, title in (("needs_you", "Project stalled: zeal.city"), ("digest", "Nightly digest"),
                    ("work_done", "Work done"), ("found", "Heartbeat"), ("alert", "Something broke")):
    store.feed_add(uid, kind, title, "body", important=True)

routes.user_from_request = lambda req: {"id": uid}
routes.store = store
config.SEARCH, config.SEARCH_URL = "ddgs", "http://search.invalid"
page = routes.feed_list_route(None)
titles = [i["title"] for i in page["items"]]
welcome = [c[0] for c in onboarding.CARDS]
check("1. the Feed tab lists researched posts and the welcome cards, nothing else",
      "LlamaIndex ships an OCR model" in titles and all(w in titles for w in welcome)
      and not any(t in titles for t in ("I can file the two issues you specified", "I will add a regression test",
                                         "Project stalled: zeal.city", "Nightly digest", "Work done", "Heartbeat",
                                         "Something broke")), str(titles))
check("2. the badge counts only those (the welcome cards are seen)", page["unseen"] == 1, str(page["unseen"]))
phone = [r["title"] for r in store.feed_since(uid, 0, now=now + 10)]
check("3. the phone's notification check still sees notifications",
      "Project stalled: zeal.city" in phone and "Heartbeat" in phone, str(phone)[:120])
check("11. /api/feed says what it researches and that search is on",
      page["research"] is True and isinstance(page["topics"], list))

# 4: a project notification
proj = store.project_add(uid, "zeal.city", "x", now, manager_chat_id=main)
eng.notify_human(uid, "Project stalled: zeal.city", "3 stints with the same words", chat_id=main)
notes = [e for e in store.events_after(main, 0) if e["type"] == "notice"]
msgs, _r, _s = fold._replay(store, main)
check("4. a project notification is a notice in the manager's chat, outside the model's context",
      len(notes) == 1 and notes[0]["payload"]["title"] == "Project stalled: zeal.city"
      and "same words" in notes[0]["payload"]["text"]
      and not any("same words" in str(m.get("content")) for m in msgs), str(len(notes)))

# 5: heartbeat
store.memory_write(uid, "HEARTBEAT", "# Heartbeat\n\n## Checks\nIs anything waiting on me?\n")
client.chat = lambda cfg, messages, tools=None, **kw: {
    "content": json.dumps({"notes": [{"i": 1, "text": "Your deploy finished."}]}), "reasoning": None,
    "tool_calls": [], "usage": {}}
heartbeat.tick(store, eng, uid, store.settings_get(uid))
hb = [e for e in store.events_after(main, 0) if e["type"] == "notice" and "deploy finished" in e["payload"]["text"]]
tab = [i["title"] for i in routes.feed_list_route(None)["items"]]
check("5. a heartbeat note is a notice in the main chat, not a Feed post", len(hb) == 1 and "Heartbeat" not in tab)

# 6: the writer
store.memory_write(uid, "PROACTIVE_PREFERENCES", store.memory_read(uid, "PROACTIVE_PREFERENCES").replace(
    "(topics you want brought to you; the Feed and check-ins follow this)\n", "open-weight language models\n"))
research.search = lambda q, limit=6: [{"title": "Qwen4 released", "url": "https://n.example/qwen4",
                                       "snippet": "Qwen4 open weights released today.", "published": "2026-11-29"}]
research.fetch_excerpt = lambda url: {"title": "Qwen4", "text": "Qwen4 open weights were released today. "
                                    + "The family ships in four sizes under an open licence, with a longer context. " * 6,
                                    "image": ""}
calls = []


def writer(cfg, messages, tools=None, **kw):
    calls.append(messages)
    return {"content": json.dumps([
        {"title": "Qwen4 ships with open weights.", "body": "Qwen4 ships with open weights. [Qwen4](https://n.example/qwen4) is out.",
         "source_url": "https://n.example/qwen4"},
        {"title": "I can set up the benchmark", "body": "offer", "actionable": True},
        {"title": "Unsourced claim", "body": "something the model made up"}]),
        "reasoning": None, "tool_calls": [], "usage": {}}


client.chat = writer
feed_posts.generate(store, uid, store.settings_get(uid))
tab = [i["title"] for i in routes.feed_list_route(None)["items"]]
allrows = [r["title"] for r in store.feed_list(uid)]
qwen = [r for r in store.feed_list(uid) if r["title"].startswith("Qwen4")]
check("6a. only the cited post is written; the offer and the unsourced card are dropped; the headline "
      "has no full stop and the body does not repeat it",
      "Qwen4 ships with open weights" in tab and "I can set up the benchmark" not in allrows
      and "Unsourced claim" not in allrows
      and qwen and qwen[0]["body"].startswith("[Qwen4]"), str(tab[:3]) + str(qwen[0]["body"][:40] if qwen else ""))
calls.clear()
research.search = lambda q, limit=6: []
feed_posts.generate(store, uid, store.settings_get(uid))
check("6b. a pass that found nothing calls no model and writes nothing", not calls)
config.SEARCH = "off"
research.search = lambda q, limit=6: (_ for _ in ()).throw(AssertionError("searched while off"))
n0 = len(store.feed_list(uid))
feed_posts.generate(store, uid, store.settings_get(uid))
check("7. with search off nothing is searched or written", len(store.feed_list(uid)) == n0 and not calls)
config.SEARCH = "ddgs"

# 8 + 9: topics
store.interest_record(uid, "zeal.city audit of the five asks", "interest", "active",
                      [{"chat_id": 1, "seq": 1, "created_at": now}, {"chat_id": 1, "seq": 2, "created_at": now - 90000}], int(now))
store.interest_state(uid, "retro handheld emulation", int(now))
store.events_append(main, "user_message", {"text": "llama.cpp on my V100s is still slow with batch 9"})
store.events_append(main, "user_message", {"text": "box64 runs the Steam client on the RG34XXSP"})
asked = []
timeouts = []
store.chat_create(uid, "Foundry VTT module ideas", "side")
store.memory_write(uid, "USER", "# USER\nRuns a homelab with V100s.\n")


def world(cfg, messages, tools=None, **kw):
    asked.append(messages)
    timeouts.append(cfg.get("timeout"))
    return {"content": json.dumps(["llama.cpp release", "box64 ARM emulation", "zeal.city audit"]),
            "reasoning": None, "tool_calls": [], "usage": {}}


client.chat = world
got = feed_posts.derive_world_topics(store, uid, store.settings_get(uid), now)
topics = feed_posts.research_topics(store, uid)
check("8. research order: Tell-me-about, owner-added, world; never the chat topic about their own work",
      topics[:2] == ["open-weight language models", "retro handheld emulation"]
      and "llama.cpp release" in topics and "zeal.city audit of the five asks" not in topics
      and "zeal.city audit" not in topics, str(topics))
rows = {r["topic"]: r for r in store.interest_list(uid, int(now))}
sent = json.loads(asked[0][1]["content"])
check("9a. world topics come from the person's messages, chat titles and profile, "
      "and are stored as removable interests",
      "llama.cpp" in json.dumps(sent["messages"]) and "Foundry VTT module ideas" in sent["chat_titles"]
      and "V100s" in sent["profile"]
      and rows["llama.cpp release"]["source"] == "world", str(got))
store.interest_retire(uid, rows["box64 ARM emulation"]["id"])
asked.clear()
again = feed_posts.derive_world_topics(store, uid, store.settings_get(uid), now + 60)
check("9b. not re-derived within three days", again == [] and not asked)
later = feed_posts.derive_world_topics(store, uid, store.settings_get(uid), now + 4 * 86400)
check("9c. a removed one is not proposed again", "box64 ARM emulation" not in later, str(later))

# 10: cadence
ran = []
orig_gen, orig_world = feed_posts.generate, feed_posts.derive_world_topics
feed_posts.generate = lambda *a, **k: ran.append("gen")
feed_posts.derive_world_topics = lambda *a, **k: ran.append("world")
t = now + 10 * 86400
first = nightly.feed_refresh(store, eng, uid, now=t, wait=True)
inside = nightly.feed_refresh(store, eng, uid, now=t + 3600, wait=True)
after = nightly.feed_refresh(store, eng, uid, now=t + config.FEED_REFRESH_S + 1, wait=True)
eng.user_busy_human = lambda u: True
busy = nightly.feed_refresh(store, eng, uid, now=t + 3 * config.FEED_REFRESH_S, wait=True)
feed_posts.generate, feed_posts.derive_world_topics = orig_gen, orig_world
labels = [lab for lab, *_ in nightly._jobs(store, eng, uid, store.settings_get(uid), t)]
check("10. its own 4-hour pass: once, not inside the window, again after, never mid-conversation; "
      "the nightly jobs write no Feed posts",
      first and not inside and after and not busy and ran.count("gen") == 2
      and not any("Feed" in lab for lab in labels), f"{first} {inside} {after} {busy} {ran} {labels}")

# 12: a failed pass is due again soon, not after four hours
eng.user_busy_human = lambda u: False


def boom(*a, **k):
    raise client.LLMError("network error: router down")


feed_posts.generate, feed_posts.derive_world_topics = boom, (lambda *a, **k: [])
t2 = time.time() + 30 * 86400
store.settings_set_feed_research_last(uid, 0)
nightly.feed_refresh(store, eng, uid, now=t2, wait=True)
due = float(store.settings_get(uid)["feed_research_last"]) + config.FEED_REFRESH_S - time.time()
feed_posts.generate, feed_posts.derive_world_topics = orig_gen, orig_world
check("12. a failed pass is due again after FEED_RETRY_S, not after the whole window",
      abs(due - config.FEED_RETRY_S) < 5, f"due in {due:.0f}s")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
