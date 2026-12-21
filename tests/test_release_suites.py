"""An accepted failure cannot excuse its neighbours (#505)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from _releasegate_kit import (SHA, SOON, CI_RUN, RESULTS, check, evidence_name,
                              green_api, fail_job, verdict, write_list)
from release_gate_list import validate_allowances

entry = {"workflow": "CI", "check": "tests (no browser)", "reason": "flake",
         "expires": SOON, "issue": "#77"}


def main():
    for suites in (None, [], ["*"], ["test_owner_setup_ui.py"], ["missing.py"],
                   ["test_issue_drafting.py"] * 2, ["test_issue_drafting.py", 1]):
        item = dict(entry, suites=suites) if suites is not None else entry
        check(f"reject bad suite selection {suites}", validate_allowances({"failures": [item]}, "x")[1])
    api = green_api()
    fail_job(api, 110, entry["check"])
    fail_job(api, 110, "CI ok")
    api.runs[0].update(conclusion="failure")
    def run(*suites):
        path = write_list({"failures": [dict(entry, suites=list(suites))]})
        return verdict(api, ["--known-failures", str(path)])
    code, out, _ = run("test_issue_drafting.py")
    check("only the failed suite plus its CI ok rollup", code == 0 and "test_issue_drafting.py" in out)
    fail_job(api, 110, "CI no new failures")
    check("both aggregates repeat the waived suite", run("test_issue_drafting.py")[0] == 0)
    aggregate = next(c for c in api.checks if c["name"] == "CI no new failures")
    for step in ("Lint and docs pass (they pass on main)", "Validate reports and check Bandit",
                 "No failure that main does not have"):
        aggregate["steps"] = [{"name": step, "conclusion": "failure"}]
        check(f"no aggregate waiver without successful validation: {step}", run("test_issue_drafting.py")[0] == 1)
    del aggregate["steps"]
    child = next(c for c in api.checks if c["name"] == entry["check"])
    child["conclusion"] = "success"
    check("aggregates alone cannot lift each other", verdict(api)[0] == 1)
    child["conclusion"] = "failure"
    check("another suite cannot substitute", run("chat_stop.py")[0] != 0)
    check("stale suite alongside a real failure", run("test_issue_drafting.py", "chat_stop.py")[0] != 0)
    artifact = api.store / str(CI_RUN) / evidence_name("fast")
    saved = artifact.read_bytes()
    artifact.unlink()
    check("missing download refuses", run("test_issue_drafting.py")[0] != 0)
    artifact.write_text("{")
    check("unreadable artifact refuses", run("test_issue_drafting.py")[0] != 0)
    artifact.write_bytes(b'{"sha":"wrong",' + saved[1:])
    check("duplicate evidence field refuses", run("test_issue_drafting.py")[0] != 0)
    artifact.write_bytes(saved)
    api.runs[0]["run_attempt"] = 2
    check("an earlier attempt cannot substitute", run("test_issue_drafting.py")[0] != 0)
    api.runs[0]["run_attempt"] = 1
    fail_job(api, 110, "lint")
    check("no unrelated failing job lifted", run("test_issue_drafting.py")[0] != 0)
    from release_suites import verify
    def infra(*args):
        return {"jobs": [{"name": entry["check"], "head_sha": SHA, "conclusion": "failure",
                          "run_attempt": 1,
                          "steps": [{"name": "setup", "conclusion": "failure"}]}]}
    try:
        verify(infra, "octo/troubadour", SHA, api.runs[0], entry["check"], entry)
    except ValueError as exc:
        check("failed setup refused", "outside" in str(exc))
    else:
        check("failed setup refused", False)
    from release_suites import failed_suites, notes
    from ci_gate import suite_names
    good = {"rc": 0, "pass": 1, "fail": 0, "skip": 0, "status": "pass"}
    bad = dict(good, rc=1, fail=1, status="fail")
    rows = {n: {"status": "pass", "attempts": [good]} for n in suite_names("fast")}
    rows["chat_stop.py"] = {"status": "fail", "attempts": [bad]}
    rows["chat_mgmt.py"] = {"status": "flaky", "attempts": [bad, good]}
    report = {"sha": SHA, "kind": "fast", "suites": rows}
    check("both failures count including recovery", failed_suites(report, SHA, "fast") ==
          {"chat_stop.py", "chat_mgmt.py"})
    for label, data in (("foreign", dict(report, sha="0"*40)), ("wrong job", dict(report, kind="browser")),
                        ("partial", dict(report, suites={})), ("missing", None)):
        try:
            failed_suites(data, SHA, "fast")
        except ValueError:
            check(label, True)
        else:
            check(label, False)
    for key, value in (("skip", 1), ("rc", "TIMEOUT"), ("status", "pass"), ("fail", 0)):
        broken = dict(rows, **{"chat_stop.py": {"status": "fail", "attempts": [{**bad, key: value}]}})
        try:
            failed_suites(dict(report, suites=broken), SHA, "fast")
        except ValueError:
            check(f"reject {key}", True)
        else:
            check(f"reject {key}", False)
    note = notes([dict(entry, suites=["chat_stop.py"])])
    check("notes list suite issue expiry and reason", all(x in note for x in ("chat", "#77", SOON, "flake")))
    check("empty default adds nothing", notes([]) == "")
    return int(any(not ok for _, ok in RESULTS))


if __name__ == "__main__":
    sys.exit(main())
