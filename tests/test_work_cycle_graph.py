"""Exercise graph edits through the manager tool and a reopened SQLite store."""
import json
from pathlib import Path
import tempfile
import time

from test_work_cycles import _FakeEngine, _software_validation_plan, _passing_vals
from agentcore import work_cycle_tools
from server import work_cycle_engine as wce
from server.db import Store


def check(label, result):
    print("PASS" if result else "FAIL", label)
    assert result, label


def task(key, deps=None, origin="agent"):
    return {"key": key, "title": key, "assignment": "Implement " + key,
            "dependencies": deps or [], "validation_plan": _software_validation_plan(),
            "acceptance_criteria": [{"origin": origin, "text": "Keep " + key}]}


with tempfile.TemporaryDirectory() as tmp:
    db = str(Path(tmp) / "graph.db")
    store = Store(db)
    uid = store.create_user("reader@example.test", "fixture")
    manager = store.assistant_chat(uid)
    project = store.project_add(uid, "Graph", "Preserve work", time.time(), manager_chat_id=manager)
    pid = project["id"]
    eng = _FakeEngine(store)

    def call(action, chat=manager, **changes):
        return work_cycle_tools.execute(
            "project.cycle", uid, dict(action=action, project_id=pid, **changes),
            store, {"_engine": eng}, chat)

    def status():
        return json.loads(call("status")[1])

    def by_key():
        return {t["key"]: t for t in status()["todos"]}

    ok, msg = call("plan", scope="release", todos=[task("saved"), task("draft", ["saved"]),
                   task("verify", ["draft"], origin="owner"), task("obsolete")])
    check("plan created", ok)
    ok, msg = wce.worker_report_todo(store, eng, project, "saved", deliverable_ref="rev",
                                      validations=_passing_vals(_software_validation_plan()))
    assert ok, msg
    ok, msg = wce.manager_review_todo(store, eng, project, manager, "saved", "accept")
    assert ok, msg
    prior = by_key()
    token = status().get("expected_revision")
    check("status gives a plan revision", bool(token))

    def edit(todos, drop=None, revision=token, **kw):
        return call("replan", todos=todos, drop=drop or [], expected_revision=revision,
                    rationale="Separate design from implementation", **kw)

    for label, todos, drop in (
        ("cycle", [{"key": "draft", "dependencies": ["verify"]}], []),
        ("unknown", [task("new", ["absent"])], []),
        ("dangling", [], ["draft"]),
        ("owner requirement", [], ["verify"]),
        ("duplicate", [task("extra"), task("extra")], []),
        ("rewrite accepted work", [{"key": "saved", "assignment": "New scope"}], []),
        ("empty edit", [], []),
        ("unsupported field", [{"key": "draft", "state": "accepted"}], []),
    ):
        before = status()
        ok, why = edit(todos, drop)
        check("atomic rejection of " + label, not ok and before == status())
    check("worker cannot replan", not edit([task("new")], chat=project["chat_id"])[0])
    ok, msg = edit([{"key": "draft", "assignment": "Implement approved design",
                     "dependencies": ["design"]}, task("design", ["saved"])], ["obsolete"])
    check("manager splits task and retires unused work", ok)
    revised = by_key()
    check("new work waits only for unmet inputs", revised["draft"]["state"] == "pending"
          and revised["design"]["state"] == "ready")
    check("accepted work untouched", revised["saved"] == prior["saved"])
    check("retired task retained outside progress", revised["obsolete"]["state"] == "cancelled"
          and status()["progress"]["total"] == 4)
    check("old plan cannot overwrite current graph", not edit([task("late")])[0])
    check("old worker report cannot replace revised assignment",
          not wce.worker_report_todo(store, eng, project, "draft",
                                     expected_revision=prior["draft"]["expected_revision"])[0])
    revision = status()["revisions"][-1]
    check("audited rationale, before and after", revision["revision"] == 2
          and "Separate design" in revision["rationale"]
          and revision["diff"]["changed"]["draft"]["before"]["dependencies"] == ["saved"]
          and revision["diff"]["changed"]["draft"]["after"]["dependencies"] == ["design"])
    old = status()
    store = Store(db)
    eng = _FakeEngine(store)
    check("reopening database keeps edits and evidence", old == status())
    store.todo_transition(revised["design"]["id"], "in_progress")
    check("active task cannot be silently reassigned", not edit(
        [{"key": "design", "assignment": "Replace"}], revision=status()["expected_revision"])[0])
    check("a stale snapshot cannot add a task after work starts",
          not edit([task("late")], revision=old["expected_revision"])[0])

    def specialist(role):
        return dict(role=role, brief="Check " + role, artifact="draft.md")

    def assign(role):
        return edit([{"key": "draft", "specialist": specialist(role) if role else None}],
                    revision=status()["expected_revision"])

    check("manager assigns pending task", assign("author")[0])
    before_transfer = by_key()["draft"]
    check("manager transfers pending ownership", assign("reviewer")[0])
    after_transfer = by_key()["draft"]
    change = status()["revisions"][-1]["diff"]["changed"]["draft"]
    check("transfer audited and old version invalidated",
          change["before"]["specialist"]["role"] == "author" and
          change["after"]["specialist"]["role"] == "reviewer" and
          before_transfer["expected_revision"] != after_transfer["expected_revision"])
    check("conflicting output rejected", not edit(
        [{"key": "verify", "specialist": specialist("another")}],
        revision=status()["expected_revision"])[0])
    check("cannot redirect active work", not edit(
        [{"key": "design", "specialist": dict(specialist("lead"), artifact="design.md")}],
        revision=status()["expected_revision"])[0])
    store = Store(db)
    eng = _FakeEngine(store)
    check("transfer survives restart", by_key()["draft"] == after_transfer)
    check("manager returns task to single worker", assign(None)[0] and
          "specialist" not in by_key()["draft"])

    # A draft can finish before its task is claimed by the integrating worker.
    ok, msg = edit([dict(task("index"), specialist=specialist("author"))],
                   revision=status()["expected_revision"])
    assert ok, msg
    ready = by_key()["index"]
    store.project_begin_turn(pid, 1, time.time())
    draft = {"version": ready["expected_revision"], "artifact": "draft.md", "text": "first draft"}
    store.save_specialist_draft(pid, ready["id"], ready["expected_revision"], draft)
    ok, msg = edit([{"key": "index", "assignment": "Implement index with review notes"}],
                   revision=status()["expected_revision"])
    check("assignment-only edit keeps the same role draft",
          ok and by_key()["index"].get("specialist_draft") == draft
          and by_key()["index"]["specialist"]["role"] == "author"
          and "previous_draft" not in status()["revisions"][-1]["diff"]["changed"]["index"])
    ok, msg = edit([{"key": "index", "specialist": specialist("editor")}],
                   revision=status()["expected_revision"])
    check("new role does not inherit draft", ok and "specialist_draft" not in by_key()["index"])
    check("previous output survives in manager history",
          status()["revisions"][-1]["diff"]["changed"]["index"]["previous_draft"] == draft)
    check("finished work unchanged after transfers", by_key()["saved"] == prior["saved"])
