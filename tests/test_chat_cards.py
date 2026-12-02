"""GitHub #14: validate and emit bounded cards without replaying data."""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentcore import cards, client
from server import config
from server.db import Store
from server.engine import Engine

VALUES = [876000 + i for i in range(200)]
VALID = {"version": 1, "title": "Measurements", "size": "wide", "components": [
    {"type": "chart", "kind": "bar", "label": "Measurements", "values": VALUES},
    {"type": "table", "columns": ["Day", "Status"], "rows": [["Monday", "Ready"]]},
]}


class Fixture:
    """No physical sandbox or live viewers are needed."""
    def ensure(self, user_id):
        return {}

    def get_takeover(self, user_id):
        return False

    def count(self, chat_id):
        return 1

    def publish(self, chat_id, event):
        pass


def check(root):
    config.SANDBOX_ROOT = root / "sand"
    store = Store(root / "db")
    uid = store.create_user("cards@example.test", "test-password")
    other = store.create_user("other@example.test", "test-password")
    store.settings_put(uid, {"base_url": "https://fake.example.test", "model": "fixture"})
    chat = store.assistant_chat(uid)
    engine = Engine(store, Fixture(), Fixture())

    peer_image = store.attachment_add(other, None, "fake.png", "image/png", 1, "fake.png")
    for component in [{"type": "script", "text": "invalid"},
                      {"type": "image", "source": "attachment", "id": peer_image["id"],
                       "alt": "A peer image"},
                      {"type": "chart", "kind": "line", "label": "bad", "values": [float("inf")]}]:
        invalid = {"version": 1, "components": [component]}
        ok, error = cards.emit_card(uid, {"spec": invalid}, store,
                                    lambda t, p: engine.emit(chat, t, p))
        assert not ok and "Card rejected" in error
    assert not store.events_after(chat, 0)
    print("PASS invalid, foreign and non-finite cards never enter the event log")

    requests = []

    def scripted(cfg, messages, schemas=None, **kwargs):
        requests.append(json.dumps(messages))
        if len(requests) == 1:
            return {"tool_calls": [{"id": "card-call", "name": "card.emit",
                                    "arguments": json.dumps({"spec": VALID})}]}
        return {"content": "I showed the measurements."}

    from agentcore.loop import run_turn
    with patch.object(client, "chat", side_effect=scripted):
        for text in ("Show measurements.", "What did you show?"):
            engine.emit(chat, "user_message", {"text": text})
            run_turn(uid, chat, text, store=store, sandbox=Fixture(),
                     cfg=engine._cfg(uid), emit=lambda t, p: engine.emit(chat, t, p),
                     gate=lambda *args: "allow_once")
    events = store.events_after(chat, 0)
    event = next(e for e in events if e["type"] == "card")
    chart = event["payload"]["spec"]["components"][0]
    assert chart["sampled_from"] == 200 and len(chart["values"]) == 120
    assert chart["values"][0] == VALUES[0] and chart["values"][-1] == VALUES[-1]
    assert all(str(VALUES[-1]) not in req for req in requests[1:])
    assert len(requests) == 3
    assert not engine.is_busy(chat)
    print("PASS one stored, downsampled card and compact tool replay in both turns")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tb-card-test-") as root:
        check(Path(root))
