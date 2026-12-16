"""Controlled text draft comparison using the real scheduler and a local model."""

import argparse
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from agentcore import client
from server.db import Store
from server.specialists import prepare
from server.storage.work_cycles import BASELINE_CATEGORIES

# The evaluator keeps the answer key outside the model request.
CASES = [
    (
        "inventory",
        "Sort the distinct numeric IDs 14, 2, 14, 8 in ascending order.",
        "Return a JSON array of integers.",
        [2, 8, 14],
    ),
    (
        "ledger",
        "Sum the paid amounts. Items: paid 17, pending 23, paid 9, refund 5.",
        "Return a single integer.",
        26,
    ),
    (
        "inventory",
        "Sort the distinct numeric IDs 91, 3, 5, 91, 10 in ascending order.",
        "Return a JSON array of integers.",
        [3, 5, 10, 91],
    ),
    (
        "ledger",
        "Sum the paid amounts. Items: refund 8, paid 14, paid 3, pending 7, paid 6.",
        "Return a single integer.",
        23,
    ),
]
BRIEFS = {
    "general": "Process numeric inventory IDs and sum paid ledger entries. Check each result.",
    "inventory": "Process numeric inventory IDs. Check each result.",
    "ledger": "Sum paid ledger entries. Check each result.",
}


def plan(split):
    for index, (kind, question, shape, _) in enumerate(CASES):
        role = kind if split else "general"
        yield {
            "key": str(index),
            "title": "Numeric record",
            "assignment": question
            + " "
            + shape
            + " Output only JSON without explanation or markup.",
            "acceptance_criteria": [{"origin": "owner", "text": shape}],
            "specialist": {
                "role": role,
                "brief": BRIEFS[role],
                "artifact": f"answer-{index}",
            },
            "validation_plan": [
                {
                    "category": k,
                    "condition": "correct isolated text",
                    "method": "compare JSON to reference",
                    "required_evidence": "JSON",
                    "threshold": "exact match",
                }
                if k in ("local", "scope")
                else {
                    "category": k,
                    "not_applicable": True,
                    "na_reason": "synthetic numeric fixture with no UI or external effects",
                }
                for k in BASELINE_CATEGORIES
            ],
        }


def accepts(text, expected):
    try:
        actual = json.loads(text)
    except ValueError:
        return False
    return json.dumps(actual) == json.dumps(expected)


def run(endpoint, model, split, slots):
    cfg = {
        "base_url": endpoint,
        "model": model,
        "_llm_limits": {endpoint: slots},
        "api_key": "",
    }
    usage = []
    original = client.chat
    lock = threading.Lock()

    def measured(*args, **kwargs):
        before = time.perf_counter()
        result = original(*args, **kwargs)
        with lock:
            usage.append((before, time.perf_counter(), result.get("usage") or {}))
        return result

    with tempfile.TemporaryDirectory() as folder:
        store = Store(str(Path(folder) / "test.db"))
        uid = store.create_user("worker@example.test", "temporary-test-only")
        row = store.project_add(uid, "Numbers", "Compute records", time.time())
        store.project_begin_turn(row["id"], 1, time.time())
        store.cycle_create(
            row["id"],
            scope="Numbers",
            stakeholder_request="Compute records",
            todos=list(plan(split)),
        )
        with patch.object(client, "chat", measured):
            started = time.perf_counter()
            failures = prepare(store, row, cfg)
            seconds = time.perf_counter() - started
        tasks = store.cycle_latest(row["id"])["todos"]
        assert len(tasks) == len(CASES)
        failed_by_key = {str(f["task"]): f["error"] for f in failures}
        passed, reasons = [], []
        for task in tasks:
            draft = task.get("specialist_draft")
            text = draft.get("text") if isinstance(draft, dict) else None
            ok = isinstance(text, str) and accepts(text, CASES[int(task["key"])][-1])
            passed.append(ok)
            if not ok:
                reasons.append({
                    "key": task["key"],
                    "reason": (failed_by_key.get(task["key"], "no specialist draft")
                               if not isinstance(text, str)
                               else "answer not exact JSON"),
                })
    overlap = any(a < c < b for a, b, _ in usage for c, _, _ in usage)
    assert slots > 1 or not overlap
    return {
        "roles": 2 if split else 1,
        "slots": slots,
        "seconds": round(seconds, 2),
        "accepted": sum(passed),
        "needs_rework": len(passed) - sum(passed),
        "cases": passed,
        "failures": reasons,
        "calls": len(usage),
        "overlap": overlap,
        "prompt": sum(u.get("prompt_tokens", 0) for _, _, u in usage),
        "completion": sum(u.get("completion_tokens", 0) for _, _, u in usage),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("port", type=int)
    parser.add_argument("model")
    args = parser.parse_args()
    for split, slots in ((False, 1), (True, 1), (True, 1), (False, 1), (True, 2)):
        print(
            json.dumps(
                run(f"http://127.0.0.1:{args.port}/v1", args.model, split, slots)
            ),
            flush=True,
        )
