"""gh #661: routes._err_or_raise shows only this app's own error text.

Routes that catch a bare Exception around a store call answer through
``_err_or_raise``. A StoreError's message is written by this app and is
meant for the client. Anything else (an OSError naming a sandbox file, a
sqlite3 error, a library TypeError) carries text this app did not write and
must not reach a response body.

Expected values, written before running:
1. StoreError("chat not found") at 404 -> 404 {"detail": "chat not found"}.
2. RuntimeError / OSError / sqlite3.OperationalError whose text names a
   path -> the same status, detail "could not complete this request", and
   none of the exception's text in the body.
3. WriteFencedError and OverflowError are still re-raised (#97, #271).
4. Over HTTP with the store patched to raise: PUT /api/memory/USER whose
   write raises OSError with a path -> 400, fixed detail, no path in the
   body; DELETE /api/chats/{id} whose delete raises sqlite3.OperationalError
   -> 404, fixed detail, no sqlite text; DELETE of an unknown chat with the
   real store -> 404 "chat not found" (app text still shown).
Script-style PASS/FAIL.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from server import routes  # noqa: E402
from server.app import create_app  # noqa: E402
from server.db import StoreError, WriteFencedError  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
FIXED = "could not complete this request"
SECRET_PATH = "/srv/troubadour/sand/7/config/workspace/USER.md"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def detail(resp) -> str:
    return json.loads(resp.body)["detail"]


# 1. The app's own message is still shown.
r = routes._err_or_raise(StoreError("chat not found"), 404)
check("1. StoreError keeps its status and message",
      r.status_code == 404 and detail(r) == "chat not found", r.body)

# 2. Foreign exception text is replaced, status kept.
for exc, status in ((RuntimeError("internal detail " + SECRET_PATH), 400),
                    (OSError(28, "No space left on device", SECRET_PATH), 400),
                    (sqlite3.OperationalError("disk I/O error " + SECRET_PATH), 404)):
    r = routes._err_or_raise(exc, status)
    body = r.body.decode()
    check(f"2. {type(exc).__name__} answers the fixed message at {status}",
          r.status_code == status and detail(r) == FIXED, body)
    check(f"2. {type(exc).__name__} text is absent from the body",
          SECRET_PATH not in body and "internal detail" not in body
          and "No space" not in body and "disk I/O" not in body, body)

# 3. The two exceptions that must reach the app-level handlers still do.
for exc in (WriteFencedError("fenced"), OverflowError("Python int too large to convert to SQLite INTEGER")):
    try:
        routes._err_or_raise(exc, 400)
        raised = False
    except type(exc):
        raised = True
    check(f"3. {type(exc).__name__} is re-raised", raised)

# 4. Over HTTP, with the store patched to fail the way the OS or SQLite would.
client = TestClient(create_app())
client.post("/api/register", json={"email": "gh276@t.co", "password": "secret1"})
if client.cookies.get("tb_session") is None:
    client.post("/api/login", json={"email": "gh276@t.co", "password": "secret1"})
check("4. test account signed in", client.cookies.get("tb_session") is not None)

store = routes.store
real_write, real_delete = store.memory_write, store.chat_delete


def failing_write(*_a, **_k):
    raise OSError(28, "No space left on device", SECRET_PATH)


def failing_delete(*_a, **_k):
    raise sqlite3.OperationalError("disk I/O error " + SECRET_PATH)


try:
    store.memory_write = failing_write
    resp = client.put("/api/memory/USER", json={"text": "hello"})
    check("4. PUT /api/memory/USER with an OSError answers 400 with the fixed message",
          resp.status_code == 400 and resp.json().get("detail") == FIXED, resp.text)
    check("4. PUT /api/memory/USER body has no path or OS wording",
          SECRET_PATH not in resp.text and "No space" not in resp.text, resp.text)

    store.chat_delete = failing_delete
    resp = client.delete("/api/chats/1")
    check("4. DELETE /api/chats/1 with a sqlite3 error answers 404 with the fixed message",
          resp.status_code == 404 and resp.json().get("detail") == FIXED, resp.text)
    check("4. DELETE /api/chats/1 body has no sqlite wording",
          SECRET_PATH not in resp.text and "disk I/O" not in resp.text, resp.text)
finally:
    store.memory_write, store.chat_delete = real_write, real_delete

resp = client.delete("/api/chats/987654")
check("4. DELETE of an unknown chat still answers the store's own message",
      resp.status_code == 404 and resp.json().get("detail") == "chat not found", resp.text)

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
