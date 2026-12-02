"""GitHub #9: owner-scoped settings and host-only credential capture."""

import json
import sys
import tempfile
import time
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentcore import client, tools
from server import config, deps
from server.db import Store, StoreError
from server.engine import Engine


def main(path):
    """Pin allow-listing, destination safety and returned settings."""
    config.SANDBOX_ROOT = path.parent / "sand"
    store = Store(path)
    uid = store.create_user("owner@example.test", "test-password")
    other = store.create_user("other@example.test", "test-password")
    store.settings_put(uid, {"base_url": "https://main.example.test/v1",
                             "model": "main", "api_key": "opaque-fixture-value"})

    def run(name, args=None):
        return tools.execute(uid, name, args or {}, store, None, {}, None)

    ok, view = run("settings.get")
    assert ok, view
    public = json.loads(view)
    assert public["api_key_set"] and "opaque" not in view and "value" not in view
    print("PASS agent reads settings without credential values")
    ok, _ = run("settings.set", {"fields": {"show_reasoning": "off"}})
    assert ok and store.settings_get(uid)["show_reasoning"] == "off"
    assert store.settings_get(other)["show_reasoning"] == "collapsed"
    print("PASS routine update is owner scoped")
    for bad in ("api_key", "token_ratio", "paused"):
        ok, _ = run("settings.set", {"fields": {bad: "fixture"}})
        assert not ok
    assert store.settings_get(uid)["api_key"] == "opaque-fixture-value"
    print("PASS protected fields cannot be set by the tool")
    redirected = {"fields": {"subagent_base_url": "https://worker.example.test/v1"}}
    assert tools.tool_class("settings.set", redirected) == "sensitive-write"
    ok, _ = run("settings.set", redirected)
    assert not ok and not store.settings_get(uid)["subagent_base_url"]
    print("PASS endpoint changes do not inherit the main credential")
    ok, _ = run("settings.set", {"fields": {"vision": "invalid"}})
    assert not ok and store.settings_get(uid)["vision"] == "auto"
    print("PASS the normal settings validation still applies")

    class Manager:
        def ensure(self, uid):
            return {}

        def get_takeover(self, uid):
            return False

    class Hub:
        def publish(self, chat, event):
            pass

        def count(self, chat):
            return 1

    deps.store = store
    engine = Engine(store, Manager(), Hub())
    chat_id = store.assistant_chat(uid)
    args = dict(redirected, capture_key="subagent")
    requests = []

    def scripted(cfg, messages, schemas=None, **kwargs):
        if not schemas:
            return {"content": "Summary"}
        requests.append(json.dumps(messages))
        if len(requests) == 1:
            return {"tool_calls": [{"id": "capture", "name": "settings.set",
                                    "arguments": json.dumps(args)}]}
        return {"content": "Updated the subagent settings."}

    with patch.object(client, "chat", side_effect=scripted):
        store.grant_add(uid, "settings.set")
        engine.submit_user_message(uid, chat_id, "Set the subagent endpoint.")
        deadline = time.monotonic() + 5
        while not (approvals := store.approvals_list(uid)) and time.monotonic() < deadline:
            time.sleep(0.02)
        row = approvals[0]
        assert row["class"] == "sensitive-write"
        try:
            engine.resolve_approval(other, row["id"], "allow_once", secret="foreign")
        except LookupError:
            pass
        else:
            raise AssertionError("another account resolved the credential request")
        for action in ("always", "allow_once"):
            try:
                engine.resolve_approval(uid, row["id"], action)
            except StoreError:
                pass
            else:
                raise AssertionError("the one-time credential gate was bypassed")
        key = "synthetic-integration-fixture"
        engine.resolve_approval(uid, row["id"], "allow_once", secret=key)
        deadline = time.monotonic() + 5
        while engine.is_busy(chat_id) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not engine.is_busy(chat_id)
    settings = store.settings_get(uid)
    assert settings["subagent_base_url"] == "https://worker.example.test/v1"
    assert settings["subagent_api_key"] == key
    assert settings["api_key"] == "opaque-fixture-value"
    assert key not in json.dumps(store.events_after(chat_id, 0))
    assert key not in json.dumps(store.approvals_list(uid))
    assert key not in "".join(requests)
    print("PASS one-time approval writes the key without exposing it to events or the model")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tb-agent-settings-") as root:
        main(Path(root) / "db")
