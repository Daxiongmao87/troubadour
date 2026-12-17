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

from _releasegate_kit import (RESULTS, SHA, SOON, OTHER, CI_RUN, check,
                              check_expectations_pinned, evidence_name, fail_job, green_api,
                              suite_jobs, wf_run, write_evidence, write_list, verdict)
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

    # --- the rest of the row, not just the attempt the rule names -------------
    # A row can end in a failure, skip on its second attempt, carry an attempt with no
    # counters in it, or state a final status its own attempts do not support. All four
    # published while the rule read attempt one alone (#61, review round bd4154).
    good = {"rc": 0, "pass": 1, "fail": 0, "skip": 0, "status": "pass"}
    bad = {"rc": 1, "pass": 0, "fail": 1, "skip": 0, "status": "fail"}
    for label, row, why in (
            ("no final status at all", {"attempts": [dict(good)]}, "inconsistent final status"),
            ("a final status its attempts do not support",
             {"status": "fail", "attempts": [dict(good)]}, "inconsistent final status"),
            ("a second attempt that failed under a flaky label",
             {"status": "flaky", "attempts": [dict(bad), dict(bad)]}, "inconsistent final status"),
            ("a second attempt with no counters in it",
             {"status": "pass", "attempts": [dict(bad), {}]}, "invalid or timed-out attempt 2")):
        code, out, _ = verdict(with_row("fast", "chat_stop.py", row))
        check(f"a green job is refused by a row with {label}",
              code == 1 and "chat_stop.py" in out and why in out, blamed(out, "chat_stop"))

    code, out, _ = verdict(with_row("fast", "chat_stop.py",
                                    {"status": "flaky",
                                     "attempts": [dict(bad), {**good, "skip": 1}]}))
    check("a check skipped on the retry rather than the first attempt is refused too",
          code == 1 and "chat_stop.py skipped 1 check(s)" in out, blamed(out, "chat_stop"))

    listed = str(write_list({"failures": [dict(entry, suites=["chat_stop.py"])]}))
    for label, status, attempts in (
            ("second success", "flaky", [good, good]),
            ("success then failure", "fail", [good, bad]),
            ("extra retry", "flaky", [bad, bad, good]),
            ("failed final", "fail", [bad, bad]),
            ("empty retry", "flaky", [bad, {**good, "pass": 0}])):
        for args in ([], ["--known-failures", listed]):
            api = with_row("fast", "chat_stop.py", {"status": status, "attempts": attempts})
            code, out, _ = verdict(api, args)
            check(f"impossible green history {label}, listed={bool(args)}",
                  code == 1 and "chat_stop.py" in out, blamed(out, "chat_stop"))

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
