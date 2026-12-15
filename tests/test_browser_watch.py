"""Browser watch evidence, state transitions and chat delivery."""
import json
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import browser_watch, interests
from server.bus import Hub
from server.db import Store
from server.engine import Engine

URL = "https://example.com/releases"
OLD = "Version 2.0 is still under development."
NEW = "Version 2.0 is now available to download."


def test_browser_watch_uses_temporary_chromium_profile():
    manager = Mock()
    manager.get_takeover.return_value = False
    manager.run.return_value = {
        "rc": 0,
        "out": f"<head><title>Hidden</title></head><main>{NEW}</main><script>noise</script>",
    }
    assert browser_watch.snapshot(manager, 19, URL) == NEW
    manager.ensure.assert_called_once_with(19)
    user, command = manager.run.call_args.args
    assert user == 19
    assert "chromium --headless" in command
    assert '--user-data-dir="$profile"' in command
    assert command.endswith(URL)

    manager.get_takeover.return_value = True
    assert browser_watch.snapshot(manager, 19, URL) == ""
    assert manager.run.call_count == 1


def test_nightly_browser_watch_only_delivers_grounded_changes(tmp_path):
    path = tmp_path / "browser-watch.db"
    store = Store(path)
    user = store.create_user("browser-watch@example.test", "test-password")
    other = store.create_user("other@example.test", "test-password")
    store.settings_put(user, {"proactive": "all"})
    settings = store.settings_get(user)
    now = int(time.time())
    chat = store.assistant_chat(user)
    store.events_append(chat, "user_message", {"text": f"Watch the release at {URL}."})
    candidates = [
        {"topic": "Version 2.0", "kind": "watch", "strength": "strong",
         "source": URL, "evidence": [0]},
        {"topic": "Uncited", "kind": "watch", "strength": "strong",
         "source": "https://example.net/another", "evidence": [0]},
    ]
    with patch.object(interests.client, "chat", return_value={
        "content": json.dumps(candidates),
    }):
        interests.distill(store, user, settings, now)
    rows = {row["topic"]: row for row in store.interest_list(user, now)}
    active = rows["Version 2.0"]
    assert active["source"] == URL
    assert rows["Uncited"]["state"] == "dormant"

    engine = Engine(store, manager=Mock(), hub=Hub())
    with (
        patch.object(browser_watch, "snapshot", side_effect=[OLD, OLD, NEW, NEW, NEW]) as render,
        patch.object(interests.client, "chat", side_effect=[
            {"content": '{"quote":"This quote is invented."}'},
            {"content": json.dumps({"quote": NEW})},
        ]) as judge,
    ):
        interests.check_browser(store, engine, user, dict(settings, proactive="off"), now)
        render.assert_not_called()
        interests.check_browser(store, engine, user, settings, now)
        assert Store(path).interest_page(user, active["id"], URL) == OLD
        assert store.interest_page(other, active["id"], URL) == ""
        interests.check_browser(store, engine, user, settings, now)
        judge.assert_not_called()
        interests.check_browser(store, engine, user, settings, now)
        assert store.interest_page(user, active["id"], URL) == OLD
        interests.check_browser(store, engine, user, settings, now)
        interests.check_browser(store, engine, user, settings, now)

    updates = [event for event in store.events_after(chat)
               if event["type"] == "assistant_message"]
    assert len(updates) == 1
    assert NEW in updates[0]["payload"]["text"]
    assert URL in updates[0]["payload"]["text"]
    assert store.feed_list(user) == []
    assert store.interest_retire(user, active["id"])
    assert store.interest_page(user, active["id"], URL) == ""


if __name__ == "__main__":
    test_browser_watch_uses_temporary_chromium_profile()
    print("PASS browser watch uses a temporary Chromium profile")
    with TemporaryDirectory() as directory:
        test_nightly_browser_watch_only_delivers_grounded_changes(Path(directory))
    print("PASS nightly browser watch delivers only grounded changes")
