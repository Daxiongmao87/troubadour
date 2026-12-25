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
   and still-referenced rows alone;
4. the anchored-assistant-chat guard and the not-found error are unchanged;
5. gh #261 review (claude-fable 4124): a row still referenced elsewhere
   survives - the agent avatar's row and file when its upload chat is
   deleted, a file posted in another chat when its upload chat is deleted
   (the chat_attachments listing keeps working), and a dangling row that
   is still the avatar when the startup migration runs.
6. gh #261 review (claude-fable 4144): the protection asks once per
   chat_delete, not once per row - the events scan and the avatar check
   each run a single time for a chat with several attachments (pinned by
   counting the protection queries through a connection trace callback).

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


def container(*children):
    """A card container node; children nest, which is the whole point of #268."""
    return {"type": "container", "children": list(children)}


def card_with(component):
    """A 'card' event payload whose components hold one node."""
    return {"source": "Agent", "spec": {"components": [component]}}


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

    # 5. gh #261 review 4124: a row still referenced elsewhere survives.
    # 5a. the avatar's row and file when its upload chat is deleted
    chat5 = reopened.chat_create(uid, "avatar chat")
    f5, rel5 = add_file(uid, "avatar.bin", b"\x89PNG fake")
    row5 = reopened.attachment_add(uid, chat5["id"], "avatar.bin", "image/png",
                                   len(b"\x89PNG fake"), rel5)
    reopened.settings_put(uid, {"agent_avatar": row5["id"]})
    reopened.chat_delete(uid, chat5["id"])
    check("avatar row and file survive deletion of the chat it was uploaded in",
          reopened.attachment_get(row5["id"]) is not None and f5.exists())
    check("agent_avatar setting still resolves after the chat is gone",
          (reopened.settings_get(uid) or {}).get("agent_avatar") == row5["id"])

    # 5b. a file posted in another chat survives its upload chat's deletion
    chatB = reopened.chat_create(uid, "upload chat")
    f6, rel6 = add_file(uid, "posted.bin")
    row6 = reopened.attachment_add(uid, chatB["id"], "posted.bin",
                                   "application/octet-stream",
                                   len(b"payload"), rel6)
    chatC = reopened.chat_create(uid, "posting chat")
    reopened.events_append(chatC["id"], "user_message",
                           {"text": "hi", "attachments": [{"id": row6["id"]}]})
    reopened.chat_delete(uid, chatB["id"])
    check("a file posted in another chat survives its upload chat's deletion",
          reopened.attachment_get(row6["id"]) is not None and f6.exists())
    check("the posting chat's chat_attachments still lists the file",
          any(a["id"] == row6["id"]
              for a in reopened.chat_attachments(uid, chatC["id"])))

    # 5c. the migration keeps a dangling row that is still the avatar
    f7, rel7 = add_file(uid, "avatar2.bin", b"\x89PNG fake")
    reopened._conn.execute(
        "INSERT INTO attachments (user_id, chat_id, direction, name, mime,"
        " size, path, created_at) VALUES (?, 987655, 'user', 'avatar2.bin',"
        " 'image/png', ?, ?, ?)",
        (uid, len(b"\x89PNG fake"), rel7, time.time()))
    reopened._conn.commit()
    avatar2 = reopened._conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    reopened.settings_put(uid, {"agent_avatar": avatar2})
    reopened2 = Store(db_path)  # _create_schema runs the heal on open
    check("migration keeps a dangling row that is still the agent avatar",
          reopened2.attachment_get(avatar2) is not None and f7.exists())

    # 6. gh #261 review 4144: the protection asks once per chat_delete,
    # not once per row. Per-row scanning cost the whole events table under
    # the lock - fable measured 4.76 s for 20 attachments over 100,000
    # events. Count the executed protection queries with a trace callback.
    chat6 = reopened2.chat_create(uid, "batch chat")
    six = []
    for i in range(5):
        fb, relb = add_file(uid, f"batch{i}.bin")
        six.append(reopened2.attachment_add(
            uid, chat6["id"], f"batch{i}.bin", "application/octet-stream",
            len(b"payload"), relb))
    counts = {"avatar": 0, "events": 0, "cards": 0}

    def trace(sql):
        if "json_tree" in sql:
            counts["cards"] += 1
        elif "json_each" in sql and "$.attachments" in sql:
            counts["events"] += 1
        elif "agent_avatar IN" in sql:
            counts["avatar"] += 1

    reopened2._conn.set_trace_callback(trace)
    try:
        reopened2.chat_delete(uid, chat6["id"])
    finally:
        reopened2._conn.set_trace_callback(None)
    check("protection scans the events table once for 5 attachments",
          counts["events"] == 1, counts)
    check("protection checks the avatar set once",
          counts["avatar"] == 1, counts)
    # gh #268 criterion 4: the card lookup must also be asked once, not once
    # per candidate row. Without this counter nothing fails if the json_tree
    # statement is later moved inside the per-row loop.
    check("protection asks the card-reference set once for 5 attachments",
          counts["cards"] == 1, counts)
    check("the batched chat's attachments are all deleted",
          all(reopened2.attachment_get(r["id"]) is None for r in six))

    # 7. gh #268: a card component that shows an attachment protects the row
    # and its stored bytes. The reference lives at payload.spec.components on
    # a 'card' event, and components NEST via `children`, so a one-level
    # json_each projection would miss the deep ones and delete their files.
    # 7a. a nested reference (container > form > children) protects the row
    display = reopened2.chat_create(uid, "card display chat")
    doomed = reopened2.chat_create(uid, "card upload chat")
    f7a, rel7a = add_file(uid, "cardpic.bin", b"\x89PNG nested")
    row7a = reopened2.attachment_add(uid, doomed["id"], "cardpic.bin", "image/png",
                                     len(b"\x89PNG nested"), rel7a)
    reopened2.events_append(display["id"], "card", card_with(container(
        {"type": "form", "children": [
            {"type": "image", "source": "attachment", "id": row7a["id"]},
        ]})))
    reopened2.chat_delete(uid, doomed["id"])
    check("gh #268: a NESTED card reference keeps the attachment row",
          reopened2.attachment_get(row7a["id"]) is not None)
    check("gh #268: a NESTED card reference keeps the stored bytes",
          f7a.exists())

    # 7b. the reference is found wherever it nests, at any depth, and the
    # reversed key order (id before source) does not defeat the match
    display2 = reopened2.chat_create(uid, "card display chat 2")
    doomed2 = reopened2.chat_create(uid, "card upload chat 2")
    f7b, rel7b = add_file(uid, "cardpic2.bin", b"\x89PNG deep")
    row7b = reopened2.attachment_add(uid, doomed2["id"], "cardpic2.bin", "image/png",
                                     len(b"\x89PNG deep"), rel7b)
    leaf = {"id": row7b["id"], "source": "attachment", "type": "image"}
    reopened2.events_append(display2["id"], "card",
                            card_with(container(container(container(leaf)))))
    reopened2.chat_delete(uid, doomed2["id"])
    check("gh #268: a three-level nested card reference protects the row",
          reopened2.attachment_get(row7b["id"]) is not None and f7b.exists())

    # 7c. the guard's other direction: a card in the DELETED chat does not
    # protect its own attachment. The card event cascades with the chat, so
    # nothing still shows the file - this is the row that should go.
    doomed3 = reopened2.chat_create(uid, "self-referencing chat")
    f7c, rel7c = add_file(uid, "cardpic3.bin", b"\x89PNG self")
    row7c = reopened2.attachment_add(uid, doomed3["id"], "cardpic3.bin", "image/png",
                                     len(b"\x89PNG self"), rel7c)
    reopened2.events_append(doomed3["id"], "card", {"source": "Agent", "spec": {
        "components": [{"type": "image", "source": "attachment", "id": row7c["id"]}]}})
    reopened2.chat_delete(uid, doomed3["id"])
    check("a card in the deleted chat does not protect its own attachment",
          reopened2.attachment_get(row7c["id"]) is None and not f7c.exists())

    # 7d. a non-attachment source with the same id is not a reference
    doomed4 = reopened2.chat_create(uid, "url-source chat")
    f7d, rel7d = add_file(uid, "cardpic4.bin", b"\x89PNG url")
    row7d = reopened2.attachment_add(uid, doomed4["id"], "cardpic4.bin", "image/png",
                                     len(b"\x89PNG url"), rel7d)
    other = reopened2.chat_create(uid, "url source chat")
    reopened2.events_append(other["id"], "card", {"source": "Agent", "spec": {
        "components": [{"type": "image", "source": "url", "id": row7d["id"]}]}})
    reopened2.chat_delete(uid, doomed4["id"])
    check("a source:'url' node is not an attachment reference",
          reopened2.attachment_get(row7d["id"]) is None and not f7d.exists())

    # 7e. gh #268 review (claude-opus): the heal, not just the cascade. Both
    # call sites go through _drop_unreferenced_attachments, so the nested
    # card protection has to hold on the startup path too - a dangling row
    # from a deletion that predates the cascade fix, shown by a card nested
    # two levels deep in a chat that still exists.
    survivor = reopened2.chat_create(uid, "heal survivor chat")
    f7e, rel7e = add_file(uid, "cardpic5.bin", b"\x89PNG heal")
    reopened2._conn.execute(
        "INSERT INTO attachments (user_id, chat_id, direction, name, mime,"
        " size, path, created_at) VALUES (?, 987656, 'user', 'cardpic5.bin',"
        " 'image/png', ?, ?, ?)",
        (uid, len(b"\x89PNG heal"), rel7e, time.time()))
    reopened2._conn.commit()
    heal_id = reopened2._conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    reopened2.events_append(survivor["id"], "card", card_with(container(
        {"type": "form", "children": [
            {"type": "image", "source": "attachment", "id": heal_id},
        ]})))
    healed = Store(db_path)  # _create_schema runs the startup heal on open
    check("gh #268: the STARTUP HEAL keeps a row a nested card still shows",
          healed.attachment_get(heal_id) is not None and f7e.exists())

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