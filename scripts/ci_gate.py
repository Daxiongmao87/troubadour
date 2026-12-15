#!/usr/bin/env python3
"""ci_gate.py - fail on any failure that main does not already have.

    python3 scripts/ci_gate.py BASELINE [--fast RESULTS] [--browser RESULTS] [--bandit BANDIT_JSON]
    python3 scripts/ci_gate.py --observed [--fast ...] [--browser ...] [--bandit ...]

The merge rule while main is red: a pull request may not add a failure. Every
suite and Bandit finding that is clean on main must stay clean, and main's
failing suites must not fail worse. GitHub can only require a check to pass,
so the `CI no new failures` job runs this script and is the check to require.

BASELINE is `.github/ci-baseline.json` as it stands on the pull request's base
branch, never the pull request's own copy, so a pull request cannot widen it.
A pull request that fixes a failure removes its entry; once main is green the
file is empty and `CI ok` plus `static analysis` can be required directly.

What counts as worse, per suite (RESULTS is tests/run_all.py's results.json):
  * a suite not in the baseline exits non-zero or prints a FAIL line;
  * a baseline suite fails a check the baseline does not list for it, times out
    when the baseline says it ran, or passes fewer checks than the baseline's
    `min_pass` (a suite that stops early hides the checks after the stop).
Per Bandit finding: a finding whose (test id, file, code line) is not in the
baseline, or appears more often than the baseline allows. Line numbers are
left out on purpose so an edit elsewhere in the file does not move a finding.

--observed prints what this run saw in the baseline's own format, for
refreshing the file after main changes. Exit status: 0 no new failures,
1 new failures, 2 bad input (a results file is missing: the job that should
have written it did not finish, which is a failure, not a pass).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path


def suite_names(kind: str) -> list[str]:
    """The runner and regression check must agree on the tested checkout."""
    names = []
    for path in sorted((Path(__file__).resolve().parents[1] / "tests").glob("*.py")):
        if path.name.startswith(("_", ".")) or path.name in {"run_all.py", "journey_kit.py", "journey_report.py"}:
            continue
        if kind:
            src = path.read_text(encoding="utf-8", errors="replace")
            browser = "playwright" in src or "journey_kit" in src
            if browser != (kind == "browser"):
                continue
        names.append(path.name)
    return names


def valid_result(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    rc = item.get("rc")
    if type(rc) is not int and rc != "TIMEOUT":
        return False
    if any(type(item.get(k)) is not int or item[k] < 0 for k in ("pass", "fail", "skip")):
        return False
    # The runner counts every FAIL line but stores distinct normalized names.
    names = item.get("failed")
    return (isinstance(names, list) and all(isinstance(name, str) and name.strip() for name in names)
            and len(names) <= item["fail"] and bool(names) == bool(item["fail"]))


def load(path: str) -> dict:
    with open(path) as fh:
        return json.load(fh)


def check_name(raw: str) -> str:
    """A FAIL name without the measured values some suites print after it.

    ``cron digest stored important=0 [[]]`` and ``... got=(32768, 'default')``
    carry values that move between runs; the words before them name the check.
    Cut at the first bracket, parenthesis or brace, and at the first word that
    holds ``=``.
    """
    name = re.split(r"\s[\[({]|[\[({]", raw, maxsplit=1)[0]
    words = []
    for word in name.split():
        if "=" in word:
            break
        words.append(word)
    return " ".join(words)[:100] or raw[:100]


def suite_failures(entry: dict) -> set[str]:
    """Every failure a suite reported: its FAIL names, plus how it exited."""
    names = {check_name(n) for n in entry.get("failed") or []}
    if entry.get("rc") == 0 and not any(entry.get(key) for key in ("pass", "fail", "skip")):
        names.add("(no check output)")
    if entry.get("fail") and not names:
        names.add("(unnamed failure)")
    rc = entry.get("rc")
    if rc == "TIMEOUT":
        names.add("(timed out)")
    elif rc not in (0, None):
        names.add("(exited non-zero)")
    return names


def bandit_keys(report: dict) -> Counter:
    keys: Counter = Counter()
    for r in report.get("results", []):
        line = ""
        for raw in (r.get("code") or "").splitlines():
            m = re.match(r"\s*(\d+)\s?(.*)$", raw)
            if m and int(m.group(1)) == r.get("line_number"):
                line = m.group(2).strip()
                break
        keys[f'{r.get("test_id")}|{r.get("filename", "").removeprefix("./")}|{line}'] += 1
    return keys


def observed(runs: dict[str, dict], bandit: dict | None) -> dict:
    out: dict = {"suites": {}, "bandit": {}}
    for kind, res in runs.items():
        for name, entry in sorted(res.get("suites", {}).items()):
            fails = suite_failures(entry)
            if fails:
                out["suites"][name] = {"failed": sorted(fails), "min_pass": entry.get("pass", 0)}
    if bandit is not None:
        out["bandit"] = dict(sorted(bandit_keys(bandit).items()))
    return out


def compare(base: dict, runs: dict[str, dict], bandit: dict | None) -> list[str]:
    new: list[str] = []
    allowed = base.get("suites", {})
    for kind, res in runs.items():
        for name, entry in sorted(res.get("suites", {}).items()):
            fails = suite_failures(entry)
            known = allowed.get(name)
            if known is None:
                for f in sorted(fails):
                    new.append(f"{kind}: {name}: {f}")
                continue
            for f in sorted(fails - {check_name(n) for n in known.get("failed", [])}):
                new.append(f"{kind}: {name}: {f} (main does not fail this)")
            if entry.get("pass", 0) < known.get("min_pass", 0):
                new.append(f"{kind}: {name}: passed {entry.get('pass', 0)} checks, main passes "
                           f"{known['min_pass']} (the suite stopped early or lost checks)")
    if bandit is not None:
        limit = Counter(base.get("bandit", {}))
        for key, n in sorted(bandit_keys(bandit).items()):
            if n > limit.get(key, 0):
                new.append(f"bandit: {key} x{n} (main allows {limit.get(key, 0)})")
    return new


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("baseline", nargs="?")
    ap.add_argument("--sha")
    ap.add_argument("--fast")
    ap.add_argument("--browser")
    ap.add_argument("--bandit")
    ap.add_argument("--observed", action="store_true")
    a = ap.parse_args(argv)

    runs: dict[str, dict] = {}
    for kind in ("fast", "browser"):
        path = getattr(a, kind)
        if path is None:
            continue
        if not os.path.exists(path):
            print(f"::error::no {kind} results at {path}: the tests job did not finish")
            return 2
        try:
            report = runs[kind] = load(path)
        except (ValueError, OSError):
            print(f"::error::unreadable {kind} results")
            return 2
        if a.sha:
            if (not isinstance(report, dict) or report.get("sha") != a.sha
                    or report.get("kind") != kind or not isinstance(report.get("suites"), dict)):
                print(f"::error::mismatched {kind} results for this checkout")
                return 2
            expected = set(suite_names(kind))
            actual = set(report["suites"])
            if not expected or actual != expected:
                print(f"::error::{kind} suite mismatch: missing {sorted(expected - actual)!r}, "
                      f"unexpected {sorted(actual - expected)!r}")
                return 2
            for name, item in report["suites"].items():
                if not valid_result(item):
                    print(f"::error::invalid {kind} result for {name!r}")
                    return 2
    bandit = None
    if a.bandit is not None:
        if not os.path.exists(a.bandit):
            print(f"::error::no Bandit report at {a.bandit}")
            return 2
        bandit = load(a.bandit)

    if a.observed:
        print(json.dumps(observed(runs, bandit), indent=1))
        return 0
    if not a.baseline:
        ap.error("BASELINE is required unless --observed")

    base = load(a.baseline)
    new = compare(base, runs, bandit)
    seen = observed(runs, bandit)
    ran = {name for res in runs.values() for name in res.get("suites", {})}
    fixed = sorted((set(base.get("suites", {})) & ran) - set(seen["suites"]))
    if fixed:
        print("Fixed here (remove from .github/ci-baseline.json): " + ", ".join(fixed))
    if new:
        print(f"{len(new)} new failure(s) that main does not have:")
        for line in new:
            print("  " + line)
            print(f"::error::{line}")
        return 1
    print("No new failures. What this run saw, in baseline form:")
    print(json.dumps(seen, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
