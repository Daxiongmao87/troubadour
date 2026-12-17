"""scripts/release_ci_gate.py: never publish a release whose commit is red or unfinished (#76).

The gate stands between `git push --tags` and a GitHub release that the updater
offers to every instance (#43), so it is tested the way that matters: each rule
gets the verdict that must be refused, with the blocking check named, and the one
that must publish. Expected values, written first:

* green `CI` and `Security` for the exact commit publish;
* a failed, cancelled, skipped, unfinished or missing run refuses, and the log
  says which workflow and which job;
* a run that concluded success but skipped, or never reported, a job its own
  workflow file runs on a push refuses - the roll-up of a run is not the work of
  the workflows the gate requires;
* results reported for any other commit - a branch head, a later commit - never
  satisfy the gate, even when the API hands them back;
* an unfinished run is waited for, then refused when the wait runs out, and
  publishes if it goes green inside the wait;
* the escape hatch is the committed known-failures list: it lifts a job that
  reported failure, only with a reason and a linked issue, never a wildcard,
  never an unfinished or cancelled job, and an entry that matches nothing refuses
  rather than staying armed for the next release;
* every answer the API can give says its own cause - a 404 does not tell an
  operator to audit a token that was fine - and a refusal says what to do next;
* the escape hatch is the committed known-failures list, the API root the token is
  sent to is checked, and nothing the gate prints can reflow the line it documents.

Standard library only, and no network: the unit tests hand the gate a fake
fetch, the command tests run the real script against a local stand-in for the
GitHub API (both in `_releasegate_kit.py`).
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import redirect_stdout

# The kit puts scripts/ on sys.path, which is where release_ci_gate lives, so it is
# imported first and the gate module after it.
from _releasegate_kit import (  # noqa: F401
    AppearsAfter, Clock, FakeAPI, GoingGreen, OTHER, QUIET, REPO, RESULTS, ROOT,
    RedirectHandler, RUNNER_BEFORE, RUNNER_OWNED, SHA, SUMMARY_IDS, TMP,
    ThreadingHTTPServer, check, check_expectations_pinned, cli, private_summary,
    fail_job, gate_command, green_api, job, serve, suite_jobs, verdict, wf_run,
    write_list, SOON,
)
import release_ci_gate as gate_mod  # noqa: E402


def main() -> int:
    # The happy path, which must stay open.
    code, out, _ = verdict(green_api())
    check("green CI and Security on the tagged commit publish", code == 0 and "OK:" in out, out.strip())

    # A failing run refuses, naming the workflow and the job.
    api = green_api()
    api.runs[0]["conclusion"] = "failure"
    fail_job(api, 110, "tests (no browser)")
    code, out, _ = verdict(api)
    check("a tag on a commit whose CI run failed is refused", code == 1 and "REFUSED" in out, out.strip())
    check("the refusal names the failing job",
          'CI: job "tests (no browser)" concluded failure' in out, out)
    check("the refusal links the run", "actions/runs/11" in out, out)

    api = green_api()
    api.runs[1]["conclusion"] = "failure"
    fail_job(api, 120, "static analysis")
    code, out, _ = verdict(api)
    check("a failing Security job is refused too, by name",
          code == 1 and 'Security: job "static analysis"' in out, out)

    api = green_api()
    api.runs[0].update(status="completed", conclusion="cancelled")
    code, out, _ = verdict(api)
    check("a run cancelled by a later push blocks at the run itself, before any job "
          "is classified (review round 13: only `success` publishes and only a "
          "`failure` run has waivable jobs, whatever the job rows say)",
          code == 1 and "CI: run 11 concluded cancelled" in out
          and "only a run that concluded `success` publishes" in out
          and "named no failing job" not in out, out.strip()[-300:])

    for conclusion in ("cancelled", "skipped", "timed_out", "action_required"):
        api = green_api()
        api.runs[0].update(conclusion=conclusion)
        code, out, _ = verdict(api)
        check(f"a CI run concluded {conclusion} blocks rather than publishes",
              code == 1 and f"CI: run 11 concluded {conclusion}" in out, out.strip())

    # Unfinished or missing results block; they never read as a pass.
    api = green_api()
    api.runs[0].update(status="in_progress", conclusion=None)
    code, out, _ = verdict(api)
    check("a CI run still going blocks", code == 1 and "CI: in_progress" in out, out.strip())

    api = green_api()
    api.runs = [api.runs[0]]
    code, out, _ = verdict(api)
    check("a missing Security run blocks, and is named",
          code == 1 and "Security: no run reported" in out, out.strip())

    clock = Clock()
    api = green_api()
    api.runs[0].update(status="queued", conclusion=None)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                               sleep=clock.sleep, clock=clock.now, say=QUIET,
                               workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("an unfinished run is waited for, bounded, then refused",
          blocked.blocked and any("CI: queued" in b and "60 minutes" in b for b in blocked.blocked),
          blocked.blocked)
    check("the wait actually waited", len(clock.slept) > 2 and sum(clock.slept) >= 60, clock.slept)

    clock = Clock()
    api = GoingGreen(2, runs=[wf_run("CI", run_id=11, suite=110, status="in_progress", conclusion=None),
                             wf_run("Security", run_id=12, suite=120)],
                     checks=suite_jobs(110) + suite_jobs(120, "Security"))
    verdict_after = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                     sleep=clock.sleep, clock=clock.now, say=QUIET,
                                     workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("a run that goes green inside the wait publishes",
          not verdict_after.blocked and len(clock.slept) == 2, verdict_after.blocked or clock.slept)

    # Only the tagged commit's results count.
    code, out, _ = verdict(FakeAPI(runs=[wf_run("CI", sha=OTHER), wf_run("Security", sha=OTHER)],
                               ignore_head_sha=True))
    check("a green run for another commit does not publish this one",
          code == 1 and "CI: no run reported" in out and "Security: no run reported" in out, out.strip())

    code, out, _ = verdict(FakeAPI(runs=[wf_run("CI", sha=OTHER, conclusion="failure"),
                                     wf_run("CI", run_id=2, suite=20),
                                     wf_run("Security", run_id=3, suite=30)],
                                checks=suite_jobs(20) + suite_jobs(30, "Security"),
                                ignore_head_sha=True))
    check("a branch head's failing run is not read for the tagged commit", code == 0, out.strip())

    api = FakeAPI(runs=[wf_run("CI", run_id=2, suite=20, conclusion="failure"),
                       wf_run("CI", sha=OTHER, run_id=9, conclusion="success"),
                       wf_run("Security", run_id=3, suite=30)],
                  checks=[job("tests (browser)", 20, conclusion="failure")])
    code, out, _ = verdict(api)
    check("a later commit's green CI does not clear the tagged one",
          code == 1 and 'CI: job "tests (browser)"' in out, out.strip())

    # The newest run decides; a push run is the one that gates main.
    api = green_api()
    api.runs.insert(0, wf_run("CI", run_id=5, suite=50, conclusion="failure"))
    code, out, _ = verdict(api)
    check("a re-run that passed clears the earlier failure", code == 0, out.strip())

    api = green_api()
    api.runs.append(wf_run("CI", run_id=99, suite=990, event="pull_request", conclusion="failure"))
    code, out, _ = verdict(api)
    check("the run a push to main made gates the commit, not a pull request run", code == 0, out.strip())

    # A repository that renamed the workflow would otherwise wait out the clock.
    clock = Clock()
    api = green_api(workflows=("CI", "CodeQL"))
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                              sleep=clock.sleep, clock=clock.now, say=QUIET,
                              workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("a required workflow the repository does not define refuses at once",
          result.defects and any("no workflow named `Security`" in b for b in result.defects)
          and not result.blocked and not clock.slept, result.defects or clock.slept)

    # A workflow that never ran is not a workflow that is still going. Waiting the
    # full --wait-minutes for it would spend an hour re-reading an empty answer, so
    # the short --missing-run-minutes bound is the one that fires.
    clock = Clock()
    api = green_api()
    api.runs = [api.runs[0]]                      # Security never reported
    lines: list[str] = []
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                               sleep=clock.sleep, clock=clock.now, say=lines.append,
                               workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("a workflow that never ran is refused on the short bound, not the hour",
          result.blocked and any("Security: no run reported" in b and "2 minutes" in b
                                 for b in result.blocked)
          and sum(clock.slept) <= 120, (result.blocked, clock.slept))
    check("and it names the bound that fired and the knob that moves it",
          any("--missing-run-minutes" in b and "RELEASE_GATE_MISSING_RUN_MINUTES" in b
              for b in result.blocked), result.blocked)
    check("the wait says the short bound out loud too",
          any("RELEASE_GATE_MISSING_RUN_MINUTES" in ln for ln in lines), lines[:2])

    # The short bound must not outrun reality: a run created moments after the commit
    # is a run that is coming, and the gate waits for it and publishes.
    clock = Clock()
    api = AppearsAfter(2, wf_run("Security", run_id=12, suite=120),
                       runs=[wf_run("CI", run_id=11, suite=110)],
                       checks=suite_jobs(110) + suite_jobs(120, "Security"))
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                               sleep=clock.sleep, clock=clock.now, say=QUIET,
                               workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("a run created moments after the commit is waited for, not refused",
          not result.blocked and len(clock.slept) == 2, result.blocked or clock.slept)

    # A shorter wait than the missing bound: the wait is what expires, and says so.
    clock = Clock()
    api = green_api()
    api.runs = [api.runs[0]]
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 1, 20,
                               sleep=clock.sleep, clock=clock.now, say=QUIET,
                               workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("when the wait is the shorter bound, the wait is what the message names",
          result.blocked and any("still not reported after waiting 1 minute" in b
                                 and "RELEASE_GATE_WAIT_MINUTES" in b
                                 for b in result.blocked), result.blocked)

    # 0 is the documented way to refuse at once, for this bound as for the other.
    clock = Clock()
    api = green_api()
    api.runs = [api.runs[0]]
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                               sleep=clock.sleep, clock=clock.now, say=QUIET,
                               missing_minutes=0, workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("--missing-run-minutes 0 refuses a workflow that has reported nothing at once",
          result.blocked and not clock.slept, result.blocked or clock.slept)

    # The known-failures escape hatch.
    failing = green_api()
    failing.runs[0]["conclusion"] = "failure"
    fail_job(failing, 110, "tests (no browser)")
    entry = {"check": "tests (no browser)", "workflow": "CI",
             "reason": "quarantined while the flake is fixed", "issue": "#77", "suites": ["test_issue_drafting.py"], "expires": SOON}
    out = io.StringIO()
    with redirect_stdout(out):
        blocked = gate_mod.run_gate(failing, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET, workflow_dir=None)
    check("an accepted failing check publishes, said out loud",
          not blocked.blocked and any("accepted as a known failure" in a and "#77" in a
                                      for a in blocked.accepted), blocked.accepted or blocked.blocked)

    wrong = {**entry, "workflow": "Security"}
    out = io.StringIO()
    with redirect_stdout(out):
        blocked = gate_mod.run_gate(failing, REPO, SHA, ["CI", "Security"], [wrong], 0, 0, workflow_dir=None)
    check("an entry for another workflow does not lift this one",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    # The run failed *and* the job is unfinished: the pass through `evaluate` that
    # looks at jobs is reached, and it is the guard below that must refuse the entry.
    api = green_api()
    api.runs[0].update(conclusion="failure")
    for reported in api.checks:
        if reported["check_suite"]["id"] == 110 and reported["name"] == "tests (no browser)":
            reported.update(status="in_progress", conclusion=None)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET, workflow_dir=None)
    check("an unfinished job can never be accepted away",
          blocked.blocked and not blocked.accepted
          and any('CI: job "tests (no browser)" in_progress' in b for b in blocked.blocked),
          (blocked.blocked, blocked.accepted))

    # The pair is the identity: an entry says which workflow *and* which job, so one
    # entry can never cover a same-named job in the other workflow.
    both = green_api()
    both.runs[0].update(conclusion="failure")
    both.runs[1].update(conclusion="failure")
    fail_job(both, 110, "tests (no browser)")
    both.checks.append(job("tests (browser)", 120, conclusion="failure"))
    both.checks.append(job("tests (no browser)", 120, conclusion="failure"))
    fail_job(both, 110, "tests (browser)")
    pair = [{**entry, "check": c, "workflow": w, "suites": ["test_owner_setup_ui.py" if c == "tests (browser)" else "test_issue_drafting.py"]}
            for c in ("tests (browser)", "tests (no browser)") for w in ("CI", "Security")]
    blocked = gate_mod.run_gate(both, REPO, SHA, ["CI", "Security"], pair, 0, 0, say=QUIET, workflow_dir=None)
    check("Security refuses even a same-named job with an explicit entry",
          blocked.blocked and len(blocked.accepted) == 2 and blocked.stale,
          (blocked.accepted, blocked.stale))

    # An allowance scoped to Security must not count as used because CI accepted a
    # same-named job; a dead entry has to keep being reported until it is removed.
    half = green_api()
    half.runs[0].update(conclusion="failure")
    fail_job(half, 110, "tests (no browser)")
    blocked = gate_mod.run_gate(half, REPO, SHA, ["CI", "Security"],
                                [entry, {**entry, "workflow": "Security"}], 0, 0, say=QUIET, workflow_dir=None)
    check("an allowance scoped to another workflow is reported as stale, by name",
          any("Security" in stale and "remove it" in stale for stale in blocked.stale),
          blocked.stale)

    # A missing `workflow` is a wildcard smuggled in through a key, so an entry that
    # skips it lifts nothing at all - even handed straight to the gate.
    unnamed = {k: v for k, v in entry.items() if k != "workflow"}
    blocked = gate_mod.run_gate(failing, REPO, SHA, ["CI", "Security"], [unnamed], 0, 0, say=QUIET, workflow_dir=None)
    check("an entry with no workflow waives nothing, so the hole cannot be reached at all",
          blocked.blocked and not blocked.accepted, (blocked.blocked, blocked.accepted))

    api = green_api()
    api.runs[0].update(conclusion="cancelled")
    for reported in api.checks:
        if reported["check_suite"]["id"] == 110 and reported["name"] == "tests (no browser)":
            reported.update(conclusion="cancelled")
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET, workflow_dir=None)
    check("a cancelled job cannot be accepted away either",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    api = green_api()
    api.runs[0].update(conclusion="failure")
    api.checks = [c for c in api.checks if c["check_suite"]["id"] != 110]
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET, workflow_dir=None)
    check("a failed run whose jobs cannot be seen is refused, never accepted",
          blocked.blocked and any("named no failing job" in b for b in blocked.blocked), blocked.blocked)

    # A waiver that matches nothing has expired: the file no longer describes this
    # commit, so it stops the release rather than printing a note nobody acts on.
    code, out, summary = cli(green_api(),
                             ["--known-failures", str(write_list({"failures": [entry]}))])
    check("a known-failures entry that matches nothing refuses the release, and names "
          "the route that works: re-running cannot remove an entry the tag carries",
          code == 1 and "not publishable" in out
          and "remove the entry on main and cut a new tag" in out
          and "re-running this job cannot remove it" in out
          and "remove it from .github/release-known-failures.json" not in out,
          out.strip()[-300:])
    check("and the stale entry is named in the job summary as a blocker",
          "**blocked** the known-failures file still accepts CI job" in summary, summary[-300:])
    blocked = gate_mod.run_gate(green_api(), REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET, workflow_dir=None)
    check("an allowance that matches nothing is said out loud, not passed over",
          any("remove it" in stale for stale in blocked.stale), blocked.stale)

    # The API itself is not something the list can waive.
    api = green_api(fail=f"/repos/{REPO}/actions/runs")
    code, out, _ = verdict(api, [])
    check("an unreadable API is a refusal, not a pass",
          code == 1 and "could not be read" in out, out.strip())
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET, workflow_dir=None)
    check("the known-failures list cannot waive an unreadable API",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=502)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                sleep=clock.sleep, clock=clock.now, say=QUIET,
                                workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("a failed read is retried inside the wait, then refused with the reason",
          blocked.blocked and len(clock.slept) > 2 and "502" in blocked.blocked[0],
          (blocked.blocked[:1], len(clock.slept)))

    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                sleep=clock.sleep, clock=clock.now, say=QUIET, workflow_dir=None)
    check("a read the token is not allowed to make refuses at once, not after an hour",
          blocked.defects and not clock.slept and "actions:read" in blocked.defects[0],
          (blocked.defects[:1], clock.slept))

    # A rate limit is GitHub saying "later", not "never": it answers with 403 or 429
    # and a header, so the header - not the status - decides whether to wait.
    def headers(**kw):
        return type("H", (), {"get": staticmethod(lambda k, d="": str(kw.get(k.lower(), "")))})()

    check("a 403 with retry-after is a throttle, and for as long as the header says",
          gate_mod.throttle_wait(403, headers(**{"retry-after": "30"}), 1000.0) == 30.0)
    check("a 403 with the primary limit spent waits until x-ratelimit-reset",
          gate_mod.throttle_wait(403, headers(**{"x-ratelimit-remaining": "0",
                                                 "x-ratelimit-reset": "1300"}), 1000.0) == 300.0)
    check("a 429 with no clock named still waits the documented minute",
          gate_mod.throttle_wait(429, headers(), 1000.0) == 60.0)
    check("a 403 with neither header is the permissions answer it claims to be",
          gate_mod.throttle_wait(403, headers(**{"x-ratelimit-remaining": "812"}), 1000.0) is None)
    check("and a 500 is not a rate limit either",
          gate_mod.throttle_wait(500, headers(**{"retry-after": "5"}), 1000.0) is None)
    check("a throttled 403 is not permanent, an unthrottled one is",
          not gate_mod.ApiError("x", 403, 30.0).permanent and gate_mod.ApiError("x", 403).permanent)
    check("a 429 is never permanent, and neither is a network failure",
          not gate_mod.ApiError("x", 429).permanent and not gate_mod.ApiError("x", 0).permanent)

    # The throttle is a wait: a gate with a wait to spend reads again and
    # publishes; the same 403 with no wait left refuses as an unfinished read,
    # never as a permissions problem.
    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403, fail_retry_after=30.0,
                    fail_limit=1)
    after = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                              sleep=clock.sleep, clock=clock.now, say=QUIET,
                              workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("a 403 that says rate limited is retried inside the wait, then publishes",
          not after.blocked and not after.pending, after.blocked or after.pending)
    check("the retry waits at least as long as GitHub asked for, not just the interval",
          clock.slept[:1] == [30.0], clock.slept[:3])

    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403, fail_retry_after=45.0,
                    fail_limit=1)
    gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                      sleep=clock.sleep, clock=clock.now, say=QUIET,
                      workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("and a longer header is honoured as long as GitHub wrote it",
          clock.slept[:1] == [45.0], clock.slept[:3])

    code, out, _ = verdict(green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403,
                                     fail_retry_after=30.0))
    check("a throttled read with no wait left is refused as unfinished, not as a token bug",
          code == 1 and "GitHub is rate limiting this token; reading again in 30s" in out and "actions:read" not in out,
          out.strip()[-300:])

    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403, fail_retry_after=30.0)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 5, 20,
                                sleep=clock.sleep, clock=clock.now, say=QUIET,
                                workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("a throttle that outlasts the wait refuses, and says the wait is what ran out",
          blocked.blocked and "still not finished after waiting 5 minutes" in blocked.blocked[0]
          and "actions:read" not in blocked.blocked[0], blocked.blocked[:1])

    # Over real HTTP, with GitHub's headers on a real 403: the gate reads them, waits
    # the second the header asked for, and publishes when the next read answers.
    server, api_base = serve(green_api(), throttle=1, throttle_status=403, throttle_after=1)
    summary = TMP / f"summary-{next(SUMMARY_IDS)}"
    started = time.monotonic()
    try:
        proc = subprocess.run(
            gate_command(api_base, ["--wait-minutes", "1", "--interval-seconds", "0.2"]),
            capture_output=True, text=True,
            env={**os.environ, "GITHUB_TOKEN": "", "GH_TOKEN": "",
                 "GITHUB_ACTIONS": "false", "GITHUB_STEP_SUMMARY": str(summary)})
    finally:
        server.shutdown()
        server.server_close()
    log = proc.stdout + proc.stderr
    check("the command retries a real 403 that carries Retry-After and publishes",
          proc.returncode == 0 and "GitHub is rate limiting this token; reading again in 1s" in log, log.strip()[:400])
    check("the retry actually held off for the second the header asked for",
          time.monotonic() - started >= 1.0, f"{time.monotonic() - started:.2f}s")
    check("and it never told the operator to go and check the token",
          "actions:read" not in log, log.strip()[:400])

    # What a maintainer watching the tag job sees while the gate waits. The old inline
    # loop echoed the check state every poll; the gate must not turn that into an hour
    # of silence, and a refusal for time running out has to name the bound that fired.
    lines: list[str] = []
    clock = Clock()
    api = green_api()
    api.runs[0].update(status="queued", conclusion=None)
    api.runs[1].update(status="in_progress", conclusion=None)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                sleep=clock.sleep, clock=clock.now, say=lines.append,
                                workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("one workflow catalog read across polls", sum(path.endswith("/actions/workflows") for path, _ in api.calls) == 1)
    checks_that_waited = [ln for ln in lines if "waiting" in ln and "CI: queued" in ln]
    check("every poll says what is still unfinished", len(checks_that_waited) > 2, checks_that_waited[:2])
    re_reading = [ln for ln in lines if "re-reading in" in ln]
    check("every poll says how long is left and names the bound it counts down",
          re_reading and all("of the 60 minutes wait left" in ln and "RELEASE_GATE_WAIT_MINUTES" in ln
              for ln in re_reading), re_reading[:2])
    check("the wait says where both knobs are set, once",
          any("RELEASE_GATE_INTERVAL_SECONDS" in ln and "docs/generation-caps.md" in ln
              for ln in lines), lines[:3])
    check("the exhausted refusal names the bound, the flag and the environment name",
          blocked.blocked and "still not finished after waiting 60 minutes" in blocked.blocked[0]
          and "--wait-minutes" in blocked.blocked[0]
          and "RELEASE_GATE_WAIT_MINUTES" in blocked.blocked[0]
          and "docs/generation-caps.md" in blocked.blocked[0], blocked.blocked[:1])

    # The same bound through the command line the workflow actually runs, with real
    # sleeping: this is the path a maintainer hits, and the ledger documents it.
    waiting = green_api()
    waiting.runs[0].update(status="in_progress", conclusion=None)
    started = time.monotonic()
    code, out, summary = cli(waiting, ["--wait-minutes", "0.05", "--interval-seconds", "1"])
    waited = time.monotonic() - started
    check("the command waits for an unfinished run and then refuses", code == 1, out.strip()[-300:])
    check("the wait it waited is the one it was given", 3.0 <= waited < 30.0, f"{waited:.1f}s")
    check("the log echoed the wait instead of hanging silently",
          out.count("  waiting    read") >= 3, out.strip()[-400:])
    check("the refusal tells the operator which bound fired and how to raise it",
          "still not finished after waiting 3 seconds" in out
          and "raise --wait-minutes / RELEASE_GATE_WAIT_MINUTES" in out, out.strip()[-400:])
    check("and the same words reach the job summary and the Actions annotations",
          "still not finished after waiting 3 seconds" in summary
          and any(ln.startswith("::error::") and "RELEASE_GATE_WAIT_MINUTES" in ln
                  for ln in out.splitlines()), summary[-300:])

    # The same command a maintainer would run, for a required workflow that never
    # reported: it must come back on the short bound rather than the hour.
    never = green_api()
    never.runs = [never.runs[0]]
    started = time.monotonic()
    code, out, summary = cli(never, ["--wait-minutes", "5", "--interval-seconds", "1",
                                     "--missing-run-minutes", "0.05"])
    waited = time.monotonic() - started
    check("the command refuses a workflow that never ran on the short bound",
          code == 1 and "Security: no run reported" in out and waited < 30.0, f"{waited:.1f}s")
    check("and the refusal it logs names the short bound, not the wait",
          "--missing-run-minutes" in out and "0.05 minute" not in out
          and "3 seconds" in out, out.strip()[-400:])
    check("with the same words in the job summary, markdown-escaped so the knob reads "
          "as itself rendered",
          "Security: no run reported" in summary
          and "RELEASE\\_GATE\\_MISSING\\_RUN\\_MINUTES" in summary,
          summary[-300:])

    # Pagination: the answer that matters may be on the last page.
    many = [wf_run("CI", run_id=i + 1, suite=(i + 1) * 10) for i in range(140)]
    api = FakeAPI(runs=many + [wf_run("Security", run_id=999, suite=9990),
                               wf_run("Security", run_id=1000, suite=10000, conclusion="failure")],
                  checks=[job("dependencies", 10000, conclusion="failure"),
                          job("secrets", 10000)])
    code, out, _ = verdict(api)
    check("every page is read, so the newest Security run is the one judged",
          code == 1 and 'Security: job "dependencies" concluded failure' in out
          and "run 1000" in out, out.strip()[:300])

    # Bad input is exit 2 and says so: a broken gate must not look like a clean one.
    code, out, _ = verdict(green_api(), ["--sha", "main"])
    check("a branch name instead of a commit id is refused as bad input",
          code == 2 and "40-character commit id" in out, out.strip())
    code, out, _ = verdict(green_api(), ["--sha", SHA[:8]])
    check("an abbreviated commit id is refused as bad input", code == 2, out.strip())
    code, out, _ = verdict(green_api(), ["--workflows", " "])
    check("an empty required list is refused as bad input", code == 2, out.strip())
    # A knob that is not a value the gate can act on has to fail like the others: it
    # changes what the gate *does*, which is worse than a message it ignores.
    code, out, _ = verdict(green_api(), ["--wait-minutes", "-1"])
    check("a negative wait is bad input, not a silent 'refuse at once'",
          code == 2 and "not a value the gate can act on" in out
          and "wait-forever" in out, out.strip())
    code, out, _ = verdict(green_api(), ["--wait-minutes", "60", "--interval-seconds", "0"])
    check("a zero interval while waiting is bad input, not a loop that never pauses",
          code == 2 and "--interval-seconds" in out and "secondary rate limit" in out, out.strip())
    code, out, _ = verdict(green_api(), ["--missing-run-minutes", "-1"])
    check("a negative missing-run bound is bad input too",
          code == 2 and "--missing-run-minutes" in out, out.strip())
    code, out, _ = cli(green_api(), env={"RELEASE_GATE_MISSING_RUN_MINUTES": "soon"}, bare=True)
    check("and so is a missing-run bound that is not a number of minutes",
          code == 2 and "RELEASE_GATE_MISSING_RUN_MINUTES" in out, out.strip()[-300:])
    code, out, _ = verdict(green_api(), ["--wait-minutes", "inf"])
    check("an infinite wait is bad input, not a job GitHub cancels at 6 hours",
          code == 2 and "finite" in out, out.strip())
    code, out, _ = verdict(green_api(), ["--interval-seconds", "nan"])
    check("not a number is bad input too", code == 2 and "finite" in out, out.strip())
    code, out, _ = verdict(green_api(), ["--wait-minutes", "0", "--interval-seconds", "0"])
    check("0 refuses at once, and needs no interval to do it", code == 0, out.strip()[-200:])
    code, out, _ = cli(green_api(), env={"RELEASE_GATE_WAIT_MINUTES": "not-a-number"}, bare=True)
    check("the same rule for the environment: a bad name fails loudly, before any read",
          code == 2 and "RELEASE_GATE_WAIT_MINUTES" in out, out.strip()[-300:])
    code, out, _ = cli(green_api(), env={"RELEASE_GATE_WAIT_MINUTES": "-5"}, bare=True)
    check("including a negative wait from the environment", code == 2 and "--wait-minutes" in out,
          out.strip()[-300:])
    code, out, _ = cli(green_api(), env={"RELEASE_REQUIRED_WORKFLOWS": " "}, bare=True)
    check("and an empty required list from the environment", code == 2 and "--workflows" in out,
          out.strip()[-200:])
    code, out, _ = verdict(green_api(), ["--repo", "troubadour"])
    check("a repo without an owner is refused as bad input", code == 2, out.strip())
    # The known-failures file's own rules.
    def lint_problems(body) -> list[str]:
        return gate_mod.validate_allowances(body, "list.json")[1]

    ok_entry = {"check": "tests (browser)", "workflow": "CI", "reason": "flake", "issue": "#77",
                "suites": ["test_owner_setup_ui.py"], "expires": SOON}
    check("a complete entry is accepted", lint_problems({"failures": [ok_entry]}) == [],
          lint_problems({"failures": [ok_entry]}))
    check("a wildcard is refused", lint_problems({"failures": [{**ok_entry, "check": "*"}]}),
          lint_problems({"failures": [{**ok_entry, "check": "*"}]}))
    check("a wildcard inside a longer name is refused",
          lint_problems({"failures": [{**ok_entry, "check": "tests*"}]}))
    no_reason = {k: v for k, v in ok_entry.items() if k != "reason"}
    no_issue = {k: v for k, v in ok_entry.items() if k != "issue"}
    check("an entry with no reason is refused", lint_problems({"failures": [no_reason]}))
    check("an entry with no linked issue is refused", lint_problems({"failures": [no_issue]}))
    check("an entry whose issue is free text is refused",
          lint_problems({"failures": [{**ok_entry, "issue": "the maintainer said so"}]}))
    check("an entry naming no check is refused",
          lint_problems({"failures": [{**ok_entry, "check": "  "}]}))
    check("an entry naming no workflow is refused (it would waive the job everywhere)",
          lint_problems({"failures": [{k: v for k, v in ok_entry.items() if k != "workflow"}]}))
    check("an entry whose workflow is blank is refused",
          lint_problems({"failures": [{**ok_entry, "workflow": "   "}]}))
    check("a wildcard workflow is refused", lint_problems({"failures": [{**ok_entry, "workflow": "C*"}]}))
    check("a Security entry for a CI job is refused",
          lint_problems({"failures": [ok_entry, {**ok_entry, "workflow": "Security"}]}) != [],
          lint_problems({"failures": [ok_entry, {**ok_entry, "workflow": "Security"}]}))
    check("and the same job in the same workflow twice is",
          lint_problems({"failures": [ok_entry, dict(ok_entry)]}))
    check("an unknown key is refused", lint_problems({"failures": [{**ok_entry, "forever": True}]}))
    check("an unknown top-level key is refused", lint_problems({"failures": [], "skip": True}))
    check("a list that is not an object is refused", lint_problems([ok_entry]))
    check("failures that is not a list is refused", lint_problems({"failures": {"a": 1}}))
    check("a bare issue number counts as a link",
          lint_problems({"failures": [{**ok_entry, "issue": "#77"}]}) == [])

    broken = TMP / "broken-known-failures.json"
    broken.write_text("{ not json")
    code, out, _ = verdict(green_api(), ["--known-failures", str(broken)])
    check("a known-failures file that does not parse is bad input, not an empty list",
          code == 2 and "cannot be read" in out, out.strip())
    bad_list = broken.with_name("wildcard-known-failures.json")
    bad_list.write_text(json.dumps({"failures": [{**ok_entry, "check": "*"}]}))
    code, out, _ = verdict(green_api(), ["--known-failures", str(bad_list)])
    check("a wildcard in the committed file stops the release as bad input", code == 2, out.strip())
    lint_summary = TMP / f"summary-{next(SUMMARY_IDS)}"
    linted = io.StringIO()
    with redirect_stdout(linted), private_summary(lint_summary):
        code = gate_mod.main(["--lint-known-failures", str(bad_list)])
    check("--lint-known-failures reports the same defect, with the same exit status, for the dry run",
          code == 2 and "wildcard" in linted.getvalue(), linted.getvalue().strip())
    # Round 13: the lint refusal goes through bad_input, so the pull request that
    # introduced it gets the summary row CONTRIBUTING sends the operator to - the
    # dry run's `bash -e` step dies here, and log-only output left it empty.
    check("and the lint refusal writes the summary row too, not just the log",
          code == 2 and "not a valid known-failures list" in lint_summary.read_text(),
          lint_summary.read_text()[-200:] if lint_summary.is_file() else "(no summary)")

    # The file this repository commits, and how the workflow calls it.
    committed = ROOT / ".github" / "release-known-failures.json"
    linted = io.StringIO()
    with redirect_stdout(linted), private_summary(TMP / f"summary-{next(SUMMARY_IDS)}"):
        code = gate_mod.main(["--lint-known-failures", str(committed)])
    body = json.loads(committed.read_text())
    check("this repository's known-failures list is valid", code == 0, linted.getvalue().strip())
    check("and accepts nothing today, so every release needs a green commit",
          body.get("failures") == [], body)

    # The prose and the schema are one rule, so neither can drift in the one
    # mechanism that can turn a red job into a published release. Slice the
    # release-gate block out of the document first: `check` and `workflow` are
    # ordinary vocabulary elsewhere in CONTRIBUTING.md (review round 5).
    about = str(body.get("_about", ""))
    contributing = (ROOT / "CONTRIBUTING.md").read_text()
    start = contributing.index("**What must be green to publish")
    # The slice ends at a structural anchor of its own - the paragraph that maps
    # the gate's modules onto the seam; ending it at the keys' own last occurrences
    # was a tautology that raised ValueError on an absent key (review round 12).
    terminus = contributing.index("Five files, along the seam", start)
    section = contributing[start:terminus]
    for key in sorted(gate_mod.ENTRY_KEYS):
        check(f"the file's own `_about` names `{key}` as required", f"`{key}`" in about,
              about[:120])
        check(f"and CONTRIBUTING's release-gate section names `{key}` as required",
              f"`{key}`" in section, f"missing `{key}` in the release section")

    # The required-workflow list is parsed here and nowhere else, because a workflow
    # name may hold spaces and a comma is the only separator.
    check("a workflow name may hold spaces",
          gate_mod.parse_workflows("CI, PR title ,Android,") == ["CI", "PR title", "Android"],
          gate_mod.parse_workflows("CI, PR title ,Android,"))
    out, own = io.StringIO(), TMP / f"summary-{next(SUMMARY_IDS)}"
    with redirect_stdout(out), private_summary(own):
        code = gate_mod.main(["--workflows", "CI, Security, Release", "--lint-required"])
    check("--lint-required resolves each name through the workflow lookup and prints "
          "the names the gate itself would use, one per line",
          code == 0 and out.getvalue().splitlines() == ["CI", "Security", "Release"],
          out.getvalue())
    out, own = io.StringIO(), TMP / f"summary-{next(SUMMARY_IDS)}"
    with redirect_stdout(out), private_summary(own):
        code = gate_mod.main(["--workflows", " , ", "--lint-required"])
    check("a required list that names nothing is bad input here too", code == 2, out.getvalue())
    check("and bad input is legible where CONTRIBUTING sends an operator to look, not "
          "just exit 2 in a scrolling log",
          "Release gate input" in own.read_text() and "bad input" in own.read_text(),
          own.read_text()[-200:] if own.is_file() else "(no summary)")
    # --list-required printed the raw names with no resolution and lost its only
    # consumer in round 8; round 13 folds its printing into --lint-required and
    # drops it - two flags differing by one validation step survive only to cause
    # confusion.
    try:
        gate_mod.main(["--workflows", "CI", "--list-required"])
        gone = False
    except SystemExit as exc:
        gone = exc.code == 2
    check("and the superseded --list-required is gone: argparse refuses it", gone)

    # End to end: the same decisions through the command line and a real HTTP API.
    code, out, summary = cli(green_api())
    check("the command publishes on green", code == 0 and "OK:" in out, out.strip())
    check("the job summary says the commit may be published, and why",
          SHA in summary and "Gate passed:" in summary and "publishing may proceed" in summary
          and "CI: success (run 11" in summary, summary)
    check("and does not claim a release that this step has not published yet",
          "Published" not in summary, summary)
    check("the job summary holds no runner commands, only what a person reads",
          "::" not in summary, summary)

    api = green_api()
    api.runs[0]["conclusion"] = "failure"
    fail_job(api, 110, "tests (no browser)")
    code, out, summary = cli(api)
    check("the command refuses a failing CI run and names the job",
          code == 1 and 'CI: job "tests (no browser)" concluded failure' in out, out.strip())
    check("and annotates the refusal for the Actions log", "::error::" in out, out.strip())
    check("and writes the same named blockers to the job summary",
          code == 1 and "Refused" in summary
          and 'blocked** CI: job "tests (no browser)" concluded failure' in summary, summary)
    code, out, _ = cli(api, env={"GITHUB_ACTIONS": "false"})
    check("outside Actions the log stays plain text", code == 1 and "::error::" not in out, out.strip())

    code, out, _ = cli(green_api(fail=f"/repos/{REPO}/commits"))
    check("the command refuses when the API will not answer", code == 1 and "could not be read" in out,
          out.strip()[:300])
    code, out, _ = cli(green_api(), ["--sha", SHA[:12]])
    check("the command will not run on an abbreviated commit id", code == 2, out.strip())

    # --- this round: what a permanent answer actually says -------------------
    # Every permanent status refuses at once and names its own cause - a 422 for a
    # commit GitHub has never heard of must not send the operator to audit a token.
    for status, want in ((401, "token was rejected"), (404, "no such repository"),
                         (422, "malformed")):
        code, out, _ = verdict(green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=status))
        # A 401 really is the token, so it keeps the permissions hint; 404 and 422
        # must not send anyone to audit it.
        check(f"a {status} refusal names its own cause",
              code == 1 and want in out and "waiting will not help" in out
              and ("actions:read" in out) == (status == 401), out.strip()[-260:])
    code, out, _ = verdict(green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403))
    check("only a 403 that carries no rate-limit header is told to check the token",
          code == 1 and "actions:read" in out and "no such repository" not in out,
          out.strip()[-260:])
    # The routing follows the cause (review rounds 10, 13): every permanent status
    # comes from the gate's own inputs - the repository, the commit, or the token's
    # permissions - so all of them, the headerless 403 included, refuse with the
    # defect tail; the 403 used to stay a "blocker that waiting can clear", but
    # `permanent` short-circuits the wait, sending the operator to re-run a run
    # that never answered.
    code, out, _ = verdict(green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=404))
    check("a 404 refusal routes to the defect tail, not the re-run one",
          code == 1 and "no re-run fixes this refusal" in out
          and "gh run rerun" not in out, out.strip()[-300:])
    code, out, _ = verdict(green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403))
    check("and a headerless 403 routes there too: it never waits, so it is a defect "
          "of the gate's token, not a re-runnable blocker of the commit",
          code == 1 and "no re-run fixes this refusal" in out
          and "gh run rerun" not in out and "actions:read" in out,
          out.strip()[-300:])

    # GitHub answers a secondary rate limit with 403 and no headers sometimes, and
    # its guidance is then to wait at least a minute and retry.
    check("a 403 whose body says rate limit waits the documented minute",
          gate_mod.throttle_wait(403, {}, 1000.0, "You have exceeded a secondary rate limit")
          == 60.0, gate_mod.throttle_wait(403, {}, 1000.0, "secondary rate limit"))
    check("a 403 that says nothing about a rate limit is still the permissions answer",
          gate_mod.throttle_wait(403, {}, 1000.0, "Resource not accessed by integration") is None)
    server, api_base = serve(green_api(), throttle=0)
    try:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "release_ci_gate.py"),
             "--repo", REPO, "--sha", SHA, "--api-base", api_base, "--known-failures", "",
             "--wait-minutes", "0", "--interval-seconds", "0", "--workflows", "Nothing"],
            capture_output=True, text=True,
            env={**os.environ, "GITHUB_TOKEN": "", "GH_TOKEN": "",
                 "GITHUB_ACTIONS": "false", "GITHUB_STEP_SUMMARY": str(TMP / "never")})
    finally:
        server.shutdown()
        server.server_close()
    check("the refusal says what to do next, not just what is wrong",
          "next: no re-run fixes this refusal" in proc.stdout
          and "gh run rerun" not in proc.stdout and "CONTRIBUTING.md" in proc.stdout,
          proc.stdout.strip()[-300:])

    # The excerpt is a cut, and a cut with no marker reads as GitHub's whole answer.
    long_body = "x" * 400
    check("an excerpt says it was cut", gate_mod.excerpt(long_body).endswith("[cut at 200 chars]")
          and len(gate_mod.excerpt(long_body)) < len(long_body), gate_mod.excerpt(long_body)[-40:])
    check("and an excerpt that fits is left alone", gate_mod.excerpt("short") == "short")

    # --- this round: one line of text from anywhere --------------------------
    messy = {"check": "tests (no browser)", "workflow": "CI",
             "reason": "flake\nsee **the tracker** for #77\n::error::pwned\n"
                       "- not a new bullet",
             "issue": "#77", "suites": ["test_issue_drafting.py"], "expires": SOON}
    check("a reason that holds newlines is collapsed to one line",
          "\n" not in gate_mod.describe(messy, "CI", "tests (no browser)"),
          gate_mod.describe(messy, "CI", "tests (no browser)"))
    check("and the annotation it becomes is one log line",
          "\n" not in gate_mod.annotate("warning", "a\nb")
          and gate_mod.annotate("error", "100%") == "::error::100%25",
          gate_mod.annotate("error", "100%"))
    entry_file = write_list({"failures": [messy]})
    failing_messy = green_api()
    failing_messy.runs[0]["conclusion"] = "failure"
    fail_job(failing_messy, 110, "tests (no browser)")
    code, out, summary = cli(failing_messy, ["--known-failures", str(entry_file)])
    accepted_rows = [ln for ln in summary.splitlines() if ln.startswith("- accepted CI: job")]
    check("an accepted failure with free text is one bullet in the job summary, "
          "markdown-escaped so it cannot render as a mislabelled link",
          code == 0 and len(accepted_rows) == 1
          and "see \\*\\*the tracker\\*\\*" in summary
          and "see **the tracker**" not in summary,
          summary[-300:])
    # The property, not a spelling of it: a reason carrying an annotation of its own
    # must not add a line to the log. The old check grepped for a prefix no log
    # line could carry, so it could not fail (review round 5).
    forged = [ln for ln in out.splitlines() if ln.startswith("::")]
    check("a reason carrying an annotation forges no second annotation line",
          code == 0 and len(forged) == 2
          and all(ln.startswith("::warning::CI: ") for ln in forged)
          and not any(ln.startswith("::error::") for ln in forged),
          out[-300:])
    def one_column(ln: str) -> bool:
        # The label column, plus the two refusal shapes that are not labels:
        # blockers print as `  - <text>` and the recovery tail as `  next:`.
        if ln.startswith(("  - ", "  next:", "  note:")):
            return True
        return ln[2:12].strip() in {"ok", "accepted", "waived", "unfinished", "waiting"}

    check("the gate's own labels all sit in one column, and every label it "
          "advertises is one it can print (the note channel is gone)",
          all(one_column(ln) for ln in out.splitlines()
              if ln.startswith("  ") and ln[2:12].strip()), out[:200])
    # The same rule over a refusal log, where the aligned column matters most:
    # the blocker rows and the recovery tail are not label rows and must not
    # pretend to be (review round 8).
    ref_api = green_api()
    ref_api.runs[0].update(conclusion="failure")
    fail_job(ref_api, 110, "tests (no browser)")
    rcode, rout, _ = verdict(ref_api)
    check("and the column rule holds over a refusal log too",
          rcode == 1 and all(one_column(ln) for ln in rout.splitlines()
                             if ln.startswith("  ") and ln[2:12].strip()), rout[:200])

    # --- this round: the inputs that land in a request path ------------------
    for bad in ("troubadour", "owner/repo/extra", "owner/repo?x=1", "owner/repo#frag",
                "owner/repo;rm", "owner/ repo", "owner/..", "../owner", "owner/."):
        code, out, _ = verdict(green_api(), ["--repo", bad])
        check(f"--repo {bad!r} is bad input, because it lands in the request path",
              code == 2 and "OWNER/REPO" in out, out.strip()[:160])
    code, out, _ = verdict(green_api(), ["--repo", "Daxiongmao87/troubadour"])
    check("and a plain OWNER/REPO is accepted", code == 0, out.strip()[:160])

    # --- this round: where the token is sent ---------------------------------
    # `--api-base` is an input and this is the request that carries the credential,
    # so the destination is checked before the token is attached.
    for bad in ("http://api.github.com", "ftp://api.github.com", "https:///nohost",
                "http://example.invalid", "not a url"):
        check(f"an API root of {bad!r} is refused before any token goes to it",
              gate_mod.api_root_problem(bad) is not None, gate_mod.api_root_problem(bad))
    check("a root carrying credentials of its own is refused",
          gate_mod.api_root_problem("https://user:pw@api.github.com") is not None)
    for good in ("https://api.github.com", "https://github.example.com/api/v3",
                 "http://127.0.0.1:8080", "http://localhost"):
        check(f"and {good!r} is allowed", gate_mod.api_root_problem(good) is None,
              gate_mod.api_root_problem(good))
    code, out, _ = cli(green_api(), ["--api-base", "http://example.invalid"],
                       env={"GITHUB_TOKEN": "x"})
    check("the command refuses a non-https API root as bad input",
          code == 2 and "https API root" in out, out.strip()[:200])
    before = RedirectHandler.served   # a delta, not an absolute: the next redirect
    # check above must not turn this red for a reason unrelated to the rule
    server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        proc = subprocess.run(gate_command(f"http://127.0.0.1:{server.server_address[1]}"),
                              capture_output=True, text=True,
                              env={**os.environ, "GITHUB_TOKEN": "", "GH_TOKEN": "",
                                   "GITHUB_ACTIONS": "false",
                                   "GITHUB_STEP_SUMMARY": str(TMP / "redirect-summary")})
        code, out = proc.returncode, proc.stdout + proc.stderr
    finally:
        server.shutdown()
        server.server_close()
    check("a redirect to a host the token may not be sent to is refused, not followed",
          code == 1 and "refusing to follow a redirect" in out
          and "not an https API root" in out,
          out.strip()[-300:])
    # The count the name claims: the stand-in answered exactly the one request the
    # gate sent, so nothing went to the host the redirect names - the old check
    # asserted only that the message mentioned the hop, either way (review round).
    check("and the stand-in served exactly the one request, never the redirect target",
          RedirectHandler.served - before == 1, f"served {RedirectHandler.served - before}")

    # The token is a credential, and the log of a release job is read by whoever
    # comes next: it must never carry it, whatever the read answered.
    secret = "ghS_" + "secret_never_printed"
    server, api_base = serve(green_api(fail=f"/repos/{REPO}/actions/runs"))
    try:
        proc = subprocess.run(gate_command(api_base), capture_output=True, text=True,
                              env={**os.environ, "GITHUB_TOKEN": secret,
                                   "GITHUB_ACTIONS": "true",
                                   "GITHUB_STEP_SUMMARY": str(TMP / "token-summary")})
    finally:
        server.shutdown()
        server.server_close()
    leaked_log = secret in proc.stdout + proc.stderr
    leaked_summary = secret in (TMP / "token-summary").read_text()
    check("the token never reaches the log or the job summary, even in a failure",
          proc.returncode == 1 and not leaked_log and not leaked_summary,
          (proc.returncode, leaked_log, leaked_summary))

    # --- this round: a list that was named and is not there -----------------
    code, out, _ = verdict(green_api(), ["--known-failures", str(TMP / "no-such-list.json")])
    check("a known-failures path that does not exist is bad input, not an empty list",
          code == 2 and "no such file" in out, out.strip()[-300:])
    linted = io.StringIO()
    with redirect_stdout(linted), private_summary(TMP / f"summary-{next(SUMMARY_IDS)}"):
        code = gate_mod.main(["--lint-known-failures", str(TMP / "no-such-list.json")])
    check("and the dry run says so with the same exit status",
          code == 2 and "no such file" in linted.getvalue(), linted.getvalue().strip())
    code, out, _ = verdict(green_api(), ["--known-failures", ""])
    check("while an empty --known-failures is still the documented opt-out", code == 0, out.strip())
    check("and the run says which list it read",
          "known failures: " in out and "none" in out, out.strip()[:200])

    # --- this round: an entry's `issue` is evidence --------------------------
    for bad in ("http://github.com/o/r/issues/1", "the maintainer said so", "https://evil.example/#77",
                "https://github.com/o/r/discussions/1", "#", ""):
        problems = lint_problems({"failures": [{**ok_entry, "issue": bad}]})
        check(f"an issue of {bad!r} is not a decision anyone can check", problems, problems)
    for good in ("#77", "https://github.com/Daxiongmao87/troubadour/issues/77",
                 "https://github.com/Daxiongmao87/troubadour/pull/52"):
        check(f"and {good!r} is", lint_problems({"failures": [{**ok_entry, "issue": good}]}) == [],
              lint_problems({"failures": [{**ok_entry, "issue": good}]}))

    # --- this round: a green run whose jobs never ran ------------------------
    # The pass condition is a whole run's conclusion, so a job an `if:` takes off a
    # push is invisible in it: Security concludes success with Bandit never run.
    api = green_api()
    for reported in api.checks:
        if reported["check_suite"]["id"] == 120 and reported["name"] == "static analysis":
            reported.update(conclusion="skipped")
    code, out, _ = verdict(api)
    check("a required job reported as skipped refuses, though the run concluded success",
          code == 1 and 'job "static analysis" was skipped' in out, out.strip()[-300:])
    check("and the refusal says why that matters, and names the fix that is not a "
          "re-run: a skipped job is skipped again on every re-run of the tag",
          "no known-failures entry can lift" in out and "no re-run fixes this refusal" in out
          and "the only fix is on `main`" in out,
          out.strip()[-300:])
    api = green_api()
    api.checks = [c for c in api.checks
                  if not (c["check_suite"]["id"] == 120 and c["name"] == "dependencies")]
    code, out, _ = verdict(api)
    check("a required job that never reported at all refuses too",
          code == 1 and 'job "dependencies" never reported' in out, out.strip()[-300:])
    # The expectation comes from the workflow's own file; the lists it yields are
    # pinned as literals in the kit (review round 10), so a parser regression that
    # drops a job fails here and not only in the parser's own unit checks.
    check_expectations_pinned()
    check("a job whose own `if:` keeps it off a push is not expected",
          "dependency review" not in gate_mod.push_jobs(
              (ROOT / ".github" / "workflows" / "security.yml").read_text().splitlines()))
    gaps = gate_mod.job_expectation_problems(str(TMP / "no-such-workflows"), "CI", 1)
    check("a workflow file that cannot be read refuses, it is not a note nobody acts on",
          len(gaps) == 1 and "no file naming it" in gaps[0]
          and "refusing a run this gate cannot ask about" in gaps[0], gaps)

    # --- this round: the workflow list itself, when it cannot be read --------
    code, out, _ = verdict(green_api(workflows=()))
    check("a workflow list the API answers with nothing refuses, it does not pass",
          code == 1 and "listed no workflows at all" in out, out.strip()[-300:])
    code, out, _ = verdict(FakeAPI(runs=[], checks=[], workflows=("CI", "Security")))
    check("and a commit with no runs at all refuses on the runs, not on a guess",
          code == 1 and "no run reported" in out and "listed no workflows" not in out,
          out.strip()[-300:])
    code, out, _ = verdict(green_api(fail=f"/repos/{REPO}/actions/workflows"))
    check("and a workflow list the API will not answer refuses as unreadable",
          code == 1 and "could not be read" in out, out.strip()[-300:])

    # The common mixed state: CI still going, Security never reported. The refusal
    # names the blocker and still says what was left running.
    clock = Clock()
    api = green_api()
    api.runs[0].update(status="queued", conclusion=None)
    api.runs = [api.runs[0]]
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                               sleep=clock.sleep, clock=clock.now, say=QUIET,
                               workflow_dir=gate_mod.WORKFLOWS_DIR)
    check("when the short bound fires, the running workflow is still reported",
          any("Security: no run reported" in b for b in result.blocked)
          and any("CI: queued" in pending for pending in result.pending)
          and not any(b.startswith("CI:") for b in result.blocked),
          (result.blocked, result.pending))

    # --- this round: the ledger quotes the numbers the code defines ----------
    ledger = (ROOT / "docs" / "generation-caps.md").read_text().splitlines()
    def ledger_cell(needle: str) -> str:
        # The three transport constants live in the reading half of the gate
        # (`release_gate_api.py`), the two waits in the deciding half; the row names
        # whichever module holds the number.
        rows = [ln for ln in ledger
                if ("release_ci_gate" in ln or "release_gate_api" in ln) and needle in ln]
        return rows[0].split("|")[2].strip() if rows else ""
    for needle, want in (("--wait-minutes", f"{gate_mod.DEFAULT_WAIT_MINUTES:g} / "
                                            f"{gate_mod.DEFAULT_INTERVAL_S:g}"),
                         ("--missing-run-minutes", f"{gate_mod.DEFAULT_MISSING_RUN_MINUTES:g}"),
                         ("REQUEST_TIMEOUT_S", f"{gate_mod.REQUEST_TIMEOUT_S:g}"),
                         ("PAGE_SIZE", f"{gate_mod.PAGE_SIZE:g}"),
                         ("ERROR_BODY_CHARS", f"{gate_mod.ERROR_BODY_CHARS:g}")):
        check(f"the ledger row for {needle} quotes the number the code defines",
              ledger_cell(needle) == want, f"{needle}: ledger says {ledger_cell(needle)!r}")
    # Isolation, proved: the gate writes a job summary when the environment names
    # one. Its own call, not whichever verdict happened to be first: SUMMARY_IDS
    # is shared, so another check's file would change what this asserts about.
    _, _, own = verdict(green_api())
    check("the gate really does write a job summary when the environment names one",
          "Release gate for" in own and "Gate passed:" in own, own[:160])
    # Content-independent: the file the runner owns must still hold exactly what
    # was written at the top of this file. Outside Actions RUNNER_OWNED falls
    # back to the file the isolation redirects to, so this bites inside CI only.
    leaked = RUNNER_OWNED.read_text() if RUNNER_OWNED.is_file() else ""
    check("and none of this suite's gate sections reached the CI job summary it runs in",
          leaked == RUNNER_BEFORE, leaked[-200:])

    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
