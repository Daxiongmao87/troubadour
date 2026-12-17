"""Legacy cap reviews resume at normal startup without reopening real gates."""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.db import Store  # noqa: E402


def main():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "db.sqlite"
        seed = Store(path)
        uid = seed.create_user("old-project@example.test", "example passphrase")
        origin = seed.assistant_chat(uid)

        def create(title):
            row = seed.project_add(uid, title, "Keep working", 1, manager_chat_id=origin)
            return row["id"], row["chat_id"]

        pid, worker = create("Old automatic cap")
        seed.project_begin_turn(pid, 4, 1)
        seed.events_append(worker, "assistant_message", {"text": "Already completed work"})
        seed.project_supervision_finish_round(uid, pid, worker)
        seed.project_set(pid, {
            "status": "review", "review_reason": "cap", "next_check_at": 0,
            "checks": 4, "stint_checks": 4, "spent_chars": 320,
            "last_report": "Keep this report", "notified_at": 2,
        })
        preserved = []
        for status, reason, archived in (
            ("review", "done-claimed", 0), ("review", "needs-input", 0),
            ("waiting", None, 0), ("stakeholder_review", None, 0),
            ("review", "changes-requested", 0),
            ("cancelled", "cap", 0), ("review", "cap", 2),
        ):
            other, _ = create(status)
            seed.project_set(other, {"status": status, "review_reason": reason})
            seed._conn.execute("UPDATE projects SET archived=? WHERE id=?", (archived, other))
            seed._conn.commit()
            preserved.append(seed.project_get(other))
        old = seed.project_get(pid)
        events = seed.events_after(worker)
        supervision = seed.project_supervision_state(uid, pid)
        assert Store(path, migrate_only=True).project_get(pid) == old

        store = Store(path)
        resumed = store.project_get(pid)
        assert resumed == dict(old, status="queued", review_reason=None, notified_at=0), resumed
        assert [r["id"] for r in store.project_due(3)] == [pid]
        assert store.events_after(worker) == events
        assert store.project_supervision_state(uid, pid) == supervision
        assert [store.project_get(r["id"]) for r in preserved] == preserved
        assert Store(path).project_get(pid) == resumed
        print("PASS startup resumes only obsolete cap reviews and preserves worker history")
        print("TOTAL 1 FAIL 0")


if __name__ == "__main__":
    main()
