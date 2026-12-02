"""GitHub #16: discoveries are batched while operational notices remain immediate."""

import json
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentcore import client
from server import config, feed_notifications
from server.db import Store


def check():
    """Drive the actual store, queue and composer with a scripted endpoint."""
    with tempfile.TemporaryDirectory(prefix="tb-feed-batch-") as root:
        config.SANDBOX_ROOT = Path(root) / "sand"
        store = Store(Path(root) / "db")
        uid = store.create_user("batch@example.test", "test-password")
        store.settings_put(uid, {"base_url": "https://model.example.test/v1",
                                 "model": "test", "proactive": "all"})
        now = time.time()
        for title, seconds in [("First", 0), ("Second", 3), ("Third", 4)]:
            with patch("server.storage.feed.time.time", return_value=now + seconds):
                store.feed_add(uid, "post", title, f"Verified detail for {title}.",
                               sources=[{"url": f"https://news.example.test/{title}"}],
                               batch_notice=True)
        with patch("server.storage.feed.time.time", return_value=now + 5):
            store.feed_add(uid, "needs_you", "Approval", "Needs a decision.", important=True)
        with patch.object(config, "FEED_NOTIFY_BATCH_S", 10):
            rows = store.feed_since(uid, now - 1, now=now + 8)
            assert [row["title"] for row in rows] == ["Approval"]
            print("PASS urgent notice is immediate and posts do not ping")
            with patch.object(client, "chat", return_value={
                "content": json.dumps({"sentences": [
                    {"text": "The three releases are worth comparing before upgrading.",
                     "items": [1, 2, 3]}
                ]})
            }) as model:
                assert not feed_notifications.flush(store, uid, now=now + 8)
                assert model.call_count == 0
                assert feed_notifications.flush(store, uid, now=now + 11)
                assert model.call_count == 1
                payload = json.loads(model.call_args.args[1][1]["content"])
                assert len(payload) == 3
                assert not feed_notifications.flush(store, uid, now=now + 20)
            rows = store.feed_since(uid, now - 1, now=now + 20)
            assert len(rows) == 2 and rows[1]["feed_summary"]
            assert "worth comparing" in rows[1]["body"]
            for title in ("First", "Second", "Third"):
                assert f"https://news.example.test/{title}" in rows[1]["body"]
            print("PASS one model-written digest preserves all source URLs")
            with patch("server.storage.feed.time.time", return_value=now + 21):
                store.feed_add(uid, "post", "Lone", "One more item.",
                               sources=[{"url": "https://news.example.test/lone"}],
                               batch_notice=True)
            with patch.object(client, "chat", side_effect=client.LLMError("fixture failure")):
                assert not feed_notifications.flush(store, uid, now=now + 29)
                assert feed_notifications.flush(store, uid, now=now + 32)
            latest = store.feed_since(uid, now + 20, now=now + 35)
            assert len(latest) == 1 and "https://news.example.test/lone" in latest[0]["body"]
            print("PASS a single item waits and model failure produces a sourced fallback")
            with patch("server.storage.feed.time.time", return_value=now + 40):
                store.feed_add(uid, "post", "Quiet finding", "One more source.",
                               sources=[{"url": "https://news.example.test/quiet"}],
                               deliver_at=now + 70, batch_notice=True)
            with patch.object(client, "chat", side_effect=client.LLMError("fixture failure")):
                assert feed_notifications.flush(store, uid, now=now + 52)
            assert not store.feed_since(uid, now + 35, now=now + 69)
            after_quiet = store.feed_since(uid, now + 69, now=now + 70)
            assert len(after_quiet) == 1 and "https://news.example.test/quiet" in after_quiet[0]["body"]
            print("PASS the batch composes during quiet hours and delivers when they end")


if __name__ == "__main__":
    check()
