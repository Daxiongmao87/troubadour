"""#261: chat deletion cascades to attachment rows (and their stored bytes).

On `origin/main` 1bcc8dc the attachments table declares no foreign key on
chat_id (only user_id), while the events table cascades correctly and the
database runs with foreign_keys=ON. chat_delete() issued a bare
DELETE FROM chats, so every chat deletion leaked its attachment rows: a
read-only scan of a self-hosted instance found 7 rows referencing deleted
chats, and the leak is unbounded in principle. This suite is red on that
commit for exactly that mechanism and pins what replaces it:

1. deleting a chat removes its attachment rows and their stored files;
2. rows with no chat binding survive - Feed research images and draft
   uploads are legitimate unbound rows (the chat_attachments docstring:
   "Uploads can still be drafts");
3. a store opened over a database with pre-existing dangling rows
   migrates them away (rows plus best-effort files), leaving unbound rows
   alone;
4. the anchored-assistant-chat guard and the not-found error are unchanged.

Run alone: `python3 tests/test_chat_delete_attachments.py` (no browser, no
server needed).
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("TROUBADOUR_ENV_FILE", "")
_TMP = tempfile.mkdtemp(prefix="tb261-")
os.environ.setdefault("TROUBADOUR_DB_PATH", f"{_TMP}/d.db")
os.environ.setdefault("TROUBADOUR_SANDBOX_ROOT", f"{_TMP}/sand")
os.environ.setdefault("TROUBADOUR_UPLOAD_ROOT", f"{_TMP}/up")
os.environ.setdefault("TROUBADOUR_SEARCH", "off")
os.environ.setdefault("TROUBADOUR_CRON_ENABLED", "false")
os.environ.setdefault("TROUBADOUR_NIGHTLY_ENABLED", "false")
os.environ.setdefault("TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS", "127.0.0.1,localhost")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from server import config  # noqa: E402
from server.db import Store  # noqa: E402
from server.storage.base import StoreError  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(desc, ok, detail=""):
    RESULTS.append((desc, bool(ok)))
    print(("PASS " if ok else "FAIL ") + desc + ("" if ok else f"  [{detail}]"))


def add_file(user_id, name, data=b"payload"):
    """Write a stored-bytes file the way the upload path would, return (path, rel)."""
    up = Path(config.UPLOAD_ROOT) / str(user_id)
    up.mkdir(parents=True, exist_ok=True)
    f = up / name
    f.write_bytes(data)
    return f, f"{user_id}/{name}"


def main() -> int:
    db_path = os.path.join(_TMP, "d.db")
    store = Store(db_path)
    uid = store.create_user("t261@x.io", "correct-horse-battery")
    chat = store.chat_create(uid, "attachments chat")
    cid = chat["id"]

    # 1. the cascade: rows and stored bytes go with the chat
    f1, rel1 = add_file(uid, "a.bin")
    row1 = store.attachment_add(uid, cid, "a.bin", "application/octet-stream",
                                len(b"payload"), rel1)
    check("attachment row posted to the chat before delete",
          store.attachment_get(row1["id"]) is not None)
    store.chat_delete(uid, cid)
    check("gh #261: chat deletion removes the chat's attachment rows",
          store.attachment_get(row1["id"]) is None)
    check("gh #261: chat deletion removes the stored attachment file",
          not f1.exists())

    # 2. unbound rows (Feed images / drafts) are not orphans and survive
    f2, rel2 = add_file(uid, "draft.bin")
    row2 = store.attachment_add(uid, None, "draft.bin", "application/octet-stream",
                                len(b"payload"), rel2)
    chat2 = store.chat_create(uid, "second chat")
    store.chat_delete(uid, chat2["id"])
    check("unbound (chat_id IS NULL) attachment rows survive chat deletion",
          store.attachment_get(row2["id"]) is not None and f2.exists())

    # 3. the migration heals rows orphaned before the cascade fix existed
    f3, rel3 = add_file(uid, "orphan.bin")
    store._conn.execute(
        "INSERT INTO attachments (user_id, chat_id, direction, name, mime,"
        " size, path, created_at) VALUES (?, 987654, 'user', 'orphan.bin',"
        " 'application/octet-stream', ?, ?, ?)",
        (uid, len(b"payload"), rel3, time.time()))
    store._conn.commit()
    orphan_id = store._conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    reopened = Store(db_path)  # _create_schema runs the heal on open
    check("migration removes dangling attachment rows on open",
          reopened.attachment_get(orphan_id) is None)
    check("migration removes the dangling row's stored file",
          not f3.exists())
    check("migration leaves unbound rows alone",
          reopened.attachment_get(row2["id"]) is not None)

    # 4. existing guards and errors are unchanged
    ac = reopened.assistant_chat(uid)
    try:
        reopened.chat_delete(uid, ac)
        check("assistant-chat delete guard unchanged", False, "no StoreError raised")
    except StoreError as exc:
        check("assistant-chat delete guard unchanged", "assistant" in str(exc))
    try:
        reopened.chat_delete(uid, 999999)
        check("not-found delete still raises", False, "no StoreError raised")
    except StoreError as exc:
        check("not-found delete still raises", "not found" in str(exc))

    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())