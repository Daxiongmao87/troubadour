"""#196/#197: drive the tool loop with answers derived only from decoded pixels."""
import base64
import io
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client, loop, tools  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402


def check(name, condition):
    print("PASS" if condition else "FAIL", name)
    assert condition, name


def send(chat, uid, color):
    path = root / f"{len(list(root.iterdir()))}.png"
    Image.new("RGB", (24, 24), color).save(path)
    row = store.attachment_add(uid, chat, "photo.png", "image/png", path.stat().st_size, path.name)
    store.events_append(chat, "user_message", {"text": "photo", "attachments": [row]})
    return row


def turn(actions, vision="on", fold=False):
    events, frames = [], []

    def emit(kind, payload):
        events.append((kind, payload))
        store.events_append(cid, kind, payload)

    def chat(cfg, messages, schemas, **kwargs):
        colors = []
        for m in messages:
            if isinstance(m["content"], list):
                for part in m["content"]:
                    if part["type"] == "image_url":
                        data = base64.b64decode(part["image_url"]["url"].split(",")[1])
                        r, g, b = Image.open(io.BytesIO(data)).getpixel((0, 0))
                        colors.append("red" if r > 200 else "blue" if b > 200 else "green")
        frames.append(colors)
        if actions:
            name, args = actions.pop(0)
            if args == "first":
                result = next(p for t, p in events if t == "tool_result")
                args = {"id": json.loads(result["output"])[0]["id"]}
            return {"tool_calls": [{"id": str(len(frames)), "name": name,
                                    "arguments": json.dumps(args)}], "content": None}
        return {"content": "red" if "red" in colors else "unknown", "tool_calls": []}

    store.events_append(cid, "user_message", {"text": "What color was the first photo?"})
    with patch.object(client, "chat", chat), patch.object(
            loop, "_maybe_compact", side_effect=lambda *a, **k: len(frames) == 2):
        loop.run_turn(uid, cid, "", store=store, sandbox=Mock(get_takeover=lambda _: False),
                      cfg={"vision": vision, "compact_enabled": fold, "context_window": 32768, "cross_chat_reads": 0},
                      emit=emit, gate=lambda *args: "deny")
    return frames, [p for t, p in events if t == "tool_result"], events


with tempfile.TemporaryDirectory() as tmp, patch.object(config, "UPLOAD_ROOT", tmp), \
        patch.object(config, "IMAGE_TURNS", 1):
    root = Path(tmp)
    store = Store(str(root / "test.db"))
    uid = store.create_user("a@example.test", "fixture")
    other = store.create_user("b@example.test", "fixture")
    cid = store.chat_create(uid, "photos")["id"]
    old, second, third, newest = [send(cid, uid, c) for c in ("red", "green", "green", "blue")]
    foreign = send(store.chat_create(other, "other")["id"], other, "red")
    sibling = send(store.chat_create(uid, "other")["id"], uid, "red")
    draft = store.attachment_add(uid, cid, "draft", "image/png", 1, old["path"])
    listing = ("chat.attachments", {})
    show = "chat.show_attachment"
    frames, _, ev = turn([])
    check("no recovery without tool", frames == [["blue"]] and ev[-1][1]["text"] == "unknown")
    frames, results, ev = turn([listing])
    check("current chat listing succeeds", results[0]["ok"])
    rows = json.loads(results[0]["output"])
    check("only submitted photos, with window and no paths",
          [r["id"] for r in rows] == [old["id"], second["id"], third["id"], newest["id"]]
          and [r["in_window"] for r in rows] == [False, False, False, True]
          and set(rows[0]) == {"id", "name", "mime", "size", "created_at", "in_window"}
          and frames == [["blue"], ["blue"]])
    frames, results, ev = turn([listing, (show, "first"), listing])
    check("visual answer from recovered pixels", ev[-1][1]["text"] == "red")
    check("window and cost", frames[-1] == ["red"] and "tokens" in results[1]["output"]
          and json.loads(results[2]["output"])[0]["in_window"])
    frames, _, ev = turn([(show, {"id": old["id"]}), (show, {"id": second["id"]})])
    check("second image replaces first", frames == [["blue"], ["red"], ["green"]])
    frames, results, ev = turn([listing, (show, "first"), listing], fold=True)
    check("reopened pixels survive a projection rebuild and another tool round",
          frames == [["blue"], ["blue"], ["red"], ["red"]]
          and ev[-1][1]["text"] == "red" and "data:image" not in json.dumps(ev))
    check("no carry into next turn", turn([])[0] == [["blue"]])
    for row in (foreign, sibling, draft):
        frames, results, ev = turn([(show, {"id": row["id"]})])
        check("other account, chat or unsent draft refused", not results[0]["ok"] and frames[-1] == ["blue"])
    check("vision off", turn([(show, {"id": old["id"]})], "off")[0] == [[], []])
    with patch.object(config, "IMAGE_TURNS", 0):
        frames, _, ev = turn([(show, {"id": old["id"]})])
        check("unlimited retains all photos once", frames[-1] == ["green", "green", "blue", "red"])
        check("no inline image in event history", "data:image" not in json.dumps(ev))
    document = store.attachment_add(uid, cid, "note.txt", "text/plain", 4, "note.txt")
    store.events_append(cid, "attachment", {"attachments": [document]})
    frames, results, ev = turn([listing, (show, {"id": document["id"]})])
    check("posted document listed without vision", json.loads(results[0]["output"])[-1]["id"] == document["id"]
          and not results[1]["ok"] and frames[-1] == ["blue"])
    for corrupt in (True, False):
        path = root / old["path"]
        if corrupt:
            path.write_bytes(b"corrupt")
        else:
            path.unlink()
        frames, results, ev = turn([(show, {"id": old["id"]})])
        check("missing or corrupt reported", not results[0]["ok"]
              and any(t == "status" and "photo.png" in p["text"] for t, p in ev))
    check("tools visible within chat", {listing[0], show} <= {
        item["function"]["name"] for item in tools.schemas_for({"cross_chat_reads": 0})})
