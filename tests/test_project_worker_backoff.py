"""#627: terminal worker failures defer the scheduler, persist their cause, and recover."""
from pathlib import Path
import sys
import sqlite3
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client, llm_gate  # noqa: E402
from server import config  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402


class Manager:
    def ensure(self, uid):
        return {"mode": "stub"}

    def get_takeover(self, uid):
        return False


class Hub:
    def publish(self, chat_id, event):
        pass

    def count(self, chat_id):
        return 0


def main():
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "store.db"))
        uid = store.create_user("backoff@example.test", "test passphrase")
        store.settings_put(uid, {"base_url": "http://model.test/v1",
                                 "model": "stub", "api_key": "test-secret-key",
                                 "context_window": 24000})
        p = store.project_add(uid, "retry me", "make progress", 1)
        pid, cid = p["id"], p["chat_id"]
        eng = Engine(store, Manager(), Hub())
        failures = []
        count = 0

        def check(name, condition):
            nonlocal count
            count += 1
            print(f"{'PASS' if condition else 'FAIL'} {name}")
            if not condition:
                failures.append(name)

        def run(result):
            # Move the clock past the recorded deadline without sleeping a
            # real backoff interval; actual due filtering is tested below.
            store.project_set(pid, {"next_check_at": 0})
            with patch.object(client, "chat", side_effect=result):
                eng._project_tick(store.project_get(pid))
                until = time.monotonic() + 20
                while eng.is_busy(cid) or pid in eng._project_live:
                    if time.monotonic() >= until:
                        raise RuntimeError("worker did not settle")
                    time.sleep(0.01)
            return store.project_get(pid)

        def overflow(*args, **kwargs):
            raise client.LLMError("LLM HTTP 400: request (30000 tokens) "
                                  "exceeds the available context size (14000 tokens); test-secret-key")

        def reply(*args, **kwargs):
            return {"content": "progress [project: continue]",
                    "tool_calls": [], "usage": {}}

        with patch.object(config, "PROJECT_TICK_S", 15), \
                patch.object(config, "BACKGROUND_BACKOFF_S", 15), \
                patch.object(config, "BACKGROUND_BACKOFF_MAX_S", 120):
            row = run(overflow)
            check("first refusal is deferred, visible cause persisted",
                  row.get("failure_streak") == 1 and
                  row["next_check_at"] > time.time() + 13 and
                  "exceeds the available context size" in (row["error"] or "") and
                  "test-secret-key" not in (row["error"] or ""))
            check("scheduler cannot pick the failed worker immediately",
                  pid not in {r["id"] for r in store.project_due(time.time())})
            row = run(overflow)
            check("second consecutive failure increases delay",
                  row.get("failure_streak") == 2 and
                  row["next_check_at"] > time.time() + 28 and row["status"] == "running")
            row = run(lambda *args, **kwargs: (_ for _ in ()).throw(llm_gate.Preempted()))
            check("preemption is not a failure or a success",
                  row.get("failure_streak") == 2 and row["next_check_at"] == 0)
            row = run(reply)
            check("successful worker restores normal cadence and clears cause",
                  row.get("failure_streak") == 0 and not row["error"] and
                  row["next_check_at"] <= time.time() and row["status"] == "running")
            row = run(overflow)
            check("a new failure streak starts at the first delay",
                  row.get("failure_streak") == 1 and
                  time.time() + 13 < row["next_check_at"] < time.time() + 17)
            def blank(*args, **kwargs):
                return {"content": None, "tool_calls": [], "usage": {}}

            row = run(blank)
            check("terminal error event without exception also backs off",
                  row.get("failure_streak") == 2 and
                  "model returned no content" in (row["error"] or "") and
                  row["next_check_at"] > time.time() + 28)
            for _ in range(4):
                row = run(overflow)
            check("persistent failures keep retrying at existing pacing ceiling",
                  row.get("failure_streak") == 6 and row["status"] == "running"
                  and time.time() + 118 < row["next_check_at"] < time.time() + 122)
            row = run(reply)
            row = run(overflow)
            # Reopening the database models a restarted server.
            reopened = Store(str(Path(tmp) / "store.db"))
            check("failure streak and retry survive store reopen",
                  reopened.project_get(pid).get("failure_streak") == 1 and
                  reopened.project_get(pid)["next_check_at"] == row["next_check_at"])
            store.project_set(pid, {"model_routing": "subagent"})
            row = run(reply)
            check("unavailable routing keeps failure deferred through finalization",
                  row.get("failure_streak") == 2 and
                  "subagent endpoint" in (row["error"] or "") and
                  row["next_check_at"] > time.time() + 28)
            store.project_set(pid, {"model_routing": "main"})
            row = run(reply)
            check("routing repair clears failure state after successful turn",
                  row.get("failure_streak") == 0 and not row["error"])
        # Reproduce an older project database without the new column.
        # SQLite's ALTER TABLE path must preserve the prior project record.
        with sqlite3.connect(str(Path(tmp) / "store.db")) as con:
            columns = [r[1] for r in con.execute("PRAGMA table_info(projects)")]
            if "failure_streak" in columns:
                con.execute("ALTER TABLE projects DROP COLUMN failure_streak")
        migrated = Store(str(Path(tmp) / "store.db")).project_get(pid)
        check("legacy project migration adds a zero streak without losing the project",
              migrated.get("failure_streak") == 0 and migrated["title"] == "retry me")
        print(f"TOTAL {count} FAIL {len(failures)}")
        return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
