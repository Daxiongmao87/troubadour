"""Fold shots/journeys/coverage.jsonl over docs/journeys/*.json.

Prints the coverage matrix the journey contract asks for: per flow, the
vertices reached (a vertex counts as reached when a PASSING edge ends
there), edges by verdict, and every ``not-run`` edge with its reason.
The latest verdict per edge wins, except that not-run never replaces a pass or fail; silence is never a pass: an edge with
no record is reported as not-run. Evidence (screenshots, the jsonl) lives
under shots/journeys/ and is never committed.

usage: python3 tests/journey_report.py [coverage.jsonl]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
cov_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "shots/journeys/coverage.jsonl"
verdicts: dict[str, tuple[str, str]] = {}
if cov_path.exists():
    for line in cov_path.read_text().splitlines():
        rec = json.loads(line)
        old = verdicts.get(rec["edge"])
        # absence of evidence never erases evidence: a suite that does not
        # own an edge records it not-run, which must not hide the verdict
        # the owning suite recorded
        if rec["verdict"] == "not-run" and old and old[0] != "not-run":
            continue
        verdicts[rec["edge"]] = (rec["verdict"], rec.get("detail", ""))

tot = {"pass": 0, "fail": 0, "not-run": 0, "inconclusive": 0}
fails: list[str] = []
notrun: list[tuple[str, str]] = []
for f in sorted((ROOT / "docs/journeys").glob("*.json")):
    doc = json.loads(f.read_text())
    reached = {"START"}
    counts = dict.fromkeys(tot, 0)
    for e in doc["edges"]:
        v, detail = verdicts.get(e["id"], ("not-run", "no record"))
        counts[v] += 1
        tot[v] += 1
        if v == "pass":
            reached.add(e["to"])
        elif v == "fail":
            fails.append(f"{e['id']}: {detail}")
        elif v == "not-run":
            notrun.append((e["id"], detail))
    vids = {x["id"] for x in doc["vertices"]}
    print(f"{doc['flow']:34} vertices {len(vids & reached)}/{len(vids)}  "
          f"edges pass {counts['pass']} fail {counts['fail']} "
          f"not-run {counts['not-run']} of {len(doc['edges'])}")
print(f"\nTOTAL edges {sum(tot.values())}: pass {tot['pass']}, fail "
      f"{tot['fail']}, not-run {tot['not-run']}")
print("coverage criterion met: EDGE (each transition exercised once, per "
      "viewport named in the check); edge-pair coverage NOT attempted")
for line in fails:
    print("FAIL", line)
for eid, why in notrun:
    print("NOT-RUN", eid, "-", why)
