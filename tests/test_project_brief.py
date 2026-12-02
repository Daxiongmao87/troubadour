"""GitHub #13: a project carries its own briefing across worker turns."""

import json
import sys
import tempfile
import time
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentcore import client
from server import config, deps, project_brief
from server.db import Store
from server.engine import Engine


def check(root):
    """Check the first-run, read, refresh and failure contracts."""
    config.SANDBOX_ROOT = root / "sand"
    db = Store(root / "db")
    uid = db.create_user("project@example.test", "test-password")
    other = db.create_user("else@example.test", "test-password")
    project = db.project_add(uid, "Build tools", "Check the build", 10, 4, 1000)
    peer = db.project_add(uid, "Review", "Review changes", 10, 2, 1000)
    sandbox_dir = config.SANDBOX_ROOT / str(uid) / "config"
    workspace = sandbox_dir / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "runner.txt").write_text("python3 -m unittest")
    (workspace / "tests").mkdir()
    (workspace / "tests" / "test_main.py").write_text("# sample suite")

    class Fixtures:
        def ensure(self, user_id):
            return {}

        def get_takeover(self, user_id):
            return False

        def publish(self, chat_id, event):
            pass

        def count(self, chat_id):
            return 1

    deps.store = db
    db.settings_put(uid, {"base_url": "https://fake.example.test", "model": "test",
                          "context_window": 65536, "policy": "cautious"})
    eng = Engine(db, Fixtures(), Fixtures())
    first = eng._project_prompt(project)
    assert "inspect" in first and "project.brief.write" in first
    assert str(project["id"]) in project_brief.sandbox_path(project["id"])
    text = "# Project brief\nRun `python3 -m unittest` with tests/test_main.py.\n"
    requests = []

    def scripted(cfg, messages, schemas=None, **kwargs):
        requests.append(messages)
        assert any(tool["function"]["name"] == "project.brief.write" for tool in schemas)
        if len(requests) == 1:
            assert "Create the project briefing first" in messages[-1]["content"]
            # Cite the actual runner and verification path in the workspace.
            assert (workspace / "runner.txt").read_text() in text
            assert (workspace / "tests" / "test_main.py").is_file()
            return {"tool_calls": [{
                "id": "brief", "name": "project.brief.write",
                "arguments": json.dumps({"text": text}),
            }]}
        if len(requests) == 3:
            assert "Updated checklist" in messages[0]["content"]
        return {"content": "Next check. [project: continue]"}

    def tick():
        eng._project_tick(db.project_get(project["id"]))
        deadline = time.monotonic() + 5
        while eng.is_busy(project["chat_id"]) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not eng.is_busy(project["chat_id"])

    with patch.object(client, "chat", side_effect=scripted):
        tick()
    path = config.SANDBOX_ROOT / str(uid) / "config" / "projects" / str(project["id"]) / "AGENTS.md"
    assert path.read_text() == text
    assert "Create the project briefing first" not in eng._project_prompt(project)
    assert "python3 -m unittest" in project_brief.context(project_brief.read(uid, project["id"]))
    print("PASS subsequent project prompts read their persisted briefing")
    assert "python3 -m unittest" not in eng._project_prompt(peer)
    assert project_brief.read(other, project["id"])["text"] == ""
    print("PASS briefing stays within its project and account")
    path.write_text(text + "Updated checklist.\n")
    with patch.object(client, "chat", side_effect=scripted):
        tick()
    assert len(requests) == 3
    turns = db.events_after(project["chat_id"], 0)
    assert all("Updated checklist" not in e["payload"].get("text", "")
               for e in turns if e["type"] == "user_message")
    project_brief.create(uid, project["id"], "Proposed new test runner.", proposal=True)
    assert "Updated checklist" in path.read_text()
    assert project_brief.read(uid, project["id"], proposal=True)["text"].strip() == (
        "Proposed new test runner.")
    print("PASS explicit refresh proposal preserves existing edits")
    path.write_bytes(b"a" * (config.PROJECT_BRIEF_MAX_BYTES + 10))
    assert project_brief.read(uid, project["id"])["truncated"]
    assert "briefing truncated" in project_brief.context(project_brief.read(uid, project["id"]))
    path.unlink()
    path.symlink_to(root / "db")
    assert not project_brief.read(uid, project["id"])["text"]
    print("PASS oversized brief announces truncation and symlink is not read")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tb-brief-") as root:
        check(Path(root))
