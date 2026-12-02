"""Regression suite for gh #76: image attachments stop vanishing silently.

The projection kept only the LAST human turn's attachment rows and
``_attach_turn_images`` attached that one turn, so from the next turn on
the pixels were gone with no trace anywhere: an older image turn replayed
as its bare text, an image-only turn replayed as an EMPTY user row, and
nothing in the transcript or the prompt said so. The owner re-uploaded
the same screenshot eight times in chat 1246 for exactly that reason.

Expected values, written before measuring anything:

1. ``IMAGE_TURNS=2`` with three image turns: the newest TWO ride as
   ``image_url`` content parts, at message indices 2 and 4 of the replay
   ``[u1, a1, u2, a2, u3, a3]``; the oldest does not.
2. the turn left out says so in ITS OWN text:
   ``attachments: shot-1.png (image not sent this turn)`` — appended after
   its original text, not parked in another row.
3. an image-only turn that does not ride is never an empty string: the
   marker is its whole content.
4. ``IMAGE_TURNS=1`` reproduces the shipped window exactly (newest only)
   and marks the other two — the old behaviour plus the honest sentence.
5. ``IMAGE_TURNS=3`` puts all three back on the wire and marks nothing.
6. a turn whose attachments are all non-image (``text/plain``,
   ``image/svg+xml``) neither rides nor is marked: the window is about
   pixels, and marking a file that was never sendable would be a lie.
7. a turn carrying BOTH a picture and a text file rides the picture, and
   its marker names the picture only.
8. a head (system + summary rows) shifts EVERY attached index by exactly
   its length — gh #49 trap (a) now applies per turn, not once — and the
   head rows themselves stay untouched.

Script-style like the other tests/: PASS/FAIL per check, exit code = FAIL
count. No server, no network, no LLM: a real ``Store`` on a temp path,
real PNGs under ``config.UPLOAD_ROOT``, and the projection plus the attach
called directly.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from agentcore import fold, loop  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
tmp = Path(tempfile.mkdtemp(prefix="tb76-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
store = Store(str(tmp / "t.db"))
uid = store.create_user("img76@x.io", "pass-123")
STATUSES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:170]}]" if detail else ""))


def emit(kind, payload):
    STATUSES.append(f"{kind}:{payload.get('text', '')}")


def attachment(name: str, kind: str = "image/png") -> dict:
    """One real upload: bytes on disk under UPLOAD_ROOT plus its row."""
    folder = Path(config.UPLOAD_ROOT) / str(uid)
    folder.mkdir(parents=True, exist_ok=True)
    img = folder / name
    if kind == "image/png":
        Image.new("RGB", (16, 16), "white").save(img, "PNG")
    else:
        img.write_bytes(b"not a picture at all")
    row = store.attachment_add(uid, cid, name, kind, img.stat().st_size,
                               f"{uid}/{name}")
    return {"id": row["id"], "name": row["name"], "mime": row["mime"],
            "size": row["size"]}


def fresh_chat(turns: list[dict]) -> tuple[str, list[int]]:
    """Seed ``turns`` as user/assistant pairs; return (chat, user idx).

    Each entry is the ``attachments`` list for that human turn; a turn
    whose dict carries ``"text"`` uses it verbatim, else it gets text."""
    chat = store.chat_create(uid, f"chat {len(turns)}", "side")["id"]
    idxs = []
    for i, spec in enumerate(turns, start=1):
        payload = {"text": spec.get("text", f"question {i} about the thing")}
        if spec.get("attachments"):
            payload["attachments"] = spec["attachments"]
        store.events_append(chat, "user_message", payload)
        idxs.append(len(idxs) * 2)
        store.events_append(chat, "assistant_message",
                            {"text": f"reply {i}"})
    return chat, idxs


def replay(chat: str):
    msgs, ride, _summary = fold._replay(store, chat)
    return msgs, ride


def img_parts(msg) -> bool:
    c = msg.get("content")
    return isinstance(c, list) and any(
        isinstance(p, dict) and p.get("type") == "image_url" for p in c)


def text_of(msg) -> str:
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return ""


cid, _ = fresh_chat([{"attachments": None}])          # open a chat early
shots = [attachment(f"shot-{i}.png") for i in (1, 2, 3)]

# 1 / 2: the default window of two, and the marker on the turn left out.
cid, user_idx = fresh_chat([{"attachments": [shots[0]]},
                            {"attachments": [shots[1]]},
                            {"attachments": [shots[2]]}])
config.IMAGE_TURNS = 2
msgs, ride = replay(cid)
check("window=2: exactly the newest two turns ride",
      [i for i, _ in ride] == [user_idx[1], user_idx[2]],
      f"ride={ride} user_idx={user_idx}")
STATUSES.clear()
loop._attach_turn_images(msgs, 0, ride, store, emit)
check("window=2: the newest two carry image parts",
      img_parts(msgs[user_idx[1]]) and img_parts(msgs[user_idx[2]]),
      f"t2={img_parts(msgs[user_idx[1]])} t3={img_parts(msgs[user_idx[2]])}")
check("window=2: the oldest carries no image part",
      not img_parts(msgs[user_idx[0]]),
      f"content={str(msgs[user_idx[0]].get('content'))[:80]}")
check("window=2: the left-out turn names its own file in its own text",
      msgs[user_idx[0]].get("content")
      == "question 1 about the thing\n\n"
         "attachments: shot-1.png (image not sent this turn)",
      f"content={str(msgs[user_idx[0]].get('content'))[:160]}")
check("window=2: every image that rode was encoded", STATUSES == [],
      f"statuses={STATUSES}")

# 4: window=1 is the shipped window, plus the sentences.
config.IMAGE_TURNS = 1
msgs, ride = replay(cid)
check("window=1: only the newest turn rides",
      [i for i, _ in ride] == [user_idx[2]], f"ride={ride}")
loop._attach_turn_images(msgs, 0, ride, store, emit)
check("window=1: the two older turns are both marked",
      "shot-1.png (image not sent this turn)"
      in text_of(msgs[user_idx[0]])
      and "shot-2.png (image not sent this turn)"
      in text_of(msgs[user_idx[1]]),
      f"t1={text_of(msgs[user_idx[0]])[:90]} t2={text_of(msgs[user_idx[1]])[:90]}")

# 5: a window that covers everything marks nothing.
config.IMAGE_TURNS = 3
msgs, ride = replay(cid)
marked = [i for i, m in enumerate(msgs)
          if m.get("role") == "user" and "not sent this turn" in text_of(m)]
check("window=3: all three ride and nothing is marked",
      [i for i, _ in ride] == user_idx and marked == [],
      f"ride={[i for i, _ in ride]} marked={marked}")

# 3: an image-only turn left out is never an empty user row.
cid2, idx2 = fresh_chat([{"attachments": [shots[0]], "text": ""},
                         {"attachments": None},
                         {"attachments": [shots[1]]}])
config.IMAGE_TURNS = 1
msgs, ride = replay(cid2)
check("image-only turn left out is not empty",
      msgs[idx2[0]].get("content")
      == "attachments: shot-1.png (image not sent this turn)",
      f"content={str(msgs[idx2[0]].get('content'))[:120]!r}")

# 6: a non-image attachment neither rides nor is marked.
txt = attachment("notes.txt", "text/plain")
svg = attachment("logo.svg", "image/svg+xml")
cid3, idx3 = fresh_chat([{"attachments": [txt]}, {"attachments": [svg]}])
config.IMAGE_TURNS = 2
msgs, ride = replay(cid3)
loop._attach_turn_images(msgs, 0, ride, store, emit)
check("non-image attachments never ride", ride == [], f"ride={ride}")
check("non-image attachments are never marked",
      not any("not sent this turn" in text_of(msgs[i]) for i in idx3),
      f"t1={text_of(msgs[idx3[0]])[:80]} t2={text_of(msgs[idx3[1]])[:80]}")

# 7: mixed attachments — the picture rides, the marker names only it.
cid4, idx4 = fresh_chat([{"attachments": [shots[0], txt]},
                         {"attachments": [shots[1]]}])
config.IMAGE_TURNS = 1
msgs, ride = replay(cid4)
check("mixed turn is marked by its picture name only",
      msgs[idx4[0]].get("content", "").endswith(
          "attachments: shot-1.png (image not sent this turn)")
      and "notes.txt" not in text_of(msgs[idx4[0]]),
      f"content={text_of(msgs[idx4[0]])[:160]}")

# 8: the head shifts every index exactly once, per turn.
config.IMAGE_TURNS = 2
msgs, ride = replay(cid)
head_rows = [{"role": "system", "content": "SYS"},
             {"role": "user", "content": "SUMMARY"}]
full = head_rows + msgs
loop._attach_turn_images(full, len(head_rows), ride, store, emit)
check("head shifts both attached turns, and only them",
      img_parts(full[2 + user_idx[1]]) and img_parts(full[2 + user_idx[2]])
      and not img_parts(full[user_idx[0]])
      and full[0]["content"] == "SYS" and full[1]["content"] == "SUMMARY",
      f"idx2={img_parts(full[2 + 2])} idx4={img_parts(full[2 + 4])}")

# control: the marker text is emitted by the projection, not by the UI.
msgs, ride = replay(cid)
config.IMAGE_TURNS = 1
msgs, ride = replay(cid)
check("the left-out marker comes from the projection alone",
      "image not sent this turn" in text_of(msgs[0])
      and not any(img_parts(m) for m in msgs),
      f"first={text_of(msgs[0])[:90]}")
config.IMAGE_TURNS = 2

bad = sum(1 for _, ok, _ in RESULTS if not ok)
print(f"TOTAL {len(RESULTS)} FAIL {bad}")
sys.exit(1 if bad else 0)
