"""API error contract and static delivery (reliability audit R-1, R-2, R-3).

Mechanism pinned: server/app.py owns three global handlers and two
middlewares, so no route has to remember to translate a failure.

  * StoreError   -> 400 (404 when the message says "not found"), the
    detail a plain string the client can toast. goal_add / idea_add
    raised it uncaught: an empty title answered 500.
  * validation   -> 422 whose detail is ONE string. FastAPI's default
    is a list of dicts, which web/app.js api() turned into the toast
    "[object Object]".
  * anything else-> 500 {"detail": "internal error"}: logged with its
    traceback, never echoed (no paths, no SQL, no exception text).
  * static web/  -> ``Cache-Control: no-cache`` (revalidate by ETag) so
    a deploy is never hidden behind heuristic freshness, and gzip for
    the 150 kB script.
  * input bounds -> titles/bodies/prompts/feed pages have ceilings, and
    string settings must be strings.

Script-style like the other tests/: PASS/FAIL per check, non-zero exit
on any FAIL. In-process (TestClient + temp DB): no server, no sandbox.
"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbapi-",
                       dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand",
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false")
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from server import deps, routes  # noqa: E402
from server.app import app  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


c = TestClient(app, raise_server_exceptions=False)
r = c.post("/api/register", json={"email": "api@t.co",
                                  "password": "secret1"})
check("setup: registered", r.status_code == 201, r.text)
uid = deps.store.get_user_by_email("api@t.co")["id"]


def detail(resp) -> object:
    try:
        return resp.json().get("detail")
    except Exception:  # noqa: BLE001
        return None


# --- StoreError -> 4xx -------------------------------------------------------
for path in ("/api/goals", "/api/ideas"):
    r = c.post(path, json={})
    check(f"empty POST {path} is 400, not 500", r.status_code == 400,
          f"{r.status_code} {r.text}")
    check(f"empty POST {path} names the problem",
          isinstance(detail(r), str) and "required" in detail(r), r.text)

# --- validation detail is a string ------------------------------------------
r = c.get("/api/chats/1/events?after=abc")
check("422 keeps status 422", r.status_code == 422, str(r.status_code))
check("422 detail is one string (toast-safe)",
      isinstance(detail(r), str) and "after" in detail(r), r.text)
r = c.post("/api/goals", content=b"{nope",
           headers={"content-type": "application/json"})
check("malformed JSON is 422 with a string detail",
      r.status_code == 422 and isinstance(detail(r), str), r.text[:120])

# --- unhandled -> generic 500 ------------------------------------------------
orig = routes.store.goal_list


def boom(*_a, **_k):
    raise RuntimeError("secret /srv/hidden/db path SELECT * FROM users")


routes.store.goal_list = boom
try:
    r = c.get("/api/goals")
finally:
    routes.store.goal_list = orig
check("unhandled error is a JSON 500", r.status_code == 500
      and r.headers.get("content-type", "").startswith("application/json"),
      f"{r.status_code} {r.headers.get('content-type')}")
check("500 detail is generic", detail(r) == "internal error", r.text)
check("500 leaks no exception text",
      "secret" not in r.text and "SELECT" not in r.text, r.text)

# --- bounds ------------------------------------------------------------------
r = c.post("/api/goals", json={"title": "x" * 201})
check("goal title over 200 chars is 400", r.status_code == 400,
      str(r.status_code))
r = c.post("/api/ideas", json={"title": "ok", "body": "y" * 8001})
check("idea body over 8000 chars is 400", r.status_code == 400,
      str(r.status_code))
r = c.put("/api/feed/prompt", json={"prompt": "z" * 4001})
check("feed prompt over 4000 chars is 400", r.status_code == 400,
      str(r.status_code))
r = c.put("/api/feed/prompt", json={"prompt": "z" * 4000})
check("feed prompt at the ceiling still saves", r.status_code == 200,
      str(r.status_code))
r = c.put("/api/settings", json={"model": 5})
check("a non-string model is 400", r.status_code == 400,
      f"{r.status_code} {r.text}")
r = c.put("/api/settings", json={"model": "qwen3"})
check("a string model still saves", r.status_code == 200, r.text)
r = c.post("/api/register", json={"email": 5, "password": "secret1"})
check("register with a non-string email is a clean 400",
      r.status_code == 400 and "attribute" not in r.text, r.text)

for i in range(520):
    deps.store.feed_add(uid, "post", f"t{i}", "b")
r = c.get("/api/feed?limit=1000000")
items = r.json().get("items", [])
check("feed limit is capped", r.status_code == 200 and len(items) <= 500,
      f"{len(items)} items")

# --- static delivery ---------------------------------------------------------
r = c.get("/core.js", headers={"accept-encoding": "gzip"})
check("core.js revalidates (no-cache)",
      "no-cache" in r.headers.get("cache-control", ""),
      str(r.headers.get("cache-control")))
check("core.js is gzipped", r.headers.get("content-encoding") == "gzip",
      str(r.headers.get("content-encoding")))
r2 = c.get("/", headers={"accept-encoding": "gzip"})
check("index.html revalidates (no-cache)",
      "no-cache" in r2.headers.get("cache-control", ""),
      str(r2.headers.get("cache-control")))
r3 = c.get("/api/goals")
check("API JSON is not given a static cache policy",
      "no-cache" not in r3.headers.get("cache-control", "")
      or r3.status_code != 200, str(r3.headers.get("cache-control")))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
