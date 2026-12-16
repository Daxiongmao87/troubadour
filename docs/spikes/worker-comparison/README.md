# Project draft comparison (#128)

The table below was measured at the #256 branch code before it merged
(`55eea7a`, with its test-only follow-up `125e181`, 17 specialist checks at
the time), not on the merged scheduler which added draft refusal rules. It has
not been rerun on merged main; `check.py` now also covers refused drafts.
The published numbers are the original run's record.

No draft met the exact JSON requirement. The general role scored 0/8,
the split roles scored 0/8 at one slot, and the concurrency check scored
0/4. The score does not distinguish formatting failures from arithmetic
errors. This experiment gives no evidence of a quality gain.

The two-slot run had overlapping calls and took 741.15 seconds. That is
between the two one-slot specialist times (733.27 and 2793.92 seconds).
The spread within one condition and the different completion lengths make
a speedup claim unreliable.

The first four runs measure output quality with one application slot. The
fifth checks whether two roles can run concurrently. Compare the fifth run
only with the two other split runs for timing. The CPU was shared with
other jobs and load varied during the experiment.

| Run | Roles | Slots | Accepted | Need rework | Seconds | Prompt tokens | Completion tokens |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 1 | 1 | 0 | 4 | 2004.33 | 2864 | 1345 |
| 2 | 2 | 1 | 0 | 4 | 733.27 | 2468 | 2096 |
| 3 | 2 | 1 | 0 | 4 | 2793.92 | 2479 | 3257 |
| 4 | 1 | 1 | 0 | 4 | 526.42 | 2804 | 1501 |
| 5 | 2 | 2 | 0 | 4 | 741.15 | 2488 | 2507 |

## What was measured

Each run creates a fresh SQLite project and uses the specialist scheduler
from #126. One general worker gets all four tasks or two workers each get
their own category. The tasks alternate between sorting unique IDs and
summing paid amounts. Workers retain their own previous drafts within
each run. The role brief and the resulting history differ, so actual prompt
usage differs even with identical context capacity.

The evaluator parses the returned text as JSON and compares the serialized
value to the answer key. Extra prose, Markdown fences, wrong types and
wrong numbers all require rework. Each failure counts once. No correction
turns are included. The timer covers draft preparation, inference and
persistence. Token counts come from the inference server. Overlap means
that the intervals around two client calls intersected.

This small sample measures text drafts only. It cannot establish the cost
of completing whole projects with planning, tools, reviews and remediation.
The comparison uses the same scheduler for both conditions. It does not
measure performance against the earlier project loop.

## Reproduce

Use the app's Python environment and a local CPU build of llama.cpp at
`e3546c7948e3af463d0b401e6421d5a4c2faf565`. Use
[Qwen3-0.6B-Q8_0.gguf](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/tree/23749fefcc72300e3a2ad315e1317431b06b590a)
with SHA-256 `9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031`.
The server reported two slots with 20,480 tokens each. Every condition
uses the same server defaults and has the same per-request context budget.

```sh
llama-server -m Qwen3-0.6B-Q8_0.gguf -ngl 0 --fit off --host 127.0.0.1 \
  --port 27692 --no-ui -a local-project-benchmark -np 2 -t 4 -tb 4 --no-context-shift
```

In a second terminal, run from the repository root.

```sh
python3 docs/spikes/worker-comparison/compare.py 27692 local-project-benchmark
```

For a model-free check, run `python3 docs/spikes/worker-comparison/check.py`.
It injects three correct answers and one incorrect answer and checks
per-role history, usage accounting, call overlap and the evaluator.

The script prints one JSON record for each complete run. It uses synthetic
data and sends requests only to the loopback endpoint. Reruns can differ.
