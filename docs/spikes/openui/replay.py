"""Feed real coalesced frames and reopened event history to the preview test."""
import json
import secrets
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from agentcore.streaming import StreamRound
from server.db import Store


def example(store, path, user, source):
    chat = store.chat_create(user, "Preview")["id"]
    chunks = []
    views = []

    def emit(event, payload):
        if event == "assistant_delta":
            chunks.append(payload["text"])
            views.append(payload.get("openui", []))

    stream = StreamRound(emit, lambda: None)
    for char in source:
        stream(char)
    stream.end()
    assert "".join(chunks) == stream.text("text") == source
    store.events_append(chat, "assistant_message", {"text": stream.text("text")})
    reopened = Store(path)
    try:
        saved = reopened.events_after(chat)[0]["payload"]["text"]
        assert saved.encode() == source.encode()
        return {"frames": chunks, "views": views, "saved": saved}
    finally:
        reopened._conn.close()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "chat.db")
        store = Store(path)
        try:
            user = store.create_user("preview@example.invalid", secrets.token_urlsafe())
            prefix = 'Before\r\n```openui\r\nroot = Card([Text("First 🌒'
            print(json.dumps([example(store, path, user, source) for source in
                              (prefix, prefix + '")])\r\n```\r\nAfter')]))
        finally:
            store._conn.close()
