"""GitHub #15: heartbeat notifications follow changes in owner-relevant state."""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentcore import client
from server import config, heartbeat
from server.db import Store


class Notices:
    """Record deliveries, including their quiet-hours release time."""

    def __init__(self):
        self.rows = []

    def notify_human(self, user_id, title, body, **kwargs):
        row = (user_id, title, body, kwargs)
        self.rows.append(row)
        return row


def main(root):
    """Drive consecutive ticks and reopen the database between observations."""
    config.SANDBOX_ROOT = Path(root) / "sand"
    path = Path(root) / "db"
    store = Store(path)
    original = store.create_user("heartbeat@example.test", "test-password")
    other = store.create_user("other@example.test", "test-password")
    settings = store.settings_get(original)
    engine = Notices()
    for user_id in (original, other):
        store.memory_write(user_id, "HEARTBEAT",
                           "## Checks\nDid anything begin waiting on me?\n")
    first = store.project_add(original, "Alpha", "scope", 60, 4, 500)
    second = store.project_add(original, "Beta", "scope", 60, 4, 500)
    for project in (first, second):
        store.project_set(project["id"], {"status": "review", "review_reason": "cap"})

    def tick(db, user_id, *notes):
        response = {"content": json.dumps({"notes": list(notes)})}
        with patch.object(client, "chat", return_value=response):
            return heartbeat.tick(db, engine, user_id, settings, now=100)

    def note(project, text):
        return {"i": 1, "text": text, "subjects": [f"project:{project['id']}"]}

    outcomes = {}
    outcomes["manager-only cap"] = tick(store, original, note(first, "Alpha is capped"))
    for project in (first, second):
        store.project_set(project["id"], {"status": "stakeholder_review"})
    outcomes["two owner requests in one tick"] = tick(
        store, original, note(first, "Alpha awaits a decision"),
        note(second, "Beta also awaits a decision"))
    outcomes["repeat with new wording after DB reopen"] = tick(
        Store(path), original, note(first, "Please review Alpha"),
        note(second, "Please review Beta"))
    outcomes["foreign subject"] = tick(store, other, note(first, "Please review Alpha"))
    store.project_set(first["id"], {"status": "waiting", "review_reason": "needs-input"})
    outcomes["changed cause"] = tick(store, original, note(first, "Alpha needs an answer"))
    store.project_set(first["id"], {"status": "running"})
    outcomes["resolved"] = tick(store, original)
    store.project_set(first["id"], {"status": "stakeholder_review"})
    outcomes["later incident"] = tick(store, original, note(first, "Alpha awaits review again"))
    expected = {
        "manager-only cap": 0,
        "two owner requests in one tick": 1,
        "repeat with new wording after DB reopen": 0,
        "foreign subject": 0,
        "changed cause": 1,
        "resolved": 0,
        "later incident": 1,
    }
    for name, count in outcomes.items():
        print(f"{'PASS' if expected[name] == count else 'FAIL'} {name}: {count}")
    assert outcomes == expected, outcomes
    assert "Alpha awaits" in engine.rows[0][2] and "Beta also" in engine.rows[0][2]
    print("PASS the one notice contains both new findings")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tb-heartbeat-") as root:
        main(root)
