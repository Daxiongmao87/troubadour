"""The rules the second review of #76 found unpinned, each checked until it bites.

This suite is the regression half of the review round: every check here was red
against the code as the first review left it, and each names the rule it now
pins. It shares `tests/_releasegate_kit.py` with `test_release_ci_gate.py` and
stays a file of its own because that file is at the 1000-line limit the
repository keeps (`tests/test_file_sizes.py`).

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

import os
import subprocess
import sys
import threading
import time
import urllib.error

from _releasegate_kit import (  # noqa: F401
    QUIET, REPO, RESULTS, ROOT, SHA, SUMMARY_IDS, TMP, RedirectHandler,
    ThreadingHTTPServer, check, cli, fail_job, gate_command, green_api, job,
    suite_jobs, verdict, wf_run, write_list,
)
import release_ci_gate as gate_mod
import release_gate_api as api_mod  # noqa: E402  # noqa: E402

WORKFLOWS = gate_mod.WORKFLOWS_DIR
ENTRY = {"check": "static analysis", "workflow": "Security",
         "reason": "flake accepted while #77 is open", "issue": "#77"}
CI_ENTRY = {"check": "tests (no browser)", "workflow": "CI",
            "reason": "flake", "issue": "#77"}


def main() -> int:
    # --- a job that reported badly inside a run that concluded success --------
    # `continue-on-error: true` on one job leaves the roll-up green with the job
    # failing. Before this round the gate printed "Security: success" and
    # published: one line in security.yml would have turned a red Bandit run
    # into a green release with nothing recorded anywhere.
    api = green_api()
    fail_job(api, 120, "static analysis")          # the run still concludes success
    code, out, _ = verdict(api)
    check("a job that reported failure inside a run that concluded success refuses",
          code == 1 and 'job "static analysis" concluded failure inside a run that '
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
          "- accepted Security: job" in summary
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
    check("a waived failure run is still asked which push jobs ran, and a skipped one blocks",
          any('job "CI ok" was skipped' in b for b in result.blocked)
          and not any("tests (no browser)" in b for b in result.blocked),
          (result.blocked, result.accepted))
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
            env={**os.environ, "GITHUB_ACTIONS": "false",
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
    check("and the real Security workflow reads the same as before: its `if:` with a "
          "negated repository.private is still pull-request-only",
          gate_mod.push_jobs((ROOT / ".github" / "workflows" / "security.yml")
                             .read_text().splitlines())
          == ["secrets", "dependencies", "static analysis"],
          gate_mod.push_jobs((ROOT / ".github" / "workflows" / "security.yml")
                             .read_text().splitlines()))

    # --- a workflow file the local lookup cannot resolve blocks ---------------
    qdir = TMP / f"quoted-workflows-{next(SUMMARY_IDS)}"
    qdir.mkdir()
    (qdir / "ci.yml").write_text('name: "CI"\njobs:\n  lint:\n    name: lint\n'
                                 "    runs-on: ubuntu-24.04\n")
    found = gate_mod._workflow_file(str(qdir), "CI")
    check("a workflow whose name is quoted locally still matches the name the API reports",
          found is not None and gate_mod.push_jobs(found[1]) == ["lint"], found)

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
          and "the blocked checks above" in summary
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
            "workflow": "CI", "reason": "r", "issue": "#77"}
    allowances, _ = gate_mod.validate_allowances({"failures": [evil]}, "list.json")
    check("an entry's `check` is collapsed at validation, so nothing downstream prints "
          "a newline it carries",
          allowances and "\n" not in allowances[0]["check"], allowances)
    problems = gate_mod.validate_allowances(
        {"failures": [{"check": "c", "workflow": "CI", "reason": "r", "issue": "#77",
                       "bad\nkey": "x"}]}, "list.json")[1]
    check("and an unknown key is collapsed into the problem line like every other "
          "value from the committed file",
          problems and all("\n" not in pr for pr in problems), problems)
    code, out, summary = verdict(green_api(),
                                 ["--known-failures", str(write_list({"failures": [evil]}))])
    log_lines = out.splitlines()
    check("a stale entry whose `check` carries a newline forges no log line and no "
          "summary heading: the refusal is one bullet per blocker, as promised",
          code == 1
          and any("the known-failures file still accepts" in ln for ln in log_lines)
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
    stale_list = write_list({"failures": [
        {"check": "gone", "workflow": "CI", "reason": "r", "issue": "#77"}]})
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
          code == 1 and "next: make the checks above pass for this commit" in out
          and "gh run rerun" in out and "no re-run fixes" not in out, out.strip()[-400:])
    api = green_api()
    api.runs[0].update(conclusion="failure")
    fail_job(api, 110, "tests (no browser)")
    code, out, summary = verdict(api, ["--known-failures", str(stale_list)])
    check("and a mixed refusal offers the re-run route plus the note that part of the "
          "list is not re-runnable, in both channels",
          code == 1
          and "next: make the checks above pass for this commit" in out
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

    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
