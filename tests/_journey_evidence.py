"""Fold shots/journeys/coverage.jsonl into one run-bound journey report (#79).

    python3 tests/_journey_evidence.py COMMIT COVERAGE_JSONL OUT_JSON

Each record keeps the commit SHA and attempt number the verdict was written
with (journey_kit stamps both). Every pass, fail and inconclusive record must
carry both, naming this run's commit; those are refused when missing, blank,
foreign or malformed. Only an explicit not-run placeholder written by a manual
writer may take the runner's commit and attempt 1, because silence is never
creditable coverage. Refused lines are reported, never silently kept.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

KIND = "journeys"
VERDICTS = ("pass", "fail", "not-run", "inconclusive")


def report(sha: str, cov_path: str | Path) -> tuple[dict, list[int]]:
    """The report a journey gate consumes, plus line numbers that were refused."""
    records: list[dict] = []
    broken: list[int] = []
    path = Path(cov_path)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            broken.append(number)
            continue
        if (not isinstance(rec, dict) or not isinstance(rec.get("edge"), str)
                or not rec["edge"].strip() or rec.get("verdict") not in VERDICTS):
            broken.append(number)
            continue
        named = rec.get("sha")
        if isinstance(named, str) and named and named != sha:
            broken.append(number)
            continue
        if rec["verdict"] == "not-run" and not named:
            rec["sha"] = sha
            named = sha
        if not isinstance(named, str) or not named or named != sha:
            broken.append(number)
            continue
        attempt = rec.get("attempt")
        if rec["verdict"] == "not-run" and attempt is None:
            attempt = 1
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            broken.append(number)
            continue
        rec["attempt"] = attempt
        records.append(rec)
    return {"sha": sha, "kind": KIND, "records": records}, broken


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    body, broken = report(argv[0], argv[1])
    Path(argv[2]).write_text(json.dumps(body, indent=1, sort_keys=True), encoding="utf-8")
    if broken:
        print(f"journey evidence: malformed or foreign-commit records at lines {broken}",
              file=sys.stderr)
        return 1
    print(f"journey evidence: {len(body['records'])} records on {argv[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
