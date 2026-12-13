"""Milestone 1 & 2 tests: managed project work cycles, dynamic validation,
per-TODO manager review/remediation, and separate integrated final review (#79).
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentcore import project_tools, tools, work_cycle_tools  # noqa: E402
from server import work_cycle_engine as wce  # noqa: E402
from server.db import Store  # noqa: E402
from server.storage.base import StoreError  # noqa: E402

fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"PASS {name}")
    else:
        print(f"FAIL {name}: {detail}")
        fails.append(f"{name}: {detail}")


class _FakeEngine:
    def __init__(self, store):
        self.store = store
        self.messages = []
        self.notes = []

    def _manager_chat(self, row):
        return row.get("manager_chat_id") or self.store.assistant_chat(row["user_id"])

    def submit_user_message(self, uid, chat_id, text, source="engine", label=""):
        self.messages.append({"uid": uid, "chat_id": chat_id, "text": text, "label": label})
        self.store.events_append(chat_id, "user_message", {
            "text": text, "source": source, "label": label,
        })

    def project_note(self, row, text, **kw):
        self.notes.append({"pid": row["id"], "text": text})
        self.store.events_append(row["chat_id"], "user_message", {
            "text": text, "source": "engine", "label": "Project note", "keep": True,
        })
        return True, "note delivered"


def _v_item(category, label, cond, method, req_ev, thresh, **extra):
    return {
        "category": category, "label": label, "required": True,
        "condition": cond, "method": method,
        "required_evidence": req_ev, "threshold": thresh,
        **extra,
    }


def _software_validation_plan():
    return [
        _v_item("local", "Unit & integration checks",
                "All unit assertions pass", "Run pytest suite",
                "pytest stdout + exit 0", "0 failures"),
        _v_item("holistic", "Cross-shell layout & API coherence",
                "Zero layout or API regressions", "Inspect rendered view & response schema",
                "JSON payload + screenshot", "All fields intact, zero overflow"),
        _v_item("scope", "Original ask coverage",
                "All stakeholder ask items satisfied", "Compare output against ask",
                "Checklist mapping", "100% owner criteria met"),
        _v_item("security", "Owner scoping & no XSS/injection",
                "Cross-account isolation holds", "Call API as foreign account + grep innerHTML",
                "404 status + static scan", "0 leaks, 0 innerHTML"),
        _v_item("journey_map", "J07/J08 journey map updates",
                "Affected journey edges mapped & passing", "Run Playwright journey check",
                "Playwright log + journey JSON", "0 failing edges",
                journey_refs=["J07-E11"]),
    ]


def _research_validation_plan():
    return [
        _v_item("local", "Source verification",
                "All URLs resolve and quote accurately", "Fetch each cited source",
                "Source excerpts", "100% verified"),
        _v_item("holistic", "Executive summary consistency",
                "Summary aligns with data tables", "Cross-check totals",
                "Comparison notes", "0 contradictions"),
        _v_item("scope", "Brief questions answered",
                "Every prompt question addressed", "Checklist audit",
                "Question-to-section map", "All questions covered"),
        _v_item("security", "No sensitive data leaked",
                "No private credentials or PII", "Scan document",
                "Grep output", "0 hits"),
        {"category": "journey_map", "label": "UI journey map",
         "required": False, "na_reason": "Research memo with no user-facing UI flow"},
        _v_item("factual_accuracy", "Primary source citations",
                "Every pricing figure backed by primary source", "Verify against vendor pricing page",
                "Vendor pricing table snapshot", "100% primary citations"),
    ]


def _passing_vals(plan, state="git:abc123"):
    out = []
    for item in plan:
        if item.get("required", True):
            out.append({
                "category": item["category"],
                "status": "passed",
                "summary": f"Verified {item['category']}",
                "evidence_refs": [f"cmd:{item['category']}_check", "output:0_fail"],
                "deliverable_state": state,
            })
        else:
            out.append({
                "category": item["category"],
                "status": "not_applicable",
                "na_reason": item["na_reason"],
            })
    return out


def _record_manager_turn_check(store, chat_id, cmd="pytest tests/test_all.py", out="all passed"):
    store.events_append(chat_id, "user_message", {"text": "review cycle"})
    store.events_append(chat_id, "tool_call", {
        "call_id": "c1", "name": "shell", "args": {"cmd": cmd},
    })
    store.events_append(chat_id, "tool_result", {
        "call_id": "c1", "ok": True, "output": out,
    })


def main():
    tmp = tempfile.mkdtemp(prefix="tb-work-cycles-")
    store = Store(os.path.join(tmp, "test.db"))
    u1 = {"id": store.create_user("alice@example.com", "secret-pass-1")}
    u2 = {"id": store.create_user("bob@example.com", "secret-pass-2")}
    mgr_chat = store.assistant_chat(u1["id"])
    eng = _FakeEngine(store)

    # 1. Legacy project without a cycle remains submittable
    legacy = store.project_add(
        u1["id"], "Legacy task", "Simple spec", time.time(),
        manager_chat_id=mgr_chat,
    )
    ok_leg, why_leg = wce.verify_ready_for_submit(store, legacy)
    check("legacy project without cycle passes verify_ready_for_submit", ok_leg, why_leg)

    # 2. Schema / role scoping for new tools
    worker_schemas = project_tools.schemas({"_project": legacy["id"]}, True)
    mgr_schemas = project_tools.schemas({}, True)
    check("worker gets brief, TODO report and question tools",
          {s["function"]["name"] for s in worker_schemas} == {"project.brief.write", "project.todo_report", "project.ask_manager"},
          str([s["function"]["name"] for s in worker_schemas]))
    check("manager gets project.cycle only",
          {s["function"]["name"] for s in mgr_schemas} == {"project.init", "project.cycle"},
          str([s["function"]["name"] for s in mgr_schemas]))
    check("project.cycle status is read class",
          tools.tool_class("project.cycle", {"action": "status"}) == "read")
    check("project.cycle plan is write class",
          tools.tool_class("project.cycle", {"action": "plan"}) == "write")
    check("project.todo_report is read class",
          tools.tool_class("project.todo_report", {}) == "read")

    # 3. Validation-plan enforcement: missing baseline category & unjustified N/A rejected
    proj = store.project_add(
        u1["id"], "Work Cycle Project", "Build feature with validation", time.time(),
        manager_chat_id=mgr_chat, ask="Ship reliable work cycles",
    )
    ok, msg = wce.plan_cycle(
        store, proj, scope="v1", stakeholder_request="Ship it", plan_summary="Bad plan",
        todos=[{
            "key": "T1", "title": "Incomplete plan", "assignment": "Do thing",
            "acceptance_criteria": [{"origin": "owner", "text": "Must work"}],
            "validation_plan": [
                _v_item("local", "Local", "Works", "Run test", "Log", "0 fail"),
                # missing holistic, scope, security, journey_map!
            ],
        }],
    )
    check("missing baseline validation categories rejected", not ok and "missing required baseline" in msg.lower(), msg)

    bad_na_plan = _software_validation_plan()
    bad_na_plan[4] = {"category": "journey_map", "not_applicable": True, "na_reason": ""}
    ok, msg = wce.plan_cycle(
        store, proj, scope="v1", stakeholder_request="Ship it", plan_summary="Bad NA",
        todos=[{
            "key": "T1", "title": "Unjustified N/A", "assignment": "Do thing",
            "acceptance_criteria": [{"origin": "owner", "text": "Must work"}],
            "validation_plan": bad_na_plan,
        }],
    )
    check("unjustified N/A rejected (missing != N/A)", not ok and "na_reason" in msg.lower(), msg)

    incomplete_v_plan = _software_validation_plan()
    incomplete_v_plan[0] = {"category": "local", "required": True}
    ok, msg = wce.plan_cycle(
        store, proj, scope="v1", stakeholder_request="Ship it", plan_summary="Incomplete spec",
        todos=[{
            "key": "T1", "title": "Missing validation spec", "assignment": "Do thing",
            "acceptance_criteria": [{"origin": "owner", "text": "Must work"}],
            "validation_plan": incomplete_v_plan,
        }],
    )
    check("applicable validation missing condition/method/evidence/threshold rejected",
          not ok and "requires condition" in msg.lower(), msg)

    # 4. Cyclic DAG rejected
    ok, msg = wce.plan_cycle(
        store, proj, scope="v1", stakeholder_request="Ship it", plan_summary="Cyclic",
        todos=[
            {"key": "A", "title": "A", "assignment": "Work A", "depends_on": ["B"],
             "acceptance_criteria": [{"origin": "owner", "text": "A"}],
             "validation_plan": _software_validation_plan()},
            {"key": "B", "title": "B", "assignment": "Work B", "depends_on": ["A"],
             "acceptance_criteria": [{"origin": "owner", "text": "B"}],
             "validation_plan": _software_validation_plan()},
        ],
    )
    check("cyclic TODO dependency rejected", not ok and "cycle" in msg.lower(), msg)

    # 5. Valid software cycle with DAG dependencies (T1 -> T2)
    sw_plan = _software_validation_plan()
    ok, res_json = wce.plan_cycle(
        store, proj, scope="Software feature", stakeholder_request="Ship feature + UI",
        plan_summary="Two-step DAG",
        todos=[
            {
                "key": "T1", "title": "Backend API", "assignment": "Implement SQLite ledger",
                "acceptance_criteria": [
                    {"origin": "owner", "text": "Persist TODOs before dispatch"},
                    {"origin": "agent", "text": "Add schema index"},
                ],
                "validation_plan": sw_plan,
            },
            {
                "key": "T2", "title": "Frontend view", "assignment": "Render cycle progress",
                "depends_on": ["T1"],
                "acceptance_criteria": [{"origin": "owner", "text": "Show 4-stage progress"}],
                "validation_plan": sw_plan,
            },
        ],
    )
    check("valid software DAG cycle created", ok, res_json)
    cyc = store.cycle_latest(proj["id"])
    t1, t2 = cyc["todos"][0], cyc["todos"][1]
    check("T1 starts ready, T2 starts pending on dependency",
          t1["state"] == "ready" and t2["state"] == "pending",
          f"{t1['state']}, {t2['state']}")
    check("initial 4-stage progress is 0/2 across all stages",
          cyc["progress"]["total"] == 2 and cyc["progress"]["implemented"] == 0
          and cyc["progress"]["verified"] == 0 and cyc["progress"]["manager_accepted"] == 0
          and cyc["progress"]["stakeholder_accepted"] is False,
          str(cyc["progress"]))

    # 6. Distinct non-software research/document cycle with custom category & justified N/A
    doc_proj = store.project_add(
        u1["id"], "Market Memo", "Write executive research memo", time.time(),
        manager_chat_id=mgr_chat, ask="Summarize competitor pricing",
    )
    ok_doc, res_doc = wce.plan_cycle(
        store, doc_proj, scope="Research memo", stakeholder_request="Competitor pricing memo",
        plan_summary="Non-software research cycle",
        todos=[{
            "key": "R1", "title": "Compile cited memo", "assignment": "Draft markdown report",
            "acceptance_criteria": [{"origin": "owner", "text": "Include primary source links"}],
            "validation_plan": _research_validation_plan(),
        }],
    )
    check("non-software cycle supports custom categories + justified N/A", ok_doc, res_doc)
    doc_cyc = store.cycle_latest(doc_proj["id"])
    cats = {v["category"]: v["status"] for v in doc_cyc["todos"][0]["validations"]}
    check("research cycle records factual_accuracy=pending and journey_map=not_applicable",
          cats.get("factual_accuracy") == "pending" and cats.get("journey_map") == "not_applicable",
          str(cats))

    # 7. Worker cannot self-accept; worker report wakes manager
    cfg_worker = {"_engine": eng, "_project": proj["id"]}
    ok_self, msg_self = work_cycle_tools.execute(
        "project.todo_report", u1["id"],
        {"todo_key": "T1", "status": "accepted"}, store, cfg_worker, proj["chat_id"],
    )
    check("worker cannot self-accept TODO", not ok_self and "cannot accept" in msg_self.lower(), msg_self)

    # Worker reports T1 with incomplete/failing validations first
    store.todo_transition(t1["id"], "in_progress")
    ok_rep, msg_rep = wce.worker_report_todo(
        store, eng, proj, "T1", status="manager_review",
        summary="Built backend", deliverable_ref="git:rev1",
        validations=[
            {"category": "local", "status": "passed", "evidence_refs": ["pytest:ok"], "deliverable_state": "git:rev1"},
            {"category": "security", "status": "failed", "summary": "Missing owner check"},
        ],
    )
    check("worker report transitions T1 to manager_review and wakes manager",
          ok_rep and len(eng.messages) == 1 and "T1" in eng.messages[0]["text"],
          f"{ok_rep} {msg_rep} msgs={len(eng.messages)}")

    def review(revision, validations=None):
        return work_cycle_tools.execute(
            "project.cycle", u1["id"],
            {"project_id": proj["id"], "action": "review_todo", "todo_key": "T1",
             "decision": "accept", "expected_revision": revision, "validations": validations},
            store, {"_engine": eng}, mgr_chat)

    before_review = store.todo_get(t1["id"])
    ok_old, reason = review("outdated", [{"category": "local", "status": "failed"}])
    check("stale manager cannot change evidence",
          not ok_old and "stale" in reason and store.todo_get(t1["id"]) == before_review)
    ok_bad, reason = review(wce.task_revision(before_review),
                            [{"category": "local", "status": "failed"}, {}])
    check("malformed manager batch rolls back all evidence",
          not ok_bad and "category" in reason and store.todo_get(t1["id"]) == before_review)

    # 8. Engine rejects manager acceptance while validations are failed/pending
    ok_acc, msg_acc = wce.manager_review_todo(store, eng, proj, mgr_chat, "T1", "accept")
    check("manager cannot accept T1 with failed/pending validations", not ok_acc, msg_acc)

    # 9. Anti-downgrade guard: failed -> not_applicable blocked without explicit allow_downgrade_na + rationale
    try:
        store.todo_record_validation(
            t1["id"], "security", "not_applicable",
            na_reason="Trying to hide failure",
        )
        check("anti-downgrade blocks failed -> N/A", False, "should have raised")
    except StoreError as exc:
        check("anti-downgrade blocks failed -> N/A", "downgrade" in str(exc).lower(), str(exc))

    # 10. Passed validation without evidence_refs or deliverable_state rejected
    try:
        store.todo_record_validation(
            t1["id"], "holistic", "passed", evidence_refs=[], deliverable_state="",
        )
        check("passed validation without evidence rejected", False, "should have raised")
    except StoreError as exc:
        check("passed validation without evidence rejected", "evidence" in str(exc).lower(), str(exc))

    # 11. Manager sends T1 to remediation with feedback (preserving history)
    ok_rem, msg_rem = wce.manager_review_todo(
        store, eng, proj, mgr_chat, "T1", "remediate",
        feedback="Fix missing owner check in security validation",
    )
    check("manager sends T1 to remediation and notes worker", ok_rem and len(eng.notes) == 1, msg_rem)
    t1_after_rem = store.todo_get(t1["id"])
    hist_text = json.dumps(t1_after_rem["review_history"])
    check("remediation records feedback and preserves review history",
          t1_after_rem["state"] == "remediation" and "owner check" in hist_text
          and len(t1_after_rem["review_history"]) >= 2,
          str(t1_after_rem["review_history"]))

    # 12. Stale/duplicate worker completion rejected via expected_attempt
    store.todo_transition(t1["id"], "in_progress")
    t1_in_prog = store.todo_get(t1["id"])
    ok_stale, msg_stale = wce.worker_report_todo(
        store, eng, proj, "T1", status="manager_review",
        summary="Stale retry", expected_attempt=1,
        validations=[{"category": "local", "status": "failed"}],
    )
    check("stale expected_attempt rejected", not ok_stale and "stale" in msg_stale.lower(), msg_stale)

    check("rejected attempt leaves task evidence unchanged",
          store.todo_get(t1["id"]) == t1_in_prog)
    ok_batch, _ = wce.worker_report_todo(
        store, eng, proj, "T1", status="manager_review",
        validations=[{"category": "local", "status": "failed"},
                     {"category": "not-in-plan", "status": "failed"}])
    check("invalid batch leaves earlier evidence untouched",
          not ok_batch and store.todo_get(t1["id"]) == t1_in_prog)

    # 13. Stakeholder-origin criteria immutability & criteria revision invalidates passed evidence
    try:
        store.todo_revise(
            t1["id"], rationale="drop owner requirement", actor="manager",
            acceptance_criteria=[{"origin": "agent", "text": "Only internal index"}],
            stakeholder_authorized=False,
        )
        check("owner criteria cannot be removed without stakeholder_authorized", False, "should have raised")
    except StoreError as exc:
        check("owner criteria cannot be removed without stakeholder_authorized",
              "stakeholder" in str(exc).lower(), str(exc))

    # Revising criteria WITH owner criterion preserved bumps criteria_version & marks passed validations stale
    revised = store.todo_revise(
        t1["id"], rationale="clarify pagination limit", actor="manager",
        acceptance_criteria=[
            {"origin": "owner", "text": "Persist TODOs before dispatch"},
            {"origin": "agent", "text": "Add schema index + limit"},
        ],
    )
    local_v = next(v for v in revised["validations"] if v["category"] == "local")
    check("criteria revision bumps criteria_version and marks passed validation stale",
          revised["criteria_version"] == 2 and local_v["status"] == "stale",
          f"v={revised['criteria_version']} local={local_v['status']}")

    # 14. Worker completes T1 cleanly with fresh passing validations -> manager accepts -> T2 unlocks!
    def report(revision):
        return work_cycle_tools.execute(
            "project.todo_report", u1["id"],
            {"todo_key": "T1", "status": "manager_review", "summary": "Fixed owner check",
             "deliverable_ref": "git:rev2", "validations": _passing_vals(sw_plan, state="git:rev2"),
             "expected_revision": revision, "expected_attempt": t1_in_prog["attempts"]},
            store, cfg_worker, proj["chat_id"])

    for token in (None, wce.task_revision(t1_in_prog)):
        ok_old, reason = report(token)
        check("missing or pre-revision token leaves the revised task unchanged",
              not ok_old and "stale" in reason and store.todo_get(t1["id"]) == revised)
    ok_rep2, msg_rep2 = report(wce.task_revision(revised))
    check("worker resubmits T1 with all passing evidence", ok_rep2, msg_rep2)
    cyc_mid = store.cycle_latest(proj["id"])
    check("4-stage progress shows T1 implemented & verified before manager acceptance",
          cyc_mid["progress"]["implemented"] == 1 and cyc_mid["progress"]["verified"] == 1
          and cyc_mid["progress"]["manager_accepted"] == 0,
          str(cyc_mid["progress"]))

    _, status = work_cycle_tools.execute("project.cycle", u1["id"],
                                         {"action": "status", "project_id": proj["id"]},
                                         store, cfg_worker, proj["chat_id"])
    token = next(t["expected_revision"] for t in json.loads(status)["todos"] if t["key"] == "T1")
    check("status and report provide the same revision", token == json.loads(msg_rep2)["expected_revision"])
    ok_acc1, msg_acc1 = review(token)
    check("manager accepts T1 after all validations pass", ok_acc1, msg_acc1)
    cyc_after_t1 = store.cycle_latest(proj["id"])
    t2_unlocked = next(t for t in cyc_after_t1["todos"] if t["key"] == "T2")
    check("accepting T1 unlocks dependent T2 to ready",
          t2_unlocked["state"] == "ready" and cyc_after_t1["progress"]["manager_accepted"] == 1,
          f"T2={t2_unlocked['state']} prog={cyc_after_t1['progress']}")

    # 15. Complete and accept T2
    store.todo_transition(t2_unlocked["id"], "in_progress")
    ok_t2, msg_t2 = wce.worker_report_todo(
        store, eng, proj, "T2", status="manager_review",
        summary="Rendered 4-stage UI", deliverable_ref="git:rev3",
        validations=_passing_vals(sw_plan, state="git:rev3"),
    )
    ok_acc2, msg_acc2 = wce.manager_review_todo(store, eng, proj, mgr_chat, "T2", "accept")
    check("T2 completed and manager-accepted", ok_t2 and ok_acc2, f"{msg_t2} / {msg_acc2}")

    # 16. project.submit blocked until separate integrated final review passes
    ok_sub0, msg_sub0 = wce.verify_ready_for_submit(store, proj)
    check("submit blocked before final review passes",
          not ok_sub0 and "final review" in msg_sub0.lower(), msg_sub0)

    # 17. Reopening T1 cascades to dependent T2 and marks passed validations stale
    reopened = store.cycle_reopen_todos(cyc["id"], ["T1"], "integration regression in shared API")
    st_map = {t["key"]: t["state"] for t in reopened["todos"]}
    stale_cnt = sum(1 for t in reopened["todos"] for v in t["validations"] if v["status"] == "stale")
    check("reopening T1 cascades to T2 and marks passed validations stale",
          st_map == {"T1": "remediation", "T2": "remediation"} and stale_cnt == 10,
          f"states={st_map} stale={stale_cnt}")

    # Re-verify & re-accept T1 and T2
    for key, rev in (("T1", "git:rev4"), ("T2", "git:rev4")):
        wce.worker_report_todo(
            store, eng, proj, key, status="manager_review",
            summary=f"Re-verified {key}", deliverable_ref=rev,
            validations=_passing_vals(sw_plan, state=rev),
        )
        ok_a, why_a = wce.manager_review_todo(store, eng, proj, mgr_chat, key, "accept")
        check(f"re-accepted {key} after integration reopen", ok_a, why_a)

    # 18. Final review with independent reviewer objection CANNOT be bypassed by repeated submission
    _record_manager_turn_check(store, mgr_chat, cmd="pytest tests/test_work_cycles.py", out="10 passed")
    ok_fr1, msg_fr1 = wce.manager_final_review(
        store, eng, proj, mgr_chat,
        summary="Integrated check", evidence=["pytest tests/test_work_cycles.py"],
        deliverable_state="git:rev4",
        reviewer_fn=lambda r, d: "Missing cross-account 404 test on /api/projects/{id}/cycle",
    )
    ok_fr2, msg_fr2 = wce.manager_final_review(
        store, eng, proj, mgr_chat,
        summary="Repeated submission without fix", evidence=["pytest tests/test_work_cycles.py"],
        deliverable_state="git:rev4",
        reviewer_fn=lambda r, d: "Missing cross-account 404 test on /api/projects/{id}/cycle",
    )
    check("unresolved objection blocks final review AND repeated submission cannot bypass",
          not ok_fr1 and not ok_fr2 and "cannot bypass" in msg_fr2.lower(),
          f"fr1={msg_fr1} fr2={msg_fr2}")

    # Resolving objection with fresh passing check passes final review
    _record_manager_turn_check(store, mgr_chat, cmd="pytest tests/test_work_cycles.py -k cross_account", out="passed")
    ok_fr3, msg_fr3 = wce.manager_final_review(
        store, eng, proj, mgr_chat,
        summary="All integrated checks green",
        evidence=["pytest tests/test_work_cycles.py -k cross_account"],
        deliverable_state="git:rev5",
        reviewer_fn=lambda r, d: "",
    )
    check("final review passes once reviewer objection is resolved", ok_fr3, msg_fr3)

    ok_ready, why_ready = wce.verify_ready_for_submit(store, proj)
    check("verify_ready_for_submit passes after final review", ok_ready, why_ready)

    # 19. Stakeholder decision updates cycle while preserving history
    store.cycle_set_status(cyc["id"], "submitted")
    store.cycle_mark_stakeholder_decision(proj["id"], "changes", "Adjust badge contrast")
    cyc_chg = store.cycle_latest(proj["id"])
    check("stakeholder changes moves cycle to remediation and records note",
          cyc_chg["status"] == "remediation" and len(cyc_chg["revisions"]) >= 2,
          str(cyc_chg["status"]))
    store.cycle_mark_stakeholder_decision(proj["id"], "accept", "Looks great")
    cyc_acc = store.cycle_latest(proj["id"])
    check("stakeholder accept sets stakeholder_accepted=True",
          cyc_acc["status"] == "accepted" and cyc_acc["progress"]["stakeholder_accepted"] is True,
          str(cyc_acc["progress"]))

    # 20. Restart reconciliation returns interrupted in_progress TODOs to ready safely
    r_proj = store.project_add(
        u1["id"], "Crash Recovery", "Recover cleanly", time.time(),
        manager_chat_id=mgr_chat,
    )
    wce.plan_cycle(
        store, r_proj, scope="Recovery", stakeholder_request="Survive restart",
        plan_summary="One TODO",
        todos=[{
            "key": "C1", "title": "Interrupted work", "assignment": "Survive server restart",
            "acceptance_criteria": [{"origin": "owner", "text": "Resume cleanly"}],
            "validation_plan": sw_plan,
        }],
    )
    r_cyc = store.cycle_latest(r_proj["id"])
    store.todo_transition(r_cyc["todos"][0]["id"], "in_progress")
    n_rec = wce.reconcile_on_boot(store)
    r_cyc2 = store.cycle_latest(r_proj["id"])
    check("reconcile_on_boot returns interrupted in_progress TODO to ready",
          n_rec == 1 and r_cyc2["todos"][0]["state"] == "ready",
          f"n={n_rec} state={r_cyc2['todos'][0]['state']}")

    # 21. An accepted input changes while a child is running. A sibling is unrelated.
    fork = store.project_add(u1["id"], "Replanning", "Review inputs", time.time(),
                             manager_chat_id=mgr_chat)
    wce.plan_cycle(store, fork, scope="Graph", todos=[
        {"key": key, "title": key, "assignment": "Implement " + key,
         "depends_on": deps, "validation_plan": sw_plan,
         "acceptance_criteria": [{"origin": "agent", "text": "Works as planned"}]}
        for key, deps in (("root", []), ("child", ["root"]), ("leaf", ["child"]), ("other", []))
    ])

    def graph():
        return {t["key"]: t for t in store.cycle_latest(fork["id"])["todos"]}

    def finish(key):
        ok, msg = wce.worker_report_todo(
            store, eng, fork, key, deliverable_ref="git:verified",
            validations=_passing_vals(sw_plan, state="git:verified"))
        assert ok, msg
        ok, msg = wce.manager_review_todo(store, eng, fork, mgr_chat, key, "accept")
        assert ok, msg

    finish("root")
    finish("other")
    finish("child")
    store.todo_transition(graph()["leaf"]["id"], "in_progress")
    prior = graph()
    store.todo_revise(prior["root"]["id"], rationale="confirm existing checks", validation_plan=sw_plan)
    check("repeating the plan alone preserves acceptance and downstream work",
          graph()["root"]["state"] == "accepted" and graph()["leaf"] == prior["leaf"])
    prior = graph()
    store.todo_revise(prior["root"]["id"], rationale="require updated output format",
                      acceptance_criteria=[{"origin": "agent", "text": "Supply new format"}],
                      validation_plan=sw_plan)
    changed = graph()
    check("revising an accepted task invalidates it even if its validation plan is repeated",
          changed["root"]["state"] == "remediation" and
          all(v["status"] == "stale" for v in changed["root"]["validations"]))
    check("only affected descendants lose readiness and acceptance",
          changed["child"]["state"] == "remediation" and changed["leaf"]["state"] == "pending"
          and changed["other"] == prior["other"])
    ctx = wce.worker_cycle_context(store, fork)
    check("worker receives only unblocked work", "- root [" in ctx and "- child [" not in ctx
          and "- leaf [" not in ctx)
    ok, _ = wce.worker_report_todo(store, eng, fork, "leaf",
                                   expected_revision=wce.task_revision(prior["leaf"]))
    check("old running child cannot submit after upstream revision", not ok and graph() == changed)
    ok, _ = wce.worker_report_todo(store, eng, fork, "child",
                                   expected_revision=wce.task_revision(changed["child"]))
    check("current token cannot bypass an unaccepted dependency", not ok and graph() == changed)
    if changed["root"]["state"] == "remediation":
        wce.reconcile_on_boot(store)
        check("restart preserves completed sibling and dependency wait", graph() == changed)
        finish("root")
        check("reaccepted input refreshes child token", graph()["child"] != changed["child"])
        finish("child")
        check("only the final dependency unlocks the leaf", graph()["leaf"]["state"] == "ready"
              and graph()["other"] == prior["other"])

    # The manager observes a new immutable reference without changing the plan.
    snapshot = graph()
    token = wce.task_revision(snapshot["root"])

    def replace(ref, revision=token, chat=mgr_chat, engine=eng):
        return work_cycle_tools.execute("project.cycle", u1["id"], {
            "project_id": fork["id"], "action": "revise", "todo_key": "root",
            "rationale": "Upstream release rebuilt", "deliverable_ref": ref,
            "expected_revision": revision}, store, {"_engine": engine}, chat)

    before_stale = graph()
    try:
        store.todo_revise(snapshot["root"]["id"], rationale="criteria change with a stale token",
                          expected_revision="old",
                          acceptance_criteria=[{"origin": "agent", "text": "Stale change"}])
        stale_ok, stale_msg = False, ""
    except StoreError as exc:
        stale_ok, stale_msg = True, str(exc)
    check("a stale token is refused on criteria and plan changes, not only artifact changes",
          stale_ok and "stale TODO revision" in stale_msg and graph() == before_stale, stale_msg)

    for label, opts in [("stale", {"revision": "old"}), ("worker", {"chat": fork["chat_id"]}),
                        ("no engine", {"engine": None})]:
        ok, msg = replace("git:replacement", **opts)
        check(label + " cannot replace an accepted artifact", not ok and graph() == snapshot, msg)
    ok, stale_msg = replace("git:replacement", revision="old")
    check("a stale artifact token says to re-read rather than blaming the task state",
          not ok and "stale TODO revision" in stale_msg and graph() == snapshot, stale_msg)
    before_missing = graph()
    ok, missing_msg = work_cycle_tools.execute("project.cycle", u1["id"], {
        "project_id": fork["id"], "action": "revise", "todo_key": "root",
        "rationale": "Upstream release rebuilt", "deliverable_ref": "git:no-token"},
        store, {"_engine": eng}, mgr_chat)
    check("replacement without expected_revision is refused and leaves the graph unchanged",
          not ok and "stale TODO revision" in missing_msg and graph() == before_missing, missing_msg)
    ok, msg = replace(" git:verified ")
    check("a whitespace variant of the current reference is the same reference, reported as unchanged",
          ok and graph() == snapshot and json.loads(msg).get("deliverable") == "unchanged", msg[:140])
    ok, msg = replace("git:replacement")
    changed = graph()
    check("changed artifact reopens the root, its child and waiting leaf",
          ok and json.loads(msg).get("deliverable") == "replaced"
          and changed["root"]["deliverable_ref"] == "git:replacement"
          and changed["root"]["state"] == changed["child"]["state"] == "remediation"
          and changed["leaf"]["state"] == "pending" and changed["other"] == snapshot["other"]
          and all(v["status"] == "stale" for key in ("root", "child") for v in changed[key]["validations"]),
          msg[:140])
    diff = store.cycle_latest(fork["id"])["revisions"][-1]["diff"]
    check("revision records both immutable references",
          diff.get("deliverable_before") == "git:verified" and diff.get("deliverable_after") == "git:replacement")
    ok, stale_again = replace("git:obsolete")
    check("replaying a replacement with the old token does not alter the graph",
          not ok and "stale TODO revision" in stale_again and graph() == changed, stale_again)
    wce.reconcile_on_boot(store)
    finish("root")
    fresh = wce.task_revision(graph()["root"])
    ok, msg = replace("git:obsolete", revision=fresh)
    second = graph()
    check("a further replacement with the current token reopens the branch again, leaving the sibling",
          ok and json.loads(msg).get("deliverable") == "replaced"
          and second["root"]["deliverable_ref"] == "git:obsolete"
          and second["root"]["state"] == "remediation"
          and second["other"] == snapshot["other"], msg[:140])

    # 22. Owner scoping
    check("owner scoping blocks foreign user from Alice's project",
          store.project_get_for(u2["id"], proj["id"]) is None)

    print(f"\nSUMMARY: {len(fails)} failures")
    if fails:
        sys.exit(1)


if __name__ == "__main__":
    main()
