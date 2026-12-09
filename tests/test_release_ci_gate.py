"""scripts/release_ci_gate.py: never publish a release whose commit is red or unfinished (#76).

The gate stands between `git push --tags` and a GitHub release that the updater
offers to every instance (#43), so it is tested the way that matters: each rule
gets the verdict that must be refused, with the blocking check named, and the one
that must publish. Expected values, written first:

* green `CI` and `Security` for the exact commit publish;
* a failed, cancelled, skipped, unfinished or missing run refuses, and the log
  says which workflow and which job;
* results reported for any other commit - a branch head, a later commit - never
  satisfy the gate, even when the API hands them back;
* an unfinished run is waited for, then refused when the wait runs out, and
  publishes if it goes green inside the wait;
* the escape hatch is the committed known-failures list: it lifts a job that
  reported failure, only with a reason and a linked issue, never a wildcard,
  never an unfinished or cancelled job, and it never silences the API itself.

Standard library only, and no network: the unit tests hand the gate a fake
fetch, the command tests run the real script against a local stand-in for the
GitHub API.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import release_ci_gate as gate_mod  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
# A directory of this run's own. The gate appends to $GITHUB_STEP_SUMMARY, so a
# file named the same in an earlier run of this suite would be read back with the
# previous run's verdicts still in it - a refusal from last hour sitting in front of
# today's green section, which is how a check about the happy path reads a refusal.
TMP = Path(os.environ.get("TMPDIR", "/tmp")) / f"release-ci-gate-tests-{os.getpid()}"
TMP.mkdir(parents=True, exist_ok=True)

# Hermetic against the Actions environment. This suite runs inside CI, where
# $GITHUB_STEP_SUMMARY is the real job summary of the run that runs it and
# $GITHUB_ACTIONS is true - and the gate writes a summary section and `::error::`
# annotations whenever it sees either. Without this, every refusing verdict below
# appends a fabricated "Release gate for 0123..." section to the CI job summary, so
# the gate writes to a file of the check's own instead (see `verdict`), and the file
# standing in for the runner's own summary is checked at the end to prove nothing was
# written to it. The CLI cases set both variables explicitly; they are testing them.
RUNNER_SUMMARY = TMP / "runner-owned-job-summary.md"
RUNNER_SUMMARY.write_text("## CI job summary as the runner wrote it\n")
RUNNER_OWNED = Path(os.environ.get("GITHUB_STEP_SUMMARY") or RUNNER_SUMMARY)
RUNNER_BEFORE = RUNNER_OWNED.read_text() if RUNNER_OWNED.is_file() else ""
os.environ["GITHUB_STEP_SUMMARY"] = str(RUNNER_SUMMARY)
os.environ.pop("GITHUB_ACTIONS", None)


@contextlib.contextmanager
def private_summary(path: Path):
    """Point $GITHUB_STEP_SUMMARY at `path` for the duration of one in-process call."""
    saved = os.environ.get("GITHUB_STEP_SUMMARY")
    os.environ["GITHUB_STEP_SUMMARY"] = str(path)
    try:
        yield path
    finally:
        if saved is None:
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
        else:
            os.environ["GITHUB_STEP_SUMMARY"] = saved
SUMMARY_IDS = iter(range(1, 1000))
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "9999999999999999999999999999999999999999"
REPO = "octo/troubadour"


def check(name: str, ok: bool, detail: object = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail).replace(chr(10), ' | ')[:220]}")


def wf_run(name, sha=SHA, status="completed", conclusion="success", event="push",
           run_id=1, suite=None):
    return {"id": run_id, "name": name, "head_sha": sha, "status": status,
            "conclusion": conclusion, "event": event, "run_number": run_id,
            "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
            "check_suite_id": suite if suite is not None else run_id * 10}


def job(name, suite, status="completed", conclusion="success", sha=SHA):
    return {"name": name, "head_sha": sha, "status": status, "conclusion": conclusion,
            "check_suite": {"id": suite}}


class FakeAPI:
    """The three endpoints the gate reads, answering like GitHub does.

    ignore_head_sha stands in for a proxy or a stale cache that hands back the
    branch head's runs when asked for one commit: the gate must not believe it.
    """

    def __init__(self, runs=(), checks=(), workflows=("CI", "Security", "CodeQL"),
                 ignore_head_sha=False, fail=None, fail_status=502, fail_retry_after=None,
                 green_after=None, fail_limit=None):
        self.runs, self.checks, self.workflows = list(runs), list(checks), list(workflows)
        self.ignore_head_sha, self.fail = ignore_head_sha, fail
        self.fail_status, self.fail_retry_after = fail_status, fail_retry_after
        self.green_after, self.fail_limit = green_after, fail_limit
        self.quiet_reads = self.fail_count = 0
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, path, params):
        self.calls.append((path, dict(params)))
        if self.green_after is not None and path.endswith("/actions/runs"):
            self.quiet_reads += 1
            if self.quiet_reads > self.green_after:
                for r in self.runs:
                    r["status"], r["conclusion"] = "completed", "success"
        if (self.fail and path.startswith(self.fail)
                and (self.fail_limit is None or self.fail_count < self.fail_limit)):
            self.fail_count += 1
            raise gate_mod.ApiError(f"HTTP {self.fail_status} from {path}: try again",
                                    self.fail_status, self.fail_retry_after)
        page, per = int(params.get("page", 1)), int(params.get("per_page", 30))
        if path.endswith("/actions/runs"):
            want = params.get("head_sha")
            body = self.runs if self.ignore_head_sha else [r for r in self.runs if r["head_sha"] == want]
            return {"workflow_runs": page_of(body, page, per)}
        if path.endswith("/check-runs"):
            want = path.split("/commits/")[1].split("/")[0]
            body = [c for c in self.checks
                    if self.ignore_head_sha or c["head_sha"] == want]
            return {"check_runs": page_of(body, page, per)}
        if path.endswith("/actions/workflows"):
            return {"total_count": len(self.workflows),
                    "workflows": page_of([{"name": w} for w in self.workflows], page, per)}
        raise AssertionError(f"unexpected path {path}")


def page_of(body, page, per):
    return body[(page - 1) * per:page * per]

class GoingGreen(FakeAPI):
    """CI is still running for the first `polls` reads of the runs, then succeeds."""

    def __init__(self, polls, **kw):
        super().__init__(**kw)
        self.polls, self.seen = polls, 0

    def __call__(self, path, params):
        if path.endswith("/actions/runs"):
            self.seen += 1
            if self.seen > self.polls:
                for r in self.runs:
                    r["status"], r["conclusion"] = "completed", "success"
        return super().__call__(path, params)


def QUIET(line: str) -> None:
    """A progress sink that drops the line: for checks about the verdict, not the log."""
    return None


class Clock:
    """A clock the gate advances by sleeping, so a bounded wait is measured, not waited."""

    def __init__(self):
        self.t, self.slept = 0.0, []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds

    def now(self):
        return self.t


class AppearsAfter(FakeAPI):
    """A required workflow whose run is created `polls` reads into the wait.

    GitHub answers a push by creating the run seconds later, and a tag can follow its
    merge by less than that: this is the race the short `--missing-run-minutes` bound
    has to survive without waiting an hour for a run that was never coming.
    """

    def __init__(self, polls, late, **kw):
        super().__init__(**kw)
        self.polls, self.late, self.seen = polls, late, 0

    def __call__(self, path, params):
        if path.endswith("/actions/runs"):
            self.seen += 1
            if self.seen == self.polls + 1:
                self.runs.append(self.late)
        return super().__call__(path, params)


def green_api(**kw):
    return FakeAPI(runs=[wf_run("CI", run_id=11, suite=110), wf_run("Security", run_id=12, suite=120)],
                   checks=[job("lint", 110), job("tests (no browser)", 110), job("CI ok", 110),
                           job("secrets", 120), job("static analysis", 120)], **kw)


def verdict(api, extra=()) -> tuple[int, str, str]:
    """main() with the API handed in: the contract the workflow step relies on.

    Returns the exit status, what the log saw and what the gate wrote to the job
    summary, which is written to a file of the check's own so that nothing this suite
    invents can reach the summary of the CI run that runs it.
    """
    out = io.StringIO()
    summary = TMP / f"summary-{next(SUMMARY_IDS)}"
    argv = ["--repo", REPO, "--sha", SHA, "--known-failures", "", "--wait-minutes", "0", *extra]
    with redirect_stdout(out), private_summary(summary):
        code = gate_mod.main(argv, fetch=api)
    return code, out.getvalue(), summary.read_text() if summary.exists() else ""


class ApiHandler(BaseHTTPRequestHandler):
    """The three endpoints over real HTTP.

    `throttle` makes the first that-many reads answer the way GitHub answers a rate
    limit - a 403 with `Retry-After` and `x-ratelimit-remaining: 0` - because the
    gate's whole reading of a 403 turns on headers it cannot invent.
    """

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's name
        url = urlparse(self.path)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        headers: dict[str, str] = {"Content-Type": "application/json"}
        status = 200
        if self.server.throttle and self.server.throttled < self.server.throttle:
            self.server.throttled += 1
            status = self.server.throttle_status
            headers.update({"Retry-After": str(self.server.throttle_after),
                            "x-ratelimit-remaining": "0",
                            "x-ratelimit-reset": str(int(time.time())
                                                     + self.server.throttle_after)})
            payload = json.dumps({"message": "You have exceeded a secondary rate limit"})
        else:
            try:
                body = self.server.routes(url.path, params)
                payload = json.dumps(body)
            except gate_mod.ApiError as exc:  # a broken read answers like GitHub
                status, payload = 502, json.dumps({"message": str(exc)})
        raw = payload.encode()
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve(api, throttle=0, throttle_status=403, throttle_after=1) -> tuple[ThreadingHTTPServer, str]:
    """Serve `api` on a loopback port and hand back the server and its API root."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), ApiHandler)
    server.routes = lambda path, params: api(path, params)
    server.throttle, server.throttled = throttle, 0
    server.throttle_status, server.throttle_after = throttle_status, throttle_after
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def gate_command(api_base, extra=()) -> list[str]:
    return [sys.executable, str(ROOT / "scripts" / "release_ci_gate.py"),
            "--repo", REPO, "--sha", SHA, "--api-base", api_base,
            "--known-failures", "", "--wait-minutes", "0", "--interval-seconds", "0", *extra]


def cli(api, extra=(), env=None, bare=False) -> tuple[int, str, str]:
    """Run the real script as a command against a local stand-in for the GitHub API.

    Returns the exit status, what the job log saw, and what the run wrote to the
    job summary file the Actions runner would have set. `bare` leaves out the
    wait and interval flags, so a test can see what the environment alone decides.
    """
    server, api_base = serve(api)
    summary = TMP / f"summary-{next(SUMMARY_IDS)}"
    cmd = ([sys.executable, str(ROOT / "scripts" / "release_ci_gate.py"),
            "--repo", REPO, "--sha", SHA, "--api-base", api_base,
            "--known-failures", "", *extra] if bare else gate_command(api_base, extra))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              env={**os.environ, "GITHUB_ACTIONS": "true",
                                   "GITHUB_STEP_SUMMARY": str(summary), **(env or {})})
    finally:
        server.shutdown()
        server.server_close()
    text = summary.read_text() if summary.exists() else ""
    return proc.returncode, proc.stdout + proc.stderr, text


def main() -> int:
    # The happy path, which must stay open.
    code, out, _ = verdict(green_api())
    check("green CI and Security on the tagged commit publish", code == 0 and "OK:" in out, out.strip())

    # A failing run refuses, naming the workflow and the job.
    api = green_api()
    api.runs[0]["conclusion"] = "failure"
    api.checks[1].update(conclusion="failure")
    code, out, _ = verdict(api)
    check("a tag on a commit whose CI run failed is refused", code == 1 and "REFUSED" in out, out.strip())
    check("the refusal names the failing job",
          'CI: job "tests (no browser)" concluded failure' in out, out)
    check("the refusal links the run", "actions/runs/11" in out, out)

    api = green_api()
    api.runs[1]["conclusion"] = "failure"
    api.checks[4].update(conclusion="failure")
    code, out, _ = verdict(api)
    check("a failing Security job is refused too, by name",
          code == 1 and 'Security: job "static analysis"' in out, out)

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
                               sleep=clock.sleep, clock=clock.now, say=QUIET)
    check("an unfinished run is waited for, bounded, then refused",
          blocked.blocked and any("CI: queued" in b and "60 minutes" in b for b in blocked.blocked),
          blocked.blocked)
    check("the wait actually waited", len(clock.slept) > 2 and sum(clock.slept) >= 60, clock.slept)

    clock = Clock()
    api = GoingGreen(2, runs=[wf_run("CI", run_id=11, suite=110, status="in_progress", conclusion=None),
                             wf_run("Security", run_id=12, suite=120)],
                     checks=[job("tests (no browser)", 110)])
    verdict_after = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                     sleep=clock.sleep, clock=clock.now, say=QUIET)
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
                                checks=[job("tests (browser)", 20, conclusion="failure")],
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
                              sleep=clock.sleep, clock=clock.now, say=QUIET)
    check("a required workflow the repository does not define refuses at once",
          result.blocked and any("no workflow named `Security`" in b for b in result.blocked)
          and not clock.slept, result.blocked or clock.slept)

    # A workflow that never ran is not a workflow that is still going. Waiting the
    # full --wait-minutes for it would spend an hour re-reading an empty answer, so
    # the short --missing-run-minutes bound is the one that fires.
    clock = Clock()
    api = green_api()
    api.runs = [api.runs[0]]                      # Security never reported
    lines: list[str] = []
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                               sleep=clock.sleep, clock=clock.now, say=lines.append)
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
                       checks=[job("lint", 110), job("tests (no browser)", 110)])
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                               sleep=clock.sleep, clock=clock.now, say=QUIET)
    check("a run created moments after the commit is waited for, not refused",
          not result.blocked and len(clock.slept) == 2, result.blocked or clock.slept)

    # A shorter wait than the missing bound: the wait is what expires, and says so.
    clock = Clock()
    api = green_api()
    api.runs = [api.runs[0]]
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 1, 20,
                               sleep=clock.sleep, clock=clock.now, say=QUIET)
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
                               missing_minutes=0)
    check("--missing-run-minutes 0 refuses a workflow that has reported nothing at once",
          result.blocked and not clock.slept, result.blocked or clock.slept)

    # The known-failures escape hatch.
    failing = green_api()
    failing.runs[0]["conclusion"] = "failure"
    failing.checks[1].update(conclusion="failure")
    entry = {"check": "tests (no browser)", "workflow": "CI",
             "reason": "quarantined while the flake is fixed", "issue": "#77"}
    out = io.StringIO()
    with redirect_stdout(out):
        blocked = gate_mod.run_gate(failing, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET)
    check("an accepted failing check publishes, said out loud",
          not blocked.blocked and any("accepted as a known failure" in a and "#77" in a
                                      for a in blocked.accepted), blocked.accepted or blocked.blocked)

    wrong = {**entry, "workflow": "Security"}
    out = io.StringIO()
    with redirect_stdout(out):
        blocked = gate_mod.run_gate(failing, REPO, SHA, ["CI", "Security"], [wrong], 0, 0)
    check("an entry for another workflow does not lift this one",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    # The run failed *and* the job is unfinished: the pass through `evaluate` that
    # looks at jobs is reached, and it is the guard below that must refuse the entry.
    api = green_api()
    api.runs[0].update(conclusion="failure")
    api.checks[1].update(status="in_progress", conclusion=None)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET)
    check("an unfinished job can never be accepted away",
          blocked.blocked and not blocked.accepted
          and any('CI: job "tests (no browser)" in_progress' in b for b in blocked.blocked),
          (blocked.blocked, blocked.accepted))

    # The pair is the identity: an entry says which workflow *and* which job, so one
    # entry can never cover a same-named job in the other workflow.
    both = green_api()
    both.runs[0].update(conclusion="failure")
    both.runs[1].update(conclusion="failure")
    both.checks[1].update(conclusion="failure")                       # CI: tests (no browser)
    both.checks[4].update(conclusion="failure")                       # Security: static analysis
    both.checks.append(job("tests (no browser)", 120, conclusion="failure"))   # Security, same name
    both.checks.append(job("static analysis", 110, conclusion="failure"))      # CI, same name
    pair = [{**entry, "check": c, "workflow": w} for c, w in
            (("tests (no browser)", "CI"), ("static analysis", "Security"),
             ("static analysis", "CI"), ("tests (no browser)", "Security"))]
    blocked = gate_mod.run_gate(both, REPO, SHA, ["CI", "Security"], pair, 0, 0, say=QUIET)
    check("the same job name in two workflows is two decisions, both recorded and both used",
          not blocked.blocked and len(blocked.accepted) == 4 and not blocked.stale,
          (blocked.accepted, blocked.stale))

    # An allowance scoped to Security must not count as used because CI accepted a
    # same-named job; a dead entry has to keep being reported until it is removed.
    half = green_api()
    half.runs[0].update(conclusion="failure")
    half.checks[1].update(conclusion="failure")
    blocked = gate_mod.run_gate(half, REPO, SHA, ["CI", "Security"],
                                [entry, {**entry, "workflow": "Security"}], 0, 0, say=QUIET)
    check("an allowance scoped to another workflow is still reported as stale",
          not blocked.blocked and any("Security" in s and "remove that entry" in s
                                      for s in blocked.stale), blocked.stale)

    # A missing `workflow` is a wildcard smuggled in through a key, so an entry that
    # skips it lifts nothing at all - even handed straight to the gate.
    unnamed = {k: v for k, v in entry.items() if k != "workflow"}
    blocked = gate_mod.run_gate(failing, REPO, SHA, ["CI", "Security"], [unnamed], 0, 0, say=QUIET)
    check("an entry with no workflow waives nothing, so the hole cannot be reached at all",
          blocked.blocked and not blocked.accepted, (blocked.blocked, blocked.accepted))

    api = green_api()
    api.runs[0].update(conclusion="cancelled")
    api.checks[1].update(conclusion="cancelled")
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET)
    check("a cancelled job cannot be accepted away either",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    api = green_api()
    api.runs[0].update(conclusion="failure")
    api.checks = [c for c in api.checks if c["check_suite"]["id"] != 110]
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET)
    check("a failed run whose jobs cannot be seen is refused, never accepted",
          blocked.blocked and any("named no failing job" in b for b in blocked.blocked), blocked.blocked)

    blocked = gate_mod.run_gate(green_api(), REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET)
    check("an allowance that matches nothing is said out loud and removed by whoever added it",
          not blocked.blocked and any("remove that entry" in s for s in blocked.stale), blocked.stale)

    # The API itself is not something the list can waive.
    api = green_api(fail=f"/repos/{REPO}/actions/runs")
    code, out, _ = verdict(api, [])
    check("an unreadable API is a refusal, not a pass",
          code == 1 and "could not be read" in out, out.strip())
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0, say=QUIET)
    check("the known-failures list cannot waive an unreadable API",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=502)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                sleep=clock.sleep, clock=clock.now, say=QUIET)
    check("a failed read is retried inside the wait, then refused with the reason",
          blocked.blocked and len(clock.slept) > 2 and "502" in blocked.blocked[0],
          (blocked.blocked[:1], len(clock.slept)))

    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                sleep=clock.sleep, clock=clock.now, say=QUIET)
    check("a read the token is not allowed to make refuses at once, not after an hour",
          blocked.blocked and not clock.slept and "actions:read" in blocked.blocked[0],
          (blocked.blocked[:1], clock.slept))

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

    # The throttle is read from the response, then waited out - inside the wait,
    # honouring the header, and without ever blaming the token.
    # The throttle is a wait, so a gate with a wait to spend reads again and publishes;
    # the same 403 with no wait left refuses as an unfinished read, never as a
    # permissions problem.
    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403, fail_retry_after=30.0,
                    fail_limit=1)
    after = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                              sleep=clock.sleep, clock=clock.now, say=QUIET)
    check("a 403 that says rate limited is retried inside the wait, then publishes",
          not after.blocked and not after.pending, after.blocked or after.pending)
    check("the retry waits at least as long as GitHub asked for, not just the interval",
          clock.slept[:1] == [30.0], clock.slept[:3])

    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403, fail_retry_after=45.0,
                    fail_limit=1)
    gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                      sleep=clock.sleep, clock=clock.now, say=QUIET)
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
                                sleep=clock.sleep, clock=clock.now, say=QUIET)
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
            env={**os.environ, "GITHUB_ACTIONS": "false", "GITHUB_STEP_SUMMARY": str(summary)})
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
                                sleep=clock.sleep, clock=clock.now, say=lines.append)
    checks_that_waited = [ln for ln in lines if "waiting" in ln and "CI: queued" in ln]
    check("every poll says what is still unfinished", len(checks_that_waited) > 2, checks_that_waited[:2])
    re_reading = [ln for ln in lines if "re-reading in" in ln]
    check("every poll says how long is left and names the bound it counts down",
          all("of the 60 minutes wait left" in ln and "RELEASE_GATE_WAIT_MINUTES" in ln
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
    check("the wait it waited is the one it was given", 3.0 <= waited < 8.0, f"{waited:.1f}s")
    check("the log echoed the wait instead of hanging silently",
          out.count("  waiting  read") >= 3, out.strip()[-400:])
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
          code == 1 and "Security: no run reported" in out and waited < 10, f"{waited:.1f}s")
    check("and the refusal it logs names the short bound, not the wait",
          "--missing-run-minutes" in out and "0.05 minute" not in out
          and "3 seconds" in out, out.strip()[-400:])
    check("with the same words in the job summary",
          "Security: no run reported" in summary and "RELEASE_GATE_MISSING_RUN_MINUTES" in summary,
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

    ok_entry = {"check": "tests (browser)", "workflow": "CI", "reason": "flake", "issue": "#77"}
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
    check("the same job in two workflows is two decisions, not a duplicate",
          lint_problems({"failures": [ok_entry, {**ok_entry, "workflow": "Security"}]}) == [],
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
    linted = io.StringIO()
    with redirect_stdout(linted):
        code = gate_mod.main(["--lint-known-failures", str(bad_list)])
    check("--lint-known-failures reports the same defect for the dry run",
          code == 1 and "wildcard" in linted.getvalue(), linted.getvalue().strip())

    # The file this repository commits, and how the workflow calls it.
    committed = ROOT / ".github" / "release-known-failures.json"
    linted = io.StringIO()
    with redirect_stdout(linted):
        code = gate_mod.main(["--lint-known-failures", str(committed)])
    body = json.loads(committed.read_text())
    check("this repository's known-failures list is valid", code == 0, linted.getvalue().strip())
    check("and accepts nothing today, so every release needs a green commit",
          body.get("failures") == [], body)

    # The prose and the schema are one rule, so neither can drift from the other in
    # the one mechanism that can turn a red job into a published release.
    about = str(body.get("_about", ""))
    contributing = (ROOT / "CONTRIBUTING.md").read_text()
    for key in sorted(gate_mod.ENTRY_KEYS):
        check(f"the file's own `_about` names `{key}` as required", f"`{key}`" in about,
              about[:120])
        check(f"and CONTRIBUTING names `{key}` as required", f"`{key}`" in contributing,
              f"missing `{key}` in the release section")

    # The required-workflow list is parsed here and nowhere else, because a workflow
    # name may hold spaces and a comma is the only separator.
    check("a workflow name may hold spaces",
          gate_mod.parse_workflows("CI, PR title ,Android,") == ["CI", "PR title", "Android"],
          gate_mod.parse_workflows("CI, PR title ,Android,"))
    out = io.StringIO()
    with redirect_stdout(out):
        code = gate_mod.main(["--workflows", "CI, Release dry run, Security", "--list-required"])
    check("--list-required prints the names the gate itself would use, one per line",
          code == 0 and out.getvalue().splitlines() == ["CI", "Release dry run", "Security"],
          out.getvalue())
    out = io.StringIO()
    with redirect_stdout(out):
        code = gate_mod.main(["--workflows", " , ", "--list-required"])
    check("a required list that names nothing is bad input here too", code == 2, out.getvalue())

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
    api.checks[1].update(conclusion="failure")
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

    # Isolation, proved: the gate writes a job summary when the environment names one,
    # and this suite names one because it runs inside CI. If the isolation at the top of
    # this file is removed, the file the runner owns gains a section and this fails.
    own = (TMP / "summary-1").read_text()
    check("the gate really does write a job summary when the environment names one",
          "Release gate for" in own and "Gate passed:" in own, own[:160])
    leaked = RUNNER_OWNED.read_text() if RUNNER_OWNED.is_file() else ""
    check("and none of this suite's gate sections reached the CI job summary it runs in",
          "Release gate for" not in leaked and SHA not in leaked, leaked[-200:])

    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
