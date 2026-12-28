"""Durable fixed worker run selection and atomic promotion policy checks."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore.project_model import worker_route
from server.db import Store, StoreError


def check(label, cond):
    assert cond, label
    print("PASS", label)


with tempfile.TemporaryDirectory() as tmp:
    path = str(Path(tmp) / "db")
    store = Store(path)
    uid = store.create_user("worker@example.test", "fixture")
    other = store.create_user("other@example.test", "fixture")
    check("legacy opt-out default", store.project_model_policy(uid) == {
        "project_worker_default": "", "project_promotion": False})
    for bad in ({"project_promotion": 1}, {"project_promotion": True},
                {"project_worker_default": "bogus"}):
        try:
            store.settings_put(uid, bad)
        except StoreError:
            check("reject invalid policy " + str(bad), True)
        else:
            raise AssertionError("accepted " + str(bad))
    store.settings_put(uid, {"base_url": "http://main.test", "model": "primary",
                             "subagent_base_url": "http://sub.test", "subagent_model": "secondary",
                             "project_worker_default": "subagent", "project_promotion": True})
    cfg = store.settings_get(uid)
    p = store.project_add(uid, "managed", "goal", 1)
    pid, chat, stint = p["id"], p["chat_id"], p["stint"]
    a = worker_route(cfg, p, store)
    check("subagent start without overflow or fallback", a["model"] == "secondary"
          and "_fallback" not in a and "_overflow" not in a)
    check("other account cannot inspect run", store.project_model_run(other, pid, stint) is None)
    check("other account cannot start run", store.project_model_begin(other, pid, chat, stint, "main", "fake") is None)
    store.project_begin_turn(pid, 1, 1)
    store.events_append(chat, "assistant_message", {"text": "I keep failing this check."})
    for _ in range(5):
        store.project_supervision_finish_round(uid, pid, chat)
    entry = store.project_supervision_due(100)[0]
    manager = store.internal_channel(uid, "test review")
    seq = store.events_last_seq(chat)
    check("review settles and records promotion", store.project_supervision_settle(
        entry, manager, "worker struggled", "repair", None,
        promotion=(stint, "primary", "Repeated failed checks", seq)))
    run = store.project_model_run(uid, pid, stint)
    check("record exact worker, project, source, target and reason",
          (run["worker_chat"], run["project_id"], run["initial_model"], run["promoted_model"],
           run["promotion_reason"], run["worker_seq"]) ==
          (chat, pid, "secondary", "primary", "Repeated failed checks", seq))
    check("next worker route main", worker_route(cfg, p, store)["model"] == "primary")
    check("duplicate review cannot demote or record again", not store.project_supervision_settle(
        entry, manager, "again", "", None,
        promotion=(stint, "not-primary", "again", seq)))
    store = Store(path)
    check("one-way selection persists after restart", worker_route(store.settings_get(uid), p, store)["model"] == "primary")
    store.settings_put(uid, {"project_promotion": False, "project_worker_default": "subagent"})
    check("disable does not demote existing run", worker_route(store.settings_get(uid), p, store)["model"] == "primary")
    store.project_set(pid, {"status": "review"})
    store.project_new_stint(pid, 2)
    p = store.project_get(pid)
    check("new stint starts at saved default", worker_route(store.settings_get(uid), p, store)["model"] == "secondary")
    check("new run promotion disabled", not store.project_model_run(uid, pid, p["stint"])["promotion_enabled"])
    store.settings_put(uid, {"project_worker_default": "main", "project_promotion": True})
    p2 = store.project_add(uid, "main default", "goal", 1)
    check("main default begins on main", worker_route(store.settings_get(uid), p2, store)["model"] == "primary")
    store.settings_put(uid, {"project_worker_default": "subagent", "subagent_model": "", "subagent_base_url": ""})
    p3 = store.project_add(uid, "no subagent", "goal", 1)
    check("no configured subagent default resolves to main", worker_route(store.settings_get(uid), p3, store)["model"] == "primary")
    store.project_set(p3["id"], {"status": "review"})
    store.project_new_stint(p3["id"], 3)
    store.project_set(p3["id"], {"model_routing": "subagent"})
    try:
        worker_route(store.settings_get(uid), store.project_get(p3["id"]), store)
    except ValueError:
        check("explicit legacy subagent-only still fails visibly", True)
    else:
        raise AssertionError("legacy route silently fell back")

    # A late review from an old stint must not promote its replacement, nor
    # may a newer review cite only evidence from before the replacement ran.
    store.settings_put(uid, {"project_worker_default": "subagent", "project_promotion": True,
                             "subagent_model": "secondary", "subagent_base_url": "http://sub.test"})
    p4 = store.project_add(uid, "stale review", "goal", 1)
    pid4, chat4, stint4 = p4["id"], p4["chat_id"], p4["stint"]
    worker_route(store.settings_get(uid), p4, store)
    store.project_begin_turn(pid4, 1, 1)
    store.events_append(chat4, "assistant_message", {"text": "old stint evidence"})
    old_seq = store.events_last_seq(chat4)
    for _ in range(3):
        store.project_supervision_finish_round(uid, pid4, chat4)
    old = next(x for x in store.project_supervision_due(100) if x["project_id"] == pid4)
    store.project_set(pid4, {"status": "review"})
    store.project_new_stint(pid4, 2)
    p4 = store.project_get(pid4)
    worker_route(store.settings_get(uid), p4, store)
    check("late review cannot promote a replacement stint",
          store.project_supervision_settle(old, manager, "old", "", None,
              promotion=(stint4, "primary", "old evidence", old_seq))
          and store.project_model_run(uid, pid4, p4["stint"])["promoted_model"] is None)
    store.project_begin_turn(pid4, 2, 2)
    store.events_append(chat4, "assistant_message", {"text": "new stint evidence"})
    for _ in range(3):
        store.project_supervision_finish_round(uid, pid4, chat4)
    new = next(x for x in store.project_supervision_due(100) if x["project_id"] == pid4)
    check("old transcript evidence cannot promote a new stint",
          store.project_supervision_settle(new, manager, "new", "", None,
              promotion=(p4["stint"], "primary", "old evidence", old_seq))
          and store.project_model_run(uid, pid4, p4["stint"])["promoted_model"] is None)

    # Review cursor, review record, manager transcript and promotion must
    # commit together. A failure after the promotion write must roll all
    # of them back and release the SQLite writer, not leak a half-decision.
    from unittest.mock import patch
    p5 = store.project_add(uid, "atomic promotion", "goal", 1)
    pid5, chat5, stint5 = p5["id"], p5["chat_id"], p5["stint"]
    worker_route(store.settings_get(uid), p5, store)
    store.project_begin_turn(pid5, 1, 1)
    store.events_append(chat5, "assistant_message", {"text": "scoped struggle"})
    seq5 = store.events_last_seq(chat5)
    for _ in range(3):
        store.project_supervision_finish_round(uid, pid5, chat5)
    pending5 = next(x for x in store.project_supervision_due(100) if x["project_id"] == pid5)
    manager5 = store.internal_channel(uid, "Atomic review fixture")
    promotion5 = (stint5, "primary", "Observed struggle", seq5)

    def fail_after_promotion(*args, **kwargs):
        assert store._conn.in_transaction
        assert store.project_model_run(uid, pid5, stint5)["promoted_model"] == "primary"
        assert store.project_supervision_state(uid, pid5)["reviewed_round"] == 3
        assert len(store.project_review_history(uid, pid5)) == 1
        raise RuntimeError("injected failure after promotion")

    with patch.object(store, "events_append", side_effect=fail_after_promotion):
        try:
            store.project_supervision_settle(pending5, manager5, "review", "", None, promotion=promotion5)
        except RuntimeError as exc:
            check("post-promotion write failure propagates", str(exc) == "injected failure after promotion")
        else:
            raise AssertionError("settlement falsely succeeded")
    check("failed settlement released its transaction", not store._conn.in_transaction)
    reopened = Store(path)
    check("failed promotion not visible on another connection",
          reopened.project_model_run(uid, pid5, stint5)["promoted_model"] is None
          and reopened.project_supervision_state(uid, pid5)["reviewed_round"] == 0
          and reopened.project_supervision_state(uid, pid5)["pending_round"] == 3
          and not reopened.project_review_history(uid, pid5)
          and not reopened.events_after(manager5, 0))
    check("unrelated writer succeeds after failure",
          reopened.create_user("writer-after-failure@example.test", "fixture") > 0)
    check("same pending review can retry and commit everything",
          reopened.project_supervision_settle(pending5, manager5, "review", "", None, promotion=promotion5)
          and reopened.project_model_run(uid, pid5, stint5)["promoted_model"] == "primary"
          and reopened.project_supervision_state(uid, pid5)["reviewed_round"] == 3
          and len(reopened.project_review_history(uid, pid5)) == 1
          and len(reopened.events_after(manager5, 0)) == 1)
