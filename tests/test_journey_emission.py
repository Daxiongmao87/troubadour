"""Journey verdicts carry the commit and runner attempt, and an empty selection fails (#79).

Run by run_all as a browser-classified suite (imports journey_kit), but it
launches no browser: an empty selection must stop before Playwright starts.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _journey_evidence as je  # noqa: E402
import journey_kit as j  # noqa: E402
import run_all  # noqa: E402

RESULTS: list[bool] = []


def check(name: str, ok: bool) -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name}")


def main() -> int:
    head = subprocess.run(["git", "-C", str(j.ROOT), "rev-parse", "--verify", "HEAD"], check=False,
                          capture_output=True, text=True).stdout.strip()

    os.environ["JOURNEY_ATTEMPT"] = "2"
    try:
        row = json.loads(j.record("J01-E01", "pass", "d:ok", ["d"]))
    finally:
        os.environ.pop("JOURNEY_ATTEMPT", None)
    check("a verdict record names the checkout commit",
          isinstance(row.get("sha"), str) and len(row["sha"]) == 40 and row["sha"] == head)
    check("a verdict record names the runner attempt from JOURNEY_ATTEMPT",
          row.get("attempt") == 2 and row.get("viewports") == ["d"])
    check("a record without JOURNEY_ATTEMPT defaults to the first attempt",
          json.loads(j.record("J01-E02", "not-run", "missing"))["attempt"] == 1)
    for bad in ("0", "-1", "x", ""):
        os.environ["JOURNEY_ATTEMPT"] = bad
        try:
            j.record("J01-E01", "pass", "d:ok", ["d"])
        except SystemExit:
            check(f"refuse malformed JOURNEY_ATTEMPT {bad!r}", True)
        else:
            check(f"refuse malformed JOURNEY_ATTEMPT {bad!r}", False)
        finally:
            os.environ.pop("JOURNEY_ATTEMPT", None)

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["JOURNEY_COVERAGE"] = str(Path(tmp) / "run" / "coverage.jsonl")
        try:
            check("JOURNEY_COVERAGE isolates a run's verdict file",
                  j.coverage_path() == Path(tmp) / "run" / "coverage.jsonl")
        finally:
            os.environ.pop("JOURNEY_COVERAGE", None)
    check("without JOURNEY_COVERAGE the shared evidence path stays the default",
          j.coverage_path() == j.SHOTS / "coverage.jsonl")

    saved_registry, saved_shots = list(j.REGISTRY), j.SHOTS
    with tempfile.TemporaryDirectory() as tmp:
        try:
            j.SHOTS = Path(tmp) / "journeys"
            isolated = Path(tmp) / "isolated" / "coverage.jsonl"
            os.environ["JOURNEY_COVERAGE"] = str(isolated)

            @j.edge("J01-E99", vps=("d",))
            def _dummy(ctx):
                return True, "unused"

            os.environ["JOURNEY_ONLY"] = "J01-E404"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = j.run(lambda _: None, "J01-")
            check("JOURNEY_ONLY matching no registered edge fails nonzero",
                  rc != 0 and "FAIL no registered journey edge matched" in out.getvalue())
            check("an empty selection writes no coverage file",
                  not (j.SHOTS / "coverage.jsonl").exists() and not isolated.exists())
            os.environ.pop("JOURNEY_ONLY", None)
            j.REGISTRY[:] = []
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = j.run(lambda _: None, "J09-")
            check("a prefix with no registered edge fails nonzero",
                  rc != 0 and "FAIL no registered journey edge matched" in out.getvalue())
        finally:
            os.environ.pop("JOURNEY_ONLY", None)
            os.environ.pop("JOURNEY_COVERAGE", None)
            j.REGISTRY[:] = saved_registry
            j.SHOTS = saved_shots

    sha = "1" * 40
    with tempfile.TemporaryDirectory() as tmp:
        cov = Path(tmp) / "coverage.jsonl"
        rows = [
            json.dumps({"edge": "J01-E01", "verdict": "pass", "detail": "d:ok",
                        "viewports": ["d"], "sha": sha, "attempt": 2}),
            json.dumps({"edge": "J01-E02", "verdict": "not-run", "detail": "needs X"}),
            json.dumps({"edge": "J01-E03", "verdict": "pass", "detail": "old commit",
                        "sha": "2" * 40, "attempt": 1}),
            "{not json",
            json.dumps({"edge": "J01-E04", "verdict": "maybe"}),
            json.dumps({"edge": "J01-E05", "verdict": "pass", "attempt": 0}),
            json.dumps({"edge": "J01-E06", "verdict": "pass", "detail": "unstamped"}),
            json.dumps({"edge": "J01-E07", "verdict": "pass", "sha": "", "attempt": 1}),
            json.dumps({"edge": "J01-E08", "verdict": "pass", "sha": sha}),
        ]
        cov.write_text("\n".join(rows) + "\n", encoding="utf-8")
        body, broken = je.report(sha, cov)
        check("one run-bound report carries the commit and kind",
              body.get("sha") == sha and body.get("kind") == "journeys")
        check("record attempt and viewports survive the fold",
              [(r["edge"], r["attempt"], r.get("viewports")) for r in body["records"]]
              == [("J01-E01", 2, ["d"]), ("J01-E02", 1, None)])
        check("only a manual not-run record may take the runner commit",
              all(r["sha"] == sha for r in body["records"]))
        check("foreign, unstamped, blank, malformed and attemptless verdicts are refused",
              broken == [3, 4, 5, 6, 7, 8, 9])
        out = Path(tmp) / "journeys.json"
        rc = je.main([sha, str(cov), str(out)])
        saved = json.loads(out.read_text(encoding="utf-8"))
        check("the command writes the report and fails on refused lines",
              rc == 1 and saved == body)
        clean = Path(tmp) / "clean.jsonl"
        clean.write_text(rows[0] + "\n", encoding="utf-8")
        out2 = Path(tmp) / "clean.json"
        rc = je.main([sha, str(clean), str(out2)])
        check("the command exits zero for a clean coverage file",
              rc == 0 and json.loads(out2.read_text())["records"][0]["edge"] == "J01-E01")

        outdir = Path(tmp) / "runner"
        outdir.mkdir()
        (outdir / "coverage.jsonl").write_text(rows[0] + "\n" + rows[1] + "\n", encoding="utf-8")
        broken = run_all.write_journeys(sha, str(outdir))
        written = json.loads((outdir / "journeys.json").read_text(encoding="utf-8"))
        check("run_all writes journeys.json for one run's isolated coverage",
              broken == [] and written["sha"] == sha and written["kind"] == "journeys"
              and len(written["records"]) == 2)

    failed = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
