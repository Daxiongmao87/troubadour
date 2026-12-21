"""A partial run must say what was inconclusive, even when no checks failed."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

REPORT = Path(__file__).with_name("journey_report.py")
results = []


def check(name, ok):
    results.append(ok)
    print("PASS" if ok else "FAIL", name)


def run(path):
    return subprocess.run([sys.executable, str(REPORT), str(path)], text=True, capture_output=True)


with tempfile.TemporaryDirectory() as tmp:
    evidence = Path(tmp) / "coverage.jsonl"
    empty = run(evidence)
    check("no evidence does not claim coverage", empty.returncode == 0
          and "coverage criterion met" not in empty.stdout
          and "NOT-RUN J01-E01" in empty.stdout)
    rows = [
        {"edge": "J01-E01", "verdict": "inconclusive", "detail": "page did not load"},
        {"edge": "J01-E01", "verdict": "not-run"},
        {"edge": "J01-E02", "verdict": "pass"},
    ]
    evidence.write_text("".join(json.dumps(r) + "\n" for r in rows))
    report = run(evidence)
    check("inconclusive result survives and is explained", report.returncode == 0
          and "INCONCLUSIVE J01-E01 - page did not load" in report.stdout
          and "pass 1, fail 0, inconclusive 1" in report.stdout)
    evidence.write_text(json.dumps(rows[0]) + "\n[]\n")
    bad = run(evidence)
    check("bad evidence identifies the source line", bad.returncode == 2 and
          f"{evidence}:2:" in bad.stderr and "Traceback" not in bad.stderr)

sys.exit(0 if all(results) else 1)
