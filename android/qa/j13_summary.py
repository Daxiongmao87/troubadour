"""Turn a j13_check.py run into a CI verdict and a readable summary.

    python3 android/qa/j13_summary.py SHOTS_DIR [SUMMARY_MD]

Reads SHOTS_DIR/verdicts.json (written by j13_check.py), prints one line per
edge, and appends a Markdown table to SUMMARY_MD (CI passes
$GITHUB_STEP_SUMMARY). Exit status:

* 1 when any edge failed;
* 1 when an edge was not run because the harness broke (a segment aborted, or
  the run never reached the edge): a crash must not read as green;
* 1 when there is no verdicts.json at all (the run died before the end);
* 1 when an edge has any verdict other than pass, fail or not-run;
* 0 otherwise. An edge the harness reports as not-run on purpose (something
  the emulator cannot show, with the reason) is listed, never counted as a
  pass, and does not fail the job by itself;
* with J13_COMPLETE=true (a release or a run started by hand, #504) any edge
  that was not run exits 1.

Standard library only.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
JOURNEY = REPO / "docs/journeys/J13-android-app.json"


def broken(reason: str) -> bool:
    """A not-run that means the harness failed, not a declared limit."""
    return reason.startswith("not reached") or " aborted: " in reason


def order(eid: str) -> tuple[int, str]:
    """J13-E07 sorts by its number; an id without one sorts last, by name."""
    num = eid.rsplit("E", 1)[-1]
    return (int(num), eid) if num.isdigit() else (10**6, eid)


def main() -> int:
    shots = Path(sys.argv[1])
    summary = Path(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else None
    triggers = {e["id"]: e["trigger"] for e in json.loads(JOURNEY.read_text())["edges"]}
    vfile = shots / "verdicts.json"
    if not vfile.is_file():
        msg = (f"No verdicts.json in {shots}: the emulator check stopped before "
               "it could record any verdict. See the step log above.")
        print(msg)
        if summary:
            with summary.open("a") as f:
                f.write(f"## Android emulator journey (J13)\n\n**Failed:** {msg}\n")
        return 1
    verdicts: dict[str, list[str]] = json.loads(vfile.read_text())
    missing = sorted(set(triggers) - set(verdicts))
    for eid in missing:            # an edge the harness does not know about
        verdicts[eid] = ["not-run", "not reached: the harness has no check for this edge"]
    rows = sorted(verdicts.items(), key=lambda kv: order(kv[0]))
    passed = [e for e, (v, _) in rows if v == "pass"]
    failed = [e for e, (v, _) in rows if v == "fail"]
    skipped = [(e, d) for e, (v, d) in rows if v == "not-run"]
    harness = [e for e, d in skipped if broken(d)]
    odd = [e for e, (v, _) in rows if v not in ("pass", "fail", "not-run")]
    complete = os.environ.get("J13_COMPLETE") == "true"
    bad = bool(failed or harness or odd or (complete and skipped))

    head = (f"{len(passed)} pass, {len(failed)} fail, {len(skipped)} not run"
            + (f", {len(odd)} unknown" if odd else "") + f" (of {len(rows)} edges)")
    print(head)
    for eid, (v, d) in rows:
        print(f"  {v:7} {eid} {d}")

    if summary:
        def cell(s: str) -> str:
            return s.replace("|", "\\|").replace("\n", " ")
        out = ["## Android emulator journey (J13)", "",
               f"**{'Failed' if bad else 'Passed'}:** {head}.", ""]
        if odd:
            out += [f"Unknown verdict (fails the job): {', '.join(odd)}.", ""]
        if harness:
            out += [f"Not run because the harness broke (fails the job): "
                    f"{', '.join(harness)}.", ""]
        if skipped and len(skipped) > len(harness):
            out += ["Not run on purpose ("
                    + ("fails a release" if complete else "listed, not counted as passes") + "): "
                    + ", ".join(e for e, d in skipped if not broken(d)) + ".", ""]
        out += ["| Edge | Verdict | Step | Detail |", "|---|---|---|---|"]
        mark = {"pass": "pass", "fail": "**fail**", "not-run": "_not run_"}
        for eid, (v, d) in rows:
            out.append(f"| {eid} | {mark.get(v, v)} | {cell(triggers.get(eid, ''))} | {cell(d)} |")
        with summary.open("a") as f:
            f.write("\n".join(out) + "\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
