"""A CI job that concluded success is asked what its own suites did (#61).

`ci.yml` runs the suites with `RETRIES: "1"`, so a suite that fails and then passes
leaves the job green, and a suite the runner skipped leaves it greener still. Before
this the gate read that job's evidence only when the job had failed, which meant the
artifact could report anything at all on the way to a release: the green branch
appended "success" and never opened the file the job had just uploaded. Every world
here concludes success in both suite jobs, so the refusal a check observes can only
come from the artifact.

The rule these pin:

* a skipped check, a suite that passed only on the retry, a suite that did not pass
  and a suite that ran no checks are each refused, named per suite;
* what the evidence cannot answer at all - another commit, another kind, an inventory
  that is not this checkout's, a job that published nothing - refuses too, and cannot
  be waived, because there is then no suite name for an entry to speak to;
* a known-failures entry excuses its own named suites and nothing else, and an entry
  that excuses a green job's problem counts as used instead of as a stale entry;
* two runs of one commit are judged on their own artifacts, and a job re-run on
  attempt 2 cannot read what attempt 1 published.

Standard library only, no network: the same local stand-in as the other gate suites.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from _releasegate_kit import (RESULTS, SHA, SOON, OTHER, CI_RUN, check,
                              check_expectations_pinned, evidence_name, fail_job, green_api,
                              suite_jobs, wf_run, write_evidence, write_list, verdict)
import release_suites
from ci_gate import suite_names  # noqa: E402

entry = {"workflow": "CI", "check": "tests (no browser)", "reason": "flake",
         "expires": SOON, "issue": "#77"}


def faulted(kind, suite, mode):
    """A green world whose one artifact faults one named suite in one way.

    The suite is asserted to be in the kind's inventory first: `write_evidence` marks a
    name only if this checkout runs it, so an invented name would plant nothing and the
    check would pass with no fault in the world at all.
    """
    assert suite in suite_names(kind), f"{suite} is not a {kind} suite"
    api = green_api()
    write_evidence(kind, run=CI_RUN, store=api.store, **{mode: [suite]})
    return api


def rewrite(api, kind, body):
    """Replace one run's artifact with a body the gate has to judge as it stands."""
    path = api.store / str(CI_RUN) / evidence_name(kind)
    path.write_text(json.dumps(body))
    return path


def with_row(kind, suite, row):
    """A green world whose one artifact carries one suite's row exactly as given.

    `write_evidence` cannot express these shapes - it builds a whole report from passes -
    so the row is written verbatim here, which is the point: the gate is being asked about
    a row nobody would publish on purpose.
    """
    assert suite in suite_names(kind), f"{suite} is not a {kind} suite"
    api = green_api()
    write_evidence(kind, run=CI_RUN, store=api.store)
    path = api.store / str(CI_RUN) / evidence_name(kind)
    body = json.loads(path.read_text())
    path.write_text(json.dumps(dict(body, suites=dict(body["suites"], **{suite: row}))))
    return api


def blamed(out, needle) -> str:
    """The blocker lines a refusal actually printed, without the operator advice.

    Every refusal ends with the same paragraph about re-running a tag, so the tail of
    `out` says nothing about which rule fired; the line that names the suite does.
    """
    return " | ".join(line.strip() for line in out.splitlines() if needle in line)[:220]


def waived_row(row, suite="test_issue_drafting.py"):
    """A **failed** job's artifact carrying one suite's row verbatim, plus a waiver for it.

    The waiver path is the other half of the same rule: `failed_suites` is what an entry is
    checked against, so a history outside the runner's grammar has to be refused here too.
    An allowance pinned to evidence that could never be published excuses nothing real, and
    the release would go out on the strength of a row nobody ran.
    """
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    path = api.store / str(CI_RUN) / evidence_name("fast")
    body = json.loads(path.read_text())
    path.write_text(json.dumps(dict(body, suites=dict(body["suites"], **{suite: row}))))
    return api, str(write_list({"failures": [dict(entry, suites=[suite])]}))


def main() -> int:
    check_expectations_pinned()

    # --- what a green job can hide, per suite --------------------------------
    code, out, _ = verdict(faulted("fast", "chat_stop.py", "skipped"))
    check("a green suite job whose own evidence skipped a check is refused",
          code == 1 and "tests (no browser)" in out and "chat_stop.py skipped 1 check(s)" in out,
          blamed(out, "skipped"))

    code, out, _ = verdict(faulted("fast", "test_issue_drafting.py", "retried"))
    check("and a suite that passed only on the retry the runner allows is refused",
          code == 1 and "test_issue_drafting.py passed only on a retry" in out,
          blamed(out, "retry"))

    code, out, _ = verdict(faulted("browser", "test_owner_setup_ui.py", "skipped"))
    check("the browser job is held to the same rule as the other one",
          code == 1 and "tests (browser)" in out
          and "test_owner_setup_ui.py skipped 1 check(s)" in out, blamed(out, "skipped"))

    # --- what the evidence cannot answer at all ------------------------------
    # No suite name exists for these, so no entry can speak to them.
    api = green_api()
    write_evidence("fast", run=CI_RUN, store=api.store)
    keep = api.store / str(CI_RUN) / evidence_name("fast")
    rows = json.loads(keep.read_text())["suites"]
    rows.pop(next(iter(rows)))
    rewrite(api, "fast", {"sha": SHA, "kind": "fast", "suites": rows})
    code, out, _ = verdict(api)
    check("evidence whose inventory is not this checkout's refuses rather than "
          "scoring the suites it happens to list", code == 1 and "inventory" in out,
          blamed(out, "inventory"))

    api = green_api()
    write_evidence("fast", run=CI_RUN, store=api.store)
    rows = json.loads((api.store / str(CI_RUN) / evidence_name("fast")).read_text())["suites"]
    rewrite(api, "fast", {"sha": OTHER, "kind": "fast", "suites": rows})
    code, out, _ = verdict(api)
    check("and evidence for another commit refuses instead of carrying this one",
          code == 1 and "cannot be read" in out, blamed(out, "cannot be read"))

    # The other kind is published first: a withheld run that had published nothing at
    # all would refuse both jobs, and the check would read as one job's refusal while it
    # was the fixture forgetting the other one.
    api = green_api()
    write_evidence("browser", run=CI_RUN, store=api.store)
    api.withdraw("fast")
    code, out, _ = verdict(api)
    check("a green suite job that published no evidence refuses on its own",
          code == 1 and "tests (no browser)" in out and "could not download" in out
          and "evidence-browser" not in out, blamed(out, "download"))
    code, out, _ = verdict(api)
    check("and the artifact is not quietly published by a later read of the same run",
          code == 1 and "could not download" in out, blamed(out, "download"))

    # --- histories the runner cannot produce ---------------------------------
    # `run_all.py:279` enters a retry only on a nonzero exit, `RETRIES: "1"` in ci.yml caps
    # the list at two, and `attempt_result` never writes a `pass` with no passing check in
    # it. So a pass that is not last, a third attempt and a zero-check pass are not reports
    # about a suite at all - they are evidence that did not come from the runner. Each of
    # these published until three reviewers reproduced it (#61).
    good = {"rc": 0, "pass": 1, "fail": 0, "skip": 0, "status": "pass"}
    bad = {"rc": 1, "pass": 0, "fail": 1, "skip": 0, "status": "fail"}
    zero = {**good, "pass": 0}
    for label, row, why in (
            ("no final status at all", {"attempts": [dict(good)]}, "inconsistent final status"),
            ("a final status its attempts do not support",
             {"status": "fail", "attempts": [dict(good)]}, "inconsistent final status"),
            ("two passing attempts", {"status": "flaky", "attempts": [dict(good), dict(good)]},
             "retried after exit 0 on attempt 1"),
            ("a first attempt retried though it exited 0",
             {"status": "flaky", "attempts": [{**bad, "rc": 0}, dict(good)]},
             "retried after exit 0 on attempt 1"),
            ("three attempts under a single retry",
             {"status": "flaky", "attempts": [dict(bad), dict(bad), dict(good)]},
             "3 attempts, ci.yml retries once"),
            ("three failures no retry allows",
             {"status": "fail", "attempts": [dict(bad), dict(bad), dict(bad)]},
             "3 attempts, ci.yml retries once"),
            ("a passing attempt that ran no checks", {"status": "pass", "attempts": [dict(zero)]},
             "incomplete or inconsistent attempt 1"),
            ("a retry that ran no checks", {"status": "flaky", "attempts": [dict(bad), dict(zero)]},
             "incomplete or inconsistent attempt 2"),
            ("a second attempt with no counters in it",
             {"status": "pass", "attempts": [dict(good), {}]}, "invalid or timed-out attempt 2"),
            ("a failed second attempt under a flaky label",
             {"status": "flaky", "attempts": [dict(good), dict(bad)]},
             "retried after exit 0 on attempt 1")):
        code, out, _ = verdict(with_row("fast", "chat_stop.py", row))
        check(f"a green job is refused by a row carrying {label}",
              code == 1 and "chat_stop.py" in out and why in out, blamed(out, "chat_stop"))

    code, out, _ = verdict(with_row("fast", "chat_stop.py",
                                    {"status": "flaky",
                                     "attempts": [dict(bad), {**good, "skip": 1}]}))
    check("a check skipped on the retry rather than the first attempt is refused too",
          code == 1 and "chat_stop.py skipped 1 check(s)" in out, blamed(out, "chat_stop"))

    # A suite that failed both attempts cannot have been inside a job that concluded success:
    # `run_all.py` exits nonzero on any failed check or any nonzero suite exit. So this row is
    # a contradiction between a job and its own artifact, not a flake somebody promised to
    # fix, and an entry naming the suite must not buy it passage (bd4154, #61).
    failing = with_row("fast", "chat_stop.py",
                       {"status": "fail", "attempts": [dict(bad), dict(bad)]})
    code, out, _ = verdict(failing)
    check("a suite whose evidence ends in failure is refused as a contradiction, not a problem",
          code == 1 and "ended in failure inside a job that concluded success" in out,
          blamed(out, "chat_stop"))
    listed = str(write_list({"failures": [dict(entry, suites=["chat_stop.py"])]}))
    code, out, _ = verdict(failing, ["--known-failures", listed])
    check("and no waiver carries it, because an entry cannot promise to fix a failure its own "
          "job reports never happened", code == 1 and "cannot be read" in out,
          blamed(out, "cannot be read"))
    listed = str(write_list({"failures": [dict(entry, suites=["chat_stop.py"])]}))
    flaked = with_row("fast", "chat_stop.py",
                      {"status": "flaky", "attempts": [dict(bad), dict(good)]})
    code, out, _ = verdict(flaked, ["--known-failures", listed])
    check("while the flake a waiver was really written for - fail, then pass - still publishes",
          code == 0 and "1 accepted known failure" in out, out.strip()[-200:])

    # --- a malformed row must refuse, never crash --------------------------------
    # Both shapes below are foreign to the runner, but reading them carelessly raised KeyError
    # instead of refusing, and the gate reports a KeyError as a defect of its own inputs
    # (exit 2, "no re-run fixes this"): the operator is sent to the gate while the artifact
    # that actually misled everyone stays unexplained (#61, reproduced by both reviewers).
    counters = {"rc": 0, "pass": 1, "fail": 0, "skip": 0}
    for label, row in (
            ("an attempt with every counter but no status",
             {"status": "pass", "attempts": [dict(counters)]}),
            ("a final status missing from the row itself",
             {"attempts": [dict(good)]})):
        code, out, _ = verdict(with_row("fast", "chat_stop.py", row))
        check(f"a row carrying {label} is refused by name rather than crashing the gate",
              code == 1 and "THE GATE FAILED" not in out and "chat_stop.py" in out,
              blamed(out, "chat_stop") or out.strip()[-160:])
        listed = str(write_list({"failures": [dict(entry, suites=["chat_stop.py"])]}))
        code, out, _ = verdict(with_row("fast", "chat_stop.py", dict(row)),
                               ["--known-failures", listed])
        check(f"while a waiver is read against {label} it still refuses, still without a crash",
              code == 1 and "THE GATE FAILED" not in out and "chat_stop.py" in out,
              blamed(out, "chat_stop") or out.strip()[-160:])

    waived_api, waived_list = waived_row(
        {"status": "fail", "attempts": [{**counters, "rc": 1, "pass": 0, "fail": 1}]})
    code, out, _ = verdict(waived_api, ["--known-failures", waived_list])
    check("the waiver path reads a status-less attempt the same way, on the suite's name",
          code == 1 and "THE GATE FAILED" not in out
          and "test_issue_drafting.py: incomplete or inconsistent attempt 1" in out,
          blamed(out, "incomplete") or out.strip()[-160:])

    # --- the green path an honest release still takes ------------------------
    code, out, summary = verdict(green_api())
    check("a green job whose evidence says every suite passed first time still publishes",
          code == 0 and "OK:" in out, out.strip()[-200:])
    check("and the green line it reports is the one every earlier suite expects",
          "CI: success (run 11" in out and "CI: success (run 11" in summary, summary[-200:])

    # --- a named suite can still be waived, and only that suite --------------
    listed = str(write_list({"failures": [dict(entry, suites=["test_issue_drafting.py"])]}))
    code, out, _ = verdict(faulted("fast", "test_issue_drafting.py", "retried"),
                           ["--known-failures", listed])
    check("a retry the known-failures file names by suite is accepted, and the "
          "release publishes", code == 0 and "1 accepted known failure" in out, out.strip()[-220:])

    listed = str(write_list({"failures": [dict(entry, suites=["chat_stop.py"])]}))
    code, out, _ = verdict(faulted("fast", "test_issue_drafting.py", "retried"),
                           ["--known-failures", listed])
    check("an entry naming a different suite does not excuse the one that retried",
          code == 1 and "test_issue_drafting.py passed only on a retry" in out,
          out.strip()[-220:])

    # --- a waiver cannot excuse evidence the runner could not have written ----
    # `failed_suites` is where an entry is matched against the artifact, so the grammar the
    # green path enforces has to hold here too. An allowance pinned to a row nobody could
    # publish excuses nothing that actually happened, and the release would go out on the
    # strength of an attempt no runner wrote.
    for label, row, why in (
            ("two passing attempts", {"status": "flaky", "attempts": [dict(good), dict(good)]},
             "retried after exit 0 on attempt 1"),
            ("three attempts under a single retry",
             {"status": "fail", "attempts": [dict(bad)] * 3}, "3 attempts, ci.yml retries once"),
            ("a retry that ran no checks",
             {"status": "flaky", "attempts": [dict(bad), dict(zero)]},
             "incomplete or inconsistent attempt 2"),
            ("a second attempt with no counters in it",
             {"status": "pass", "attempts": [dict(good), {}]}, "invalid or timed-out attempt 2")):
        api, listed = waived_row(row)
        code, out, _ = verdict(api, ["--known-failures", listed])
        check(f"the waiver path is refused too by a row carrying {label}",
              code == 1 and "test_issue_drafting.py" in out and why in out, blamed(out, why))

    api, listed = waived_row({"status": "fail", "attempts": [dict(bad)]})
    code, out, _ = verdict(api, ["--known-failures", listed])
    check("while the honest failed row the waiver was written for still publishes",
          code == 0 and "1 accepted known failure" in out, out.strip()[-200:])

    # --- the bound these rules cite is the one CI actually runs ---------------
    # Two attempts is only a fact about this repo while ci.yml asks for one retry. If that
    # setting moves, a third attempt stops being impossible and this rule has to move with
    # it - so the file is read here rather than trusted from the ticket text.
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows"
                / "ci.yml").read_text(encoding="utf-8")
    check("ci.yml still runs the suites with a single retry, which is what makes a third "
          "attempt impossible", 'RETRIES: "1"' in workflow and release_suites.MAX_ATTEMPTS == 2,
          "MAX_ATTEMPTS=%d, ci.yml: %s"
          % (release_suites.MAX_ATTEMPTS,
             ", ".join(line.strip() for line in workflow.splitlines() if "RETRIES" in line)))

    # --- two runs of one commit, two answers ---------------------------------
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    api.runs.append(wf_run("CI", run_id=99, suite=990, event="workflow_dispatch"))
    api.checks += suite_jobs(990)
    code, out, _ = verdict(api)
    check("a newer green run of the same commit is judged on its own artifact, not "
          "the one the failed run published", code == 0 and "run 99" in out, out.strip()[-220:])

    # --- the attempt that published the artifact is the job's own ------------
    api = green_api()
    api.runs[0]["run_attempt"] = 2
    write_evidence("fast", run=CI_RUN, attempt=2, store=api.store)
    second = api.store / str(CI_RUN) / evidence_name("fast", 2)
    code, out, _ = verdict(api)
    check("a re-run whose job published on its own attempt publishes",
          code == 0 and second.exists(), out.strip()[-200:])
    second.unlink()
    write_evidence("fast", run=CI_RUN, attempt=1, store=api.store)
    code, out, _ = verdict(api)
    check("while the same job cannot borrow the evidence its first attempt left",
          code == 1 and "could not download" in out
          and (api.store / str(CI_RUN) / evidence_name("fast", 1)).exists(), out.strip()[-220:])
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
