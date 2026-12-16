"""Exercise the scorer and scheduler with known answers, without a model."""

import json
import threading
from unittest.mock import patch

from compare import CASES, accepts, client, run


def check(split, slots):
    barrier = threading.Barrier(slots)
    seen = []

    def answer(cfg, messages):
        data = json.loads(messages[-1]["content"])
        key = int(data["task"]["key"])
        assert data["role"] == (CASES[key][0] if split else "general")
        assert len(data["previous_artifacts"]) == (key // 2 if split else key)
        seen.append(key)
        barrier.wait()
        return {
            "content": json.dumps(CASES[key][-1]) if key != 1 else "wrong",
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        }

    with patch.object(client, "chat", answer):
        row = run("http://127.0.0.1/v1", "fixture", split, slots)
    assert sorted(seen) == list(range(4))
    assert row["cases"] == [True, False, True, True]
    assert (row["accepted"], row["needs_rework"]) == (3, 1)
    assert (row["prompt"], row["completion"]) == (12, 8)
    assert row["overlap"] == (slots == 2)
    print("PASS roles", row["roles"], "slots", slots)


def check_refusal():
    def refuse(cfg, messages):
        return {
            "content": "",
            "finish_reason": "length",
            "usage": {"prompt_tokens": 3, "completion_tokens": 0},
        }

    with patch.object(client, "chat", refuse):
        row = run("http://127.0.0.1/v1", "fixture", False, 1)
    assert row["accepted"] == 0 and row["needs_rework"] == 4
    assert len(row["failures"]) == 4
    assert row["cases"] == [False, False, False, False]
    assert row["calls"] == 1 and (row["prompt"], row["completion"]) == (3, 0)
    assert "no complete text artifact" in row["failures"][0]["reason"]
    print("PASS refused drafts count as rework without requiring one call per case")


if __name__ == "__main__":
    assert accepts(" 26\n", 26)
    for text in ("1.0", "true", "result 1", "[1]", "invalid"):
        assert not accepts(text, 1)
    for assignment in ((False, 1), (True, 1), (True, 2)):
        check(*assignment)
    check_refusal()
