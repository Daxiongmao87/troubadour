"""gh #732: GET /api/chats/search merges title and content matches.

Expected values, written before running:

1. Unauthenticated search is 401; an empty query answers [].
2. A query found only in a message returns one content result with
   the right chat_id/seq, a snippet containing the needle, and a
   timestamp.
3. A query found only in a title returns one title result with
   seq None.
4. Two content matches come newest first (most recent event first).
5. A title match created after the newest content match sorts
   ahead of it -- title and content share one recency clock.
6. Another owner's matching chat and message never leak.
7. LIKE metacharacters are literal: "100%" matches "100% sure"
   and not "1000 things".

Script-style like tests/test_api_contract.py: PASS/FAIL per check,
non-zero exit on any FAIL. In-process (TestClient + temp DB).
"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tb316-",
                       dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand",
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false")
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from server import deps  # noqa: E402
from server.app import app  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def register(client: TestClient, email: str) -> int:
    r = client.post("/api/register", json={"email": email,
                                           "password": "secret1"})
    check(f"setup: registered {email}", r.status_code == 201, r.text)
    return deps.store.get_user_by_email(email)["id"]


store = deps.store
a = TestClient(app, raise_server_exceptions=False)
b = TestClient(app, raise_server_exceptions=False)
uid_a = register(a, "search-a@t.co")
uid_b = register(b, "search-b@t.co")

check("unauthenticated search is 401",
      TestClient(app, raise_server_exceptions=False)
      .get("/api/chats/search", params={"q": "needle"}).status_code == 401)
check("empty query answers []",
      a.get("/api/chats/search", params={"q": "  "}).json() == [])

# Content matches, oldest first by construction.
older = store.chat_create(uid_a, "Older chat", "side")["id"]
store.events_append(older, "user_message",
                    {"text": "the needle is buried here"})
newer = store.chat_create(uid_a, "Newer chat", "side")["id"]
newer_ev = store.events_append(newer, "assistant_message",
                               {"text": "a fresher needle mention"})
store.chat_create(uid_b, "Bystander", "side")["id"]
bystander = store.chat_create(uid_b, "Bystander chat", "side")["id"]
store.events_append(bystander, "user_message",
                    {"text": "needle only in B's chat"})

r = a.get("/api/chats/search", params={"q": "needle"})
rows = r.json()
check("content search answers 200", r.status_code == 200, r.text)
check("content matches are newest first",
      [x["chat_id"] for x in rows] == [newer, older], rows)
check("newest content row carries seq, snippet and timestamp",
      rows and rows[0]["seq"] == newer_ev["seq"]
      and rows[0]["match"] == "content"
      and "needle" in rows[0]["snippet"].lower()
      and bool(rows[0]["created_at"]), rows[:1])
check("other owner's content does not leak",
      all(x["chat_id"] != bystander for x in rows), rows)

# Title-only match.
titled = store.chat_create(uid_a, "Zebra planning notes", "side")["id"]
r = a.get("/api/chats/search", params={"q": "zebra"})
rows = r.json()
check("title-only match is a title result with no seq",
      len(rows) == 1 and rows[0]["chat_id"] == titled
      and rows[0]["match"] == "title" and rows[0]["seq"] is None, rows)

# Mixed merge: the title chat was created after every content event,
# so its title match is the most recent and leads the list.
r = a.get("/api/chats/search", params={"q": "a"})
rows = r.json()
check("mixed search is sorted newest first across both sources",
      rows and rows[0]["chat_id"] == titled, rows[:2])

# LIKE metacharacters are literal.
pct = store.chat_create(uid_a, "Percent chat", "side")["id"]
store.events_append(pct, "user_message", {"text": "100% sure about this"})
store.events_append(pct, "user_message", {"text": "1000 things to do"})
r = a.get("/api/chats/search", params={"q": "100%"})
rows = r.json()
check("LIKE % in query is literal",
      len(rows) == 1 and "100% sure" in rows[0]["snippet"], rows)

# Internal chats and non-message events stay out of content search.
internal = store.internal_channel(uid_a)
store.events_append(internal, "user_message", {"text": "needle in internal channel"})
tool_chat = store.chat_create(uid_a, "Tool chat", "side")["id"]
store.events_append(tool_chat, "tool_call", {"text": "needle in a tool payload"})
r = a.get("/api/chats/search", params={"q": "needle"})
rows = r.json()
check("internal chat content does not appear in search",
      all(x["chat_id"] != internal for x in rows), rows)
check("non-message events do not appear in search",
      all(x["chat_id"] != tool_chat for x in rows), rows)

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
