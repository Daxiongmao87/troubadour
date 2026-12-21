"""scripts/ci_gate.py: the merge gate while main is red (issue #83).

A gate that only ever sees green proves nothing, so every rule gets a result
that must pass and one that must fail. Expected values, written first:
main's own failures pass; a new failing suite, a new FAIL name in a baseline
suite, a timeout, a suite that stops early and a new or repeated Bandit
finding each fail with the defect named; measured values after a FAIL name
do not make it new; a moved Bandit line does not either; a missing results
file is exit 2, never a pass; a fixed suite is reported as removable; and the
committed baseline is well-formed.
"""
from __future__ import annotations

import errno
import io
import json
import socket
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import ci_gate  # noqa: E402
import run_all  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
TMP = Path(tempfile.mkdtemp(prefix="ci-gate-"))

BASE = {
    "suites": {
        "test_red.py": {"failed": ["(exited non-zero)", "cron digest stored"], "min_pass": 10},
    },
    "bandit": {"B108|sandboxctl/x.py|tmp=\"/tmp/a\"": 1},
}


def check(name: str, ok: bool, detail: object = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail).replace(chr(10), ' | ')[:200]}")


def suite(rc=0, passed=10, failed=()):
    return {"rc": rc, "pass": passed, "fail": len(failed), "skip": 0, "failed": list(failed)}


def bandit(*findings):
    return {"results": [{"test_id": t, "filename": f, "line_number": n,
                         "code": f"{n - 1} before\n{n} {code}\n{n + 1} after\n"}
                        for t, f, n, code in findings]}


MAIN_BANDIT = bandit(("B108", "sandboxctl/x.py", 7, 'tmp="/tmp/a"'))


def run(fast: dict, bandit_report: dict | None = MAIN_BANDIT, baseline: dict = BASE) -> tuple[int, str]:
    paths = {}
    for name, data in (("baseline", baseline), ("fast", {"kind": "fast", "suites": fast}),
                       ("bandit", bandit_report)):
        if data is not None:
            paths[name] = TMP / f"{name}.json"
            paths[name].write_text(json.dumps(data))
    argv = [str(paths["baseline"]), "--fast", str(paths["fast"])]
    if "bandit" in paths:
        argv += ["--bandit", str(paths["bandit"])]
    out = io.StringIO()
    with redirect_stdout(out):
        code = ci_gate.main(argv)
    return code, out.getvalue()


def test_main_failures_pass() -> None:
    code, out = run({"test_red.py": suite(1, 10, ["cron digest stored important=0 [[]]"]),
                     "test_green.py": suite()})
    check("main's own failures pass the gate", code == 0, out[-200:])


def test_values_after_a_name_are_not_new() -> None:
    code, out = run({"test_red.py": suite(1, 12, ["cron digest stored important=3 [['x']]"])})
    check("a measured value after a FAIL name does not make it new", code == 0, out[-200:])
    check("check_name cuts brackets and key=value words",
          ci_gate.check_name("5c fills a chain got=(1, 'd') detected=2") == "5c fills a chain"
          and ci_gate.check_name('runs on the anchor [{"ok"') == "runs on the anchor",
          ci_gate.check_name("5c fills a chain got=(1, 'd') detected=2"))


def test_new_failures_fail() -> None:
    code, out = run({"test_red.py": suite(1, 10, ["cron digest stored"]),
                     "test_green.py": suite(1, 9, ["the button renders"])})
    check("a failure in a suite main passes fails the gate",
          code == 1 and "test_green.py: the button renders" in out, out[-200:])
    code, out = run({"test_red.py": suite(1, 10, ["cron digest stored", "a new check"])})
    check("a new FAIL name in a suite main already fails fails the gate",
          code == 1 and "a new check (main does not fail this)" in out, out[-200:])
    code, out = run({"test_red.py": suite("TIMEOUT", 10, [])})
    check("a timeout main does not have fails the gate", code == 1 and "(timed out)" in out,
          out[-200:])
    code, out = run({"test_red.py": suite(1, 3, ["cron digest stored"])})
    check("a red suite that passes fewer checks than on main fails the gate",
          code == 1 and "passed 3 checks, main passes 10" in out, out[-200:])
    code, out = run({"test_green.py": suite(2, 5, [])})
    check("a suite that exits non-zero without a FAIL line fails the gate",
          code == 1 and "test_green.py: (exited non-zero)" in out, out[-200:])


def test_bandit() -> None:
    moved = bandit(("B108", "sandboxctl/x.py", 40, 'tmp="/tmp/a"'))
    code, out = run({"test_green.py": suite()}, moved)
    check("a Bandit finding main has, on another line, passes", code == 0, out[-200:])
    twice = bandit(("B108", "sandboxctl/x.py", 7, 'tmp="/tmp/a"'),
                   ("B108", "sandboxctl/x.py", 9, 'tmp="/tmp/a"'))
    code, out = run({"test_green.py": suite()}, twice)
    check("a Bandit finding repeated more often than on main fails",
          code == 1 and "x2 (main allows 1)" in out, out[-200:])
    new = bandit(("B108", "sandboxctl/x.py", 7, 'tmp="/tmp/a"'),
                 ("B608", "server/y.py", 3, 'q = "SELECT " + t'))
    code, out = run({"test_green.py": suite()}, new)
    check("a new Bandit finding fails", code == 1 and "B608|server/y.py" in out, out[-200:])


def test_inputs() -> None:
    (TMP / "baseline.json").write_text(json.dumps(BASE))
    out = io.StringIO()
    with redirect_stdout(out):
        code = ci_gate.main([str(TMP / "baseline.json"), "--fast", str(TMP / "absent.json")])
    check("a missing results file is exit 2, not a pass", code == 2, out.getvalue()[-200:])
    code, out = run({"test_empty.py": suite(passed=0)})
    check("a silent zero exit is not evidence", code == 1, out[-200:])
    code, out = run({"test_clean.py": dict(suite(), fail=1)})
    check("a FAIL line without a name or nonzero exit still blocks", code == 1, out[-200:])
    code, out = run({"test_red.py": suite()})
    check("a fixed suite is reported as removable from the baseline",
          code == 0 and "Fixed here (remove from .github/ci-baseline.json): test_red.py" in out,
          out[-200:])


def test_evidence():
    fail = run_all.attempt_result(1, (2, 1, 0))
    passed = run_all.attempt_result(0, (3, 0, 0))
    flaky = run_all.suite_evidence([fail, passed])
    check("retry preserves both attempts", flaky == {"status": "flaky", "attempts": [fail, passed]}
          and fail["status"] == "fail" and passed["status"] == "pass")
    for rc, counts, status in [(0, (0, 0, 3), "not-run"), (0, (0, 0, 0), "inconclusive"),
                               ("TIMEOUT", (1, 0, 0), "inconclusive"), (0, (2, 1, 0), "fail")]:
        check(f"{rc} {counts} is {status}", run_all.attempt_result(rc, counts)["status"] == status)
    sha = "a" * 40
    baseline = TMP / "clean.json"
    baseline.write_text("{}")
    for kind in ("fast", "browser"):
        complete = {name: suite() for name in ci_gate.suite_names(kind)}
        first = next(iter(complete))

        def assert_report(label, patch, expected):
            report = dict({"sha": sha, "kind": kind, "suites": complete}, **patch)
            path = TMP / "report.json"
            path.write_text(json.dumps(report))
            with redirect_stdout(io.StringIO()):
                rc = ci_gate.main([str(baseline), "--" + kind, str(path), "--sha", sha])
            check(f"{kind} {label} returns {expected}", rc == expected)

        assert_report("complete group", {}, 0)
        assert_report("wrong commit", {"sha": "b" * 40}, 2)
        assert_report("wrong group", {"kind": "other"}, 2)
        assert_report("empty", {"suites": {}}, 2)
        assert_report("invented suite", {"suites": {"invented.py": suite()}}, 2)
        assert_report("extra suite", {"suites": {**complete, "extra.py": suite()}}, 2)
        missing = complete.copy()
        missing.pop(first)
        assert_report("missing suite", {"suites": missing}, 2)
        for label, item in [
            ("exit only", {"rc": 0}), ("missing exit", {k: v for k, v in suite().items() if k != "rc"}),
            ("boolean exit", suite(False)), ("bad exit", suite("0")),
            ("negative pass count", suite(passed=-1)), ("float skip", dict(suite(), skip=0.5)),
            ("boolean fail", dict(suite(), fail=True)), ("missing failure list", {k: v for k, v in suite().items() if k != "failed"}),
            ("bad names", suite(1, 0, [None])), ("inconsistent count", dict(suite(), failed=["bad"])),
        ]:
            assert_report(label, {"suites": {**complete, first: item}}, 2)
        assert_report("timeout", {"suites": {**complete, first: suite("TIMEOUT")}}, 1)
        assert_report("duplicate failure lines", {"suites": {
            **complete, first: dict(suite(1, 0, ["same"]), fail=2)}}, 1)


def test_runner() -> None:
    timeout = run_all.attempt_result("TIMEOUT", (1, 0, 0))
    fail = run_all.attempt_result(7, (0, 2, 0))
    silent = run_all.attempt_result(0, (0, 0, 0))
    skipped = run_all.attempt_result(0, (0, 0, 1))
    passed = run_all.attempt_result(0, (1, 0, 0))
    check("a failed retry supplies its own exit and counts", run_all.reported_attempt([timeout, fail]) == 1)
    check("empty retries preserve the last failure", run_all.reported_attempt([timeout, fail, skipped, silent]) == 1)
    check("a real pass supersedes a timeout", run_all.reported_attempt([timeout, passed]) == 1)
    if sys.platform == "win32":
        return
    # The fixture child holds a port even if only its parent is killed.
    script = TMP / "listener.py"
    script.write_text("""import socket, subprocess, sys, time
s = socket.socket()
s.bind(("127.0.0.1", 0))
s.listen()
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"], pass_fds=(s.fileno(),))
print(s.getsockname()[1], flush=True)
time.sleep(10)
""")
    with (TMP / "listener.log").open("w+") as log:
        rc = run_all.run_suite(script, None, log, 2)
        log.seek(0)
        port = int(log.readline())
    # wait() reaps the parent. A child killed by the same signal can
    # still be closing its copy of the listening socket. Allow a short
    # cleanup window, well below the child's ten-second lifetime.
    deadline = time.monotonic() + 1
    with socket.socket() as retry:
        while True:
            try:
                retry.bind(("127.0.0.1", port))
                break
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise
                if time.monotonic() >= deadline:
                    check("timeout releases the fixture port for retry", False, exc)
                    return
                time.sleep(0.01)
        check("timeout releases the fixture port for retry", rc == "TIMEOUT")


def test_committed_baseline() -> None:
    data = json.loads((ROOT / ".github" / "ci-baseline.json").read_text())
    shape = (isinstance(data.get("suites"), dict) and isinstance(data.get("bandit"), dict)
             and all(isinstance(v.get("failed"), list) and isinstance(v.get("min_pass"), int)
                     for v in data["suites"].values())
             and all(isinstance(n, int) and n > 0 for n in data["bandit"].values()))
    check("the committed .github/ci-baseline.json is well-formed", shape, sorted(data))


if __name__ == "__main__":
    for fn in (test_main_failures_pass, test_values_after_a_name_are_not_new,
               test_new_failures_fail, test_bandit, test_inputs, test_evidence, test_runner, test_committed_baseline):
        fn()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    sys.exit(1 if failed else 0)
