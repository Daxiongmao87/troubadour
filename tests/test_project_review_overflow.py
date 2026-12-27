"""#628: failed review prompts must shrink on the next durable scheduler tick."""
from pathlib import Path
import json
import sqlite3
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client, llm_gate  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402
from server.project_periodic import PeriodicReviewer  # noqa: E402

ERROR = ("LLM HTTP 400: request (30000 tokens) exceeds the available "
         "context size (14000 tokens)")


def main():
    failures = []
    count = 0

    def check(name, condition, detail=""):
        nonlocal count
        count += 1
        print(f"{'PASS' if condition else 'FAIL'} {name} {detail}")
        if not condition:
            failures.append(name)

    with tempfile.TemporaryDirectory() as tmp:
        for question in (False, True):
            db = str(Path(tmp) / f"{question}.db")
            store = Store(db)
            uid = store.create_user("review-overflow@example.test", "test passphrase")
            store.settings_put(uid, {"base_url": "http://main.test/v1", "model": "main",
                "subagent_base_url": "http://sub.test/v1", "subagent_model": "sub",
                "context_window": 32768, "project_routing": "fallback"})
            row = store.project_add(uid, "overflow review", "scope " + "s" * 4200, 1)
            pid, cid = row["id"], row["chat_id"]
            store.project_begin_turn(pid, 1, 1)
            for i in range(12):
                store.events_append(cid, "tool_result", {"output": f"marker-{i} " + "e" * 2800})
            if question:
                store.project_ask(uid, pid, cid, "Please review the exact user question?", True)
            else:
                for _ in range(3):
                    store.project_supervision_finish_round(uid, pid, cid)
            calls = []
            outcome = ["overflow"]

            def chat(cfg, messages):
                calls.append((cfg["base_url"], json.loads(messages[-1]["content"]),
                              sum(len(m["content"]) for m in messages)))
                if outcome[0] == "overflow":
                    raise client.LLMError('LLM HTTP 400: {"type":"exceed_context_size_error"}' if question else ERROR)
                if outcome[0] == "preempt":
                    raise llm_gate.Preempted()
                return {"content": '{"verdict":"Reviewed.","guidance":"Proceed on scope."}'}

            def tick(store, now):
                # Actual scheduler due query and reviewer tick, advancing the
                # fixture clock instead of sleeping through 15 s backoff.
                reviewer = PeriodicReviewer(Engine(store, None, None))
                with patch.object(client, "chat", side_effect=chat), \
                        patch("server.project_periodic.time.time", return_value=now):
                    reviewer.tick(threading.Event())
                    for thread in list(reviewer.threads.values()):
                        thread.join(5)
                        if thread.is_alive():
                            raise RuntimeError("review thread did not terminate")

            now = time.time()
            label = "question" if question else "periodic"
            tick(store, now)
            check(f"{label}: one context failure does not send unchanged fallback",
                  len(calls) == 1, str([x[2] for x in calls]))
            due = store.project_questions_due if question else store.project_supervision_due
            check(f"{label}: failed target deferred but still pending",
                  not due(now) and bool(due(now + 60)))
            # New process state; no in-memory retry state is carried.
            store = Store(db)
            tick(store, now + 60)
            check(f"{label}: next tick after restart sends smaller body",
                  len(calls) == 2 and calls[1][2] < calls[0][2],
                  str([x[2] for x in calls]))
            check(f"{label}: reduced prompt actually omits evidence",
                  len(calls) == 2 and
                  len(calls[1][1]["evidence"]["events"]) < len(calls[0][1]["evidence"]["events"]))
            outcome[0] = "preempt"
            tick(store, now + 120)
            outcome[0] = "success"
            tick(store, now + 121)
            check(f"{label}: second refusal shrinks again and preemption preserves bound",
                  len(calls) == 4 and calls[2][2] < calls[1][2] and calls[3][2] == calls[2][2],
                  str([x[2] for x in calls]))
            if question:
                check("question stays verbatim, answered only on success",
                      all(c[1]["question"] == "Please review the exact user question?" for c in calls)
                      and store.project_questions(uid, pid)[0]["answer"] == "Proceed on scope.")
            else:
                state = store.project_supervision_state(uid, pid)
                check("successful retry preserves deferred evidence cursor",
                      state["reviewed_round"] == 3 and state["reviewed_after_seq"] < store.events_last_seq(cid))
            check(f"{label}: owner chat receives no routine review chatter",
                  not store.events_after(store.assistant_chat(uid)))
            settled = (store.project_questions(uid, pid)[0] if question else
                       store.project_supervision_state(uid, pid))
            check(f"{label}: successful settlement clears retry bound",
                  "retry_prompt_chars" in settled and settled["retry_prompt_chars"] is None
                  and settled["retry_route"] is None)

            if not question:
                sent_before = {e["seq"] for e in calls[0][1]["evidence"]["events"]}
                sent_after = {e["seq"] for e in calls[-1][1]["evidence"]["events"]}
                reduced_size = calls[-1][2]
                deferred = sent_before - sent_after
                check("deferred evidence is not marked reviewed on reduced success",
                      bool(deferred) and settled["reviewed_after_seq"] < min(deferred))
                for _ in range(3):
                    store.project_supervision_finish_round(uid, pid, cid)
                outcome[0] = "success"
                tick(store, now + 150)
                later = {e["seq"] for e in calls[-1][1]["evidence"]["events"]}
                check("next normal review can recover deferred evidence",
                      bool(later & deferred) and calls[-1][2] > reduced_size)

            # A minimal review (or an indivisible explicit question) cannot
            # always be reduced enough. Do not send the same request again.
            row2 = store.project_add(uid, "tiny", "s", 1)
            pid2, cid2 = row2["id"], row2["chat_id"]
            store.project_begin_turn(pid2, 1, 1)
            if question:
                store.project_ask(uid, pid2, cid2, "indivisible " + "q" * 10000, True)
            else:
                for _ in range(3):
                    store.project_supervision_finish_round(uid, pid2, cid2)
            calls.clear()
            outcome[0] = "overflow"
            tick(store, now + 180)
            sent = len(calls)
            tick(store, now + 240)
            check(f"{label}: unshrinkable prompt is not resent",
                  sent == 1 and len(calls) == 1, str([x[2] for x in calls]))
            store.settings_put(uid, {"subagent_model": "changed-model"})
            outcome[0] = "success"
            tick(store, now + 300)
            check(f"{label}: changed route allows fresh request",
                  len(calls) == 2 and calls[1][2] == calls[0][2])
            if question:
                row3 = store.project_add(uid, "near floor", "s", 1)
                pid3, cid3 = row3["id"], row3["chat_id"]
                store.project_begin_turn(pid3, 1, 1)
                store.events_append(cid3, "tool_result", {"output": "extra " + "e" * 800})
                exact = "indivisible " + "q" * 10000
                store.project_ask(uid, pid3, cid3, exact, True)
                calls.clear()
                outcome[0] = "overflow"
                tick(store, now + 360)
                outcome[0] = "success"
                tick(store, now + 420)
                check("question that cannot reach the margin still retries smaller without truncation",
                      len(calls) == 2 and calls[0][2] * .75 < calls[1][2] < calls[0][2]
                      and all(c[1]["question"] == exact for c in calls)
                      and store.project_questions(uid, pid3)[0]["answer"] == "Proceed on scope.",
                      str([x[2] for x in calls]))
            with sqlite3.connect(db) as con:
                for table in ("project_supervision", "project_questions"):
                    columns = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
                    for col in ("retry_prompt_chars", "retry_route"):
                        if col in columns:
                            con.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
            migrated = Store(db)
            old = (migrated.project_questions(uid, pid)[0] if question else
                   migrated.project_supervision_state(uid, pid))
            check(f"{label}: migration preserves completed review and adds null recovery state",
                  "retry_prompt_chars" in old and old["retry_prompt_chars"] is None and
                  (old["answer"] == "Proceed on scope." if question else old["reviewed_round"] >= 3))


    print(f"TOTAL {count} FAIL {len(failures)}")
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
