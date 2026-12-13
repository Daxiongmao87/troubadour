"""Keep audio available across normal model replay, including audio-only turns."""
import json
import secrets
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import fold, skills, tools
from server.db import Store


def replay():
    clip = {"id": 7, "name": 'a "quoted" file.wav', "mime": "audio/wav", "size": 42}
    webm = {"id": 8, "name": "sample.webm", "mime": "video/webm", "size": 84}
    for prompt in ("", "What song is this?"):
        event = {"type": "user_message", "payload": {"text": prompt, "attachments": [clip, webm]}}
        original = json.dumps(event)
        messages, images = fold._project([event])
        content = messages[0]["content"]
        assert content and content.startswith(prompt) and not images, "empty audio-only turn"
        rows = json.loads(content.splitlines()[-1])
        assert rows[0]["path"] == f'{tools.WS}/uploads/7-{clip["name"]}'
        assert rows[0]["mime"] == "audio/wav" and rows[0]["size"] == 42
        assert rows[1]["mime"] == "video/webm" and rows[1]["id"] == 8
        assert json.dumps(event) == original
        print("PASS", "mixed" if prompt else "audio only", "preserves text and original references")
    message = {"type": "user_message", "payload": {"text": "photo", "attachments": [
        dict(clip, mime="image/jpeg", name="x.jpg")]}}
    rows, images = fold._project([message])
    assert rows[0]["content"] == "photo" and images
    print("PASS unchanged image handling")


def guide(tmp):
    store = Store(str(Path(tmp) / "audio.db"))
    uid = store.create_user("audio@example.invalid", secrets.token_urlsafe())
    chat = store.chat_create(uid, "Recording")["id"]
    other = store.create_user("other@example.invalid", secrets.token_urlsafe())
    own = store.attachment_add(uid, None, "original.wav", "audio/wav", 42, "unused")
    foreign = store.attachment_add(other, None, "private.wav", "audio/wav", 17, "unused")
    projected = [{"id": r["id"], "name": "stale.wav", "mime": "audio/wav", "size": 1}
                 for r in (own, foreign)]
    store.events_append(chat, "user_message", {"text": "Listen", "attachments": projected})
    message = fold._replay(store, chat)[0][0]["content"]
    assert json.loads(message.splitlines()[-1]) == [{
        "id": own["id"], "mime": own["mime"], "size": 42,
        "path": f'{tools.WS}/uploads/{own["id"]}-original.wav'}], message
    assert store.events_after(chat, 0)[-1]["payload"]["attachments"] == projected
    print("PASS replay uses the stored sandbox name and excludes a different account")
    key = "troubadour-audio"
    rows = skills.list_for_api(store, tmp, uid)
    assert sum(r["skill_id"] == key and r["builtin"] for r in rows) == 1
    args = {"skill_id": key}
    assert key in skills.execute("skill.list", {}, store, tmp, uid)[1]
    ok, body = skills.execute("skill.read", args, store, tmp, uid)
    assert ok and body == skills.get_for_api(store, tmp, uid, key)["body"]
    assert not skills.execute("skill.write", dict(args, instructions="replace", description="x"),
                              store, tmp, uid)[0]
    print("PASS built-in skill is discoverable, consistent and read-only")


if __name__ == "__main__":
    replay()
    with tempfile.TemporaryDirectory() as temp:
        guide(temp)
