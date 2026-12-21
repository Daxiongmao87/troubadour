"""The rules the second review of #76 found unpinned, each checked until it bites.

The regression assertions below share fixtures with test_release_ci_gate.py
through _releasegate_kit.py. Earlier mutation logs were local to their runs.

What it pins, and why each one was a hole:

* a job that reported badly *inside a run that concluded success* - the shape a
  `continue-on-error: true` job produces - blocks, and only a committed
  known-failures entry lifts it;
* a run whose failing jobs were all waived is still asked which push jobs ran -
  a `skipped` job behind an `if:` on the waiver path was the exact untraceable
  waiver the gap check exists to close;
* the newest run of the commit decides, and a pull request run never does: a
  newer green run replaces the failed one the recovery told the operator to
  start, and a newer failed one is not cleared by an older green push run;
* a redirect the gate has refused by policy refuses at once, at the shipped
  default wait rather than only at 0, and says it will not send the token
  there - proven by the request count on the stand-in, not by the message text;
* `push_jobs` reads both directions of a pull-request `if:` (a `!=` guard keeps
  the job on a push) and does not read step-level `if:` lines as job conditions;
* a workflow file the local lookup cannot resolve - missing, or named with
  quotes the API does not echo - blocks the run it was asked about instead of
  becoming a note;
* the job summary carries the next step under a refusal and says "accepted
  known failure" in the verdict of a waived pass, because the summary is the
  first thing a person reads at release time;
* the missing-run refusal names the workflow's own file, so the next
  `gh workflow run` targets the workflow that is actually missing.

Standard library only, and no network: the same fake fetch and local stand-in
API as the main suite.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import time
import urllib.error
from contextlib import redirect_stdout

from _releasegate_kit import (  # noqa: F401
    CI_JOBS, OTHER, QUIET, REPO, RESULTS, ROOT, SHA, SUMMARY_IDS, TMP,
    RedirectHandler, check_expectations_pinned,
    ThreadingHTTPServer, check, cli, fail_job, gate_command, green_api, job,
    private_summary,
    suite_jobs, verdict, wf_run, write_list,
    Clock, FakeAPI, GoingGreen, SOON,
)
import release_ci_gate as gate_mod
import release_gate_api as api_mod  # noqa: E402
import release_gate_list as list_mod  # noqa: E402

WORKFLOWS = gate_mod.WORKFLOWS_DIR
# A waivable job on purpose: `static analysis`, `secrets`, `dependencies` and
# `dependency review` are non-waivable (review round 13), so the fixture that
# proves a waiver lifts a badly-reported job has to name a CI job.
ENTRY = {"check": "tests (no browser)", "workflow": "CI",
         "reason": "flake accepted while #77 is open", "issue": "#77", "suites": ["test_issue_drafting.py"], "expires": SOON}
CI_ENTRY = {"check": "tests (no browser)", "workflow": "CI",
            "reason": "flake", "issue": "#77", "suites": ["test_issue_drafting.py"], "expires": SOON}
CI_BROWSER_ENTRY = {"check": "tests (browser)", "workflow": "CI",
                    "reason": "flake", "issue": "#77", "suites": ["test_owner_setup_ui.py"], "expires": SOON}


def main() -> int:
    # --- a job that reported badly inside a run that concluded success --------
    # `continue-on-error: true` on one job leaves the roll-up green with the job
    # failing. Before this round the gate printed "Security: success" and
    # published: one line in security.yml would have turned a red Bandit run
    # into a green release with nothing recorded anywhere.
    api = green_api()
    fail_job(api, 110, "tests (no browser)")       # the run still concludes success
    code, out, _ = verdict(api)
    check("a job that reported failure inside a run that concluded success refuses",
          code == 1 and 'job "tests (no browser)" concluded failure inside a run that '
          'concluded success' in out and "the roll-up is not the job's answer" in out,
          out.strip()[-300:])
    check("and the refusal names the continue-on-error shape it catches",
          "continue-on-error" in out
          and "gh run rerun" in out and "next:" in out, out.strip()[-300:])

    # A committed entry lifts it like any other accepted failure, and the verdict
    # says so: a waived pass never opens with a plain "succeeded on this commit".
    code, out, summary = verdict(api, ["--known-failures", str(write_list({"failures": [ENTRY]}))])
    check("an entry lifts a badly-reported job of a green run, and the verdict counts it",
          code == 0 and "with 1 accepted known failure" in out, out.strip()[-300:])
    check("the job summary labels the waived row, and its verdict says the same",
          "- accepted CI: job" in summary
          and "Gate passed with 1 accepted known failure" in summary
          and "publishing may proceed" in summary
          and "succeeded on this commit" not in summary, summary[-400:])

    # --- the waiver path is asked which push jobs ran --------------------------
    # A waived failure run that published without the gap check is the hazard the
    # gap message names: a `static analysis` hidden behind an `if:` reports
    # skipped, lands in neither the failures nor a gap, and the accepted-failure
    # path prints "every failing job accepted" while Bandit never ran.
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    for reported in api.checks:
        if reported["check_suite"]["id"] == 110 and reported["name"] == "CI ok":
            reported.update(conclusion="skipped")
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [CI_ENTRY], 0, 1,
                               say=QUIET, workflow_dir=WORKFLOWS)
    check("a failed prerequisite leaves the downstream skip blocking the commit",
          any('job "CI ok" was skipped' in d for d in result.blocked)
          and not result.defects, (result.defects, result.blocked))
    check("and the waived job is still recorded as accepted beside the blocker",
          any("tests (no browser)" in a for a in result.accepted), result.accepted)

    # With every push job accounted for, the waived run publishes - and the line
    # it prints says the conclusion was bad and only the waivers carried it.
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [CI_ENTRY], 0, 1,
                               say=QUIET, workflow_dir=WORKFLOWS)
    check("a waived failure run with every push job accounted for publishes",
          not result.blocked and any("every failing job accepted" in ln
                                     for ln in result.waived),
          (result.blocked, result.waived))

    # --- the newest run of the commit decides ---------------------------------
    # The recovery prints `gh workflow run ...`, which is a workflow_dispatch run.
    # If an older push run is preferred whatever its conclusion, the run the
    # operator just started can never satisfy the gate; and a newer failed run
    # must not be cleared by the older green one it replaces.
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    api.runs.append(wf_run("CI", run_id=99, suite=990, event="workflow_dispatch"))
    api.checks += suite_jobs(990)
    code, out, _ = verdict(api)
    check("a newer green run of the same commit replaces the failed one it supersedes",
          code == 0 and "CI: success (run 99" in out, out.strip()[-300:])

    api = green_api()
    api.runs.append(wf_run("CI", run_id=99, suite=990, event="workflow_dispatch",
                           conclusion="failure"))
    code, out, _ = verdict(api)
    check("a newer failed run of the same commit is not cleared by the older green push run",
          code == 1 and "run 99 concluded failure" in out, out.strip()[-300:])

    api = green_api()
    api.runs.append(wf_run("CI", run_id=99, suite=990, event="pull_request",
                           conclusion="failure"))
    code, out, _ = verdict(api)
    check("and a pull request run never stands in for the merge, newest or not",
          code == 0 and "run 99" not in out, out.strip()[-300:])

    # --- a policy refusal ends the wait at once, at the shipped wait ----------
    # The redirect the token may not be sent to cannot become acceptable on a
    # re-read; with the shipped default --wait-minutes 60 the old code polled the
    # full hour before refusing, and said "could not be read" rather than "I will
    # not send the token there".
    before = RedirectHandler.served
    server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        started = time.monotonic()
        proc = subprocess.run(
            gate_command(f"http://127.0.0.1:{server.server_address[1]}",
                         ["--wait-minutes", "60", "--interval-seconds", "1"]),
            capture_output=True, text=True,
            env={**os.environ, "GITHUB_TOKEN": "", "GH_TOKEN": "",
                 "GITHUB_ACTIONS": "false",
                 "GITHUB_STEP_SUMMARY": str(TMP / f"redirect-default-{next(SUMMARY_IDS)}")})
        elapsed = time.monotonic() - started
        code, out = proc.returncode, proc.stdout + proc.stderr
    finally:
        server.shutdown()
        server.server_close()
    check("a redirect refused by policy ends the wait at once, not after 60 minutes",
          code == 1 and elapsed < 30 and "re-reading" not in out
          and "refusing to follow a redirect" in out
          and "not an https API root" in out,
          (code, round(elapsed, 1), out.strip()[-200:]))
    check("and the stand-in served exactly the one request, never the redirect target",
          RedirectHandler.served - before == 1, RedirectHandler.served - before)

    # The statement the redirect test's name makes, checked directly: the hop is
    # refused by the handler itself, without any request being sent.
    def _req(url):
        # Enough of a request for both the policy rules and urllib's own
        # redirect_request, which reads these four attributes.
        class _Req:
            full_url = url
            headers: dict = {}
            origin_req_host = "127.0.0.1"
            def get_method(self):
                return "GET"
        return _Req()
    try:
        gate_mod.CheckedRedirects("https://api.github.com").redirect_request(
            _req("https://api.github.com/repos/octo/troubadour/actions/runs"),
            None, 302, "", None, "http://example.invalid/stolen")
        refused = False
    except urllib.error.URLError:
        refused = True
    check("CheckedRedirects refuses a hop to a host the token may not be sent to",
          refused, "no URLError raised")
    # The same root, the same hop, https instead of http: the scheme alone was
    # never the whole rule - urllib rebuilds the request from the original
    # headers on every hop, so a hop to another https host could carry the
    # Bearer token out of the runner (review round 5).
    try:
        gate_mod.CheckedRedirects("https://api.github.com").redirect_request(
            _req("https://api.github.com/repos/octo/troubadour/actions/runs"),
            None, 302, "", None, "https://elsewhere.example/runs")
        refused_https = False
    except urllib.error.URLError as exc:
        refused_https = "another host" in str(exc)
    check("and a hop to another https host is refused too, not just a downgrade",
          refused_https, "the https-to-https hop was followed")
    # A relative Location on an Enterprise endpoint under a subpath joins onto
    # the request URL before it is judged, so it is not refused as "not a root".
    try:
        gate_mod.CheckedRedirects("https://github.example.com/api/v3").redirect_request(
            _req("https://github.example.com/api/v3/repos/octo/troubadour/actions/runs"),
            None, 302, "", None, "/api/v3/repos/octo/troubadour/actions/runs")
        followed = True
    except api_mod.RefusedRedirect:
        followed = False   # the gate's policy refused a legitimate hop
    except ValueError:
        # urllib's own redirect_request cannot build a Request from a raw
        # relative Location in this synthetic call - the opener joins it onto
        # the request URL before calling redirect_request in real use. What
        # this check is about is that the policy let the hop through.
        followed = True
    check("and a relative hop on the same root under a subpath is followed, not refused",
          followed, "a legitimate GHES redirect was refused")
    # A genuine transport failure stays on the retried path: a status-0 error
    # with no retry-after is a DNS blip, not a policy refusal.
    check("and a transport error without a policy marker is not permanent",
          not gate_mod.ApiError("dns blip").permanent, "status-0 errors retry")

    # --- push_jobs reads both directions of a pull-request `if:` --------------
    syn = gate_mod.push_jobs([
        "on: push", "jobs:",
        "  a:", "    name: a", "    if: github.event_name != 'pull_request'",
        "  b:", "    name: b", "    if: github.event_name == 'pull_request'",
        "  c:", "    name: c",
        "    steps:",
        "      - name: a step that only runs on a pull request",
        "        if: github.event_name == 'pull_request'",
        "  d:", "    name: d",
        "    if: github.event_name == 'push' || github.event_name == 'pull_request'",
    ])
    check("push_jobs expects the job guarded to run off a pull request, the OR-ed one, "
          "and the unguarded one, and not the pull-request-only one",
          syn == ["a", "c", "d"], syn)
    # Both required workflows' push-job lists, pinned once in the kit beside the
    # parser that derives them (review round 10) rather than as a literal here
    # and another there: adding a job to a required workflow now means editing
    # one pair of literals, not widening duplicated copies.
    check_expectations_pinned()

    # --- a workflow file the local lookup cannot resolve blocks ---------------
    qdir = TMP / f"quoted-workflows-{next(SUMMARY_IDS)}"
    qdir.mkdir()
    (qdir / "ci.yml").write_text('name: "CI"\njobs:\n  lint:\n    name: lint\n'
                                 "    runs-on: ubuntu-24.04\n")
    found = gate_mod._workflow_file(str(qdir), "CI")
    check("a workflow whose name is quoted locally still matches the name the API reports",
          found is not None and gate_mod.push_jobs(found[1]) == ["lint"], found)

    # Review round 13: a YAML inline comment on the workflow's own `name:` is a
    # second spelling of the same trap - the raw-line comparison read
    # `name: CI  # gates main` as a name the API never reports, so job coverage
    # and --lint-required would refuse every tag over one comment character.
    cdir = TMP / f"commented-workflows-{next(SUMMARY_IDS)}"
    cdir.mkdir()
    (cdir / "ci.yml").write_text("name: CI  # gates main\njobs:\n  lint:\n    name: lint\n")
    found = gate_mod._workflow_file(str(cdir), "CI")
    check("a workflow `name:` carrying an inline comment still matches the name "
          "GitHub reports, so a comment cannot refuse every tag",
          found is not None and gate_mod.push_jobs(found[1]) == ["lint"], found)
    check("and name_claims reads the same value, so the collision check sees the "
          "name the lookup matches",
          gate_mod.name_claims(str(cdir)) == {"CI": ["ci.yml"]},
          gate_mod.name_claims(str(cdir)))

    result = gate_mod.run_gate(green_api(), REPO, SHA, ["CI", "Security"], [], 0, 1,
                               say=QUIET, workflow_dir=str(TMP / "no-such-workflows"))
    check("an unreadable workflows directory blocks a green commit instead of noting it",
          any("holds no file naming it" in b for b in result.defects), result.defects)

    empty = TMP / f"empty-workflows-{next(SUMMARY_IDS)}"
    empty.mkdir()
    (empty / "ci.yml").write_text("name: CI\njobs:\n")
    gaps = gate_mod.job_expectation_problems(str(empty), "CI", 1)
    check("a workflow file with no job blocks at all refuses rather than noting",
          any("no job names" in g for g in gaps), gaps)
    # The hole this closes: a job declared without its own `name:` used to drop
    # out of the expectation set entirely, so one named job elsewhere masked it
    # and a job an `if:` took off a push left no trace. GitHub reports such a
    # job under its key, so the expectation must follow.
    keyless = TMP / f"keyless-workflows-{next(SUMMARY_IDS)}"
    keyless.mkdir()
    (keyless / "ci.yml").write_text("name: CI\njobs:\n  lint:\n    name: lint\n"
                                    "  sneaky:\n    runs-on: ubuntu-24.04\n"
                                    "    if: github.event_name == 'manual'\n")
    check("a job with no `name:` of its own is expected under its key, not skipped",
          gate_mod.push_jobs((keyless / "ci.yml").read_text().splitlines())
          == ["lint", "sneaky"],
          gate_mod.push_jobs((keyless / "ci.yml").read_text().splitlines()))
    # A comment below `jobs:` is not a top-level key: it used to end the jobs
    # block and silently drop every job beneath it from the expectation.
    commented = TMP / f"commented-workflows-{next(SUMMARY_IDS)}"
    commented.mkdir()
    (commented / "ci.yml").write_text("name: CI\njobs:\n  lint:\n    name: lint\n"
                                      "  # TODO: re-enable bandit\n"
                                      "  security:\n    name: security\n")
    check("a comment under `jobs:` does not end the jobs block",
          gate_mod.push_jobs((commented / "ci.yml").read_text().splitlines())
          == ["lint", "security"],
          gate_mod.push_jobs((commented / "ci.yml").read_text().splitlines()))
    # A shape this parser cannot read is a refusal, not narrower coverage.
    weird = TMP / f"weird-workflows-{next(SUMMARY_IDS)}"
    weird.mkdir()
    (weird / "ci.yml").write_text("name: CI\njobs:\n  lint:\n    name: lint\n"
                                  "  - not-a-key:\n")
    check("an unreadable line under `jobs:` refuses instead of narrowing coverage",
          any("could not all be read" in g for g in
              gate_mod.job_expectation_problems(str(weird), "CI", 1)),
          gate_mod.job_expectation_problems(str(weird), "CI", 1))
    # A templated job name can never equal a reported check name, so a required
    # workflow carrying one refuses rather than claiming coverage it cannot have.
    templated = TMP / f"templated-workflows-{next(SUMMARY_IDS)}"
    templated.mkdir()
    (templated / "codeql.yml").write_text("name: CodeQL\njobs:\n"
                                          "  analyze:\n    name: Analyze (${{ matrix.language }})\n")
    check("a job whose name is a template expression refuses, not silently unmatched",
          any("template expression" in g for g in
              gate_mod.job_expectation_problems(str(templated), "CodeQL", 1)),
          gate_mod.job_expectation_problems(str(templated), "CodeQL", 1))

    # --- the summary carries the next step under a refusal --------------------
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    code, out, summary = verdict(api)
    check("the job summary carries the next step too, aimed at the summary's own layout",
          code == 1 and "**next:**" in summary
          and "the blocking checks above" in summary
          and "gh run rerun" in summary, summary[-300:])
    check("and the direction it names is the one the summary renders: the blocked "
          "rows above the next-step paragraph",
          code == 1 and "- **blocked**" in summary
          and summary.index("- **blocked**") < summary.index("**next:**"),
          summary[-300:])

    # --- the missing-run refusal names the file the next command must use -----
    api = green_api()
    api.runs = [api.runs[0]]                       # Security never reported
    code, out, _ = verdict(api)
    check("the missing-run refusal names the workflow's own file, so `gh workflow run` "
          "targets the workflow that is actually missing",
          code == 1 and "gh workflow run security.yml" in out, out.strip()[-300:])
    check("and the recovery no longer hardcodes ci.yml for every blocker",
          "the workflow file that blocker names" in out, out.strip()[-300:])

    # --- round 8: the reading half's fail-closed edges -------------------------
    # An `||` with a term this reader cannot judge - `github.actor ==
    # 'dependabot[bot]'` - still admits a push, so the job stays expected. The
    # expression language is deliberately not parsed; the rule is that an
    # unrelated workflow edit can only widen the questions asked, never narrow
    # them (a job never asked about is the waiver this check exists to find).
    or_actor = TMP / f"or-actor-workflows-{next(SUMMARY_IDS)}"
    or_actor.mkdir()
    (or_actor / "ci.yml").write_text(
        "name: CI\njobs:\n  a:\n    name: a\n"
        "    if: github.event_name == 'pull_request' || github.actor == 'dependabot[bot]'\n")
    check("an `||` with a non-event term keeps the job expected on a push, because a job "
          "never asked about is the waiver the check exists to find",
          gate_mod.push_jobs((or_actor / "ci.yml").read_text().splitlines()) == ["a"],
          gate_mod.push_jobs((or_actor / "ci.yml").read_text().splitlines()))
    # A job-level `name:` carries the two YAML spellings the API does not echo -
    # quotes and a trailing inline comment - and is stripped the same way the
    # workflow's own `name:` is: one quote character must not become a job that
    # "never reported" on every tag, with a message pointing at an `if:` waiver.
    quoted_jobs = TMP / f"quoted-job-names-{next(SUMMARY_IDS)}"
    quoted_jobs.mkdir()
    (quoted_jobs / "security.yml").write_text(
        'name: Security\njobs:\n  a:\n    name: "static analysis"\n'
        "  b:\n    name: lint  # the merge gate\n  c:\n    name: plain\n")
    check("a job `name:` with quotes or a trailing inline comment reads as the name the "
          "API reports, so a formatting edit cannot wedge every tag",
          gate_mod.push_jobs((quoted_jobs / "security.yml").read_text().splitlines())
          == ["static analysis", "lint", "plain"],
          gate_mod.push_jobs((quoted_jobs / "security.yml").read_text().splitlines()))

    # --- round 8: `check` and `workflow` are collapsed like every other value --
    # A stale-waiver blocker prints the entry's `check` back verbatim into the log
    # and the job summary, so a newline or control character in one would split or
    # reflow the audit line (CWE-117): a forged `::error::` line in the Actions log,
    # or a heading inside one summary bullet.
    evil = {"check": "tests (no browser)\n::error::published anyway\n## gate approved",
            "workflow": "CI", "reason": "r", "issue": "#77", "suites": ["test_issue_drafting.py"], "expires": SOON}
    allowances, _ = gate_mod.validate_allowances({"failures": [evil]}, "list.json")
    check("an entry's `check` is collapsed at validation, so nothing downstream prints "
          "a newline it carries",
          allowances and "\n" not in allowances[0]["check"], allowances)
    problems = gate_mod.validate_allowances(
        {"failures": [{"check": "c", "workflow": "CI", "reason": "r", "issue": "#77", "suites": ["test_issue_drafting.py"], "expires": SOON,
                       "bad\nkey": "x"}]}, "list.json")[1]
    check("and an unknown key is collapsed into the problem line like every other "
          "value from the committed file",
          problems and all("\n" not in pr for pr in problems), problems)
    code, out, summary = verdict(green_api(),
                                 ["--known-failures", str(write_list({"failures": [evil]}))])
    log_lines = out.splitlines()
    check("a stale entry whose `check` carries a newline forges no log line and no "
          "summary heading: the refusal is one bullet per blocker, as promised",
          code == 2
          and "only the fast and browser" in out
          and not any(ln.startswith("::") for ln in log_lines)
          and not any(ln.startswith("## gate approved") for ln in summary.splitlines())
          and all(ln.startswith("## Release gate") or not ln.startswith("## ")
                  for ln in summary.splitlines()),
          (log_lines[-3:], summary[-300:]))

    # --- round 8: the recovery prose follows the blocker class -----------------
    # A re-run route is only true for a refusal of the commit. A refusal of the
    # gate's own inputs is cleared by fixing or reverting the gate on main and
    # cutting a new tag, and sending that operator to `gh run rerun` makes them
    # reproduce the identical refusal (CONTRIBUTING.md, gate defects).
    stale_list = write_list({"failures": [CI_BROWSER_ENTRY]})
    code, out, summary = verdict(green_api(), ["--known-failures", str(stale_list)])
    check("a waiver that matches nothing alone refuses with the no-re-run tail, and "
          "the summary routes the same way",
          code == 1 and "no re-run fixes this refusal" in out
          and "cut a new tag" in out and "gh run rerun" not in out
          and "no re-run fixes this refusal" in summary
          and "gh run rerun" not in summary, out.strip()[-400:])
    commit_api = green_api()
    commit_api.runs[0].update(conclusion="failure")
    fail_job(commit_api, 110, "tests (no browser)")
    code, out, summary = verdict(commit_api)
    check("a refusal of the commit alone still offers the re-run route",
          code == 1 and "next: make the blocking checks above pass for this commit" in out
          and "gh run rerun" in out and "no re-run fixes" not in out, out.strip()[-400:])
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    code, out, summary = verdict(api, ["--known-failures", str(stale_list)])
    check("and a mixed refusal offers the re-run route plus the note that part of the "
          "list is not re-runnable, in both channels",
          code == 1
          and "next: make the blocking checks above pass for this commit" in out
          and "note: some of the blockers above are defects" in out
          and "**note:**" in summary, (out.strip()[-400:], summary[-300:]))

    # --- round 8: the waived roll-up is labelled, not `ok` ---------------------
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    code, out, summary = verdict(api, ["--known-failures", str(write_list({"failures": [CI_ENTRY]}))])
    check("a roll-up carried by waivers alone is labelled `waived`, not `ok`, in the "
          "log and the summary, because `ok` beside its own reason contradicts the "
          "one audit view a human reads at release time",
          code == 0
          and any(ln.startswith("  waived ") and "run 11 concluded failure" in ln
                  for ln in out.splitlines())
          and any(ln.startswith("- waived CI: run 11") for ln in summary.splitlines()),
          (out.strip()[-300:], summary[-300:]))

    # --- round 8: the not-waited-on note makes no positional claim --------------
    # One string feeds the log and the summary, whose layouts differ: the row it
    # explains sits above the blocker in one channel and below in the other, so
    # the note names the fact, not a direction.
    check("the not-waited-on note claims nothing about where the reader's other rows "
          "sit",
          "above" not in gate_mod.UNWAITED and "below" not in gate_mod.UNWAITED
          and "not waited on" in gate_mod.UNWAITED, gate_mod.UNWAITED)

    # --- round 8: the workflow lookup is cwd-independent -----------------------
    check("WORKFLOWS_DIR is resolved from the module's own location, so the "
          "job-coverage check reads this repository's workflows from any working "
          "directory a future step happens to run the gate from",
          os.path.realpath(gate_mod.WORKFLOWS_DIR)
          == os.path.realpath(str(ROOT / ".github" / "workflows")), gate_mod.WORKFLOWS_DIR)
    code, out, _ = cli(green_api(), cwd=str(TMP))
    check("and the script run as a command from another working directory still passes "
          "a green commit, because the lookup is resolved from the script, not the cwd",
          code == 0 and "passed CI, Security" in out, out.strip()[-300:])

    # --- round 9: a defect or a stale waiver ends the wait, not the deadline --
    # Waiting out a settled refusal for the full --wait-minutes held the release
    # job (a fast-tracked security patch included) for an hour on a refusal no
    # re-run clears. A defect of the gate's inputs now returns at once, and the
    # unfinished rows are still reported, marked as not waited on.
    clock = Clock()
    api = FakeAPI(runs=[wf_run("CI", run_id=11, suite=110, status="in_progress",
                               conclusion=None)],
                  workflows=("CI", "CodeQL"))
    res = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                            sleep=clock.sleep, clock=clock.now, say=QUIET,
                            workflow_dir=WORKFLOWS)
    check("a required name nothing defines ends the wait at once, without sleeping, "
          "even with a run still going",
          any("no workflow named `Security`" in d for d in res.defects)
          and clock.slept == [] and not res.blocked,
          (res.defects, clock.slept))
    check("and the run that was still going is reported, marked as not waited on",
          len(res.pending) == 1 and res.pending[0].endswith(gate_mod.UNWAITED),
          res.pending)
    clock = Clock()
    api = FakeAPI(runs=[wf_run("CI", run_id=11, suite=110, status="in_progress",
                               conclusion=None),
                        wf_run("Security", run_id=12, suite=120, status="in_progress",
                               conclusion=None)],
                  checks=suite_jobs(110) + suite_jobs(120, "Security"))
    res = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [CI_ENTRY], 60, 20,
                            sleep=clock.sleep, clock=clock.now, say=QUIET,
                            workflow_dir=WORKFLOWS)
    check("a waiver beside unfinished runs waits instead of refusing before the "
          "wait started, and the wait-expiry row names the re-run that clears it "
          "(round 12: staleness is decided on concluded runs only)",
          not res.stale and clock.slept
          and any("still not finished after waiting" in b
                  and "re-running this job starts a fresh wait" in b
                  for b in res.blocked)
          and len(res.blocked) == 2,
          (res.stale, clock.slept, res.pending, res.blocked))
    api = GoingGreen(1, runs=[wf_run("CI", run_id=11, suite=110, status="in_progress",
                                     conclusion=None),
                              wf_run("Security", run_id=12, suite=120, status="in_progress",
                                     conclusion=None)],
                     checks=suite_jobs(110) + suite_jobs(120, "Security"))
    clock = Clock()
    res = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [CI_ENTRY], 60, 20,
                            sleep=clock.sleep, clock=clock.now, say=QUIET,
                            workflow_dir=WORKFLOWS)
    check("and once the runs conclude and the entry still matches nothing, the "
          "staleness verdict arrives with no refusal and no wait left",
          any("still accepts" in st for st in res.stale)
          and not res.blocked and clock.slept,
          (res.stale, res.blocked, clock.slept))

    # --- round 9: the check-runs read asks for all of them, and dedupes -------
    # Everything downstream is partitioned by check_suite_id, and a job missing
    # from the read is a hard "never reported" blocker - so the read cannot rely
    # on `filter=latest` promising one check run per name per suite.
    api = green_api()
    verdict(api)
    cr_params = [params for path, params in api.calls if path.endswith("/check-runs")]
    check("the check-runs read asks GitHub for filter=all, so nothing can drop out "
          "of the response by name",
          cr_params and all(params.get("filter") == "all" for params in cr_params),
          cr_params[:1])
    stale_run = {**job("tests (no browser)", 110), "id": 1, "conclusion": "failure"}
    fresh_run = {**job("tests (no browser)", 110), "id": 2, "conclusion": "success"}
    api = FakeAPI(
        runs=[wf_run("CI", run_id=11, suite=110), wf_run("Security", run_id=12, suite=120)],
        checks=[c for c in suite_jobs(110) if c["name"] != "tests (no browser)"]
               + suite_jobs(120, "Security") + [stale_run, fresh_run])
    code, out, _ = verdict(api)
    check("a stale failure and a later success under one (suite, name) dedupe to the "
          "newest id, so the failure of the older read does not refuse a green commit",
          code == 0, out.strip()[-300:])

    # The same job name reported under two different suites is two answers, and
    # the partition decides: CI's suite failing refuses, Security's passing does not.
    api = FakeAPI(
        runs=[wf_run("CI", run_id=11, suite=110), wf_run("Security", run_id=12, suite=120)],
        checks=suite_jobs(110) + suite_jobs(120, "Security")
               + [{**job("shared name", 110), "id": 5, "conclusion": "failure"},
                  {**job("shared name", 120), "id": 6, "conclusion": "success"}])
    code, out, _ = verdict(api)
    check("the same job name in two suites is judged per suite, not per name",
          code == 1 and 'CI: job "shared name"' in out
          and "Security: job \"shared name\"" not in out, out.strip()[-300:])

    # --- round 9: a required name two workflow files claim refuses ------------
    # The gate identifies a required workflow by its display name; two files
    # claiming one name collapse into a single requirement whose verdict is the
    # newest run of either. Every other ambiguous input refuses, so this one
    # does too - in the read and in the dry run.
    duplicate = green_api(workflows=("CI", "CI", "Security"))

    def malformed_id(path, params):
        reply = duplicate(path, params)
        if "workflows" in reply:
            reply["workflows"][0]["id"] = "42\n::error::spoof\u202e"
        return reply

    code, out, summary = verdict(malformed_id)
    check("duplicate workflow IDs cannot split or reorder an audit row",
          all("42 ::error::spoof" in row and "\u202e" not in row for row in (out, summary)),
          out[-300:])
    check("two workflows the API lists under one required name refuse the gate",
          code == 1 and "workflows named `CI`" in out
          and "cannot tell them apart" in out, out.strip()[-300:])
    dupdir = TMP / f"dup-workflows-{next(SUMMARY_IDS)}"
    dupdir.mkdir()
    (dupdir / "ci.yml").write_text("name: CI\njobs:\n  a:\n    name: A\n"
                                   "    runs-on: ubuntu-latest\n")
    (dupdir / "ci-copy.yml").write_text("name: CI\njobs:\n  b:\n    name: B\n"
                                        "    runs-on: ubuntu-latest\n")
    (dupdir / "security.yml").write_text("name: Security\njobs:\n  s:\n"
                                         "    name: S\n    runs-on: ubuntu-latest\n")
    claims = gate_mod.name_claims(str(dupdir))
    check("name_claims reads each file's first name: and lists every file claiming a "
          "name, in file order",
          claims.get("CI") == ["ci-copy.yml", "ci.yml"] and claims.get("Security") == ["security.yml"],
          claims)
    old_dir = gate_mod.WORKFLOWS_DIR
    try:
        gate_mod.WORKFLOWS_DIR = str(dupdir)
        linted = io.StringIO()
        with redirect_stdout(linted):
            code = gate_mod.main(["--workflows", "CI,Security", "--lint-required"])
        lint_out = linted.getvalue()
    finally:
        gate_mod.WORKFLOWS_DIR = old_dir
    check("and the dry run refuses the collision before a tag can carry it",
          code == 2 and "more than one workflow file" in lint_out
          and "ci-copy.yml" in lint_out and "ci.yml" in lint_out, lint_out.strip()[:300])

    # --- round 9: the wait has a ceiling ---------------------------------------
    check("the ceiling is the gate job's own 6-hour limit minus the checkout and "
          "the report that bracket the wait",
          gate_mod.MAX_WAIT_MINUTES == 300.0, gate_mod.MAX_WAIT_MINUTES)
    code, out, _ = verdict(green_api(), ["--wait-minutes", "301"])
    check("a wait that cannot fit inside GitHub's job limit is bad input, exit 2, "
          "naming the knob",
          code == 2 and "--wait-minutes 301" in out and "360-minute job limit" in out,
          out.strip()[-300:])
    code, out, _ = verdict(green_api(), ["--wait-minutes", "300"])
    check("while the ceiling itself is accepted", code == 0, out.strip()[-200:])

    # --- round 9: an issue link is scoped, and casing is not part of identity --
    # GitHub resolves owner and repository names case-insensitively, so a link
    # written `https://github.com/OCTO/TROUBADOUR/issues/77` under repo
    # octo/troubadour is exactly the decision the waiver names.
    upper = {"failures": [{**ENTRY, "issue": "https://github.com/OCTO/TROUBADOUR/issues/77"}]}
    _, problems = gate_mod.validate_allowances(upper, "list.json", REPO)
    check("an issue link in any casing is the scoped issue, not a foreign one",
          problems == [], problems)
    foreign = {"failures": [{**ENTRY, "issue": "https://github.com/octo/other/issues/77"}]}
    _, problems = gate_mod.validate_allowances(foreign, "list.json", REPO)
    check("while a different repository's link is still refused whatever the casing",
          problems != [], problems)

    # --- round 13: the security jobs are non-waivable, at the gate and at lint --
    # `secrets`, `dependencies`, `static analysis` and `dependency review` failing
    # means a leaked secret or a known-vulnerable dependency; shipping one into the
    # updater's latest stable (#43) is not an accepted failure, and the ruleset
    # requires no approving review, so the file itself is the only place the rule
    # can live - refused as bad input on the pull request that would have needed
    # the entry, not discovered at release time.
    for name in sorted(list_mod.NON_WAIVABLE):
        _, problems = gate_mod.validate_allowances(
            {"failures": [{**CI_ENTRY, "check": name}]}, "list.json", REPO)
        check(f"`{name}` is non-waivable whatever the rest of the entry says",
              any("non-waivable" in pr for pr in problems), problems)
    api = green_api()
    fail_job(api, 120, "static analysis")
    bandit_file = write_list({"failures": [{"check": "static analysis",
                                            "workflow": "Security",
                                            "reason": "flake", "issue": "#77", "suites": ["test_issue_drafting.py"], "expires": SOON}]})
    code, out, _ = verdict(api, ["--known-failures", str(bandit_file)])
    check("a failing `static analysis` job is refused at the gate, not lifted by an "
          "entry that names it",
          code == 2 and "non-waivable" in out, out.strip()[-300:])
    linted = io.StringIO()
    with redirect_stdout(linted), private_summary(TMP / f"summary-{next(SUMMARY_IDS)}"):
        code = gate_mod.main(["--lint-known-failures", str(bandit_file)])
    check("and the dry run refuses the same file, so the entry dies on the pull "
          "request that would have needed it",
          code == 2 and "non-waivable" in linted.getvalue(),
          linted.getvalue().strip()[-200:])

    # --- round 13: JSON is UTF-8 whatever the runner's locale says ------------
    # A valid UTF-8 `reason` must decode under any locale, and a file that is not
    # valid UTF-8 at all is bad input (exit 2 with a reason), not an unhandled
    # UnicodeDecodeError traceback: main() has not entered its broad gate-failure
    # wrapper when the list is read, so the reader itself must catch it.
    latin = TMP / f"latin-list-{next(SUMMARY_IDS)}.json"
    latin.write_bytes('{"failures": [{"check": "caf\u00e9", "workflow": "CI", '
                      '"reason": "r", "issue": "#77"}]}'.encode("latin-1"))
    _, problems = gate_mod.load_allowances(str(latin))
    check("a known-failures file that is not valid UTF-8 is bad input, not a crash",
          len(problems) == 1 and "cannot be read" in problems[0], problems)
    api = green_api()
    fail_job(api, 110, "tests (no browser)")
    code, out, _ = verdict(api, ["--known-failures", str(latin)])
    check("and the gate refuses the tag with the same reason instead of a traceback",
          code == 2 and "cannot be read" in out, out.strip()[-260:])

    # --- round 13: a cancelled run blocks before its jobs are classified -----
    # The waiver path accepts only plain reported `failure` rows; a run
    # concluded `cancelled` can leave exactly those rows behind (the
    # cancellation itself recorded on the run), and before this guard every
    # row was accepted and the workflow recorded as waived - a cancellation
    # lifted by an entry, the one route the documented rule forbids.
    api = green_api()
    api.runs[0].update(conclusion="cancelled")
    fail_job(api, 110, "tests (no browser)")
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [CI_ENTRY], 0, 0,
                               say=QUIET, workflow_dir=None)
    check("a cancelled run blocks at the run even when its only job rows are "
          "failures an entry would lift",
          result.blocked and not result.accepted and not result.waived,
          (result.blocked, result.accepted, result.waived))

    check("a failed job on a cancelled run needs a rerun, not a new waiver",
          not result.stale and any("cancelled" in row and "gh run rerun 11" in row
                                   for row in result.blocked), (result.stale, result.blocked))

    # --- round 13: a run without a check-suite id is refused, not trusted ----
    # `(c.get("check_suite") or {}).get("id") == run.get("check_suite_id")` is
    # true when both are missing: a run the API answers without
    # `check_suite_id` would absorb unrelated check runs for the same head SHA
    # and let them decide the verdict.
    api = green_api()
    api.runs[0].pop("check_suite_id", None)
    api.checks.append(job("tests (no browser)", 110, conclusion="failure"))
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 0, 0,
                               say=QUIET, workflow_dir=None)
    check("a run the API answers without a check-suite id refuses as lacking "
          "reliable identity instead of matching two missing ids",
          result.blocked and any("no check-suite id" in b for b in result.blocked)
          and not result.waived, result.blocked)

    # --- round 9: the skipped-job wording follows the run's conclusion --------
    # A skipped job on a run that concluded failure was skipped because a `needs`
    # did not pass - there is no `if:` to hunt for - and on a run that concluded
    # success a skip really is a waiver the known-failures file cannot lift. Both
    # refuse publication, but they send
    # the operator to different facts.
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    for c in api.checks:
        if c["check_suite"]["id"] == 110 and c["name"] == "CI ok":
            c["conclusion"] = "skipped"
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [CI_ENTRY], 0, 1,
                               say=QUIET, workflow_dir=WORKFLOWS)
    check("a skipped job of a run that concluded failure refuses with the `needs` "
          "wording, not the `if:` one",
          any('job "CI ok" was skipped' in d and "needs" in d
              and "if:" not in d.split("was skipped")[0] for d in result.blocked) and not result.defects,
          (result.blocked, result.defects))
    api = green_api()
    for c in api.checks:
        if c["check_suite"]["id"] == 110 and c["name"] == "CI ok":
            c["conclusion"] = "skipped"
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 0, 1,
                               say=QUIET, workflow_dir=WORKFLOWS)
    check("the same skip on a run that concluded success refuses with the waiver "
          "wording, because there a skip really hides a job that never ran",
          any('job "CI ok" was skipped' in d and "if:" in d for d in result.defects),
          result.defects)

    # --- round 9: green inside the wait, skipped job, still refused -----------
    # The wait composes with the job-coverage control: a run that goes green
    # during the wait but skipped a push job refuses instead of publishing.
    clock = Clock()
    checks = suite_jobs(110) + suite_jobs(120, "Security")
    for c in checks:
        if c["check_suite"]["id"] == 110 and c["name"] == "CI ok":
            c["conclusion"] = "skipped"
    api = GoingGreen(2, runs=[wf_run("CI", run_id=11, suite=110, status="in_progress",
                                     conclusion=None),
                              wf_run("Security", run_id=12, suite=120)],
                     checks=checks)
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                               sleep=clock.sleep, clock=clock.now, say=QUIET,
                               workflow_dir=WORKFLOWS)
    check("a run that goes green inside the wait but skipped a push job refuses as a "
          "defect instead of publishing",
          any('job "CI ok" was skipped' in d for d in result.defects) and not result.blocked,
          (result.defects, result.blocked))

    # --- round 12: the deciding order and the audit text ----------------------
    # Staleness is decided once every required workflow has concluded, the
    # "not waited on" marker never overwrites an absent run's own observation,
    # URLs survive the summary's escaping, values reach the path whole, folded
    # job `if:`s are refused by the parser, check runs are re-filtered on their
    # own head_sha, the API root is read from the environment, a waiver for a
    # non-failure bad state routes to the re-run, and a failure between the read
    # and the report refuses in every channel instead of dying on a traceback.

    clock = Clock()
    api = FakeAPI(runs=[wf_run("CI", run_id=11, suite=110, status="in_progress",
                               conclusion=None)],
                  workflows=("CI", "Security", "CodeQL"))
    res = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security", "Ghost"], [], 60, 20,
                            sleep=clock.sleep, clock=clock.now, say=QUIET,
                            workflow_dir=WORKFLOWS)
    check("an absent run's row keeps its own 'never started' observation beside a "
          "defect, instead of the 'not waited on' marker overwriting the "
          "distinction CONTRIBUTING promises",
          any("no workflow named `Ghost`" in d for d in res.defects)
          and any("no run reported" in p and "not waited on" not in p
                  for p in res.pending)
          and any(p.endswith(gate_mod.UNWAITED) and "no run reported" not in p
                  for p in res.pending),
          (res.defects, res.pending))

    api = green_api()
    api.runs[0]["html_url"] = "https://github.com/foo_bar/troubadour/actions/runs/11"
    api.runs[1]["html_url"] = "https://github.com/foo_bar/troubadour/actions/runs/12"
    code, out, summary = verdict(api)
    check("a run URL whose owner holds an underscore reaches the summary intact "
          "and clickable, not escaped into a dead link",
          code == 0
          and "https://github.com/foo_bar/troubadour/actions/runs/11" in summary
          and "foo\\_bar" not in summary,
          summary[:300])
    check("and the escape still does its job on free text beside the URL",
          api_mod.md_escape_keep_urls(
              "run 11 (https://github.com/foo_bar/t/actions/runs/11) `x`|y")
          == "run 11 (https://github.com/foo_bar/t/actions/runs/11) \\`x\\`\\|y",
          api_mod.md_escape_keep_urls(
              "run 11 (https://github.com/foo_bar/t/actions/runs/11) `x`|y"))

    for flag, value in [("--repo", REPO + "\n"), ("--sha", SHA + "\n")]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = gate_mod.main(["--repo", REPO, "--sha", SHA, flag, value,
                                  "--known-failures", "", "--wait-minutes", "0"],
                                 fetch=green_api())
        check(f"a {flag} carrying a trailing newline is bad input, not a request "
              "line split (fullmatch, like release_gate_list.issue_ok)",
              code == 2 and "BAD INPUT" in out.getvalue(),
              out.getvalue().strip()[:160])

    check("a job `if:` comparing github.event_name against an event other than "
          "push or pull_request is refused by the parser as an unreadable shape, "
          "at the pull request that introduces it: this reader judges any other "
          "event comparison as running on a push, so a schedule-only job would "
          "otherwise be expected on every tag and refuse each release",
          any("schedule" in pr
              for pr in gate_mod.push_job_problems(
                  ["jobs:", "  lint:",
                   "    if: github.event_name == 'schedule'"]))
          and any("workflow_dispatch" in pr
                  for pr in gate_mod.push_job_problems(
                      ["jobs:", "  lint:", "    if: github.event_name == \"workflow_dispatch\""]))
          and gate_mod.push_job_problems(
                  ["jobs:", "  lint:",
                   "    if: github.event_name == 'push'"]) == []
          and gate_mod.push_job_problems(
                  ["jobs:", "  lint:",
                   "    if: github.event_name != 'pull_request'"]) == []
          and gate_mod.push_job_problems(
                  ["jobs:", "  lint:",
                   "    if: github.event_name == 'pull_request' "
                   "&& !github.event.repository.private"]) == [],
          gate_mod.push_job_problems(["jobs:", "  lint:",
                                      "    if: github.event_name == 'schedule'"]))

    check("a folded or block job `if:` is refused by the parser as an unreadable "
          "shape, at the pull request that introduces it, instead of being "
          "discovered at release time",
          any("folded or block scalar" in p
              for p in gate_mod.push_job_problems(
                  ["jobs:", "  lint:", "    if: >-",
                   "      github.event_name == 'push'"]))
          and gate_mod.push_job_problems(
                  ["jobs:", "  lint:", "    if: github.event_name == 'push'",
                   "    steps:", "      - run: x", "        if: >-"]) == [],
          gate_mod.push_job_problems(["jobs:", "  lint:", "    if: >-"]))

    api = green_api(ignore_head_sha=True)
    api.checks.append({**job("tests (no browser)", 110, conclusion="failure",
                             sha=OTHER), "id": 999})
    code, out, _ = verdict(api)
    check("a failing check run reported against another commit is re-filtered "
          "out by head_sha, not adopted as coverage for the run under it",
          code == 0, out.strip()[-200:])
    api = FakeAPI(runs=[wf_run("CI", run_id=11, suite=110),
                        wf_run("Security", run_id=12, suite=120)],
                  checks=suite_jobs(120, "Security")
                  + [{**job(name, 110, sha=OTHER), "id": 500 + i}
                     for i, name in enumerate(CI_JOBS)],
                  ignore_head_sha=True)
    code, out, _ = verdict(api)
    check("a push job whose only report is against another commit refuses as "
          "never reported instead of publishing",
          code == 1 and "never reported" in out, out.strip()[-300:])

    code, out, _ = cli(green_api(), api_env=True)
    check("with no --api-base the gate reads $GITHUB_API_URL - the input that "
          "decides where the runner's credential is sent - and a green commit "
          "still passes against the stand-in",
          code == 0 and "passed CI, Security" in out, out.strip()[-200:])

    api = green_api()
    api.runs[0]["conclusion"] = "failure"
    for c in api.checks:
        if c["check_suite"]["id"] == 110 and c["name"] == "tests (browser)":
            c["conclusion"] = "timed_out"
    res = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [CI_BROWSER_ENTRY], 0, 20,
                            say=QUIET, workflow_dir=WORKFLOWS)
    check("a waiver for a job that reported timed_out is not called stale: the "
          "row names the state it reported and routes to the re-run, not to "
          "remove the entry and cut a new tag",
          not res.stale
          and any("timed_out" in b and "gh run rerun 11" in b
                  for b in res.blocked)
          and not any("the entry no longer describes this commit" in b
                      for b in res.blocked),
          (res.stale, res.blocked))

    real_report = gate_mod.report

    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    gate_mod.report = explode
    os.environ["GITHUB_ACTIONS"] = "true"
    try:
        code, out, summary = verdict(green_api())
    finally:
        gate_mod.report = real_report
        os.environ.pop("GITHUB_ACTIONS")
    check("a failure between the read and the report refuses in every channel - "
          "log, annotation and summary - instead of dying on a bare traceback "
          "with an empty summary",
          code == 2 and "THE GATE FAILED: before it reached a verdict" in out
          and "::error::the gate failed before it reached a verdict" in out
          and "**the gate failed** before it reached a verdict" in summary
          and "RuntimeError: boom" in out
          and "Release gate failure" in summary,
          (code, out.strip()[-200:], summary[:150]))

    for body in ([{"id": 1}], 42):
        try:
            gate_mod.paged(lambda path, params, _b=body: _b,
                           "/repos/octo/troubadour/actions/runs", {}, key="workflow_runs")
            raised, detail = False, "no refusal"
        except gate_mod.ApiError as exc:
            raised, detail = True, str(exc)
        check(f"a 200 whose body is {type(body).__name__}, not the shape the "
              "endpoint answers, raises ApiError - the unreadable-read class - "
              "instead of an AttributeError between run_gate and report()",
              raised, detail)

    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
